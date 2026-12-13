"""OneBot v11 接入：反向 WebSocket 客户端，连接协议端（如 NapCat / Lagrange）。

只做标准协议客户端，不引入 QQ 协议端，不写逆向逻辑。
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import websockets

from edream.async_utils import run_with_timeout
from edream.adapters.base import ParsedInbound, QQAdapter, ReplyTarget, clamp_inbound
from edream.config import QQOneBotConfig
from edream.core.agent import AgentCore

logger = logging.getLogger("edream.adapters.onebot")

_API_TIMEOUT = 10.0
# 重连退避：失败后间隔逐次放大，连接成功后归位
_RECONNECT_BACKOFF = 1.5
_RECONNECT_MAX_SECONDS = 60.0


def message_to_text(message: Any) -> str:
    """OneBot message 字段归一：字符串原样；消息段数组只取 text 段。"""
    if isinstance(message, str):
        return message
    if isinstance(message, list):
        parts = []
        for segment in message:
            if isinstance(segment, dict) and segment.get("type") == "text":
                data = segment.get("data") or {}
                parts.append(str(data.get("text", "")))
        return "".join(parts)
    return ""


def parse_onebot_event(data: dict) -> ParsedInbound | None:
    """解析 OneBot v11 上报事件（message_private / message_group）。"""
    if not isinstance(data, dict) or data.get("post_type") != "message":
        return None
    sender_id = data.get("user_id")
    if sender_id is None:
        return None
    text = clamp_inbound(message_to_text(data.get("message", "")).strip())
    if not text:
        return None
    sender = str(sender_id)
    sender_info = data.get("sender")
    if not isinstance(sender_info, dict):
        sender_info = {}
    sender_name = str(sender_info.get("card") or sender_info.get("nickname") or "")
    message_type = data.get("message_type")
    if message_type == "private":
        return ParsedInbound("private", sender, sender, text, sender_name=sender_name)
    if message_type == "group":
        group_id = data.get("group_id")
        if group_id is None:
            return None
        return ParsedInbound(
            "group", str(group_id), sender, text, sender_name=sender_name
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


class OneBotAdapter(QQAdapter):
    """OneBot v11 适配器：反向 WS 连接、access_token 鉴权、心跳与重连退避。"""

    platform = "qq_onebot"

    def __init__(
        self,
        config: QQOneBotConfig,
        agent: AgentCore,
        connect_factory: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
    ) -> None:
        super().__init__(agent)
        self._config = config
        self._connect_factory = connect_factory or self._default_connect_factory
        self._ws: Any = None
        self._session_task: asyncio.Task[None] | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._echo_counter = itertools.count(1)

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
                    await self._recv_loop(ws)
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
        try:
            parsed = parse_onebot_event(data)
        except Exception:  # noqa: BLE001 — 单帧解析失败不能掀掉整条连接
            logger.warning("OneBot 上报帧解析失败，已忽略")
            return
        if parsed is not None:
            self.ingest(parsed)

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
            raise RuntimeError(f"OneBot 消息发送失败: {wording}")
