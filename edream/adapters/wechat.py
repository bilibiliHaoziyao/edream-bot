"""微信个人号接入（官方 iLink / ClawBot 通道）：长轮询收消息 + 文本回复。

只做官方通道：微信里扫码登录拿到 bot_token，不碰任何逆向 / 外挂协议（那类客户端
违反微信使用规范，可能永久封号）。

官方通道本身的限制（不是实现取舍）：
- 只有私聊，没有群聊；
- 只能在用户发来消息后的 24 小时内回复，且必须带回那条消息的 context_token；
- 会话过期（ret / errcode 为 -14）后要重新扫码登录。

协议依据：Tencent/openclaw-weixin 的 docs/protocol.md（MIT）。
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import secrets
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from edream import __version__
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

logger = logging.getLogger("edream.adapters.wechat")

ILINK_BASE_URL = "https://ilinkai.weixin.qq.com"
# 服务端只看前三个数字识别插件代次（3.x.x 是当前代次），后缀写自己的标识
CHANNEL_VERSION = "3.0.0/edream-bot"
# iLink-App-ClientVersion：0x00MMNNPP 的十进制（3.0.0 → 196608）
CLIENT_VERSION = (3 << 16) | (0 << 8) | 0
# 会话过期：官方客户端遇到后暂停一小时；这里直接停下，等用户重新扫码
SESSION_EXPIRED_CODE = -14
_DEFAULT_POLL_TIMEOUT = 35.0
_REQUEST_TIMEOUT = 15.0


def _wechat_uin() -> str:
    """X-WECHAT-UIN：随机 uint32 的十进制串再做 base64。"""
    return base64.b64encode(str(secrets.randbelow(2**32)).encode("utf-8")).decode("ascii")


def _base_info() -> dict[str, str]:
    return {"channel_version": CHANNEL_VERSION, "bot_agent": f"edream-bot/{__version__}"}


def _post_headers(token: str = "") -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "AuthorizationType": "ilink_bot_token",
        "X-WECHAT-UIN": _wechat_uin(),
        "iLink-App-Id": "bot",
        "iLink-App-ClientVersion": str(CLIENT_VERSION),
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _app_headers() -> dict[str, str]:
    """二维码状态轮询只带应用头，不带鉴权。"""
    return {"iLink-App-Id": "bot", "iLink-App-ClientVersion": str(CLIENT_VERSION)}


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def is_trusted_ilink_host(host: str) -> bool:
    """iLink 跳转主机是否可信：只认腾讯官方域名。

    扫码流程里服务器会返回 ``redirect_host`` / ``baseurl``，之后 bot_token 会作为 Bearer
    发到那个地址；不校验的话，伪造或被劫持的响应能把令牌引到第三方。
    """
    name = str(host or "").strip().lower().rstrip(".")
    if not name or any(char in name for char in "/:@?# \t"):
        return False
    return name == "qq.com" or name.endswith(".qq.com") or name == "weixin.qq.com" or name.endswith(
        ".weixin.qq.com"
    )


def is_trusted_ilink_url(url: str) -> bool:
    parsed = urlparse(str(url or "").strip())
    return parsed.scheme == "https" and is_trusted_ilink_host(parsed.hostname or "")


def extract_text(item_list: Any) -> str:
    """消息项 -> 纯文本：文本项原文，语音项取官方转好的文字。"""
    if not isinstance(item_list, list):
        return ""
    parts: list[str] = []
    for item in item_list:
        if not isinstance(item, dict):
            continue
        if item.get("type") == 1:
            parts.append(str((item.get("text_item") or {}).get("text") or ""))
        elif item.get("type") == 3:
            parts.append(str((item.get("voice_item") or {}).get("text") or ""))
    return "".join(parts)


def parse_inbound(message: dict[str, Any]) -> ParsedInbound | None:
    """解析一条 getupdates 消息；非用户文本消息（自己发的、图片、文件等）返回 None。"""
    if _as_int(message.get("message_type")) != 1:  # 1 = 用户，2 = 机器人自己
        return None
    sender = str(message.get("from_user_id") or "")
    text = extract_text(message.get("item_list")).strip()
    if not sender or not text:
        return None
    return ParsedInbound(
        "private",
        sender,
        sender,
        clamp_inbound(text),
        msg_id=str(message.get("message_id") or ""),
        meta={"context_token": str(message.get("context_token") or "")},
    )


class ILinkClient:
    """iLink 机器人接口的最小客户端：拉取增量消息、发送文本。"""

    def __init__(
        self,
        token: str,
        base_url: str = ILINK_BASE_URL,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=_REQUEST_TIMEOUT, trust_env=True)

    async def _post(self, path: str, body: dict[str, Any], *, timeout: float) -> dict[str, Any]:
        resp = await self._client.post(
            f"{self._base_url}{path}",
            json={**body, "base_info": _base_info()},
            headers=_post_headers(self._token),
            timeout=timeout,
        )
        resp.raise_for_status()
        if not resp.text.strip():
            raise RuntimeError("微信接口返回了空响应")
        data = resp.json()
        if not isinstance(data, dict):
            raise RuntimeError("微信接口返回的不是 JSON 对象")
        return data

    async def get_updates(self, cursor: str, *, timeout: float) -> dict[str, Any]:
        """长轮询拉取增量消息；服务端最多挂起 timeout 秒。"""
        return await self._post(
            "/ilink/bot/getupdates", {"get_updates_buf": cursor}, timeout=timeout
        )

    async def send_text(self, to_user_id: str, text: str, context_token: str) -> dict[str, Any]:
        body = {
            "msg": {
                "from_user_id": "",
                "to_user_id": to_user_id,
                "client_id": f"edream-{uuid.uuid4().hex}",
                "message_type": 2,  # 机器人消息
                "message_state": 2,  # 完整消息
                "item_list": [{"type": 1, "text_item": {"text": text}}],
                "context_token": context_token,
            }
        }
        data = await self._post("/ilink/bot/sendmessage", body, timeout=_REQUEST_TIMEOUT)
        ret = _as_int(data.get("ret"))
        if ret:
            raise RuntimeError(f"微信发送失败（ret={ret}）：{data.get('errmsg') or '未知错误'}")
        return data

    async def close(self) -> None:
        await self._client.aclose()


class ILinkLogin:
    """扫码登录流程（``edream wechat-login`` 用）：取二维码 → 轮询状态 → 拿 bot_token。"""

    def __init__(
        self,
        base_url: str = ILINK_BASE_URL,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=_REQUEST_TIMEOUT, trust_env=True)

    async def fetch_qrcode(self) -> tuple[str, str]:
        """返回（轮询用的 qrcode，展示用的二维码链接）。"""
        resp = await self._client.post(
            f"{self._base_url}/ilink/bot/get_bot_qrcode?bot_type=3",
            json={"local_token_list": []},
            headers=_post_headers(),
        )
        resp.raise_for_status()
        data = resp.json()
        qrcode = str(data.get("qrcode") or "")
        image = str(data.get("qrcode_img_content") or "")
        if not qrcode or not image:
            raise RuntimeError("微信未返回二维码")
        return qrcode, image

    async def poll(self, qrcode: str, verify_code: str = "", base_url: str = "") -> dict[str, Any]:
        """长轮询一次二维码状态；超时或网络抖动按「等待中」处理。"""
        query = f"qrcode={quote(qrcode, safe='')}"
        if verify_code:
            query += f"&verify_code={quote(verify_code, safe='')}"
        try:
            resp = await self._client.get(
                f"{(base_url or self._base_url).rstrip('/')}/ilink/bot/get_qrcode_status?{query}",
                headers=_app_headers(),
                timeout=_DEFAULT_POLL_TIMEOUT + 5.0,
            )
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, json.JSONDecodeError) as exc:
            logger.warning("二维码状态轮询失败，按等待中继续: %s", exc)
            return {"status": "wait"}
        return data if isinstance(data, dict) else {"status": "wait"}

    async def close(self) -> None:
        await self._client.aclose()


class WeChatILinkAdapter(BaseAdapter):
    """微信官方 iLink 通道接入：长轮询收私聊文本，原样带回 context_token 回复。"""

    platform_type = "wechat_ilink"

    def __init__(
        self,
        agent: AgentCore,
        instance_id: str = "",
        *,
        token: str,
        base_url: str = ILINK_BASE_URL,
        poll_timeout: float = _DEFAULT_POLL_TIMEOUT,
        client: ILinkClient | None = None,
        cursor_path: Path | None = None,
    ) -> None:
        super().__init__(agent, instance_id)
        self._client = client or ILinkClient(token, base_url)
        self._poll_timeout = max(float(poll_timeout), 5.0)
        self._cursor_path = cursor_path or (
            Path.home() / ".edream" / "state" / f"ilink-{self.platform}.cursor"
        )
        self._cursor = self._load_cursor()
        self._replay = ReplayGuard()
        self._task: asyncio.Task[None] | None = None
        self._status = "connecting"  # connecting / connected / expired

    @property
    def detail(self) -> str:
        return {
            "connecting": "连接中…",
            "connected": "已连接（长轮询）",
            "expired": "会话已过期，请重新运行 edream wechat-login 扫码登录",
        }.get(self._status, "")

    @property
    def connected(self) -> bool:
        # 拉取失败时退回 connecting 退避重试：只有成功拉过消息才算可连接
        return self._running and self._status == "connected"

    # ---------- 游标（get_updates_buf）持久化：重启后不重复处理旧消息 ----------

    def _load_cursor(self) -> str:
        try:
            return self._cursor_path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _save_cursor(self) -> None:
        try:
            self._cursor_path.parent.mkdir(parents=True, exist_ok=True)
            # 临时文件 + 原子替换：写到一半被中断也不会留下半截游标
            temp = self._cursor_path.with_name(f"{self._cursor_path.name}.tmp")
            temp.write_text(self._cursor, encoding="utf-8")
            temp.replace(self._cursor_path)
        except OSError as exc:
            logger.warning("微信游标写入失败（%s），重启后可能重复处理旧消息", exc)

    # ---------- 生命周期 ----------

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._status = "connecting"
        self.register()
        self._task = asyncio.create_task(self._run_forever())
        logger.info("微信 iLink 接入已启动")

    async def stop(self) -> None:
        self._running = False
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await self._client.close()
        logger.info("微信 iLink 接入已停止")

    async def _run_forever(self) -> None:
        failures = 0
        while self._running:
            try:
                data = await self._client.get_updates(
                    self._cursor, timeout=self._poll_timeout + 10.0
                )
            except httpx.TimeoutException:
                continue  # 长轮询没等到消息：正常
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — 网络异常退避重试；鉴权失败视为会话过期
                if _is_auth_failure(exc):
                    self._expire()
                    return
                failures = await self._backoff(exc, failures)
                continue
            code = _as_int(data.get("ret")) or _as_int(data.get("errcode"))
            if code:
                if code == SESSION_EXPIRED_CODE:
                    self._expire()
                    return
                failures = await self._backoff(
                    RuntimeError(f"ret={code}: {data.get('errmsg') or '未知错误'}"), failures
                )
                continue
            failures = 0
            self._status = "connected"
            cursor = data.get("get_updates_buf")
            if isinstance(cursor, str) and cursor != self._cursor:
                self._cursor = cursor
                self._save_cursor()
            for message in data.get("msgs") or []:
                if not isinstance(message, dict):
                    continue
                if not self._replay.check_and_add(str(message.get("message_id") or "")):
                    continue
                parsed = parse_inbound(message)
                if parsed is not None:
                    self.ingest(parsed)

    async def _backoff(self, error: Exception, failures: int) -> int:
        """退避后返回下一次要用的连续失败计数（连续三次后归零，重新从短间隔开始）。"""
        delay = 30.0 if failures >= 2 else 2.0
        self._status = "connecting"
        logger.warning("微信 iLink 拉取消息失败：%s，%.0f 秒后重试", error, delay)
        await asyncio.sleep(delay)
        return failures + 1 if failures < 2 else 0

    def _expire(self) -> None:
        self._status = "expired"
        self._running = False
        # 摘掉出站通道：会话过期后不能再往外发消息
        self.unregister()
        message = "微信 iLink 会话已过期，请重新运行 edream wechat-login 扫码登录"
        logger.error("%s", message)
        self._report_failure(message)

    # ---------- 出站 ----------

    async def send(self, target: ReplyTarget, text: str) -> None:
        if not self._running:
            raise RuntimeError(f"微信 iLink 接入已停止（{self.detail}）")
        context_token = str(target.meta.get("context_token") or "")
        if not context_token:
            raise RuntimeError(
                "微信 iLink 只能回复用户 24 小时内发来的消息（缺少会话令牌），无法主动发消息"
            )
        await self._client.send_text(target.chat_id, text, context_token)


def _is_auth_failure(error: Exception) -> bool:
    return (
        isinstance(error, httpx.HTTPStatusError)
        and error.response.status_code in (401, 403)
    )


def _build_wechat(instance_id: str, config: dict[str, Any], agent: AgentCore) -> BaseAdapter:
    return WeChatILinkAdapter(
        agent,
        instance_id,
        token=str(config["bot_token"]),
        base_url=str(config.get("base_url") or ILINK_BASE_URL),
        poll_timeout=float(config.get("poll_timeout") or _DEFAULT_POLL_TIMEOUT),
    )


WECHAT_ILINK_SPEC = AdapterTypeSpec(
    type="wechat_ilink",
    label="微信个人号（官方 ClawBot）",
    description="微信官方 iLink / ClawBot 通道：扫码登录后收发私聊文本。",
    docs_url="https://github.com/Tencent/openclaw-weixin",
    risk=(
        "只有私聊、没有群聊；只能在用户发来消息后的 24 小时内回复；会话过期要重新扫码。"
        "群聊需要自行安装插件对接第三方桥接服务，主程序不内置任何外挂 / 逆向客户端。"
    ),
    fields=(
        FieldSpec(
            "bot_token", "Bot Token", type="secret", required=True,
            hint="运行 edream wechat-login 扫码获取",
        ),
        FieldSpec(
            "base_url", "接口地址", default=ILINK_BASE_URL,
            hint="一般不用改；扫码登录返回了 baseurl 时以它为准",
        ),
        FieldSpec("poll_timeout", "长轮询超时", type="int", default=35, hint="单位：秒"),
    ),
    factory=_build_wechat,
)
