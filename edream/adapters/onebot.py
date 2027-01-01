"""OneBot v11 接入：反向 WebSocket 客户端，连接协议端（如 NapCat / Lagrange）。

只做标准协议客户端，不引入 QQ 协议端，不写逆向逻辑。
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import re
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

import websockets

from edream.async_utils import run_with_timeout
from edream.adapters.base import (
    AdapterTypeSpec,
    FieldSpec,
    ParsedInbound,
    QQAdapter,
    ReplyTarget,
    clamp_inbound,
)
from edream.config import QQOneBotConfig
from edream.core.agent import AgentCore
from edream.core.events import MessageEvent

logger = logging.getLogger("edream.adapters.onebot")

_API_TIMEOUT = 10.0
# 重连退避：失败后间隔逐次放大，连接成功后归位
_RECONNECT_BACKOFF = 1.5
_RECONNECT_MAX_SECONDS = 60.0
# 字符串形态里的 @ 提及：``[CQ:at,qq=123]``
_AT_CQ_RE = re.compile(r"\[CQ:at,([^\]]*)\]")
# 缺 self_id 的告警只打一次，避免每条消息刷一行
_warned_missing_self_id = False
# NapCat / LLBot 扩展动作：官方机器人 QQ 号段（OneBot v11 标准没有「发送者是不是机器人」字段）
_ROBOT_UIN_RANGE_ACTION = "get_robot_uin_range"


def parse_robot_uin_ranges(data: Any) -> list[tuple[int, int]]:
    """解析 ``get_robot_uin_range`` 的 data：``[{"minUin": ..., "maxUin": ...}, ...]``。"""
    ranges: list[tuple[int, int]] = []
    if not isinstance(data, list):
        return ranges
    for item in data:
        if not isinstance(item, dict):
            continue
        try:
            low = int(item.get("minUin"))  # type: ignore[arg-type]
            high = int(item.get("maxUin"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if low <= high:
            ranges.append((low, high))
    return ranges


def in_robot_uin_ranges(user_id: Any, ranges: list[tuple[int, int]]) -> bool:
    """发送者是否落在官方机器人 QQ 号段内。"""
    try:
        uin = int(str(user_id).strip())
    except (TypeError, ValueError):
        return False
    return any(low <= uin <= high for low, high in ranges)


def _cq_at_target(params: str) -> str:
    """从 CQ 码参数串（``qq=123,name=xx``）里取出被 @ 的目标。"""
    for item in params.split(","):
        key, _, value = item.partition("=")
        if key.strip() == "qq":
            return value.strip()
    return ""


def _mentions_self(targets: list[str], self_id: str) -> bool:
    """是否 @ 了机器人自己。

    事件带 self_id 时只认「@ 的目标 == 自己」（@ 别人、@ 全体都不算）；
    拿不到 self_id 时保守认为只要出现 @ 就是在叫机器人，避免群里彻底叫不动
    （OneBot v11 规定事件必带 self_id，缺失只可能是实现不规范）。
    """
    if not targets:
        return False
    if not self_id:
        global _warned_missing_self_id
        if not _warned_missing_self_id:
            _warned_missing_self_id = True
            logger.warning(
                "OneBot 事件缺少 self_id，无法判断 @ 的是不是机器人，暂按「有 @ 即唤醒」处理"
            )
        return True
    return self_id in targets


def parse_onebot_message(message: Any, self_id: str = "") -> tuple[str, bool]:
    """OneBot message 字段归一：返回（纯文本, 是否 @ 了机器人自己）。

    字符串形态去掉 ``[CQ:at,...]``（其余 CQ 码原样保留）；消息段数组只取 text 段，
    at 段只用来判断是否在叫机器人。
    """
    targets: list[str] = []
    if isinstance(message, str):
        def collect(match: re.Match[str]) -> str:
            targets.append(_cq_at_target(match.group(1)))
            return " "

        text = _AT_CQ_RE.sub(collect, message)
        return text, _mentions_self(targets, self_id)
    if isinstance(message, list):
        parts = []
        for segment in message:
            if not isinstance(segment, dict):
                continue
            data = segment.get("data") or {}
            if segment.get("type") == "text":
                parts.append(str(data.get("text", "")))
            elif segment.get("type") == "at":
                targets.append(str(data.get("qq", "")))
        return "".join(parts), _mentions_self(targets, self_id)
    return "", False


# CQ 串形态里的图片 / 视频段：``[CQ:image,file=xxx,url=https://...]``
_CQ_MEDIA_RE = re.compile(r"\[CQ:(image|video),([^\]]*)\]")
# 媒体地址白名单：只接受 http/https 与 data URI（传给模型时不读本地文件）
_MEDIA_URL_PREFIXES = ("http://", "https://", "data:image/", "data:video/")


def _cq_media_url(kind: str, params: str) -> str:
    """从 CQ 码参数串里取可访问地址：优先 url，其次 file（只认 http/https）。"""
    values: dict[str, str] = {}
    for item in params.split(","):
        key, _, value = item.partition("=")
        values[key.strip()] = value.strip()
    for field in ("url", "file"):
        candidate = values.get(field, "")
        if candidate.lower().startswith(("http://", "https://")):
            return candidate
    return ""


def _segment_media_url(data: dict[str, Any]) -> str:
    """消息段里的媒体地址：优先 url，其次 file；file 可能是 base64:// 前缀。"""
    for field in ("url", "file"):
        candidate = str(data.get(field) or "").strip()
        if not candidate:
            continue
        if candidate.lower().startswith(("http://", "https://")):
            return candidate
        if candidate.startswith("base64://"):
            return "data:application/octet-stream;base64," + candidate[len("base64://"):]
    return ""


def extract_onebot_media(message: Any) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """从 OneBot message 里取出图片 / 视频地址（消息段数组与 CQ 串两种形态）。"""
    images: list[str] = []
    videos: list[str] = []
    if isinstance(message, str):
        for match in _CQ_MEDIA_RE.finditer(message):
            url = _cq_media_url(match.group(1), match.group(2))
            if not url:
                continue
            (images if match.group(1) == "image" else videos).append(url)
    elif isinstance(message, list):
        for segment in message:
            if not isinstance(segment, dict):
                continue
            kind = segment.get("type")
            if kind not in ("image", "video"):
                continue
            data = segment.get("data") or {}
            url = _segment_media_url(data)
            if url:
                (images if kind == "image" else videos).append(url)
    return tuple(images), tuple(videos)


def parse_onebot_event(data: dict) -> ParsedInbound | None:
    """解析 OneBot v11 上报事件（message_private / message_group）。"""
    if not isinstance(data, dict) or data.get("post_type") != "message":
        return None
    sender_id = data.get("user_id")
    if sender_id is None:
        return None
    self_id = str(data.get("self_id") or "")
    raw_message = data.get("message", "")
    images, videos = extract_onebot_media(raw_message)
    body, is_at = parse_onebot_message(raw_message, self_id)
    text = clamp_inbound(body.strip())
    if not text and not images and not videos:
        return None
    sender = str(sender_id)
    sender_info = data.get("sender")
    if not isinstance(sender_info, dict):
        sender_info = {}
    sender_name = str(sender_info.get("card") or sender_info.get("nickname") or "")
    avatar = str(sender_info.get("avatar") or data.get("avatar") or "")
    message_type = data.get("message_type")
    msg_id = str(data.get("message_id") or "")
    if message_type == "private":
        return ParsedInbound(
            "private",
            sender,
            sender,
            text,
            msg_id=msg_id,
            sender_name=sender_name,
            avatar=avatar,
            is_at=is_at,
            images=images,
            videos=videos,
        )
    if message_type == "group":
        group_id = data.get("group_id")
        if group_id is None:
            return None
        return ParsedInbound(
            "group",
            str(group_id),
            sender,
            text,
            msg_id=msg_id,
            sender_name=sender_name,
            avatar=avatar,
            is_at=is_at,
            images=images,
            videos=videos,
        )
    return None


def build_send_private_msg(user_id: str, text: str, echo: str) -> dict:
    return {
        "action": "send_private_msg",
        "params": {"user_id": int(user_id), "message": text},
        "echo": echo,
    }


def build_send_group_msg(group_id: str, text: str, echo: str) -> dict:
    return {
        "action": "send_group_msg",
        "params": {"group_id": int(group_id), "message": text},
        "echo": echo,
    }


def build_voice_segment(audio: bytes) -> list[dict]:
    """语音消息段：record 段用 base64:// 携带音频（OneBot v11 协议端通用）。"""
    import base64

    encoded = base64.b64encode(audio).decode("ascii")
    return [{"type": "record", "data": {"file": f"base64://{encoded}"}}]


def build_image_segment(image: bytes) -> list[dict]:
    """图片消息段：image 段用 base64:// 携带图片（表情包发送用）。"""
    import base64

    encoded = base64.b64encode(image).decode("ascii")
    return [{"type": "image", "data": {"file": f"base64://{encoded}"}}]


def build_send_image_msg(target_chat_type: str, chat_id: str, image: bytes, echo: str) -> dict:
    """构造图片出站帧：私聊 send_private_msg / 群聊 send_group_msg。"""
    segment = build_image_segment(image)
    if target_chat_type == "group":
        return {
            "action": "send_group_msg",
            "params": {"group_id": int(chat_id), "message": segment},
            "echo": echo,
        }
    return {
        "action": "send_private_msg",
        "params": {"user_id": int(chat_id), "message": segment},
        "echo": echo,
    }


def build_send_voice_msg(target_chat_type: str, chat_id: str, audio: bytes, echo: str) -> dict:
    """构造语音出站帧：私聊 send_private_msg / 群聊 send_group_msg。"""
    segment = build_voice_segment(audio)
    if target_chat_type == "group":
        return {
            "action": "send_group_msg",
            "params": {"group_id": int(chat_id), "message": segment},
            "echo": echo,
        }
    return {
        "action": "send_private_msg",
        "params": {"user_id": int(chat_id), "message": segment},
        "echo": echo,
    }


class OneBotAdapter(QQAdapter):
    """OneBot v11 适配器：反向 WS 连接、access_token 鉴权、心跳与重连退避。"""

    platform_type = "qq_onebot"

    def __init__(
        self,
        config: QQOneBotConfig,
        agent: AgentCore,
        connect_factory: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
        *,
        instance_id: str = "",
    ) -> None:
        super().__init__(agent, instance_id)
        self._config = config
        self._connect_factory = connect_factory or self._default_connect_factory
        self._ws: Any = None
        self._session_task: asyncio.Task[None] | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._echo_counter = itertools.count(1)
        self._approve_tasks: set[asyncio.Task] = set()
        # 官方机器人 QQ 号段：连上协议端后取一次，取不到就不过滤
        self._robot_uin_ranges: list[tuple[int, int]] = []

    @property
    def detail(self) -> str:
        return "已连接" if self._ws is not None else f"未连接（{self._config.ws_url}）"

    @property
    def connected(self) -> bool:
        # 断线后会在后台退避重连：接入在跑，但协议端没连上就是不可连接
        return self._running and self._ws is not None

    def _default_connect_factory(self) -> AsyncContextManager[Any]:
        headers = (
            {"Authorization": f"Bearer {self._config.access_token}"}
            if self._config.access_token
            else {}
        )
        return websockets.connect(self._config.ws_url, additional_headers=headers)

    # ---------- 生命周期 ----------

    async def start(self) -> None:
        if self._running:
            return
        self.register()
        self._running = True
        self._session_task = asyncio.create_task(self._run_forever())
        logger.info("OneBot 接入已启动: %s", self._config.ws_url)

    async def stop(self) -> None:
        self._running = False
        ws = self._ws
        if ws is not None:
            await ws.close()
        if self._session_task is not None:
            self._session_task.cancel()
            try:
                await self._session_task
            except asyncio.CancelledError:
                pass
            self._session_task = None
        # 未完成的 API 调用全部置为失败，不留悬空 Future
        for future in self._pending.values():
            if not future.done():
                future.set_exception(RuntimeError("OneBot 连接已关闭"))
        self._pending.clear()
        for task in list(self._approve_tasks):
            task.cancel()
        self._approve_tasks.clear()
        logger.info("OneBot 接入已停止")

    async def _run_forever(self) -> None:
        base = max(self._config.reconnect_interval, 1.0)
        interval = base
        while self._running:
            try:
                async with self._connect_factory() as ws:
                    self._ws = ws
                    interval = base  # 连上了就归位，下次断开从基础间隔重新退避
                    logger.info("OneBot 协议端已连接")
                    # 接收循环必须先跑起来：取号段要等协议端回包，没人收帧就永远等不到
                    recv_task = asyncio.create_task(self._recv_loop(ws))
                    try:
                        await self._refresh_robot_uin_ranges(ws)
                        await recv_task
                    finally:
                        if not recv_task.done():
                            recv_task.cancel()
                        with contextlib.suppress(BaseException):
                            await recv_task
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — 网络异常一律退避重连
                logger.warning("OneBot 连接异常: %s", exc)
            self._ws = None
            if self._running:
                logger.info("将在 %.1fs 后重连 OneBot 协议端", interval)
                await asyncio.sleep(interval)
                interval = min(interval * _RECONNECT_BACKOFF, _RECONNECT_MAX_SECONDS)

    async def _recv_loop(self, ws: Any) -> None:
        while self._running:
            raw = await ws.recv()
            if not isinstance(raw, str):
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                logger.warning("OneBot 上报了非 JSON 帧，已忽略")
                continue
            if not isinstance(data, dict):
                # 合法 JSON 但不是对象（数组 / 标量）：忽略这一帧，不能让它掀掉整条连接
                logger.warning("OneBot 上报了非对象帧，已忽略")
                continue
            self._dispatch_frame(data)

    def _dispatch_frame(self, data: dict) -> None:
        echo = data.get("echo")
        if echo is not None and echo in self._pending:
            future = self._pending.pop(echo)
            if not future.done():
                future.set_result(data)
            return
        if data.get("post_type") == "meta_event":
            # 心跳 / 生命周期事件：保持连接即可，无需处理
            return
        if data.get("post_type") == "request":
            self._handle_request(data)
            return
        try:
            parsed = parse_onebot_event(data)
        except Exception:  # noqa: BLE001 — 单帧解析失败不能掀掉整条连接
            logger.warning("OneBot 上报帧解析失败，已忽略")
            return
        if parsed is not None:
            if in_robot_uin_ranges(parsed.sender_id, self._robot_uin_ranges):
                # 群里另一个 QQ 官方机器人发的消息：直接忽略，不进队列也不唤醒
                logger.info("已忽略 QQ 官方机器人发来的消息")
                return
            self.ingest(parsed)

    async def _refresh_robot_uin_ranges(self, ws: Any) -> None:
        """取官方机器人 QQ 号段（NapCat / LLBot 扩展）；协议端不支持就不过滤。"""
        echo = f"edream-{next(self._echo_counter)}"
        try:
            result = await self._send_frame(
                ws,
                {"action": _ROBOT_UIN_RANGE_ACTION, "params": {}},
                echo,
                "获取官方机器人号段失败",
            )
        except Exception as exc:  # noqa: BLE001 — 扩展动作缺失 / 超时：降级为不过滤
            logger.info(
                "协议端不支持 %s，官方机器人消息不做过滤: %s",
                _ROBOT_UIN_RANGE_ACTION,
                type(exc).__name__,
            )
            self._robot_uin_ranges = []
            return
        self._robot_uin_ranges = parse_robot_uin_ranges(result.get("data"))
        logger.info("已加载官方机器人号段: %d 段", len(self._robot_uin_ranges))

    def _handle_request(self, data: dict) -> None:
        """处理上报请求：好友请求按配置自动同意；群请求与其它类型忽略。"""
        if data.get("request_type") != "friend":
            return
        if not self._config.auto_accept_friend:
            logger.info("收到好友请求（未开启自动同意，已忽略）")
            return
        flag = str(data.get("flag") or "")
        if not flag:
            return
        self._spawn_approve(flag)

    def _spawn_approve(self, flag: str) -> None:
        """发 set_friend_add_request 同意好友；后台任务异常只记类型。"""
        async def approve() -> None:
            try:
                await self._send_frame(
                    self._ws,
                    {"action": "set_friend_add_request", "params": {"flag": flag, "approve": True}},
                    f"edream-{next(self._echo_counter)}",
                    "OneBot 同意好友失败",
                )
                logger.info("已自动同意一位好友请求")
            except Exception as exc:  # noqa: BLE001 — 自动同意失败只记类型
                logger.warning("自动同意好友失败: %s", type(exc).__name__)

        try:
            task = asyncio.get_running_loop().create_task(approve())
            self._approve_tasks.add(task)
            task.add_done_callback(self._approve_tasks.discard)
        except RuntimeError:
            logger.warning("没有运行中的事件循环，无法自动同意好友")

    # ---------- 出站 ----------

    async def send(self, target: ReplyTarget, text: str) -> None:
        ws = self._ws
        if ws is None:
            raise RuntimeError("OneBot 协议端未连接")
        echo = f"edream-{next(self._echo_counter)}"
        if target.chat_type == "group":
            payload = build_send_group_msg(target.chat_id, text, echo)
        else:
            payload = build_send_private_msg(target.chat_id, text, echo)
        await self._send_frame(ws, payload, echo, "OneBot 消息发送失败")

    async def send_voice(self, event: MessageEvent, audio: bytes, fmt: str = "wav") -> bool:
        """语音消息：record 段以 base64:// 发给协议端；未连接时返回 False 由上层降级。"""
        ws = self._ws
        if ws is None or not audio:
            return False
        target = self._reply_target_for(event)
        echo = f"edream-{next(self._echo_counter)}"
        payload = build_send_voice_msg(target.chat_type, target.chat_id, audio, echo)
        try:
            await self._send_frame(ws, payload, echo, "OneBot 语音发送失败")
        except Exception as exc:  # noqa: BLE001 — 语音失败只记一行，上层已有文本兜底
            logger.warning("OneBot 语音发送失败: %s", type(exc).__name__)
            return False
        return True

    async def send_sticker(self, event: MessageEvent, image_path: str) -> bool:
        """表情包：把本地图片以 base64 image 段发给协议端；读不到或未连接返回 False。"""
        ws = self._ws
        if ws is None or not image_path:
            return False
        try:
            image = Path(image_path).expanduser().read_bytes()
        except OSError:
            logger.warning("表情图片读取失败: %s", Path(image_path).name)
            return False
        if not image or len(image) > 4 * 1024 * 1024:
            return False
        target = self._reply_target_for(event)
        echo = f"edream-{next(self._echo_counter)}"
        payload = build_send_image_msg(target.chat_type, target.chat_id, image, echo)
        try:
            await self._send_frame(ws, payload, echo, "OneBot 表情发送失败")
        except Exception as exc:  # noqa: BLE001 — 表情失败只记一行，文字已经送达
            logger.warning("OneBot 表情发送失败: %s", type(exc).__name__)
            return False
        return True

    async def _send_frame(
        self, ws: Any, payload: dict, echo: str, error_prefix: str
    ) -> None:
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[echo] = future
        try:
            await ws.send(json.dumps(payload, ensure_ascii=False))
            result = await run_with_timeout(future, timeout=_API_TIMEOUT)
        finally:
            self._pending.pop(echo, None)
        status = result.get("status")
        if status not in (None, "ok", "async"):
            wording = result.get("wording") or status
            raise RuntimeError(f"{error_prefix}: {wording}")


def _build_onebot(instance_id: str, config: dict[str, Any], agent: AgentCore) -> QQAdapter:
    typed = QQOneBotConfig(**config)
    typed.validate()
    return OneBotAdapter(typed, agent, instance_id=instance_id)


ONEBOT_SPEC = AdapterTypeSpec(
    type="qq_onebot",
    label="OneBot v11",
    description="连接自备的 OneBot 协议端（NapCat / Lagrange / LLOneBot 等），全自由度。",
    docs_url="https://github.com/botuniverse/onebot-11",
    risk="协议端由你自己部署与承担风险；忆梦只做标准协议客户端，不分发任何 QQ 协议端。",
    fields=(
        FieldSpec("ws_url", "反向 WS 地址", required=True, default="ws://127.0.0.1:3001", hint="协议端里填同一个地址，格式 ws://主机:端口"),
        FieldSpec("access_token", "Access Token", type="secret", hint="协议端配了鉴权才需要填"),
        FieldSpec("reconnect_interval", "重连间隔", type="float", default=5.0, hint="单位：秒；断线后逐次退避到这个值的两倍直到 60 秒"),
        FieldSpec("auto_accept_friend", "自动同意好友", type="bool", default=False, hint="收到好友请求时自动同意；默认关闭，请自行评估风险"),
    ),
    factory=_build_onebot,
)
