"""QQ 官方开放平台 Bot 接入（q.qq.com）：Webhook 接收器 + 发消息客户端。

只做标准协议客户端，不涉及任何逆向协议。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import OrderedDict
from typing import Any

import httpx
import uvicorn
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from edream.adapters.base import (
    ParsedInbound,
    QQAdapter,
    ReplyTarget,
    clamp_inbound,
    strip_mention,
)
from edream.config import QQOfficialConfig
from edream.core.agent import AgentCore

logger = logging.getLogger("edream.adapters.official")

API_BASE = "https://api.sgroup.qq.com"
TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"

# 签名时间戳允许的偏差（秒）：超出一律拒绝，防止抓包重放
SIGNATURE_TOLERANCE_SECONDS = 300
# 已处理事件 id 的去重窗口
_REPLAY_CACHE_SIZE = 4096


def _seed_from_secret(secret: str) -> bytes:
    """官方 secret 作为 Ed25519 私钥种子：重复拼接直到不少于 32 字节再截断。

    与官方文档一致（``seed = secret; while len(seed) < 32: seed *= 2; seed = seed[:32]``），
    早期用 sha256 归一会导出完全不同的公钥，平台回调一律验签失败。
    """
    seed = secret.encode("utf-8")
    if not seed:
        raise ValueError("secret 不能为空")
    while len(seed) < 32:
        seed = seed * 2
    return seed[:32]


def _sign_payload(secret: str, content: str) -> bytes:
    key = Ed25519PrivateKey.from_private_bytes(_seed_from_secret(secret))
    return key.sign(content.encode("utf-8"))


def verify_webhook_signature(
    secret: str,
    timestamp: str,
    signature_hex: str,
    body: str,
    *,
    now: float | None = None,
) -> bool:
    """校验 Webhook 回调的 Ed25519 签名（X-Signature-Ed25519 / X-Signature-Timestamp）。

    头部签名按官方文档做十六进制解码；签名体是 ``timestamp + body``；
    时间戳偏差超过 5 分钟直接拒绝（防重放）。
    """
    if not secret or not timestamp or not signature_hex:
        return False
    try:
        signature = bytes.fromhex(signature_hex.strip())
    except ValueError:
        return False
    if len(signature) != 64:
        return False
    try:
        sent_at = int(timestamp)
    except (TypeError, ValueError):
        return False
    current = time.time() if now is None else now
    if abs(current - sent_at) > SIGNATURE_TOLERANCE_SECONDS:
        return False
    try:
        key = Ed25519PrivateKey.from_private_bytes(_seed_from_secret(secret))
        key.public_key().verify(signature, (timestamp + body).encode("utf-8"))
        return True
    except Exception:  # noqa: BLE001 — 任何验签异常一律拒绝
        return False


def build_validation_response(payload: dict, secret: str) -> dict | None:
    """平台回调校验（op=13）：返回签名响应；非校验请求返回 None。

    请求体 ``d`` 里是 ``plain_token`` 与 ``event_ts``，签名体是
    ``event_ts + plain_token``，签名十六进制编码，响应是扁平的
    ``{"plain_token": ..., "signature": ...}``。
    """
    if payload.get("op") != 13:
        return None
    data = payload.get("d") or {}
    plain_token = str(data.get("plain_token", ""))
    event_ts = str(data.get("event_ts", ""))
    if not plain_token or not event_ts:
        return None
    signature = _sign_payload(secret, event_ts + plain_token).hex()
    return {"plain_token": plain_token, "signature": signature}


class _ReplayGuard:
    """按事件 id 去重：同一条回调重放时不再入队。"""

    def __init__(self, maxsize: int = _REPLAY_CACHE_SIZE) -> None:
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


def parse_inbound(payload: dict) -> ParsedInbound | None:
    """解析官方回调事件（GROUP_AT_MESSAGE_CREATE / C2C_MESSAGE_CREATE）。"""
    event_type = payload.get("t")
    data = payload.get("d") or {}
    msg_id = str(data.get("id", ""))
    if event_type == "GROUP_AT_MESSAGE_CREATE":
        chat_id = str(data.get("group_openid", ""))
        author = data.get("author") or {}
        sender_id = str(author.get("member_openid") or author.get("user_openid") or "")
        content = clamp_inbound(strip_mention(str(data.get("content", ""))))
        if chat_id and sender_id:
            # 本期不做成员昵称 API，群消息用 openid 占位
            # 群消息事件本身就是「@ 了机器人」才会上报，直接标记为被点名
            return ParsedInbound(
                "group", chat_id, sender_id, content, msg_id=msg_id, sender_name="", is_at=True
            )
        return None
    if event_type == "C2C_MESSAGE_CREATE":
        user_id = str(data.get("user_openid", ""))
        content = clamp_inbound(strip_mention(str(data.get("content", ""))))
        if user_id:
            return ParsedInbound(
                "private", user_id, user_id, content, msg_id=msg_id, sender_name=""
            )
        return None
    return None


def build_group_message_payload(content: str, msg_id: str | None, msg_seq: int = 1) -> dict:
    """构造群消息出站请求体（msg_type=0 文本）。"""
    payload: dict[str, Any] = {"content": content, "msg_type": 0, "msg_seq": msg_seq}
    if msg_id:
        payload["msg_id"] = msg_id
    return payload


def build_c2c_message_payload(content: str, msg_id: str | None, msg_seq: int = 1) -> dict:
    """构造单聊消息出站请求体。"""
    payload: dict[str, Any] = {"content": content, "msg_type": 0, "msg_seq": msg_seq}
    if msg_id:
        payload["msg_id"] = msg_id
    return payload


class QQOfficialClient:
    """官方 API 客户端：token 自动刷新 + 群/单聊消息发送。"""

    def __init__(self, config: QQOfficialConfig, client: httpx.AsyncClient | None = None) -> None:
        self._config = config
        self._client = client or httpx.AsyncClient(timeout=30.0)
        self._token = config.token
        self._token_expires_at: float = 0.0

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"QQBot {self._token}"} if self._token else {}

    async def get_access_token(self, force_refresh: bool = False) -> str:
        """取 access_token；过期或强制时用 app_id + secret 刷新。"""
        if self._token and not force_refresh and time.time() < self._token_expires_at:
            return self._token
        resp = await self._client.post(
            TOKEN_URL,
            json={"appId": self._config.app_id, "clientSecret": self._config.secret},
        )
        resp.raise_for_status()
        data = resp.json()
        token = str(data.get("access_token", ""))
        if not token:
            raise RuntimeError(f"获取 access_token 失败: {data}")
        expires_in = float(data.get("expires_in") or 0)
        self._token = token
        # 提前 60s 过期，避免临界点失效
        self._token_expires_at = time.time() + max(expires_in - 60.0, 60.0)
        return token

    async def _post_message(self, url_path: str, payload: dict) -> dict:
        await self.get_access_token()
        resp = await self._client.post(
            url_path, json=payload, headers=self._auth_headers()
        )
        if resp.status_code in (401, 403):
            # token 失效：强制刷新后重试一次
            await self.get_access_token(force_refresh=True)
            resp = await self._client.post(
                url_path, json=payload, headers=self._auth_headers()
            )
        resp.raise_for_status()
        return resp.json()

    async def send_group_message(self, group_openid: str, content: str, msg_id: str | None = None) -> dict:
        return await self._post_message(
            f"{API_BASE}/v2/groups/{group_openid}/messages",
            build_group_message_payload(content, msg_id),
        )

    async def send_c2c_message(self, user_openid: str, content: str, msg_id: str | None = None) -> dict:
        return await self._post_message(
            f"{API_BASE}/v2/users/{user_openid}/messages",
            build_c2c_message_payload(content, msg_id),
        )

    async def close(self) -> None:
        await self._client.aclose()


class QQOfficialAdapter(QQAdapter):
    """官方 Bot 接入：FastAPI Webhook 接收器 + 主动/被动发消息。"""

    platform = "qq_official"

    def __init__(
        self,
        config: QQOfficialConfig,
        agent: AgentCore,
        client: QQOfficialClient | None = None,
    ) -> None:
        super().__init__(agent)
        self._config = config
        self._client = client or QQOfficialClient(config)
        self._server: uvicorn.Server | None = None
        self._server_task: Any = None
        self._replay = _ReplayGuard()
        self._stopping = False

    def build_app(self) -> FastAPI:
        """构造 Webhook 接收器（独立方法便于测试）。"""
        app = FastAPI()
        adapter = self

        @app.post(self._config.webhook_path)
        async def webhook(request: Request) -> JSONResponse:
            raw = await request.body()
            if len(raw) > 1024 * 1024:
                return JSONResponse({"message": "payload too large"}, status_code=413)
            try:
                body = raw.decode("utf-8")
            except UnicodeDecodeError:
                return JSONResponse({"message": "invalid body"}, status_code=400)
            signature = request.headers.get("X-Signature-Ed25519", "")
            timestamp = request.headers.get("X-Signature-Timestamp", "")
            if not verify_webhook_signature(self._config.secret, timestamp, signature, body):
                return JSONResponse({"message": "invalid signature"}, status_code=401)
            try:
                payload = json.loads(body)
            except json.JSONDecodeError:
                return JSONResponse({"message": "invalid body"}, status_code=400)
            if not isinstance(payload, dict):
                return JSONResponse({"message": "invalid body"}, status_code=400)
            validation = build_validation_response(payload, self._config.secret)
            if validation is not None:
                return JSONResponse(validation)
            event_id = str((payload.get("d") or {}).get("id", ""))
            if not adapter._replay.check_and_add(event_id):
                logger.info("官方回调重复事件已忽略: reason=replay")
                return JSONResponse({"message": "ok"})
            parsed = parse_inbound(payload)
            if parsed is not None:
                adapter.ingest(parsed)
            return JSONResponse({"message": "ok"})

        return app

    async def send(self, target: ReplyTarget, text: str) -> None:
        if not target.msg_id:
            logger.warning("官方平台无来源 msg_id，主动消息仅白名单应用可用: %s", target.chat_id)
        if target.chat_type == "group":
            await self._client.send_group_message(target.chat_id, text, msg_id=target.msg_id or None)
        else:
            await self._client.send_c2c_message(target.chat_id, text, msg_id=target.msg_id or None)

    def _on_server_done(self, task: asyncio.Task[None]) -> None:
        """端口占用等启动失败发生在后台任务里：没人取异常就会一直显示「已连接」。"""
        if self._stopping or task.cancelled():
            return
        error = task.exception()
        started = bool(getattr(self._server, "started", False))
        if error is not None or not started:
            self._running = False
            logger.error(
                "官方 Bot Webhook 未能监听 %s:%s: %s",
                self._config.webhook_host,
                self._config.webhook_port,
                error or "端口未监听（可能被占用）",
            )

    async def start(self) -> None:
        if self._running:
            return
        self._stopping = False
        server_config = uvicorn.Config(
            self.build_app(),
            host=self._config.webhook_host,
            port=self._config.webhook_port,
            log_level="warning",
            lifespan="off",
        )
        self._server = uvicorn.Server(server_config)
        self._server_task = asyncio.create_task(self._server.serve())
        self._server_task.add_done_callback(self._on_server_done)
        # 构造全部成功后才挂出站通道：启动失败不能留下一个「能发消息」的幽灵 adapter
        self.register()
        self._running = True
        logger.info(
            "官方 Bot Webhook 已启动: %s:%s%s",
            self._config.webhook_host,
            self._config.webhook_port,
            self._config.webhook_path,
        )

    async def stop(self) -> None:
        self._stopping = True
        self._running = False
        if self._server is not None:
            self._server.should_exit = True
        if self._server_task is not None:
            try:
                await self._server_task
            except asyncio.CancelledError:
                pass
            self._server_task = None
        self._server = None
        logger.info("官方 Bot Webhook 已停止")
