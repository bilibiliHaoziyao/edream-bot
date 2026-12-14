"""抖音私信接入（官方开放平台 IM）：Webhook 收消息 + 回复私信。

资质门槛高：企业主体 + 认证企业号，私信能力（im.direct_message）要在控制台申请、
由经营者扫码授权。回复场景 24 小时内、用户发下一条消息前最多 6 条；
文本不超过 1000 字且不能带外链。

协议依据：developer.open-douyin.com 的「Webhooks 概述」「接收私信消息事件」
「发送私信消息」「刷新用户授权调用凭证」。
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from edream.adapters.base import (
    AdapterTypeSpec,
    BaseAdapter,
    FieldSpec,
    ParsedInbound,
    ReplayGuard,
    ReplyTarget,
    clamp_inbound,
)
from edream.adapters.webhook import WebhookServer, parse_json_object, read_body
from edream.core.agent import AgentCore

logger = logging.getLogger("edream.adapters.douyin")

DOUYIN_API = "https://open.douyin.com"
_MAX_TEXT_CHARS = 1000
# access_token 无效 / 过期：有 refresh_token 就刷新后重试一次
_TOKEN_ERROR_CODES = frozenset({2190002, 2190008})
_URL_RE = re.compile(r"https?://\S+")


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


def verify_signature(client_secret: str, raw_body: str, signature: str) -> bool:
    """X-Douyin-Signature = sha1(client_secret + 原始请求体) 的十六进制。"""
    if not client_secret or not signature:
        return False
    expected = hashlib.sha1((client_secret + raw_body).encode("utf-8")).hexdigest()
    # 两边都按字节比：非 ASCII 的请求头会让 str 版的 compare_digest 抛 TypeError（500）
    return secrets.compare_digest(expected.encode("ascii"), signature.strip().lower().encode("utf-8"))


def parse_inbound(payload: dict[str, Any], open_id: str) -> ParsedInbound | None:
    """im_receive_msg 事件 → ParsedInbound；非文本消息或缺少回复上下文时返回 None。"""
    if payload.get("event") != "im_receive_msg":
        return None
    content = payload.get("content")
    if not isinstance(content, dict) or content.get("message_type") != "text":
        return None
    sender = str(payload.get("from_user_id") or "")
    text = clamp_inbound(str(content.get("text") or "").strip())
    msg_id = str(content.get("server_message_id") or "")
    conversation = str(content.get("conversation_short_id") or "")
    if not sender or sender == open_id or not text or not msg_id or not conversation:
        return None
    sender_name = ""
    for info in content.get("user_infos") or []:
        if isinstance(info, dict) and info.get("open_id") == sender:
            sender_name = str(info.get("nick_name") or "")
    return ParsedInbound(
        "private",
        sender,
        sender,
        text,
        msg_id=msg_id,
        sender_name=sender_name,
        meta={"msg_id": msg_id, "conversation_id": conversation},
    )


def prepare_text(text: str) -> str:
    """出站文本按平台限制处理：去掉外链、截到 1000 字。"""
    cleaned = _URL_RE.sub("", text).strip()
    if len(cleaned) > _MAX_TEXT_CHARS:
        cleaned = cleaned[:_MAX_TEXT_CHARS]
    if cleaned != text:
        logger.info("抖音私信不支持外链 / 超长文本，已按平台限制裁剪")
    return cleaned


class DouyinClient:
    """抖音私信发送客户端：access_token 失效时用 refresh_token 刷新后重试一次。"""

    def __init__(
        self,
        *,
        client_key: str,
        client_secret: str,
        access_token: str,
        refresh_token: str,
        open_id: str,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._client_key = client_key
        self._client_secret = client_secret
        self._access_token = access_token
        self._refresh_token = refresh_token
        self._open_id = open_id
        self._client = client or httpx.AsyncClient(timeout=20.0, trust_env=True)

    async def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        resp = await self._client.post(
            f"{DOUYIN_API}/im/send/msg/",
            params={"open_id": self._open_id},
            json=body,
            headers={"access-token": self._access_token},
        )
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}

    async def _refresh(self) -> None:
        resp = await self._client.post(
            f"{DOUYIN_API}/oauth/refresh_token/",
            data={
                "client_key": self._client_key,
                "grant_type": "refresh_token",
                "refresh_token": self._refresh_token,
            },
        )
        resp.raise_for_status()
        data = resp.json().get("data") or {}
        token = str(data.get("access_token") or "")
        if _as_int(data.get("error_code")) or not token:
            raise RuntimeError(
                f"抖音 access_token 刷新失败（error_code={data.get('error_code')}）："
                f"{data.get('description') or '未知错误'}，请重新授权"
            )
        self._access_token = token

    async def send_text(
        self, *, to_user_id: str, conversation_id: str, msg_id: str, text: str
    ) -> dict[str, Any]:
        body = {
            "scene": "im_reply_msg",
            "msg_id": msg_id,
            "conversation_id": conversation_id,
            "to_user_id": to_user_id,
            "content": {"msg_type": 1, "text": {"text": text}},
        }
        data = await self._post(body)
        code = _as_int((data.get("data") or {}).get("error_code"))
        if code in _TOKEN_ERROR_CODES and self._refresh_token:
            await self._refresh()
            data = await self._post(body)
            code = _as_int((data.get("data") or {}).get("error_code"))
        if code != 0:
            detail = (data.get("data") or {}).get("description") or (data.get("extra") or {}).get(
                "description"
            )
            raise RuntimeError(f"抖音发送失败（error_code={code}）：{detail or '未知错误'}")
        return data

    async def close(self) -> None:
        await self._client.aclose()


class DouyinAdapter(BaseAdapter):
    """抖音私信接入：FastAPI Webhook 接收器 + 回复私信。"""

    platform_type = "douyin"

    def __init__(
        self,
        agent: AgentCore,
        instance_id: str = "",
        *,
        client_key: str,
        client_secret: str,
        access_token: str,
        refresh_token: str = "",
        open_id: str,
        webhook_host: str = "127.0.0.1",
        webhook_port: int = 8081,
        webhook_path: str = "/douyin/webhook",
        client: DouyinClient | None = None,
    ) -> None:
        super().__init__(agent, instance_id)
        self._client_secret = client_secret
        self._open_id = open_id
        self._path = webhook_path
        self._client = client or DouyinClient(
            client_key=client_key,
            client_secret=client_secret,
            access_token=access_token,
            refresh_token=refresh_token,
            open_id=open_id,
        )
        self._replay = ReplayGuard()
        self._server = WebhookServer(
            self.build_app(), webhook_host, webhook_port, name="抖音 Webhook",
            on_unexpected_exit=self._mark_down,
        )

    @property
    def detail(self) -> str:
        return f"Webhook {self._server.address}{self._path}"

    def _mark_down(self) -> None:
        self._running = False
        self.unregister()
        self._report_failure(f"Webhook 端口 {self._server.address} 未能监听（可能被占用）")

    def build_app(self) -> FastAPI:
        """构造 Webhook 接收器（独立方法便于测试）。"""
        app = FastAPI()
        adapter = self

        @app.post(self._path)
        async def webhook(request: Request) -> JSONResponse:
            body, error = await read_body(request)
            if error is not None or body is None:
                return error  # type: ignore[return-value]
            if not verify_signature(
                adapter._client_secret, body, request.headers.get("X-Douyin-Signature", "")
            ):
                return JSONResponse({"message": "invalid signature"}, status_code=401)
            payload, error = parse_json_object(body)
            if error is not None or payload is None:
                return error  # type: ignore[return-value]
            if payload.get("event") == "verify_webhook":
                challenge = (payload.get("content") or {}).get("challenge")
                if challenge is None:
                    return JSONResponse({"message": "invalid body"}, status_code=400)
                return JSONResponse({"challenge": challenge})
            # 去重键只取签名覆盖到的请求体字段：请求头没有签名保护，换一个 Msg-Id 就能重放
            content = payload.get("content")
            event_id = str(content.get("server_message_id") or "") if isinstance(content, dict) else ""
            event_id = event_id or str(payload.get("log_id") or "")
            if not adapter._replay.check_and_add(event_id):
                return JSONResponse({"message": "ok"})
            parsed = parse_inbound(payload, adapter._open_id)
            if parsed is not None:
                adapter.ingest(parsed)
            return JSONResponse({"message": "ok"})

        return app

    async def send(self, target: ReplyTarget, text: str) -> None:
        msg_id = str(target.meta.get("msg_id") or "")
        conversation = str(target.meta.get("conversation_id") or "")
        if not msg_id or not conversation:
            raise RuntimeError(
                "抖音私信只能回复 24 小时内收到的消息（缺少消息或会话标识），无法主动发消息"
            )
        await self._client.send_text(
            to_user_id=target.chat_id,
            conversation_id=conversation,
            msg_id=msg_id,
            text=prepare_text(text),
        )

    async def start(self) -> None:
        if self._running:
            return
        await self._server.start()
        self.register()
        self._running = True
        logger.info("抖音 Webhook 已启动: %s%s", self._server.address, self._path)

    async def stop(self) -> None:
        self._running = False
        await self._server.stop()
        await self._client.close()
        logger.info("抖音 Webhook 已停止")


def _douyin_callback(config: dict[str, Any]) -> dict[str, str]:
    host = str(config.get("webhook_host") or "127.0.0.1")
    port = config.get("webhook_port") or 8081
    path = str(config.get("webhook_path") or "/douyin/webhook")
    return {
        "url": f"http://{host}:{port}{path}",
        "note": "填到抖音开放平台「控制台 → 设置 → 开发配置 → Webhooks」，并订阅 im_receive_msg 事件",
    }


def _build_douyin(instance_id: str, config: dict[str, Any], agent: AgentCore) -> BaseAdapter:
    port = int(config.get("webhook_port") or 8081)
    path = str(config.get("webhook_path") or "/douyin/webhook")
    if not 1 <= port <= 65535:
        raise ValueError("抖音「回调端口」必须在 1 ~ 65535 之间")
    if not path.startswith("/"):
        raise ValueError("抖音「回调路径」必须以 / 开头")
    return DouyinAdapter(
        agent,
        instance_id,
        client_key=str(config["client_key"]),
        client_secret=str(config["client_secret"]),
        access_token=str(config["access_token"]),
        refresh_token=str(config.get("refresh_token") or ""),
        open_id=str(config["open_id"]),
        webhook_host=str(config.get("webhook_host") or "127.0.0.1"),
        webhook_port=port,
        webhook_path=path,
    )


DOUYIN_SPEC = AdapterTypeSpec(
    type="douyin",
    label="抖音私信",
    description="抖音开放平台官方 IM：Webhook 收私信，按消息回复。",
    docs_url="https://developer.open-douyin.com/docs/resource/zh-CN/dop/develop/openapi/interaction-management/private-message/send-msg",
    risk=(
        "需要企业主体 + 认证企业号，并在控制台申请私信能力（im.direct_message）、由经营者扫码授权。"
        "回复场景 24 小时内、用户发下一条消息前最多 6 条；文本不能带外链、不能超过 1000 字。"
        "access_token 15 天、refresh_token 30 天，过期后要重新授权。"
    ),
    fields=(
        FieldSpec("client_key", "Client Key", required=True, hint="抖音开放平台应用详情页"),
        FieldSpec("client_secret", "Client Secret", type="secret", required=True, hint="用于校验 Webhook 签名"),
        FieldSpec("access_token", "Access Token", type="secret", required=True, hint="经营者授权后调用 /oauth/access_token/ 取得，15 天有效"),
        FieldSpec("refresh_token", "Refresh Token", type="secret", hint="选填；填了就在 access_token 失效时自动刷新（30 天内有效）"),
        FieldSpec("open_id", "经营者 Open ID", required=True, hint="授权时返回的 open_id，也是 Webhook 里的 to_user_id"),
        FieldSpec("webhook_host", "回调监听地址", default="127.0.0.1", hint="需要公网回调时改成 0.0.0.0 并自行做反向代理与 HTTPS"),
        FieldSpec("webhook_port", "回调端口", type="int", default=8081),
        FieldSpec("webhook_path", "回调路径", default="/douyin/webhook"),
    ),
    factory=_build_douyin,
    callback_info=_douyin_callback,
)
