"""AstrBot API 桩模块：把 ``astrbot.api.*`` 映射到忆梦的插件运行时。

AstrBot 插件在 import 时就会 ``from astrbot.api.star import Star, register`` 等，
所以加载前必须把这些模块装进 ``sys.modules``。这里只实现「能跑起来」的子集：

- 消息组件与消息链（``Plain`` / ``Image`` / ``At`` / ``Reply`` …，``MessageEventResult``）
- ``AstrMessageEvent``（包着忆梦的 ``MessageEvent``，结果与 stop / llm 标志可读写）
- ``Context``（对接 ``PluginHost``：插件列表、配置、主动发消息、注册工具 / 任务、LLM 生成）
- ``Star`` 基类与 ``register`` 装饰器
- ``filter`` 装饰器：把处理器登记成 ``_ASTRBOT_FILTERS``，由 loader 分类注册

没转译的 API 一律抛 ``AstrBotAPIError``（同时是 ``NotImplementedError`` 与 ``AttributeError``）
并写明缺什么，不静默吞掉——插件作者能从插件页的错误里看到原因。
"""

from __future__ import annotations

import asyncio
import enum
import logging
import re
import sys
import types
from typing import Any

from edream.async_utils import run_with_timeout
from edream.core.decision import LLMRequest

logger = logging.getLogger("edream.plugins.astrbot")

_FILTER_ATTR = "_edream_astrbot_filters"


# ---------------------------------------------------------------- 消息组件


class ComponentType(str, enum.Enum):
    Plain = "Plain"
    Image = "Image"
    Record = "Record"
    Video = "Video"
    At = "At"
    AtAll = "AtAll"
    Face = "Face"
    Reply = "Reply"
    Share = "Share"
    Json = "Json"
    Node = "Node"
    Nodes = "Nodes"
    Forward = "Forward"
    File = "File"
    Poke = "Poke"
    Unknown = "Unknown"


class BaseMessageComponent:
    """消息组件基类：字段全部按关键字收下，未知字段忽略。"""

    type: ComponentType | None = None

    def __init__(self, **kwargs: Any) -> None:
        for key, value in kwargs.items():
            setattr(self, key, value)

    def to_text(self) -> str:
        return f"[{getattr(self.type, 'value', self.__class__.__name__)}]"

    def __repr__(self) -> str:  # 不把 base64 / 长文本打进日志
        return f"{self.__class__.__name__}()"


class Plain(BaseMessageComponent):
    type = ComponentType.Plain

    def __init__(self, text: str, convert: bool = True, **_: Any) -> None:
        super().__init__(text=str(text), convert=convert)

    def to_text(self) -> str:
        return str(getattr(self, "text", ""))


class At(BaseMessageComponent):
    type = ComponentType.At

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)

    def to_text(self) -> str:
        return f"@{getattr(self, 'qq', '')}"


class AtAll(At):
    type = ComponentType.AtAll

    def to_text(self) -> str:
        return "@全体成员"


class Reply(BaseMessageComponent):
    type = ComponentType.Reply

    def to_text(self) -> str:
        return "[回复]"


class Image(BaseMessageComponent):
    type = ComponentType.Image

    def to_text(self) -> str:
        return "[图片]"


class Record(BaseMessageComponent):
    type = ComponentType.Record

    def to_text(self) -> str:
        return "[语音]"


class Video(BaseMessageComponent):
    type = ComponentType.Video

    def to_text(self) -> str:
        return "[视频]"


class Face(BaseMessageComponent):
    type = ComponentType.Face

    def to_text(self) -> str:
        return "[表情]"


class File(BaseMessageComponent):
    type = ComponentType.File

    def to_text(self) -> str:
        return "[文件]"


class Share(BaseMessageComponent):
    type = ComponentType.Share

    def to_text(self) -> str:
        return f"[分享] {getattr(self, 'title', '') or getattr(self, 'url', '')}".strip()


class Json(BaseMessageComponent):
    type = ComponentType.Json

    def to_text(self) -> str:
        return "[JSON]"


class Node(BaseMessageComponent):
    type = ComponentType.Node


class Nodes(BaseMessageComponent):
    type = ComponentType.Nodes


class Forward(BaseMessageComponent):
    type = ComponentType.Forward


class Poke(BaseMessageComponent):
    type = ComponentType.Poke


class Unknown(BaseMessageComponent):
    type = ComponentType.Unknown


class _GenericComponent(BaseMessageComponent):
    """RPS / Dice / Shake / Location / Music / Contact / 交互按钮等：只保证能构造。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(**kwargs)


class RPS(_GenericComponent):
    type = ComponentType.Unknown


class Dice(_GenericComponent):
    type = ComponentType.Unknown


class Shake(_GenericComponent):
    type = ComponentType.Unknown


class Location(_GenericComponent):
    type = ComponentType.Unknown


class Music(_GenericComponent):
    type = ComponentType.Unknown


class Contact(_GenericComponent):
    type = ComponentType.Unknown


class Button(_GenericComponent):
    type = ComponentType.Unknown


class ActionRow(_GenericComponent):
    type = ComponentType.Unknown


class ButtonInteraction(_GenericComponent):
    type = ComponentType.Unknown


class InteractiveView(_GenericComponent):
    type = ComponentType.Unknown


class ViewContext(_GenericComponent):
    type = ComponentType.Unknown


class UIInteraction(_GenericComponent):
    type = ComponentType.Unknown


class AstrBotAPIError(NotImplementedError, AttributeError):
    """未转译的 AstrBot API。

    既是 ``NotImplementedError``（直接调用时能看见「缺什么」），又是 ``AttributeError``
    （插件里 ``hasattr(context, "xxx")`` / ``getattr(context, "xxx", None)`` 这类探测
    按「没有这个属性」走兜底，不会被异常掀掉）。
    """


class _Completed:
    """已完成的空操作：``await`` 它立即返回（send 没有可发内容时的返回值）。"""

    __slots__ = ()

    def __await__(self) -> Any:
        return iter(())


_COMPLETED = _Completed()

# 这些组件没法用文字表达（图片 / 语音 / 文件 / 合并转发…）：忆梦的出站只有文本，
# 只能降级成占位符；每个类型提醒一次，免得刷屏
_NON_TEXT_COMPONENTS = (Image, Record, Video, File, Json, Node, Nodes, Forward, Poke, Unknown)
_WARNED_COMPONENTS: set[str] = set()


def _warn_non_text(component: BaseMessageComponent) -> None:
    name = type(component).__name__
    if name in _WARNED_COMPONENTS:
        return
    _WARNED_COMPONENTS.add(name)
    logger.warning(
        "AstrBot 插件的消息链含 %s 组件，忆梦的出站目前只有文本，已降级成占位符", name
    )


def _log_task_error(task: "asyncio.Task[Any]") -> None:
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.warning("AstrBot 插件的后台任务异常: %s", error)


def chain_to_text(chain: Any) -> str:
    """消息链转纯文本：文本原样，图片 / 语音 / @ 等转成占位符。"""
    if chain is None:
        return ""
    if isinstance(chain, str):
        return chain
    if isinstance(chain, BaseMessageComponent):
        if isinstance(chain, _NON_TEXT_COMPONENTS):
            _warn_non_text(chain)
        return chain.to_text()
    if isinstance(chain, (list, tuple)):
        return "".join(chain_to_text(item) for item in chain)
    getter = getattr(chain, "get_plain_text", None)
    if callable(getter):
        return str(getter())
    return str(chain)


# ---------------------------------------------------------------- 消息链与结果


class EventResultType(enum.Enum):
    CONTINUE = enum.auto()
    STOP = enum.auto()


class ResultContentType(enum.Enum):
    LLM_RESULT = enum.auto()
    AGENT_RUNNER_ERROR = enum.auto()
    GENERAL_RESULT = enum.auto()
    STREAMING_RESULT = enum.auto()
    STREAMING_FINISH = enum.auto()


class MessageChain:
    def __init__(self, chain: list[BaseMessageComponent] | None = None) -> None:
        self.chain: list[BaseMessageComponent] = list(chain or [])
        self.type: str | None = None
        self.use_markdown_: bool | None = None

    def derive(self, chain: list[BaseMessageComponent] | None = None) -> "MessageChain":
        return MessageChain(self.chain if chain is None else chain)

    def message(self, message: str) -> "MessageChain":
        self.chain.append(Plain(message))
        return self

    def at(self, name: str, qq: str | int) -> "MessageChain":
        self.chain.append(At(qq=str(qq), name=name))
        return self

    def at_all(self) -> "MessageChain":
        self.chain.append(AtAll())
        return self

    def error(self, message: str) -> "MessageChain":
        self.chain.append(Plain(message))
        self.type = "error"
        return self

    def url_image(self, url: str) -> "MessageChain":
        self.chain.append(Image(url=url))
        return self

    def file_image(self, path: str) -> "MessageChain":
        self.chain.append(Image(file=path, path=path))
        return self

    def base64_image(self, base64_str: str) -> "MessageChain":
        self.chain.append(Image(file=f"base64://{base64_str}"))
        return self

    def use_t2i(self, use_t2i: bool) -> "MessageChain":
        self.type = "t2i" if use_t2i else None
        return self

    def use_markdown(self, use: bool | None = True) -> "MessageChain":
        self.use_markdown_ = use
        return self

    def get_plain_text(self, with_other_comps_mark: bool = False) -> str:
        if with_other_comps_mark:
            return chain_to_text(self.chain)
        return "".join(
            str(getattr(item, "text", "")) for item in self.chain if isinstance(item, Plain)
        )

    def squash_plain(self) -> "MessageChain":
        merged: list[BaseMessageComponent] = []
        for item in self.chain:
            if isinstance(item, Plain) and merged and isinstance(merged[-1], Plain):
                merged[-1] = Plain(str(merged[-1].text) + str(item.text))
            else:
                merged.append(item)
        self.chain = merged
        return self


class MessageEventResult(MessageChain):
    def __init__(self, chain: list[BaseMessageComponent] | None = None) -> None:
        super().__init__(chain)
        self.result_type: EventResultType | None = None
        self.result_content_type: ResultContentType | None = None
        self.async_stream: Any = None

    def stop_event(self) -> "MessageEventResult":
        self.result_type = EventResultType.STOP
        return self

    def continue_event(self) -> "MessageEventResult":
        self.result_type = EventResultType.CONTINUE
        return self

    def is_stopped(self) -> bool:
        return self.result_type == EventResultType.STOP

    def set_async_stream(self, stream: Any) -> "MessageEventResult":
        self.async_stream = stream
        return self

    def set_result_content_type(self, typ: ResultContentType) -> "MessageEventResult":
        self.result_content_type = typ
        return self

    def is_llm_result(self) -> bool:
        return self.result_content_type == ResultContentType.LLM_RESULT

    def is_model_result(self) -> bool:
        return self.result_content_type == ResultContentType.LLM_RESULT


class CommandResult(MessageEventResult):
    """旧 API 兼容名。"""


# ---------------------------------------------------------------- 平台消息对象


class MessageType(str, enum.Enum):
    GROUP_MESSAGE = "GroupMessage"
    FRIEND_MESSAGE = "FriendMessage"
    OTHER_MESSAGE = "OtherMessage"


class MessageMember:
    def __init__(self, user_id: str = "", nickname: str | None = None, **_: Any) -> None:
        self.user_id = str(user_id)
        self.nickname = nickname


class Group:
    def __init__(
        self,
        group_id: str = "",
        group_name: str | None = None,
        group_avatar: str | None = None,
        group_owner: str | None = None,
        group_admins: list[str] | None = None,
        members: list[MessageMember] | None = None,
        member_count: int | None = None,
        **_: Any,
    ) -> None:
        self.group_id = str(group_id)
        self.group_name = group_name
        self.group_avatar = group_avatar
        self.group_owner = group_owner
        self.group_admins = group_admins
        self.members = members
        self.member_count = member_count


class AstrBotMessage:
    def __init__(self, **kwargs: Any) -> None:
        self.type: MessageType = MessageType.OTHER_MESSAGE
        self.self_id: str = "edream"
        self.session_id: str = ""
        self.message_id: str = ""
        self.group: Group | None = None
        self.sender: MessageMember = MessageMember()
        self.message: list[BaseMessageComponent] = []
        self.message_str: str = ""
        self.raw_message: Any = None
        self.timestamp: int = 0
        for key, value in kwargs.items():
            setattr(self, key, value)


class PlatformMetadata:
    def __init__(self, name: str = "edream", description: str = "", **_: Any) -> None:
        self.name = name
        self.description = description


class Platform:
    """占位：忆梦没有 AstrBot 的平台适配器对象。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise NotImplementedError("AstrBot 平台适配器对象未转译")


# ---------------------------------------------------------------- 事件


class AstrMessageEvent:
    """包着忆梦 ``MessageEvent`` 的 AstrBot 事件。

    结果相关字段（``set_result`` / ``stop_event`` / ``should_call_llm`` /
    ``request_llm``）由 loader 在调用完处理器后读取，决定怎么落地。
    """

    def __init__(self, raw: Any, host: Any, *, admin: bool = False) -> None:
        self._raw = raw
        self._host = host
        self._admin = admin
        self._result: MessageEventResult | None = None
        self._stopped = False
        self._call_llm = True
        self._extra: dict[str, Any] = {}
        self.llm_request: LLMRequest | None = None
        self.bot: Any = None  # 平台 bot 对象未转译
        try:
            # 处理器可能在工作线程里跑（同步处理器），出站要回到主循环
            self._loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

        group_id = str(getattr(raw, "group_id", "") or "")
        user_id = str(getattr(raw, "user_id", "") or "")
        message_obj = AstrBotMessage()
        message_obj.type = MessageType.GROUP_MESSAGE if group_id else MessageType.FRIEND_MESSAGE
        message_obj.session_id = group_id or user_id
        message_obj.message_id = str(getattr(raw, "event_id", "") or "")
        message_obj.group = Group(group_id=group_id) if group_id else None
        message_obj.sender = MessageMember(
            user_id=user_id, nickname=str(getattr(raw, "sender_name", "") or "")
        )
        message_obj.message = [Plain(str(getattr(raw, "content", "") or ""))]
        message_obj.message_str = str(getattr(raw, "content", "") or "")
        message_obj.raw_message = raw
        message_obj.timestamp = int(float(getattr(raw, "timestamp", 0) or 0))
        self.message_obj = message_obj
        platform = str(getattr(raw, "platform", "") or "console")
        self.unified_msg_origin = (
            f"{platform}:{'GroupMessage' if group_id else 'FriendMessage'}:{group_id or user_id}"
        )
        self.session_id = group_id or user_id

    # ---------- 基础信息 ----------

    def get_platform_name(self) -> str:
        """平台类型（qq_onebot / console …）：AstrBot 的过滤器按类型名判断。

        忆梦的 ``platform`` 是实例 id（用户自己起的名字），拿它去比适配器类型会让所有
        ``platform_adapter_type`` 过滤器永久不匹配。
        """
        return str(
            getattr(self._raw, "platform_type", "")
            or getattr(self._raw, "platform", "")
            or "console"
        )

    def get_platform_id(self) -> str:
        return str(getattr(self._raw, "platform", "") or self.get_platform_name())

    def get_message_str(self) -> str:
        return self.message_obj.message_str

    def get_message_outline(self) -> str:
        return self.message_obj.message_str[:100]

    def get_messages(self) -> list[BaseMessageComponent]:
        return list(self.message_obj.message)

    def get_message_type(self) -> MessageType:
        return self.message_obj.type

    def get_session_id(self) -> str:
        return self.session_id

    def get_group_id(self) -> str:
        return str(getattr(self._raw, "group_id", "") or "")

    def get_self_id(self) -> str:
        return self.message_obj.self_id

    def get_sender_id(self) -> str:
        return str(getattr(self._raw, "user_id", "") or "")

    def get_sender_name(self) -> str:
        return str(getattr(self._raw, "sender_name", "") or self.get_sender_id())

    def is_private_chat(self) -> bool:
        return not self.get_group_id()

    def is_wake_up(self) -> bool:
        return True

    def is_admin(self) -> bool:
        return self._admin

    def set_extra(self, key: str, value: Any) -> None:
        self._extra[key] = value

    def get_extra(self, key: str | None = None, default: Any = None) -> Any:
        if key is None:
            return self._extra
        return self._extra.get(key, default)

    def clear_extra(self) -> None:
        self._extra.clear()

    def track_temporary_local_file(self, path: str) -> None:
        return None

    def untrack_temporary_local_file(self, path: str) -> None:
        return None

    def cleanup_temporary_local_files(self) -> None:
        return None

    # ---------- 结果与流程控制 ----------

    def set_result(self, result: MessageEventResult | str) -> None:
        self._result = MessageEventResult().message(result) if isinstance(result, str) else result

    def get_result(self) -> MessageEventResult | None:
        return self._result

    def clear_result(self) -> None:
        self._result = None

    def make_result(self) -> MessageEventResult:
        return MessageEventResult()

    def plain_result(self, text: str) -> MessageEventResult:
        return MessageEventResult().message(text)

    def image_result(self, url_or_path: str) -> MessageEventResult:
        return MessageEventResult([Image(url=url_or_path)])

    def chain_result(self, chain: list[BaseMessageComponent]) -> MessageEventResult:
        return MessageEventResult(chain)

    def stop_event(self) -> None:
        self._stopped = True

    def continue_event(self) -> None:
        self._stopped = False

    def is_stopped(self) -> bool:
        return self._stopped

    def should_call_llm(self, call_llm: bool) -> None:
        self._call_llm = bool(call_llm)

    def needs_llm(self) -> bool:
        return self._call_llm

    def request_llm(
        self,
        prompt: str,
        func_tool_manager: Any = None,
        session_id: str | None = None,
        image_urls: list[str] | None = None,
        **_: Any,
    ) -> None:
        """请求主程序用给定 prompt 调一次 LLM，结果作为本事件的回复。"""
        self.llm_request = LLMRequest(
            system_prompt="",
            prompt=str(prompt),
            contexts=[],
            session_id=session_id or self.session_id,
            image_urls=list(image_urls or []),
            func_tool=func_tool_manager,
        )

    async def process_buffer(self, buffer: str, pattern: re.Pattern[str]) -> str:
        return pattern.sub("", buffer)

    # ---------- 出站 ----------

    def send(self, message: Any) -> Any:
        """发一条消息，返回可等待对象：``await event.send(...)`` 照常工作。

        不 await 也会真的发出去——同步处理器在线程里跑，``event.send()`` 产生的协程永远
        没人 await，消息会静默丢失。
        """
        text = chain_to_text(message)
        if not text.strip():
            return _COMPLETED
        coro = self._deliver(text)
        try:
            running: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is not None:
            return asyncio.ensure_future(coro)
        loop = self._loop
        if loop is None or loop.is_closed():
            coro.close()
            logger.warning("AstrBot 插件请求发送消息，但找不到事件循环，已丢弃")
            return _COMPLETED
        return asyncio.run_coroutine_threadsafe(coro, loop)

    async def _deliver(self, text: str) -> None:
        try:
            await self._host.agent.deliver_reply(self._raw, text)
        except Exception:  # noqa: BLE001 — 没人 await 的任务不能把异常留给事件循环
            logger.exception("AstrBot 插件发送消息失败")

    async def react(self, emoji: str) -> None:
        logger.debug("AstrBot 插件请求表情回应，未转译: %s", emoji)

    async def send_typing(self) -> None:
        return None

    async def stop_typing(self) -> None:
        return None

    async def send_streaming(self, *args: Any, **kwargs: Any) -> None:
        logger.warning("AstrBot 插件使用了流式发送（send_streaming），未转译")

    async def get_group(self, group_id: str | None = None, **_: Any) -> Group | None:
        if group_id and group_id != self.get_group_id():
            return None
        return self.message_obj.group

    # ---------- 未转译的交互 ----------

    def is_button_interaction(self) -> bool:
        return False

    def get_button_interaction(self) -> None:
        return None

    def get_ui_interaction(self) -> None:
        return None

    def view_result(self, *args: Any, **kwargs: Any) -> None:
        logger.warning("AstrBot 插件使用了交互视图（view_result），未转译")


# ---------------------------------------------------------------- 上下文与 Star


class StarMetadata:
    def __init__(
        self,
        name: str = "",
        author: str = "",
        desc: str = "",
        version: str = "",
        repo: str | None = None,
        **_: Any,
    ) -> None:
        self.name = name
        self.author = author
        self.desc = desc
        self.version = version
        self.repo = repo

    @property
    def plugin_id(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"StarMetadata(name={self.name!r}, version={self.version!r})"


class LLMResponse:
    def __init__(self, completion_text: str = "", role: str = "assistant", **_: Any) -> None:
        self.completion_text = completion_text
        self.role = role
        self.raw_completion = None


class Provider:
    """占位基类：忆梦不转译自定义 Provider 注册。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise NotImplementedError("AstrBot 自定义 Provider 未转译")


class _ProviderShim:
    """``context.get_using_provider()`` 返回的最小实现：只支持 ``text_chat``。"""

    def __init__(self, host: Any) -> None:
        self._host = host

    async def text_chat(
        self, prompt: str, session_id: str | None = None, image_urls: Any = None, **_: Any
    ) -> LLMResponse:
        text = await self._host.agent._llm.chat([{"role": "user", "content": prompt}])
        return LLMResponse(completion_text=text)


class AstrBotConfig(dict):
    """AstrBot 的配置对象是 dict 子类；这里返回忆梦配置的扁平字典。"""


class Context:
    """对接 ``PluginHost`` 的上下文；未转译的方法抛 ``NotImplementedError``。"""

    def __init__(self, host: Any, registry: Any, plugin_name: str, manager: Any = None) -> None:
        self._host = host
        self._registry = registry
        self._plugin_name = plugin_name
        self._manager = manager
        self._provider = _ProviderShim(host)
        try:
            # 同步的 initialize 可能在线程里跑，起任务要回到主循环
            self._loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

    def _adopt(self, coro: Any) -> None:
        """在主循环里把协程变成任务并登记给管理器（卸载 / 禁用时随插件取消）。"""
        task = asyncio.ensure_future(coro)
        if self._manager is not None:
            self._manager.track_task(self._plugin_name, task)
        else:
            task.add_done_callback(_log_task_error)

    def _spawn(self, coro: Any) -> None:
        try:
            running: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is not None:
            self._adopt(coro)
            return
        loop = self._loop
        if loop is None or loop.is_closed():
            coro.close()
            logger.warning("AstrBot 插件的后台任务找不到事件循环，已忽略")
            return
        loop.call_soon_threadsafe(self._adopt, coro)

    # ---------- 插件信息 ----------

    def get_registered_star(self, star_name: str) -> StarMetadata | None:
        for item in self._registry_commands_snapshot():
            if item.name == star_name:
                return item
        return None

    def get_all_stars(self) -> list[StarMetadata]:
        return self._registry_commands_snapshot()

    def _registry_commands_snapshot(self) -> list[StarMetadata]:
        manager = self._manager
        if manager is None:
            return []
        items: list[StarMetadata] = []
        for item in manager.list_plugins():
            items.append(
                StarMetadata(
                    name=str(item.get("name") or ""),
                    author=str(item.get("author") or ""),
                    desc=str(item.get("description") or ""),
                    version=str(item.get("version") or ""),
                    repo=str(item.get("update_url") or "") or None,
                )
            )
        return items

    async def reload_star(self, star_name: str) -> tuple[bool, str | None]:
        """重载插件自己。AstrBot 没有这个接口，忆梦只放开「重载自己」：
        第三方插件不该有权把内置系统指令或其它插件卸掉重装。"""
        manager = self._manager
        if manager is None:
            return False, "插件系统未启用"
        if star_name != self._plugin_name:
            return False, "只能重载插件自己"
        try:
            await manager.reload(star_name)
        except Exception as exc:  # noqa: BLE001 — 失败原因原样回给插件
            return False, str(exc)
        return True, None

    # ---------- 配置 ----------

    def get_config(self, umo: str | None = None) -> AstrBotConfig:
        import dataclasses

        # 优先返回本插件自己的配置（_conf_schema.json / 面板里保存的值）；没有时退回忆梦全局配置
        configs = getattr(self._host, "plugin_configs", None)
        if isinstance(configs, dict) and self._plugin_name in configs:
            return AstrBotConfig(dict(configs[self._plugin_name]))
        return AstrBotConfig(dataclasses.asdict(self._host.config))

    async def get_locale(self, umo: str | None = None) -> str:
        return "zh_CN"

    # ---------- 出站 ----------

    async def send_message(self, session: Any, message: Any) -> bool:
        """主动发消息。``session`` 接受忆梦的 ``private:<uid>`` / ``group:<gid>`` 会话键
        或 AstrBot 的 ``平台:类型:会话`` 统一来源串。"""
        text = chain_to_text(message)
        if not text.strip():
            return False
        platform, chat_type, chat_id = _parse_session(str(session))
        if not chat_id:
            logger.warning("AstrBot 插件 send_message 的会话无法解析: %s", session)
            return False
        return await self._host.agent.deliver_proactive(
            platform,
            chat_id if chat_type == "private" else "",
            text,
            chat_type=chat_type,
            group_id=chat_id if chat_type == "group" else "",
        )

    # ---------- 工具 / 指令 / 任务 ----------

    def register_llm_tool(
        self, name: str, func: Any, desc: str = "", params: dict[str, Any] | None = None
    ) -> None:
        from edream.plugins.astrbot.loader import make_context_tool

        make_context_tool(self._registry, self._plugin_name, self._host, name, func, desc, params)

    def unregister_llm_tool(self, name: str) -> None:
        tool = self._registry.get_tool(name)
        if tool is not None and tool.plugin == self._plugin_name:
            self._registry.remove_tool(name)

    def register_commands(self, commands: Any) -> None:
        logger.warning("AstrBot 插件使用了 register_commands（动态指令注册），未转译")

    def register_task(self, task: Any, desc: str = "") -> None:
        """登记一个后台协程任务；插件卸载 / 禁用时随插件一起取消。"""
        if not asyncio.iscoroutine(task):
            logger.warning("register_task 只接受协程，已忽略: %s", desc)
            return
        self._spawn(task)

    def get_llm_tool_manager(self) -> Any:
        raise NotImplementedError("AstrBot 的 LLM 工具管理器未转译")

    def activate_llm_tool(self, name: str) -> bool:
        return True

    async def activate_llm_tool_async(self, name: str) -> bool:
        return True

    def deactivate_llm_tool(self, name: str) -> bool:
        return True

    async def deactivate_llm_tool_async(self, name: str) -> bool:
        return True

    # ---------- 模型 ----------

    def get_using_provider(self, umo: str | None = None) -> _ProviderShim:
        return self._provider

    async def get_using_provider_async(self, umo: str | None = None) -> _ProviderShim:
        return self._provider

    def get_provider_by_id(self, provider_id: str, **_: Any) -> _ProviderShim:
        return self._provider

    def get_all_providers(self) -> list[_ProviderShim]:
        return [self._provider]

    async def llm_generate(
        self, chat_provider_id: str | None = None, prompt: str = "", **_: Any
    ) -> LLMResponse:
        text = await self._host.agent._llm.chat([{"role": "user", "content": prompt}])
        return LLMResponse(completion_text=text)

    # ---------- 未转译 ----------

    def get_db(self) -> Any:
        raise NotImplementedError("AstrBot 数据库接口（get_db）未转译")

    def register_web_api(self, *args: Any, **kwargs: Any) -> None:
        raise NotImplementedError("AstrBot 插件 Web API（register_web_api）未转译")

    def get_platform(self, platform_type: Any) -> Any:
        raise NotImplementedError("AstrBot 平台对象（get_platform）未转译")

    def get_platform_inst(self, platform_id: str) -> Any:
        raise NotImplementedError("AstrBot 平台实例（get_platform_inst）未转译")

    def get_event_queue(self) -> Any:
        raise NotImplementedError("AstrBot 事件队列（get_event_queue）未转译")

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        raise AstrBotAPIError(f"AstrBot Context.{name} 未转译")


def _parse_session(session: str) -> tuple[str, str, str]:
    """解析会话串为（平台, private/group, id）。

    兼容旧格式（``private:<uid>`` / ``group:<gid>``）、命名空间格式
    （``p:<平台>:<实例>:<uid>`` / ``g:<平台>:<实例>:<gid>[:<uid>]``）
    与 AstrBot 的 ``平台:类型:会话`` 统一来源串。
    """
    if session.startswith("private:"):
        parts = session.split(":", 1)
        return "console", "private", parts[1] if len(parts) > 1 else ""
    if session.startswith("group:"):
        parts = session.split(":", 2)
        group_id = parts[1] if len(parts) > 1 else ""
        return "console", "group", group_id
    parts = session.split(":")
    if parts and parts[0] == "p" and len(parts) >= 4:
        return parts[1], "private", ":".join(parts[3:])
    if parts and parts[0] == "g" and len(parts) >= 4:
        return parts[1], "group", parts[3]
    if len(parts) >= 3:
        platform, kind, chat_id = parts[0], parts[1], parts[2]
        chat_type = "group" if "group" in kind.lower() else "private"
        return platform, chat_type, chat_id
    return "console", "private", session


class Star:
    """AstrBot 插件基类。"""

    def __init__(self, context: Context, config: dict[str, Any] | None = None) -> None:
        self.context = context
        self.config = config or {}

    async def initialize(self) -> None:
        return None

    async def terminate(self) -> None:
        return None

    async def text_to_image(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError("AstrBot 文转图（text_to_image）未转译")

    async def html_render(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError("AstrBot HTML 渲染（html_render）未转译")


def register(
    name: str,
    author: str = "",
    desc: str = "",
    version: str = "",
    repo: str | None = None,
) -> Any:
    """``@register(name, author, desc, version, repo)``：把元数据挂到插件类上。"""

    def decorator(cls: type) -> type:
        cls._astrbot_meta = {  # type: ignore[attr-defined]
            "name": name,
            "author": author,
            "desc": desc,
            "version": version,
            "repo": repo,
        }
        return cls

    return decorator


class StarTools:
    """占位：AstrBot 的 StarTools 工具集未转译。"""

    def __getattr__(self, name: str) -> Any:
        raise AstrBotAPIError(f"AstrBot StarTools.{name} 未转译")


class ServiceRequirement:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args = args
        self.kwargs = kwargs


class ServiceUnavailableError(RuntimeError):
    pass


def requires_services(*args: Any, **kwargs: Any) -> Any:
    def decorator(obj: Any) -> Any:
        return obj

    return decorator


def service_contract(*args: Any, **kwargs: Any) -> Any:
    def decorator(obj: Any) -> Any:
        return obj

    return decorator


# ---------------------------------------------------------------- filter 装饰器


def _mark(func: Any, spec: dict[str, Any]) -> Any:
    specs = getattr(func, _FILTER_ATTR, None)
    if specs is None:
        specs = []
        setattr(func, _FILTER_ATTR, specs)
    specs.append(spec)
    return func


def get_filters(func: Any) -> list[dict[str, Any]]:
    return list(getattr(func, _FILTER_ATTR, []) or [])


class EventMessageType(enum.Flag):
    GROUP_MESSAGE = enum.auto()
    PRIVATE_MESSAGE = enum.auto()
    OTHER_MESSAGE = enum.auto()
    ALL = GROUP_MESSAGE | PRIVATE_MESSAGE | OTHER_MESSAGE


class PermissionType(enum.Flag):
    ADMIN = enum.auto()
    MEMBER = enum.auto()
    GROUP_ADMIN = enum.auto()
    SHARED_GROUP_ADMIN = enum.auto()


class PlatformAdapterType(enum.Flag):
    AIOCQHTTP = enum.auto()
    QQOFFICIAL = enum.auto()
    QQOFFICIAL_WEBHOOK = enum.auto()
    TELEGRAM = enum.auto()
    WECOM = enum.auto()
    WECOM_AI_BOT = enum.auto()
    LARK = enum.auto()
    DINGTALK = enum.auto()
    DISCORD = enum.auto()
    SLACK = enum.auto()
    KOOK = enum.auto()
    VOCECHAT = enum.auto()
    WEIXIN_OFFICIAL_ACCOUNT = enum.auto()
    SATORI = enum.auto()
    MISSKEY = enum.auto()
    LINE = enum.auto()
    MATRIX = enum.auto()
    WEIXIN_OC = enum.auto()
    MATTERMOST = enum.auto()
    WEBCHAT = enum.auto()
    ALL = enum.auto()


class _FilterPlaceholder:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args = args
        self.kwargs = kwargs


class CustomFilter(_FilterPlaceholder):
    pass


class EventMessageTypeFilter(_FilterPlaceholder):
    pass


class PermissionTypeFilter(_FilterPlaceholder):
    pass


class PlatformAdapterTypeFilter(_FilterPlaceholder):
    pass


class ButtonActionFilter(_FilterPlaceholder):
    pass


class UIActionFilter(_FilterPlaceholder):
    pass


def command(
    command_name: str | None = None,
    sub_command: str | None = None,
    alias: Any = None,
    **_: Any,
) -> Any:
    def decorator(func: Any) -> Any:
        return _mark(
            func,
            {
                "type": "command",
                "name": command_name or getattr(func, "__name__", ""),
                "alias": tuple(alias or ()),
                "sub_command": sub_command,
            },
        )

    return decorator


def command_group(*args: Any, **kwargs: Any) -> Any:
    def decorator(func: Any) -> Any:
        return _mark(func, {"type": "unsupported", "name": "command_group"})

    return decorator


def event_message_type(event_message_type: Any, **_: Any) -> Any:
    def decorator(func: Any) -> Any:
        return _mark(func, {"type": "message", "message_type": event_message_type})

    return decorator


def platform_adapter_type(platform_adapter_type: Any, **_: Any) -> Any:
    def decorator(func: Any) -> Any:
        return _mark(func, {"type": "platform", "platform": platform_adapter_type})

    return decorator


def permission_type(permission_type: Any, **_: Any) -> Any:
    def decorator(func: Any) -> Any:
        return _mark(func, {"type": "permission", "permission": permission_type})

    return decorator


def regex(regex: Any, **_: Any) -> Any:
    def decorator(func: Any) -> Any:
        return _mark(func, {"type": "message", "regex": regex})

    return decorator


def custom_filter(custom_type_filter: Any, *args: Any, **kwargs: Any) -> Any:
    def decorator(func: Any) -> Any:
        return _mark(func, {"type": "unsupported", "name": "custom_filter"})

    return decorator


def llm_tool(name: str | None = None, **_: Any) -> Any:
    def decorator(func: Any) -> Any:
        return _mark(
            func, {"type": "llm_tool", "name": name or getattr(func, "__name__", "")}
        )

    return decorator


def _hook(name: str) -> Any:
    def decorator(func: Any) -> Any:
        return _mark(func, {"type": name})

    return decorator


def on_astrbot_loaded(**_: Any) -> Any:
    return _hook("on_astrbot_loaded")


def on_platform_loaded(**_: Any) -> Any:
    return _hook("on_platform_loaded")


def on_plugin_loaded(**_: Any) -> Any:
    return _hook("on_plugin_loaded")


def on_plugin_unloaded(**_: Any) -> Any:
    return _hook("on_plugin_unloaded")


def on_plugin_error(**_: Any) -> Any:
    return _hook("on_plugin_error")


def on_waiting_llm_request(**_: Any) -> Any:
    return _hook("on_waiting_llm_request")


def on_llm_request(**_: Any) -> Any:
    return _hook("on_llm_request")


def on_llm_response(**_: Any) -> Any:
    return _hook("on_llm_response")


def on_agent_begin(**_: Any) -> Any:
    return _hook("on_agent_begin")


def on_agent_done(**_: Any) -> Any:
    return _hook("on_agent_done")


def on_using_llm_tool(**_: Any) -> Any:
    return _hook("on_using_llm_tool")


def on_llm_tool_respond(**_: Any) -> Any:
    return _hook("on_llm_tool_respond")


def on_decorating_result(**_: Any) -> Any:
    return _hook("on_decorating_result")


def after_message_sent(**_: Any) -> Any:
    return _hook("after_message_sent")


def button_action(action_id: str | None = None, **_: Any) -> Any:
    return _hook("button_action")


def ui_action(action_id: str | None = None, **_: Any) -> Any:
    return _hook("ui_action")


def agent(*args: Any, **kwargs: Any) -> Any:
    def decorator(func: Any) -> Any:
        return _mark(func, {"type": "unsupported", "name": "agent"})

    return decorator


# ---------------------------------------------------------------- 模块安装


def _module(name: str, **attrs: Any) -> types.ModuleType:
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


def install() -> None:
    """把 ``astrbot.*`` 桩模块装进 ``sys.modules``（幂等；已装了真 AstrBot 就不覆盖）。"""
    if "astrbot.api.star" in sys.modules:
        return

    components = _module(
        "astrbot.api.message_components",
        ComponentType=ComponentType,
        BaseMessageComponent=BaseMessageComponent,
        Plain=Plain,
        At=At,
        AtAll=AtAll,
        Reply=Reply,
        Image=Image,
        Record=Record,
        Video=Video,
        Face=Face,
        File=File,
        Share=Share,
        Json=Json,
        Node=Node,
        Nodes=Nodes,
        Forward=Forward,
        Poke=Poke,
        Unknown=Unknown,
        RPS=RPS,
        Dice=Dice,
        Shake=Shake,
        Location=Location,
        Music=Music,
        Contact=Contact,
        Button=Button,
        ActionRow=ActionRow,
        ButtonInteraction=ButtonInteraction,
        InteractiveView=InteractiveView,
        ViewContext=ViewContext,
        UIInteraction=UIInteraction,
    )
    filter_module = _module(
        "astrbot.api.event.filter",
        command=command,
        command_group=command_group,
        event_message_type=event_message_type,
        platform_adapter_type=platform_adapter_type,
        permission_type=permission_type,
        regex=regex,
        custom_filter=custom_filter,
        llm_tool=llm_tool,
        on_astrbot_loaded=on_astrbot_loaded,
        on_platform_loaded=on_platform_loaded,
        on_plugin_loaded=on_plugin_loaded,
        on_plugin_unloaded=on_plugin_unloaded,
        on_plugin_error=on_plugin_error,
        on_waiting_llm_request=on_waiting_llm_request,
        on_llm_request=on_llm_request,
        on_llm_response=on_llm_response,
        on_agent_begin=on_agent_begin,
        on_agent_done=on_agent_done,
        on_using_llm_tool=on_using_llm_tool,
        on_llm_tool_respond=on_llm_tool_respond,
        on_decorating_result=on_decorating_result,
        after_message_sent=after_message_sent,
        button_action=button_action,
        ui_action=ui_action,
        EventMessageType=EventMessageType,
        PermissionType=PermissionType,
        PlatformAdapterType=PlatformAdapterType,
        CustomFilter=CustomFilter,
        EventMessageTypeFilter=EventMessageTypeFilter,
        PermissionTypeFilter=PermissionTypeFilter,
        PlatformAdapterTypeFilter=PlatformAdapterTypeFilter,
        ButtonActionFilter=ButtonActionFilter,
        UIActionFilter=UIActionFilter,
    )
    event_module = _module(
        "astrbot.api.event",
        AstrMessageEvent=AstrMessageEvent,
        CommandResult=CommandResult,
        EventResultType=EventResultType,
        MessageChain=MessageChain,
        MessageEventResult=MessageEventResult,
        ResultContentType=ResultContentType,
        filter=filter_module,
    )
    star_module = _module(
        "astrbot.api.star",
        Context=Context,
        Star=Star,
        StarTools=StarTools(),
        register=register,
        ServiceRequirement=ServiceRequirement,
        ServiceUnavailableError=ServiceUnavailableError,
        requires_services=requires_services,
        service_contract=service_contract,
    )
    platform_module = _module(
        "astrbot.api.platform",
        AstrMessageEvent=AstrMessageEvent,
        AstrBotMessage=AstrBotMessage,
        Group=Group,
        MessageMember=MessageMember,
        MessageType=MessageType,
        Platform=Platform,
        PlatformMetadata=PlatformMetadata,
    )
    provider_module = _module(
        "astrbot.api.provider",
        Provider=Provider,
        ProviderRequest=LLMRequest,
        LLMResponse=LLMResponse,
    )
    logger_module = _module("astrbot.api.logger", logger=logger)
    api_module = _module(
        "astrbot.api",
        logger=logger,
        llm_tool=llm_tool,
        agent=agent,
        AstrBotConfig=AstrBotConfig,
        FunctionTool=type("FunctionTool", (), {}),
        ToolExecResult=type("ToolExecResult", (), {}),
        ToolSet=type("ToolSet", (), {}),
        BaseFunctionToolExecutor=type("BaseFunctionToolExecutor", (), {}),
        html_renderer=StarTools(),
        sp=StarTools(),
        star=star_module,
        event=event_module,
        platform=platform_module,
        provider=provider_module,
        message_components=components,
    )
    core_message_result = _module(
        "astrbot.core.message.message_event_result",
        MessageChain=MessageChain,
        MessageEventResult=MessageEventResult,
        CommandResult=CommandResult,
        EventResultType=EventResultType,
        ResultContentType=ResultContentType,
    )
    core_message = _module(
        "astrbot.core.message", components=components, message_event_result=core_message_result
    )
    core_platform = _module("astrbot.core.platform", **vars(platform_module))
    core_star = _module(
        "astrbot.core.star",
        Context=Context,
        Star=Star,
        StarMetadata=StarMetadata,
        StarTools=StarTools(),
    )
    core_provider = _module(
        "astrbot.core.provider", Provider=Provider, ProviderRequest=LLMRequest, LLMResponse=LLMResponse
    )
    core_module = _module(
        "astrbot.core",
        message=core_message,
        platform=core_platform,
        star=core_star,
        provider=core_provider,
    )
    root = _module("astrbot", api=api_module, core=core_module)

    for name, module in (
        ("astrbot", root),
        ("astrbot.api", api_module),
        ("astrbot.api.star", star_module),
        ("astrbot.api.event", event_module),
        ("astrbot.api.event.filter", filter_module),
        ("astrbot.api.message_components", components),
        ("astrbot.api.platform", platform_module),
        ("astrbot.api.provider", provider_module),
        ("astrbot.api.logger", logger_module),
        ("astrbot.core", core_module),
        ("astrbot.core.message", core_message),
        ("astrbot.core.message.components", components),
        ("astrbot.core.message.message_event_result", core_message_result),
        ("astrbot.core.platform", core_platform),
        ("astrbot.core.star", core_star),
        ("astrbot.core.provider", core_provider),
    ):
        sys.modules.setdefault(name, module)


__all__ = [
    "AstrMessageEvent",
    "Context",
    "MessageChain",
    "MessageEventResult",
    "Star",
    "StarMetadata",
    "chain_to_text",
    "get_filters",
    "install",
    "register",
]
