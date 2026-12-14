"""QQ 官方开放平台 Bot 接入（q.qq.com）：Webhook 接收器 + 发消息客户端。

只做标准协议客户端，不涉及任何逆向协议。
"""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from edream.adapters.base import (
    AdapterTypeSpec,
    FieldSpec,
    ParsedInbound,
    QQAdapter,
    ReplayGuard,
    ReplyTarget,
    clamp_inbound,
    strip_mention,
)
from edream.adapters.webhook import WebhookServer, parse_json_object, read_body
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


class _ReplayGuard(ReplayGuard):
    """按事件 id 去重：同一条回调重放时不再入队。"""

    def __init__(self, maxsize: int = _REPLAY_CACHE_SIZE) -> None:
        super().__init__(maxsize)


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
        # 手动填的 token 没有过期时间可算：原样使用，直到接口返回 401/403 才尝试刷新
        self._manual_token = bool(config.token)
        self._token_expires_at: float = 0.0

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"QQBot {self._token}"} if self._token else {}

    async def get_access_token(self, force_refresh: bool = False) -> str:
        """取 access_token；过期或强制时用 app_id + secret 刷新。"""
        if self._token and not force_refresh and (self._manual_token or time.time() < self._token_expires_at):
            return self._token
        if not (self._config.app_id and self._config.secret):
            raise RuntimeError(
                "Access Token 已失效：请更新手动填写的 Access Token，"
                "或补全 App ID + App Secret 让它自动刷新"
            )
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
        self._manual_token = False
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

    platform_type = "qq_official"

    def __init__(
        self,
        config: QQOfficialConfig,
        agent: AgentCore,
        client: QQOfficialClient | None = None,
        *,
        instance_id: str = "",
    ) -> None:
        super().__init__(agent, instance_id)
        self._config = config
        self._client = client or QQOfficialClient(config)
        self._replay = _ReplayGuard()
        self._server = WebhookServer(
            self.build_app(),
            config.webhook_host,
            config.webhook_port,
            name="官方 Bot Webhook",
            on_unexpected_exit=self._mark_down,
        )

    @property
    def detail(self) -> str:
        return f"Webhook {self._config.webhook_host}:{self._config.webhook_port}{self._config.webhook_path}"

    def _mark_down(self) -> None:
        """端口没监听上：不能继续显示「已连接」，也不能留着出站通道。"""
        self._running = False
        self.unregister()
        self._report_failure(
            f"Webhook 端口 {self._config.webhook_host}:{self._config.webhook_port} 未能监听（可能被占用）"
        )

    def build_app(self) -> FastAPI:
        """构造 Webhook 接收器（独立方法便于测试）。"""
        app = FastAPI()
        adapter = self

        @app.post(self._config.webhook_path)
        async def webhook(request: Request) -> JSONResponse:
            body, error = await read_body(request)
            if error is not None or body is None:
                return error  # type: ignore[return-value]
            signature = request.headers.get("X-Signature-Ed25519", "")
            timestamp = request.headers.get("X-Signature-Timestamp", "")
            if not verify_webhook_signature(self._config.secret, timestamp, signature, body):
                return JSONResponse({"message": "invalid signature"}, status_code=401)
            payload, error = parse_json_object(body)
            if error is not None or payload is None:
                return error  # type: ignore[return-value]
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

    async def start(self) -> None:
        if self._running:
            return
        await self._server.start()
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
        self._running = False
        await self._server.stop()
        await self._client.close()
        logger.info("官方 Bot Webhook 已停止")


def _build_official(instance_id: str, config: dict[str, Any], agent: AgentCore) -> QQAdapter:
    typed = QQOfficialConfig(**config)
    typed.validate()
    return QQOfficialAdapter(typed, agent, instance_id=instance_id)


def _official_callback(config: dict[str, Any]) -> dict[str, str]:
    return {
        "url": f"http://{config.get('webhook_host') or '127.0.0.1'}:{config.get('webhook_port') or 8080}"
        f"{config.get('webhook_path') or '/qq/webhook'}",
        "note": "填到 QQ 开放平台「事件订阅」的回调地址",
    }


QQ_OFFICIAL_SPEC = AdapterTypeSpec(
    type="qq_official",
    label="QQ 官方机器人",
    description="q.qq.com 开放平台 Bot：Webhook 回调收消息，群消息本身就是 @ 事件。",
    docs_url="https://q.qq.com/",
    fields=(
        FieldSpec("app_id", "App ID", required=True, hint="开放平台应用详情页"),
        FieldSpec("secret", "App Secret", type="secret", required=True),
        FieldSpec("token", "Access Token", type="secret", hint="留空则用 App ID + Secret 自动获取并刷新"),
        FieldSpec("webhook_host", "回调监听地址", default="127.0.0.1", hint="需要公网回调时改成 0.0.0.0 并自行做反向代理与 HTTPS"),
        FieldSpec("webhook_port", "回调端口", type="int", default=8080, hint="同一台机器上多个实例要用不同端口或路径"),
        FieldSpec("webhook_path", "回调路径", default="/qq/webhook", hint="填到开放平台「事件订阅」的回调地址里"),
    ),
    factory=_build_official,
    callback_info=_official_callback,
)
