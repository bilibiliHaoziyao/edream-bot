"""平台接入适配层的公共基类：入站 / 出站契约、配置字段表与类型规格。

分层方向：adapter -> core -> memory/llm，禁止反向依赖。

0.4.6 起平台接入是「添加式」的：每种平台是一个 :class:`AdapterTypeSpec`（带配置字段表
与工厂函数），用户可以添加任意多个实例（``adapters.instances``）。内置平台与插件
注册的平台走同一套契约。
"""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable

from edream.core.agent import AgentCore
from edream.core.events import MessageEvent

logger = logging.getLogger("edream.adapters")

# 出站目标映射上限：防止长时间运行下泄漏
_MAX_PENDING_TARGETS = 1024


@dataclass(frozen=True)
class ReplyTarget:
    """一条消息的出站回复目标。"""

    chat_type: str  # private / group
    chat_id: str
    msg_id: str = ""  # 被动回复所需的来源消息 id（官方平台用）
    meta: dict[str, Any] = field(default_factory=dict)  # 平台专有的出站上下文（会话令牌等）


@dataclass(frozen=True)
class ParsedInbound:
    """解析后的入站消息（平台无关）。"""

    chat_type: str  # private / group
    chat_id: str
    sender_id: str
    content: str
    msg_id: str = ""
    sender_name: str = ""
    avatar: str = ""
    is_at: bool = False  # 这条消息是否 @ 了机器人自己
    images: tuple[str, ...] = ()  # 图片地址 / data URI
    videos: tuple[str, ...] = ()  # 视频地址
    meta: dict[str, Any] = field(default_factory=dict)  # 平台专有的出站上下文，回复时原样带回


@dataclass(frozen=True)
class FieldSpec:
    """平台配置表单里的一个字段（面板据此生成「添加平台」的表单）。"""

    name: str
    label: str
    type: str = "str"  # str / text / int / float / bool / secret / strlist / select
    required: bool = False
    default: Any = None
    hint: str = ""
    placeholder: str = ""
    options: tuple[tuple[str, str], ...] = ()  # select 的（值, 标签）

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "label": self.label,
            "type": self.type,
            "required": self.required,
            "hint": self.hint,
            "placeholder": self.placeholder,
        }
        if self.default is not None:
            data["default"] = self.default
        if self.options:
            data["options"] = [{"value": value, "label": label} for value, label in self.options]
        return data


def _coerce_field(field: FieldSpec, value: Any) -> Any:
    """按字段类型归一值；类型不对直接拒绝，不做「猜」。"""
    if field.type in ("str", "text", "secret", "select"):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
        if not isinstance(value, str):
            raise ValueError(f"「{field.label}」必须是字符串")
        return value.strip() if field.type != "text" else value
    if field.type == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"「{field.label}」必须是整数")
        return value
    if field.type == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"「{field.label}」必须是数字")
        return float(value)
    if field.type == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"「{field.label}」必须是开关（true / false）")
        return value
    if field.type == "strlist":
        if not isinstance(value, (list, tuple)) or any(not isinstance(v, str) for v in value):
            raise ValueError(f"「{field.label}」必须是字符串数组")
        return [v.strip() for v in value if v.strip()]
    raise ValueError(f"「{field.label}」的字段类型 {field.type!r} 不受支持")


@dataclass(frozen=True)
class AdapterTypeSpec:
    """一种可添加的平台：配置字段表 + 工厂函数。

    factory 签名：``factory(instance_id: str, config: dict, agent: AgentCore) -> BaseAdapter``，
    其中 config 已经过 :meth:`validate_config` 归一。
    """

    type: str
    label: str
    description: str = ""
    fields: tuple[FieldSpec, ...] = ()
    factory: Callable[..., "BaseAdapter"] | None = None
    plugin: str = ""  # 提供该平台的插件名；内置平台为空
    risk: str = ""  # 风险 / 资质提示，面板会醒目展示
    docs_url: str = ""
    callback_info: Callable[[dict[str, Any]], dict[str, str]] | None = None  # Webhook 回调信息

    def secret_fields(self) -> tuple[str, ...]:
        return tuple(field.name for field in self.fields if field.type == "secret")

    def validate_config(self, raw: dict[str, Any] | None) -> dict[str, Any]:
        """按字段表校验并补默认值；未知键、缺必填、类型不对都直接拒绝。"""
        raw = dict(raw or {})
        known = {field.name for field in self.fields}
        unknown = sorted(set(raw) - known)
        if unknown:
            raise ValueError(f"{self.label} 含未知配置项: {', '.join(unknown)}")
        cleaned: dict[str, Any] = {}
        for field in self.fields:
            value = raw.get(field.name, field.default)
            if value is None:
                if field.required:
                    raise ValueError(f"{self.label} 的「{field.label}」不能为空")
                value = "" if field.type in ("str", "text", "secret", "select") else (
                    False if field.type == "bool" else [] if field.type == "strlist" else None
                )
            else:
                value = _coerce_field(field, value)
            if field.required and value == "":
                raise ValueError(f"{self.label} 的「{field.label}」不能为空")
            if value is not None:
                cleaned[field.name] = value
        return cleaned

    def callback(self, config: dict[str, Any]) -> dict[str, str]:
        """Webhook 类平台返回回调信息（监听地址与路径），供面板展示；非 Webhook 返回空。"""
        return self.callback_info(config) if self.callback_info is not None else {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "label": self.label,
            "description": self.description,
            "fields": [field.to_dict() for field in self.fields],
            "plugin": self.plugin,
            "builtin": not self.plugin,
            "risk": self.risk,
            "docs_url": self.docs_url,
        }


class BaseAdapter(ABC):
    """平台接入基类：入站 -> MessageEvent -> AgentCore；出站经 reply handler。

    ``platform`` 是实例 id（路由键：出站通道与事件里的 platform 字段都用它）；
    ``platform_type`` 是适配器类型。旧子类用类属性 ``platform = "xxx"`` 写死路由键，
    仍然可用（类属性会盖过基类的同名属性）。
    """

    platform_type: str = ""

    def __init__(self, agent: AgentCore, instance_id: str = "") -> None:
        self._agent = agent
        self._instance_id = instance_id
        self._running = False
        self._targets: dict[str, ReplyTarget] = {}

    @property
    def platform(self) -> str:
        return self._instance_id or self.platform_type

    # ---------- 装配 ----------

    def register(self) -> None:
        """把出站回复处理器挂到 AgentCore（幂等）。"""
        self._agent.register_reply_handler(self.platform, self._handle_reply)

    def unregister(self) -> None:
        """摘掉出站通道；只有当前通道确实是自己挂的才摘。

        同一个路由键可能已经被重建的新实例接管（启动被取消留下的孤儿、被踢下线的旧
        连接）：不校验就按平台键摘，会把新实例的通道摘掉，回复全部静默丢弃。
        """
        self._agent.unregister_reply_handler(self.platform, only_if=self._handle_reply)

    def _report_failure(self, reason: str) -> None:
        """运行中掉线（端口没监听上、被踢、触发风控）：请托管器停掉实例并记错误。"""
        report = getattr(self._agent, "report_adapter_failure", None)
        if callable(report):
            report(self.platform, reason)

    @property
    def running(self) -> bool:
        """接入是否处于运行状态（WebUI 状态展示用）。"""
        return self._running

    @property
    def connected(self) -> bool:
        """是否真的连着平台（面板状态与下线提醒用）。

        默认与 :attr:`running` 相同；会自动重连的接入覆盖它，区分「接入在跑」与
        「链路已断、正在重连」——后者对用户来说就是掉线。
        """
        return self._running

    @property
    def detail(self) -> str:
        """一行运行细节（连接地址、登录状态等），面板展示用。"""
        return ""

    # ---------- 入站 ----------

    def ingest(self, parsed: ParsedInbound) -> MessageEvent:
        """解析结果 -> MessageEvent -> 注意力队列，并记录出站目标。"""
        event = MessageEvent(
            platform=self.platform,
            user_id=parsed.sender_id,
            content=parsed.content,
            group_id=parsed.chat_id if parsed.chat_type == "group" else "",
            sender_name=parsed.sender_name,
            avatar=parsed.avatar,
            chat_type=parsed.chat_type,
            is_at=parsed.is_at,
            images=tuple(parsed.images),
            videos=tuple(parsed.videos),
            platform_type=self.platform_type or self.platform,
            platform_event_id=parsed.msg_id,
        )
        if len(self._targets) >= _MAX_PENDING_TARGETS:
            # 淘汰最早一批记录（dict 保持插入序）
            for key in list(self._targets)[: len(self._targets) // 2]:
                self._targets.pop(key, None)
        self._targets[event.event_id] = ReplyTarget(
            parsed.chat_type, parsed.chat_id, msg_id=parsed.msg_id, meta=dict(parsed.meta)
        )
        self._agent.submit(event)
        return event

    # ---------- 出站 ----------

    def discard_targets(self, event_ids: list[str]) -> int:
        """清掉共享会话中非锚点事件的出站目标，返回清除数量。"""
        removed = 0
        for event_id in event_ids:
            if self._targets.pop(event_id, None) is not None:
                removed += 1
        return removed

    async def _handle_reply(self, event: MessageEvent, reply: str) -> None:
        # 只读不弹出：分段回复会对同一个 event 连发多条，弹掉第一条的目标后，
        # 后面的段就丢了 msg_id（官方平台被动回复必须带 msg_id）。
        # 目标由 AgentCore 在本轮出站结束后通过 discard_targets 统一清理。
        target = self._reply_target_for(event)
        await self.send(target, reply)

    def _reply_target_for(self, event: MessageEvent) -> ReplyTarget:
        target = self._targets.get(event.event_id)
        if target is None and event.chat_type == "group" and event.group_id:
            # 主动消息无登记目标：按事件自带的群信息构造出站目标
            target = ReplyTarget("group", event.group_id)
        if target is None:
            # 兜底：未记录目标时按私聊用户回复
            target = ReplyTarget("private", event.user_id)
        return target

    async def send_voice(self, event: MessageEvent, audio: bytes, fmt: str = "wav") -> bool:
        """发送语音消息；平台不支持时返回 False（调用方降级为文本）。"""
        return False

    async def send_sticker(self, event: MessageEvent, image_path: str) -> bool:
        """发送一张本地表情图片；平台不支持时返回 False（文字照常送达）。"""
        return False

    @abstractmethod
    async def send(self, target: ReplyTarget, text: str) -> None:
        """把回复发送到指定目标（私聊用户 / 群）。"""
        raise NotImplementedError

    # ---------- 生命周期 ----------

    @abstractmethod
    async def start(self) -> None:
        """启动接入（幂等）。"""
        raise NotImplementedError

    @abstractmethod
    async def stop(self) -> None:
        """停止接入并释放资源（幂等）。"""
        raise NotImplementedError


# 0.4.5 及更早的名字；QQ 两个适配器与既有测试都按它继承
QQAdapter = BaseAdapter


class ReplayGuard:
    """按事件 id 去重：同一条消息被平台重放时不再入队。"""

    def __init__(self, maxsize: int = 4096) -> None:
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._maxsize = maxsize

    def check_and_add(self, event_id: str) -> bool:
        """首次见到返回 True；已见过返回 False。"""
        if not event_id:
            return True
        if event_id in self._seen:
            return False
        self._seen[event_id] = None
        while len(self._seen) > self._maxsize:
            self._seen.popitem(last=False)
        return True


def strip_mention(content: str) -> str:
    """去掉群消息开头的 @ 提及标记与空白，得到纯文本。"""
    cleaned = re.sub(r"<@!\w+>|<@\w+>", " ", content, count=1)
    cleaned = cleaned.strip()
    if cleaned.startswith("@"):
        cleaned = cleaned[1:].strip()
    return cleaned


MAX_INBOUND_CHARS = 4000


def clamp_inbound(content: str) -> str:
    """入站正文限长：超长消息截断，避免单条消息把事件循环和上下文撑爆。"""
    text = content or ""
    if len(text) <= MAX_INBOUND_CHARS:
        return text
    return text[:MAX_INBOUND_CHARS] + "…（消息过长，已截断）"
