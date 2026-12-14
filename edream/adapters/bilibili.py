"""哔哩哔哩私信接入（非官方接口，高风险）：轮询会话拉新消息 + 限速回复。

B 站没有官方私信 / 机器人接口，这里调用的是网页端私信接口，账号可能被风控或封禁：
- 启用前必须确认风险，默认只读（只收不发）；
- 强制限速：轮询间隔不低于 6 秒，另有同会话发送间隔与单分钟发送上限；
- 每条回复末尾标明 AI 身份；
- 遇到风控（-352 / -412 / 验证码）立即停止，登录失效（-101）停止并提示重新登录。

参数依据：bilibili-API-collect docs/message/private_msg.md。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from edream.adapters.base import (
    AdapterTypeSpec,
    BaseAdapter,
    FieldSpec,
    ParsedInbound,
    ReplyTarget,
    clamp_inbound,
)
from edream.bilibili_wbi import USER_AGENT, get_mixin_key, sign_wbi_params, wbi_keys_from_nav
from edream.core.agent import AgentCore

logger = logging.getLogger("edream.adapters.bilibili")

VC_BASE = "https://api.vc.bilibili.com"
API_BASE = "https://api.bilibili.com"
_MIN_POLL_INTERVAL = 6.0
_MIN_SEND_INTERVAL = 5.0
_MAX_PER_MINUTE = 2
DEFAULT_AI_LABEL = "（AI 自动回复）"
_WBI_TTL_SECONDS = 12 * 3600.0
# msg[content] 是 JSON 文本，上限 2000 字节；正文留出包装的余量
_MAX_TEXT_BYTES = 1900
CODE_NOT_LOGGED_IN = -101
RISK_CODES = frozenset({-352, -412})
CODE_TOO_FAST = 21020
CODE_DAILY_LIMIT = 21046
CODE_STRANGER_LIMIT = 21047


class BilibiliDMError(RuntimeError):
    """B 站私信接口返回 code != 0（或触发风控）。"""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"B 站接口返回 code={code}: {message}")
        self.code = code
        self.detail = message


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def parse_cookie(text: str) -> dict[str, str]:
    """Cookie 串 → 字典。"""
    cookie: dict[str, str] = {}
    for part in text.split(";"):
        key, _, value = part.strip().partition("=")
        if key and value:
            cookie[key] = value
    return cookie


def extract_text(message: dict[str, Any]) -> str:
    """私信主体对象 → 文本（content 是 JSON 序列化后的私信内容对象）。"""
    try:
        content = json.loads(message.get("content") or "{}")
    except (TypeError, ValueError):
        return ""
    return str(content.get("content") or "") if isinstance(content, dict) else ""


def is_user_session(session: dict[str, Any]) -> bool:
    """只看与普通用户的会话：粉丝团与系统推送会话不处理。"""
    return _as_int(session.get("session_type")) == 1 and not _as_int(session.get("system_msg_type"))


def parse_message(message: dict[str, Any], self_uid: int) -> tuple[int, str] | None:
    """一条私信 → (msg_seqno, 文本)；自己发的、已撤回的、非文本的都返回 None。"""
    seqno = _as_int(message.get("msg_seqno"))
    if not seqno or _as_int(message.get("sender_uid")) == self_uid:
        return None
    if _as_int(message.get("msg_status")) != 0 or _as_int(message.get("msg_type")) != 1:
        return None
    text = extract_text(message).strip()
    return (seqno, text) if text else None


def clamp_outbound(text: str, label: str) -> str:
    """出站文本：标明 AI 身份，并截到接口的字节上限以内。

    先给标识留出位置再截正文：整体截断的话，长回复会把末尾的 AI 标识切掉。
    """
    tail = "" if not label or label in text else f"\n{label}"
    budget = _MAX_TEXT_BYTES - len(tail.encode("utf-8"))
    if budget <= 0:
        return tail.strip().encode("utf-8")[:_MAX_TEXT_BYTES].decode("utf-8", errors="ignore")
    encoded = text.encode("utf-8")
    body = encoded[:budget].decode("utf-8", errors="ignore") if len(encoded) > budget else text
    return body + tail


class SendLimiter:
    """出站限速：同一会话最小间隔 + 全局每分钟上限。"""

    def __init__(
        self,
        min_interval: float,
        max_per_minute: int,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._min_interval = max(float(min_interval), 0.0)
        self._max_per_minute = max(int(max_per_minute), 1)
        self._clock = clock
        self._sleep = sleep
        self._last: dict[str, float] = {}
        self._recent: list[float] = []
        # 检查 → 等待 → 记账必须原子：否则并发调用（心跳、主动引擎、插件同时发）会一起
        # 通过检查、各自等待，然后一起记账，限速被击穿。
        self._lock = asyncio.Lock()

    async def wait(self, chat_id: str) -> None:
        async with self._lock:
            now = self._clock()
            gap = self._min_interval - (now - self._last[chat_id]) if chat_id in self._last else 0.0
            self._recent = [sent for sent in self._recent if now - sent < 60.0]
            if len(self._recent) >= self._max_per_minute:
                gap = max(gap, 60.0 - (now - self._recent[0]))
            if gap > 0:
                await self._sleep(gap)
            self._last[chat_id] = self._clock()
            self._recent.append(self._last[chat_id])


class BilibiliDMClient:
    """B 站网页端私信接口的最小客户端（带 Cookie 与 WBI 签名）。"""

    def __init__(self, cookie: str, *, client: httpx.AsyncClient | None = None) -> None:
        self._cookies = parse_cookie(cookie)
        self._client = client or httpx.AsyncClient(
            timeout=15.0,
            trust_env=True,
            headers={"User-Agent": USER_AGENT, "Referer": "https://www.bilibili.com"},
        )
        self._client.cookies.update(self._cookies)
        self._mixin_key = ""
        self._mixin_key_at = 0.0

    @staticmethod
    def _check_risk(resp: httpx.Response) -> None:
        if resp.status_code in (412, 429):
            raise BilibiliDMError(-412, "触发风控（HTTP 412）")

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        query = dict(params or {})
        mixin_key = await self._wbi_key()
        if mixin_key:
            query = sign_wbi_params(query, mixin_key, int(time.time()))
        resp = await self._client.request(method, url, params=query, data=data)
        self._check_risk(resp)
        resp.raise_for_status()
        body = resp.json()
        code = _as_int(body.get("code")) if isinstance(body, dict) else 0
        if code != 0:
            raise BilibiliDMError(code, str(body.get("message") or body.get("msg") or ""))
        return body

    async def _wbi_key(self) -> str:
        if self._mixin_key and time.time() - self._mixin_key_at < _WBI_TTL_SECONDS:
            return self._mixin_key
        # nav 未登录也返回 wbi_img（code 可能是 -101），所以这里不校验 code
        wbi_img = ((await self.nav()).get("data") or {}).get("wbi_img") or {}
        img_key, sub_key = wbi_keys_from_nav(wbi_img)
        if not img_key or not sub_key:
            logger.warning("nav 接口未返回 WBI 密钥，本次请求不带签名")
            return ""
        self._mixin_key = get_mixin_key(img_key, sub_key)
        self._mixin_key_at = time.time()
        return self._mixin_key

    async def nav(self) -> dict[str, Any]:
        resp = await self._client.get(f"{API_BASE}/x/web-interface/nav")
        self._check_risk(resp)
        resp.raise_for_status()
        body = resp.json()
        return body if isinstance(body, dict) else {}

    async def self_uid(self) -> int:
        """校验登录状态并返回自己的 mid；未登录抛 BilibiliDMError(-101)。"""
        body = await self.nav()
        data = body.get("data") or {}
        if _as_int(body.get("code")) != 0 or not data.get("isLogin"):
            raise BilibiliDMError(CODE_NOT_LOGGED_IN, "Cookie 已失效或未登录")
        return _as_int(data.get("mid")) or _as_int(self._cookies.get("DedeUserID"))

    async def sessions(self) -> list[dict[str, Any]]:
        body = await self._request(
            "GET",
            f"{VC_BASE}/session_svr/v1/session_svr/get_sessions",
            params={"session_type": 4, "size": 100, "sort_rule": 2, "mobi_app": "web"},
        )
        return _dict_items((body.get("data") or {}).get("session_list"))

    async def new_sessions(self, begin_ts: int) -> list[dict[str, Any]]:
        body = await self._request(
            "GET",
            f"{VC_BASE}/session_svr/v1/session_svr/new_sessions",
            params={"begin_ts": begin_ts, "size": 100, "mobi_app": "web"},
        )
        return _dict_items((body.get("data") or {}).get("session_list"))

    async def fetch_messages(self, talker_id: str, size: int = 20) -> list[dict[str, Any]]:
        body = await self._request(
            "GET",
            f"{VC_BASE}/svr_sync/v1/svr_sync/fetch_session_msgs",
            params={"talker_id": talker_id, "session_type": 1, "size": size, "mobi_app": "web"},
        )
        data = body.get("data")
        return _dict_items(data.get("messages") if isinstance(data, dict) else None)

    async def send_text(self, receiver_id: str, text: str) -> None:
        csrf = self._cookies.get("bili_jct", "")
        if not csrf:
            raise BilibiliDMError(CODE_NOT_LOGGED_IN, "Cookie 里没有 bili_jct")
        form = {
            "msg[sender_uid]": str(_as_int(self._cookies.get("DedeUserID"))),
            "msg[receiver_id]": str(receiver_id),
            "msg[receiver_type]": "1",
            "msg[msg_type]": "1",
            "msg[dev_id]": str(uuid.uuid4()).upper(),
            "msg[timestamp]": str(int(time.time())),
            "msg[content]": json.dumps({"content": text}, ensure_ascii=False),
            "csrf": csrf,
            "csrf_token": csrf,
        }
        await self._request(
            "POST",
            f"{VC_BASE}/web_im/v1/web_im/send_msg",
            params={
                "w_sender_uid": _as_int(self._cookies.get("DedeUserID")),
                "w_receiver_id": receiver_id,
            },
            data=form,
        )

    async def close(self) -> None:
        await self._client.aclose()


def _dict_items(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


class BilibiliDMAdapter(BaseAdapter):
    """B 站私信接入：轮询新会话 → 拉消息 → 入队；回复走限速发送。"""

    platform_type = "bilibili"

    def __init__(
        self,
        agent: AgentCore,
        instance_id: str = "",
        *,
        cookie: str,
        read_only: bool = True,
        poll_interval: float = 8.0,
        send_interval: float = 6.0,
        max_per_minute: int = 2,
        ai_label: str = DEFAULT_AI_LABEL,
        client: BilibiliDMClient | None = None,
    ) -> None:
        super().__init__(agent, instance_id)
        self._client = client or BilibiliDMClient(cookie)
        self._read_only = read_only
        self._poll_interval = poll_interval
        self._ai_label = ai_label
        self._limiter = SendLimiter(send_interval, max_per_minute)
        self._seen: dict[str, int] = {}  # talker_id -> 已处理到的 msg_seqno
        self._self_uid = 0
        self._last_ts = 0
        self._status = "connecting"  # connecting / connected / expired / blocked
        self._task: asyncio.Task[None] | None = None

    @property
    def detail(self) -> str:
        if self._status == "connected":
            mode = " · 只收不发" if self._read_only else ""
            return f"已连接 · 每 {self._poll_interval:g} 秒轮询{mode}"
        return {
            "connecting": "连接中…",
            "expired": "登录已失效，请重新获取 Cookie",
            "blocked": "触发风控，已停止（建议换小号并加大轮询间隔）",
        }.get(self._status, "")

    @property
    def connected(self) -> bool:
        # 登录失效 / 触发风控后状态不再是 connected：此时就是不可连接
        return self._running and self._status == "connected"

    # ---------- 生命周期 ----------

    async def start(self) -> None:
        if self._running:
            return
        # 登录校验与基线在这里做：Cookie 失效、接口风控直接让实例显示错误
        self._self_uid = await self._client.self_uid()
        for session in await self._client.sessions():
            if is_user_session(session):
                self._seen[str(session.get("talker_id"))] = _as_int(session.get("max_seqno"))
        self._last_ts = int(time.time() * 1_000_000)
        self._status = "connected"
        self._running = True
        self.register()
        self._task = asyncio.create_task(self._run_forever())
        logger.info("B 站私信接入已启动（%s）", self.detail)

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
        logger.info("B 站私信接入已停止")

    async def _run_forever(self) -> None:
        while self._running:
            await asyncio.sleep(self._poll_interval)
            if not self._running:
                break
            # 成功后才把窗口前移到「本轮开始前」：这一轮期间到达的消息下一轮不会漏，
            # 失败时窗口不动，下一轮从原处重试，中间那段不会丢
            started = int(time.time() * 1_000_000)
            try:
                sessions = await self._client.new_sessions(self._last_ts)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — 单轮失败不影响下一轮；致命错误才停
                if self._fatal(exc):
                    return
                logger.warning("B 站拉取新会话失败：%s", exc)
                continue
            self._last_ts = started
            for session in sessions:
                if not self._running:
                    break
                talker = str(session.get("talker_id") or "")
                if not talker or not is_user_session(session):
                    continue
                if _as_int(session.get("max_seqno")) <= self._seen.get(talker, 0):
                    continue
                try:
                    messages = await self._client.fetch_messages(talker)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    if self._fatal(exc):
                        return
                    logger.warning("B 站拉取与 %s 的私信失败：%s", talker, exc)
                    continue
                for message in sorted(messages, key=lambda item: _as_int(item.get("msg_seqno"))):
                    parsed = parse_message(message, self._self_uid)
                    if parsed is None:
                        continue
                    seqno, text = parsed
                    if seqno <= self._seen.get(talker, 0):
                        continue
                    self._seen[talker] = seqno
                    self.ingest(ParsedInbound("private", talker, talker, clamp_inbound(text), msg_id=str(seqno)))

    def _fatal(self, error: Exception) -> bool:
        """登录失效 / 风控：停下并说明原因；其余错误下一轮再试。"""
        if not isinstance(error, BilibiliDMError):
            return False
        if error.code == CODE_NOT_LOGGED_IN:
            self._stop_with("expired", "B 站登录已失效，请重新获取 Cookie")
        elif error.code in RISK_CODES:
            self._stop_with("blocked", "B 站私信接口触发风控，已停止")
        else:
            return False
        return True

    def _stop_with(self, status: str, message: str) -> None:
        self._status = status
        self._running = False
        # 摘掉出站通道：登录失效 / 触发风控后不能再往外发私信
        self.unregister()
        logger.error("%s", message)
        # 让托管器也停掉实例（取消轮询、关连接）并把原因记到面板上
        self._report_failure(message)

    # ---------- 出站 ----------

    async def send(self, target: ReplyTarget, text: str) -> None:
        if not self._running:
            raise RuntimeError(f"B 站私信接入已停止（{self.detail}）")
        if self._read_only:
            raise RuntimeError("B 站私信当前是只读模式（只收不发），如需回复请先关闭只读并确认风险")
        await self._limiter.wait(target.chat_id)
        try:
            await self._client.send_text(target.chat_id, clamp_outbound(text, self._ai_label))
        except BilibiliDMError as exc:
            # 发送路径同样会撞上登录失效与风控：必须立刻停，不能等下一条消息再打一次接口
            self._fatal(exc)
            if exc.code == CODE_STRANGER_LIMIT:
                raise RuntimeError("对方未关注你，陌生人最多只能发 1 条（21047），已放弃该会话") from exc
            if exc.code in (CODE_TOO_FAST, CODE_DAILY_LIMIT):
                raise RuntimeError(f"发送过快或已达 24 小时上限（{exc.code}），请稍后再试") from exc
            raise


def _build_bilibili(instance_id: str, config: dict[str, Any], agent: AgentCore) -> BaseAdapter:
    if not config.get("acknowledge_risk"):
        raise ValueError("启用 B 站私信前必须先确认风险（勾选「我已确认风险」）")
    poll_interval = float(config.get("poll_interval") or 8.0)
    if poll_interval < _MIN_POLL_INTERVAL:
        raise ValueError(f"轮询间隔不能低于 {_MIN_POLL_INTERVAL:g} 秒")
    # 限速是安全底线，不是偏好：间隔有下限、每分钟条数有上限、AI 标识不能去掉
    return BilibiliDMAdapter(
        agent,
        instance_id,
        cookie=str(config["cookie"]),
        read_only=bool(config.get("read_only", True)),
        poll_interval=poll_interval,
        send_interval=max(float(config.get("send_interval") or _MIN_SEND_INTERVAL), _MIN_SEND_INTERVAL),
        max_per_minute=min(max(int(config.get("max_per_minute") or 1), 1), _MAX_PER_MINUTE),
        ai_label=str(config.get("ai_label") or "").strip() or DEFAULT_AI_LABEL,
    )


BILIBILI_SPEC = AdapterTypeSpec(
    type="bilibili",
    label="哔哩哔哩私信（非官方）",
    description="轮询网页端私信接口收消息并限速回复；B 站没有官方私信 / 机器人接口。",
    docs_url="https://sessionhu.github.io/bilibili-API-collect/docs/message/private_msg.html",
    risk=(
        "非官方接口：账号可能被风控、禁言甚至封禁，社区公约也禁止脚本自动化。"
        "请只使用独立小号，不要用主号；默认只收不发，开启发送前请确认风险。"
    ),
    fields=(
        FieldSpec(
            "cookie", "Cookie", type="secret", required=True,
            hint="登录 B 站后从浏览器复制，至少包含 SESSDATA、bili_jct、DedeUserID",
        ),
        FieldSpec(
            "acknowledge_risk", "我已确认风险", type="bool", default=False,
            hint="必须勾选才能启用；建议先保持只读观察一段时间",
        ),
        FieldSpec("read_only", "只收不发", type="bool", default=True, hint="关闭后才会回复私信"),
        FieldSpec("poll_interval", "轮询间隔", type="float", default=8.0, hint="单位：秒，不能低于 6"),
        FieldSpec("send_interval", "同会话发送间隔", type="float", default=6.0, hint="单位：秒，不低于 5"),
        FieldSpec("max_per_minute", "每分钟最多发送", type="int", default=2, hint="1 ~ 2 条；限速是安全底线"),
        FieldSpec("ai_label", "AI 标识", default=DEFAULT_AI_LABEL, hint="每条回复末尾追加的 AI 身份说明；留空则用默认标识"),
    ),
    factory=_build_bilibili,
)
