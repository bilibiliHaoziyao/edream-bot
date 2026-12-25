"""OneBot v11 接入：反向 WebSocket 客户端，连接协议端（如 NapCat / Lagrange）。

只做标准协议客户端，不引入 QQ 协议端，不写逆向逻辑。
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import re
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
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

logger = logging.getLogger("edream.adapters.onebot")

_API_TIMEOUT = 10.0
# 重连退避：失败后间隔逐次放大，连接成功后归位
_RECONNECT_BACKOFF = 1.5
_RECONNECT_MAX_SECONDS = 60.0
# 字符串形态里的 @ 提及：``[CQ:at,qq=123]``
_AT_CQ_RE = re.compile(r"\[CQ:at,([^\]]*)\]")
# 缺 self_id 的告警只打一次，避免每条消息刷一行
_warned_missing_self_id = False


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


def parse_onebot_event(data: dict) -> ParsedInbound | None:
    """解析 OneBot v11 上报事件（message_private / message_group）。"""
    if not isinstance(data, dict) or data.get("post_type") != "message":
        return None
    sender_id = data.get("user_id")
    if sender_id is None:
        return None
    self_id = str(data.get("self_id") or "")
    body, is_at = parse_onebot_message(data.get("message", ""), self_id)
    text = clamp_inbound(body.strip())
    if not text:
        return None
    sender = str(sender_id)
    sender_info = data.get("sender")
    if not isinstance(sender_info, dict):
        sender_info = {}
    sender_name = str(sender_info.get("card") or sender_info.get("nickname") or "")
    avatar = str(sender_info.get("avatar") or data.get("avatar") or "")
    message_type = data.get("message_type")
    if message_type == "private":
        return ParsedInbound(
            "private", sender, sender, text, sender_name=sender_name, avatar=avatar, is_at=is_at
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
            sender_name=sender_name,
            avatar=avatar,
            is_at=is_at,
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
    ),
    factory=_build_onebot,
)
