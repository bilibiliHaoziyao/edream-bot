"""QQ 官方开放平台 Bot 接入（q.qq.com）：Webhook 接收器 + 发消息客户端。

只做标准协议客户端，不涉及任何逆向协议。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import time
from typing import Any

import httpx
import uvicorn
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from edream.adapters.base import ParsedInbound, QQAdapter, ReplyTarget, strip_mention
from edream.config import QQOfficialConfig
from edream.core.agent import AgentCore

logger = logging.getLogger("edream.adapters.official")

API_BASE = "https://api.sgroup.qq.com"
TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"


def _seed_from_secret(secret: str) -> bytes:
    """官方 secret 作为 Ed25519 私钥种子；长度不是 32 字节时用 sha256 归一。"""
    raw = secret.encode("utf-8")
    return raw if len(raw) == 32 else hashlib.sha256(raw).digest()


def _sign_payload(secret: str, content: str) -> bytes:
    key = Ed25519PrivateKey.from_private_bytes(_seed_from_secret(secret))
    return key.sign(content.encode("utf-8"))


def verify_webhook_signature(secret: str, timestamp: str, signature_b64: str, body: str) -> bool:
    """校验 Webhook 回调的 Ed25519 签名（X-Signature-Ed25519 / X-Signature-Timestamp）。"""
    if not secret or not timestamp or not signature_b64:
        return False
    try:
        signature = base64.b64decode(signature_b64)
        key = Ed25519PrivateKey.from_private_bytes(_seed_from_secret(secret))
        key.public_key().verify(signature, (timestamp + body).encode("utf-8"))
        return True
    except Exception:  # noqa: BLE001 — 任何验签异常一律拒绝
        return False


def build_validation_response(payload: dict, secret: str) -> dict | None:
    """平台回调校验（op=13）：返回 challenge 签名响应；非校验请求返回 None。"""
    if payload.get("op") != 13:
        return None
    data = payload.get("d") or {}
    plain_token = str(data.get("plain_token", ""))
    challenge = str(data.get("challenge", ""))
    signature = _sign_payload(secret, plain_token + challenge).hex()
    return {"op": 13, "d": {"plain_token": plain_token, "signature": signature}}


def parse_inbound(payload: dict) -> ParsedInbound | None:
    """解析官方回调事件（GROUP_AT_MESSAGE_CREATE / C2C_MESSAGE_CREATE）。"""
    event_type = payload.get("t")
    data = payload.get("d") or {}
    msg_id = str(data.get("id", ""))
    if event_type == "GROUP_AT_MESSAGE_CREATE":
        chat_id = str(data.get("group_openid", ""))
        author = data.get("author") or {}
        sender_id = str(author.get("member_openid") or author.get("user_openid") or "")
        content = strip_mention(str(data.get("content", "")))
        if chat_id and sender_id:
            # 本期不做成员昵称 API，群消息用 openid 占位
            return ParsedInbound(
                "group", chat_id, sender_id, content, msg_id=msg_id, sender_name=""
            )
        return None
    if event_type == "C2C_MESSAGE_CREATE":
        user_id = str(data.get("user_openid", ""))
        content = strip_mention(str(data.get("content", "")))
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

    def build_app(self) -> FastAPI:
        """构造 Webhook 接收器（独立方法便于测试）。"""
        app = FastAPI()
        adapter = self

        @app.post(self._config.webhook_path)
        async def webhook(request: Request) -> JSONResponse:
            body = (await request.body()).decode("utf-8")
            signature = request.headers.get("X-Signature-Ed25519", "")
            timestamp = request.headers.get("X-Signature-Timestamp", "")
            if not verify_webhook_signature(self._config.secret, timestamp, signature, body):
                return JSONResponse({"message": "invalid signature"}, status_code=401)
            try:
                payload = json.loads(body)
            except json.JSONDecodeError:
                return JSONResponse({"message": "invalid body"}, status_code=400)
            validation = build_validation_response(payload, self._config.secret)
            if validation is not None:
                return JSONResponse(validation)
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

    async def start(self) -> None:
        if self._running:
            return
        self.register()
        self._running = True
        server_config = uvicorn.Config(
            self.build_app(),
            host="0.0.0.0",
            port=self._config.webhook_port,
            log_level="warning",
            lifespan="off",
        )
        self._server = uvicorn.Server(server_config)
        self._server_task = asyncio.create_task(self._server.serve())
        logger.info("官方 Bot Webhook 已启动: 0.0.0.0:%s%s", self._config.webhook_port, self._config.webhook_path)

    async def stop(self) -> None:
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
