"""企业微信智能机器人接入（长连接 API 模式）：WebSocket 订阅 → 收消息 → 回复。

免公网 IP、免加解密；同一机器人同时只能有一条有效长连接（新连接会踢掉旧连接）。
协议依据：企业微信开发者文档「智能机器人长连接」
（developer.work.weixin.qq.com/document/path/101463）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import websockets

from edream.adapters.base import (
    AdapterTypeSpec,
    BaseAdapter,
    FieldSpec,
    ParsedInbound,
    ReplayGuard,
    ReplyTarget,
    clamp_inbound,
)
from edream.core.agent import AgentCore

logger = logging.getLogger("edream.adapters.wecom")

WECOM_WS_URL = "wss://openws.work.weixin.qq.com"
# 开发者 → 企业微信
CMD_SUBSCRIBE = "aibot_subscribe"
CMD_PING = "ping"
CMD_RESPOND = "aibot_respond_msg"
CMD_SEND = "aibot_send_msg"
# 企业微信 → 开发者
CMD_MSG_CALLBACK = "aibot_msg_callback"
CMD_EVENT_CALLBACK = "aibot_event_callback"

_AUTH_TIMEOUT = 10.0
_ACK_TIMEOUT = 10.0
_START_WAIT = 12.0
_MAX_MISSED_PONG = 2
_RECONNECT_MAX_SECONDS = 60.0
# 群里 @ 机器人的写法是「@机器人名 正文」；正文里没有换行时按第一个 @ 词去掉
_MENTION_RE = re.compile(r"@\S+\s*")


class WeComAuthError(RuntimeError):
    """订阅被拒绝（BotID / Secret 不对）：重连也没用，直接停下。"""


def new_req_id(prefix: str) -> str:
    return f"{prefix}_{int(time.time() * 1000)}_{secrets.token_hex(4)}"


def strip_mention(content: str, bot_name: str = "") -> str:
    """去掉群里对机器人的 @ 提及：填了机器人名就精确匹配，否则去掉第一个 @ 词。"""
    if bot_name:
        return content.replace(f"@{bot_name}", "", 1)
    return _MENTION_RE.sub("", content, count=1)


def parse_inbound(frame: dict[str, Any], *, bot_name: str = "") -> ParsedInbound | None:
    """aibot_msg_callback 帧 → ParsedInbound；非普通用户的文本消息返回 None。"""
    if frame.get("cmd") != CMD_MSG_CALLBACK:
        return None
    body = frame.get("body")
    if not isinstance(body, dict) or body.get("compat_info"):
        return None  # 智能助理 / 频道来源，不是普通用户消息
    sender = str((body.get("from") or {}).get("userid") or "")
    msgtype = body.get("msgtype")
    if msgtype == "text":
        text = str((body.get("text") or {}).get("content") or "")
    elif msgtype == "voice":
        text = str((body.get("voice") or {}).get("text") or "")  # 官方已转文字
    else:
        return None
    is_group = body.get("chattype") == "group"
    if is_group:
        # 群里只有 @ 了机器人才会回调，所以必然是被点名；群会话没有 chatid 无法回复
        text = strip_mention(text, bot_name)
    text = clamp_inbound(text.strip())
    if not sender or not text:
        return None
    chat_id = str(body.get("chatid") or "") if is_group else sender
    if not chat_id:
        return None
    return ParsedInbound(
        "group" if is_group else "private",
        chat_id,
        sender,
        text,
        msg_id=str(body.get("msgid") or ""),
        is_at=is_group,
        meta={"req_id": str((frame.get("headers") or {}).get("req_id") or "")},
    )


def build_subscribe_frame(bot_id: str, secret: str) -> dict[str, Any]:
    return {
        "cmd": CMD_SUBSCRIBE,
        "headers": {"req_id": new_req_id(CMD_SUBSCRIBE)},
        "body": {"bot_id": bot_id, "secret": secret},
    }


def build_ping_frame() -> dict[str, Any]:
    return {"cmd": CMD_PING, "headers": {"req_id": new_req_id(CMD_PING)}}


def build_reply_frame(req_id: str, text: str) -> dict[str, Any]:
    """被动回复：透传回调的 req_id，用一条 finish=true 的流式消息收尾。"""
    return {
        "cmd": CMD_RESPOND,
        "headers": {"req_id": req_id},
        "body": {
            "msgtype": "stream",
            "stream": {"id": new_req_id("stream"), "finish": True, "content": text},
        },
    }


def build_push_frame(chat_id: str, text: str) -> dict[str, Any]:
    """主动推送：没有回调 req_id 时用（单聊填 userid，群聊填 chatid）。"""
    return {
        "cmd": CMD_SEND,
        "headers": {"req_id": new_req_id(CMD_SEND)},
        "body": {"chatid": chat_id, "msgtype": "markdown", "markdown": {"content": text}},
    }


class WeComAdapter(BaseAdapter):
    """企业微信智能机器人接入：订阅、心跳、断线重连、被动回复与主动推送。"""

    platform_type = "wecom"

    def __init__(
        self,
        agent: AgentCore,
        instance_id: str = "",
        *,
        bot_id: str,
        secret: str,
        ws_url: str = WECOM_WS_URL,
        heartbeat_interval: float = 30.0,
        reconnect_interval: float = 5.0,
        bot_name: str = "",
        connect_factory: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
    ) -> None:
        super().__init__(agent, instance_id)
        self._bot_id = bot_id
        self._secret = secret
        self._ws_url = ws_url
        self._heartbeat_interval = max(float(heartbeat_interval), 5.0)
        self._reconnect_interval = max(float(reconnect_interval), 1.0)
        self._bot_name = bot_name
        self._connect_factory = connect_factory or self._default_connect_factory
        self._ws: Any = None
        self._task: asyncio.Task[None] | None = None
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._replay = ReplayGuard()
        self._status = "connecting"  # connecting / connected / auth_failed / kicked
        self._error = ""
        self._first_outcome = asyncio.Event()
        self._missed_pong = 0

    @property
    def detail(self) -> str:
        return {
            "connecting": "连接中…",
            "connected": "已连接（长连接）",
            "auth_failed": f"认证失败：{self._error}",
            "kicked": "被新的连接踢下线（同一机器人同时只能有一条长连接）",
        }.get(self._status, "")

    @property
    def connected(self) -> bool:
        # 断线后会在后台退避重连：只有真的订阅成功才算可连接
        return self._running and self._status == "connected"

    def _default_connect_factory(self) -> AbstractAsyncContextManager[Any]:
        # 心跳由协议层的 ping 帧负责，关掉 websockets 自带的 ping
        return websockets.connect(self._ws_url, ping_interval=None, ping_timeout=None)

    # ---------- 生命周期 ----------

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._status = "connecting"
        self._error = ""
        self._first_outcome.clear()
        # 出站通道要先挂上：认证失败 / 被踢时由托管器（或下面的失败分支）摘掉
        self.register()
        self._task = asyncio.create_task(self._run_forever())
        try:
            await asyncio.wait_for(self._first_outcome.wait(), timeout=_START_WAIT)
        except asyncio.TimeoutError:
            return  # 还没连上：后台继续重连
        except asyncio.CancelledError:
            # 启动被取消（停机、配置又变了）：后台任务不能留成孤儿——它还连着，
            # 之后收到 disconnected_event 会把新实例的出站通道摘掉
            await self.stop()
            self.unregister()
            raise
        if self._error:
            await self.stop()
            self.unregister()
            raise RuntimeError(self._error)  # 认证失败：让面板直接显示原因

    async def stop(self) -> None:
        self._running = False
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._ws = None
        self._fail_pending("企业微信连接已关闭")
        logger.info("企业微信接入已停止")

    async def _run_forever(self) -> None:
        interval = self._reconnect_interval
        while self._running:
            try:
                async with self._connect_factory() as ws:
                    self._ws = ws
                    await self._authenticate(ws)
                    interval = self._reconnect_interval
                    self._status = "connected"
                    self._first_outcome.set()
                    heartbeat = asyncio.create_task(self._heartbeat(ws))
                    try:
                        await self._recv_loop(ws)
                    finally:
                        heartbeat.cancel()
            except asyncio.CancelledError:
                raise
            except WeComAuthError as exc:
                self._fail("auth_failed", str(exc))
                return
            except Exception as exc:  # noqa: BLE001 — 网络异常一律退避重连
                logger.warning("企业微信长连接异常: %s", exc)
            self._ws = None
            self._fail_pending("企业微信连接已断开")
            if not self._running or self._status == "kicked":
                return
            self._status = "connecting"
            await asyncio.sleep(interval)
            interval = min(interval * 2, _RECONNECT_MAX_SECONDS)

    def _fail(self, status: str, message: str) -> None:
        self._status = status
        self._error = message
        self._running = False
        self._first_outcome.set()
        logger.error("%s", message)

    async def _authenticate(self, ws: Any) -> None:
        frame = build_subscribe_frame(self._bot_id, self._secret)
        await ws.send(json.dumps(frame, ensure_ascii=False))
        req_id = frame["headers"]["req_id"]
        while True:
            raw = await asyncio.wait_for(ws.recv(), timeout=_AUTH_TIMEOUT)
            data = _load_frame(raw)
            if data is None or str((data.get("headers") or {}).get("req_id") or "") != req_id:
                continue
            errcode = data.get("errcode")
            if errcode not in (0, None):
                raise WeComAuthError(
                    f"企业微信认证失败（errcode={errcode}）：{data.get('errmsg') or '未知错误'}"
                )
            return

    async def _recv_loop(self, ws: Any) -> None:
        while self._running:
            raw = await ws.recv()
            data = _load_frame(raw)
            if data is not None:
                self._handle_frame(data)

    def _handle_frame(self, data: dict[str, Any]) -> None:
        cmd = data.get("cmd")
        if cmd == CMD_EVENT_CALLBACK:
            event = (data.get("body") or {}).get("event") or {}
            if event.get("eventtype") == "disconnected_event":
                # 新连接把旧连接踢了：不抢回来（抢回去只会两边互相踢）
                self._status = "kicked"
                self._running = False
                self.unregister()  # 别把回复发给已断的连接（只摘自己挂的那个通道）
                message = "企业微信长连接被新连接踢下线（同一机器人同时只能有一条长连接），已停止"
                logger.warning("%s", message)
                self._report_failure(message)
            return
        if cmd == CMD_MSG_CALLBACK:
            body = data.get("body") or {}
            if not self._replay.check_and_add(str(body.get("msgid") or "")):
                return
            parsed = parse_inbound(data, bot_name=self._bot_name)
            if parsed is not None:
                self.ingest(parsed)
            return
        req_id = str((data.get("headers") or {}).get("req_id") or "")
        if req_id.startswith(f"{CMD_PING}_"):
            if data.get("errcode") in (0, None):
                self._missed_pong = 0
            return
        future = self._pending.pop(req_id, None)
        if future is not None and not future.done():
            future.set_result(data)

    async def _heartbeat(self, ws: Any) -> None:
        while True:
            await asyncio.sleep(self._heartbeat_interval)
            if self._missed_pong >= _MAX_MISSED_PONG:
                logger.warning("企业微信心跳连续无应答，关闭连接重连")
                await ws.close()
                return
            self._missed_pong += 1
            await ws.send(json.dumps(build_ping_frame()))

    # ---------- 出站 ----------

    async def send(self, target: ReplyTarget, text: str) -> None:
        if not self._running:
            raise RuntimeError(f"企业微信接入已停止（{self.detail}）")
        req_id = str(target.meta.get("req_id") or "")
        frame = build_reply_frame(req_id, text) if req_id else build_push_frame(target.chat_id, text)
        ack = await self._send_and_wait(frame)
        errcode = ack.get("errcode")
        if errcode not in (0, None):
            raise RuntimeError(
                f"企业微信发送失败（errcode={errcode}）：{ack.get('errmsg') or '未知错误'}"
            )

    async def _send_and_wait(self, frame: dict[str, Any]) -> dict[str, Any]:
        ws = self._ws
        if ws is None:
            raise RuntimeError("企业微信长连接未建立")
        req_id = frame["headers"]["req_id"]
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = future
        try:
            await ws.send(json.dumps(frame, ensure_ascii=False))
            return await asyncio.wait_for(future, timeout=_ACK_TIMEOUT)
        finally:
            self._pending.pop(req_id, None)

    def _fail_pending(self, reason: str) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(RuntimeError(reason))
        self._pending.clear()


def _load_frame(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    if not isinstance(raw, str):
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("企业微信下发了非 JSON 帧，已忽略")
        return None
    return data if isinstance(data, dict) else None


def _build_wecom(instance_id: str, config: dict[str, Any], agent: AgentCore) -> BaseAdapter:
    return WeComAdapter(
        agent,
        instance_id,
        bot_id=str(config["bot_id"]),
        secret=str(config["secret"]),
        ws_url=str(config.get("ws_url") or WECOM_WS_URL),
        heartbeat_interval=float(config.get("heartbeat_interval") or 30.0),
        reconnect_interval=float(config.get("reconnect_interval") or 5.0),
        bot_name=str(config.get("bot_name") or ""),
    )


WECOM_SPEC = AdapterTypeSpec(
    type="wecom",
    label="企业微信智能机器人",
    description="企业微信「智能机器人 → API 模式 → 长连接」：免公网 IP，收单聊与群里 @ 机器人的消息。",
    docs_url="https://developer.work.weixin.qq.com/document/path/101463",
    risk="同一机器人同时只能保持一条长连接：新连接会踢掉旧连接，被踢的一方不会自动抢回。",
    fields=(
        FieldSpec("bot_id", "Bot ID", required=True, hint="企业微信管理后台 → 智能机器人 → 开启 API 模式（长连接）后获取"),
        FieldSpec("secret", "Secret", type="secret", required=True, hint="长连接专用密钥，与回调地址模式的 Token / EncodingAESKey 不同"),
        FieldSpec("ws_url", "长连接地址", default=WECOM_WS_URL),
        FieldSpec("heartbeat_interval", "心跳间隔", type="float", default=30.0, hint="单位：秒，官方建议 30"),
        FieldSpec("reconnect_interval", "重连间隔", type="float", default=5.0, hint="单位：秒，断线后逐次翻倍直到 60 秒"),
        FieldSpec("bot_name", "机器人显示名", hint="选填；填了群里就精确去掉 @ 提及，不填则去掉第一个 @ 词"),
    ),
    factory=_build_wecom,
)
