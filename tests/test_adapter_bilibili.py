"""哔哩哔哩私信（非官方）：解析与过滤、限速、接口请求形状、轮询循环、风控停机。"""

import asyncio
import json
from urllib.parse import parse_qs

import httpx
import pytest

from edream.adapters.base import ReplyTarget
from edream.adapters.bilibili import (
    BilibiliDMAdapter,
    BilibiliDMClient,
    BilibiliDMError,
    BILIBILI_SPEC,
    SendLimiter,
    clamp_outbound,
    extract_text,
    is_user_session,
    parse_cookie,
    parse_message,
)
from edream.config import AppConfig, MemoryConfig
from edream.core import AgentCore
from edream.llm import MockProvider

COOKIE = "SESSDATA=sess; bili_jct=csrf; DedeUserID=10086; buvid3=abc"
SELF_UID = 10086


def make_agent() -> AgentCore:
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=":memory:"))
    return AgentCore(config=config, llm=MockProvider())


def message(text: str = "你好", *, seqno: int = 5, sender: int = 2222, **extra) -> dict:
    return {
        "sender_uid": sender,
        "receiver_type": 1,
        "receiver_id": SELF_UID,
        "msg_type": 1,
        "content": json.dumps({"content": text}, ensure_ascii=False),
        "msg_seqno": seqno,
        "timestamp": 1654154093,
        "msg_key": 7104537732714964358,
        "msg_status": 0,
        **extra,
    }


def session(talker_id: int = 2222, max_seqno: int = 5, **extra) -> dict:
    return {"talker_id": talker_id, "session_type": 1, "system_msg_type": 0, "max_seqno": max_seqno, **extra}


class FakeClient:
    """记录调用的假客户端；每轮 new_sessions 返回预设的会话。"""

    def __init__(self, *, uid: int = SELF_UID, baseline=(), rounds=(), messages=None, send_error: BilibiliDMError | None = None) -> None:
        self.uid = uid
        self.baseline = list(baseline)
        self.rounds = list(rounds)
        self.messages = messages or {}
        self.send_error = send_error
        self.sent: list[tuple[str, str]] = []
        self.closed = False

    async def self_uid(self) -> int:
        return self.uid

    async def sessions(self):
        return list(self.baseline)

    async def new_sessions(self, begin_ts: int):
        if not self.rounds:
            await asyncio.sleep(3600)
        return list(self.rounds.pop(0))

    async def fetch_messages(self, talker_id: str, size: int = 20):
        return list(self.messages.get(talker_id, []))

    async def send_text(self, receiver_id: str, text: str) -> None:
        if self.send_error is not None:
            raise self.send_error
        self.sent.append((receiver_id, text))

    async def close(self) -> None:
        self.closed = True


async def wait_until(condition, *, tries: int = 300) -> None:
    for _ in range(tries):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("等待条件超时")


# ---------- 解析与过滤 ----------


def test_parse_cookie():
    assert parse_cookie(COOKIE) == {"SESSDATA": "sess", "bili_jct": "csrf", "DedeUserID": "10086", "buvid3": "abc"}
    assert parse_cookie("") == {}


def test_extract_text_tolerates_bad_content():
    assert extract_text(message("你好")) == "你好"
    assert extract_text({"content": "不是 JSON"}) == ""
    assert extract_text({"content": "[1, 2]"}) == ""


def test_is_user_session_filters_groups_and_system():
    assert is_user_session(session()) is True
    assert is_user_session(session(session_type=2)) is False  # 粉丝团
    assert is_user_session(session(system_msg_type=7)) is False  # 系统推送


@pytest.mark.parametrize(
    "msg",
    [
        message(sender=SELF_UID),  # 自己发的
        message(msg_status=1),  # 已撤回
        message(msg_type=2),  # 图片
        message(seqno=0),
        message("   "),
    ],
)
def test_parse_message_rejects(msg):
    assert parse_message(msg, SELF_UID) is None


def test_parse_message_keeps_text():
    assert parse_message(message("在吗", seqno=9), SELF_UID) == (9, "在吗")


def test_clamp_outbound_labels_ai_and_respects_byte_limit():
    assert clamp_outbound("你好", "（AI 自动回复）") == "你好\n（AI 自动回复）"
    assert clamp_outbound("你好\n（AI 自动回复）", "（AI 自动回复）") == "你好\n（AI 自动回复）"
    assert clamp_outbound("你好", "") == "你好"
    long_text = clamp_outbound("字" * 3000, "")
    assert len(long_text.encode("utf-8")) <= 1900
    # 长回复截断的是正文，AI 标识必须保留在末尾
    labelled = clamp_outbound("字" * 3000, "（AI 自动回复）")
    assert labelled.endswith("\n（AI 自动回复）")
    assert len(labelled.encode("utf-8")) <= 1900


# ---------- 限速 ----------


async def test_send_limiter_enforces_interval_and_per_minute_cap():
    now = [0.0]
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    limiter = SendLimiter(6.0, 2, clock=lambda: now[0], sleep=sleep)
    await limiter.wait("a")
    await limiter.wait("a")  # 同会话：等满 6 秒
    assert slept == [6.0]
    await limiter.wait("b")  # 另一会话：不受同会话间隔限制，但已到每分钟 2 条上限（等第一条满 60 秒）
    assert slept[-1] == pytest.approx(54.0)
    await limiter.wait("c")
    assert slept[-1] == pytest.approx(6.0)  # 窗口腾出一个位置后只需再等会话间隔


# ---------- 接口请求形状 ----------


def _client(handler) -> BilibiliDMClient:
    return BilibiliDMClient(COOKIE, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def _ok(data) -> httpx.Response:
    return httpx.Response(200, json={"code": 0, "message": "0", "data": data})


async def test_send_text_request_shape():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return _ok({"isLogin": True, "mid": SELF_UID, "wbi_img": {"img_key": "a" * 32, "sub_key": "b" * 32}})
        seen["request"] = request
        return _ok({"msg_key": 1})

    client = _client(handler)
    await client.send_text("2222", "你好")
    await client.close()

    request = seen["request"]
    assert request.method == "POST"
    assert request.url.path == "/web_im/v1/web_im/send_msg"
    assert request.url.params["w_sender_uid"] == str(SELF_UID)
    assert request.url.params["w_receiver_id"] == "2222"
    assert request.url.params["w_rid"] and request.url.params["wts"]  # 带 WBI 签名
    assert "SESSDATA=sess" in request.headers["cookie"]
    assert "bili_jct=csrf" in request.headers["cookie"]
    form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
    assert form["msg[sender_uid]"] == "10086"
    assert form["msg[receiver_id]"] == "2222"
    assert form["msg[receiver_type]"] == "1"
    assert form["msg[msg_type]"] == "1"
    assert form["csrf"] == "csrf" and form["csrf_token"] == "csrf"
    assert len(form["msg[dev_id]"]) == 36


async def test_client_raises_on_business_code_and_risk_http_status():
    def bad_code(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return _ok({"isLogin": True, "mid": SELF_UID, "wbi_img": {}})
        return httpx.Response(200, json={"code": 21047, "message": "陌生人最多发一条"})

    client = _client(bad_code)
    with pytest.raises(BilibiliDMError) as excinfo:
        await client.send_text("2222", "你好")
    assert excinfo.value.code == 21047
    await client.close()

    def risk(request: httpx.Request) -> httpx.Response:
        return httpx.Response(412)

    client = _client(risk)
    with pytest.raises(BilibiliDMError) as excinfo:
        await client.self_uid()
    assert excinfo.value.code == -412
    await client.close()


async def test_self_uid_requires_login():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": -101, "data": {"isLogin": False}})

    client = _client(handler)
    with pytest.raises(BilibiliDMError) as excinfo:
        await client.self_uid()
    assert excinfo.value.code == -101
    await client.close()


# ---------- 轮询循环 ----------


async def test_poll_ingests_only_new_user_messages():
    agent = make_agent()
    client = FakeClient(
        baseline=[session(max_seqno=4)],
        rounds=[
            [
                session(max_seqno=6),
                session(talker_id=3333, max_seqno=1, system_msg_type=7),  # 系统推送：跳过
                session(talker_id=4444, max_seqno=1, session_type=2),  # 粉丝团：跳过
            ]
        ],
        messages={
            "2222": [
                message("旧的", seqno=4),  # 基线之前：不回放
                message("自己发的", seqno=5, sender=SELF_UID),
                message("你好", seqno=6),
                message("已撤回", seqno=7, msg_status=1),
            ]
        },
    )
    adapter = BilibiliDMAdapter(agent, "bili", cookie=COOKIE, client=client, poll_interval=0.01)
    await adapter.start()
    await wait_until(lambda: len(agent.queue) == 1)
    event = agent.queue.snapshot()[0]
    assert (event.platform, event.platform_type, event.user_id) == ("bili", "bilibili", "2222")
    assert event.content == "你好"
    assert "只收不发" in adapter.detail
    assert adapter.connected is True
    await adapter.stop()
    assert adapter.connected is False
    assert client.closed is True


async def test_start_fails_when_cookie_expired():
    class Expired(FakeClient):
        async def self_uid(self) -> int:
            raise BilibiliDMError(-101, "未登录")

    adapter = BilibiliDMAdapter(make_agent(), "bili", cookie=COOKIE, client=Expired())
    with pytest.raises(BilibiliDMError):
        await adapter.start()
    assert adapter.running is False


async def test_login_loss_and_risk_control_stop_polling():
    for code, expected in ((-101, "登录已失效"), (-352, "风控")):
        class Failing(FakeClient):
            async def new_sessions(self, begin_ts: int):
                raise BilibiliDMError(code, "x")

        adapter = BilibiliDMAdapter(make_agent(), "bili", cookie=COOKIE, client=Failing(), poll_interval=0.01)
        await adapter.start()
        await wait_until(lambda: not adapter.running)
        assert adapter.connected is False
        assert expected in adapter.detail
        await adapter.stop()


# ---------- 出站 ----------


async def test_read_only_blocks_sending():
    adapter = BilibiliDMAdapter(make_agent(), "bili", cookie=COOKIE, client=FakeClient(), read_only=True)
    await adapter.start()
    with pytest.raises(RuntimeError, match="只读"):
        await adapter.send(ReplyTarget("private", "2222"), "你好")
    await adapter.stop()


async def test_send_appends_ai_label():
    client = FakeClient()
    adapter = BilibiliDMAdapter(
        make_agent(), "bili", cookie=COOKIE, client=client, read_only=False, send_interval=0.0
    )
    await adapter.start()
    await adapter.send(ReplyTarget("private", "2222"), "你好")
    assert client.sent == [("2222", "你好\n（AI 自动回复）")]
    await adapter.stop()


async def test_send_gives_up_on_stranger_limit():
    client = FakeClient(send_error=BilibiliDMError(21047, "x"))
    adapter = BilibiliDMAdapter(
        make_agent(), "bili", cookie=COOKIE, client=client, read_only=False, send_interval=0.0
    )
    await adapter.start()
    with pytest.raises(RuntimeError, match="21047"):
        await adapter.send(ReplyTarget("private", "2222"), "你好")
    await adapter.stop()


async def test_risk_stop_unregisters_outbound_and_blocks_sending():
    """触发风控后不能再往外发私信：出站通道摘掉，send 直接拒绝。"""
    agent = make_agent()

    class Risk(FakeClient):
        async def new_sessions(self, begin_ts: int):
            raise BilibiliDMError(-352, "风控")

    adapter = BilibiliDMAdapter(
        agent, "bili", cookie=COOKIE, client=Risk(), read_only=False, poll_interval=0.01, send_interval=0.0
    )
    await adapter.start()
    await wait_until(lambda: not adapter.running)
    assert "bili" not in agent._reply_handlers
    with pytest.raises(RuntimeError, match="已停止"):
        await adapter.send(ReplyTarget("private", "2222"), "你好")
    await adapter.stop()


async def test_failed_poll_does_not_skip_the_window():
    """某一轮拉取失败时时间窗不前移：中间那段消息下一轮还能拉到。"""
    agent = make_agent()
    begins: list[int] = []

    class Flaky(FakeClient):
        async def new_sessions(self, begin_ts: int):
            begins.append(begin_ts)
            if len(begins) == 1:
                raise BilibiliDMError(-400, "临时错误")
            await asyncio.sleep(3600)

    adapter = BilibiliDMAdapter(agent, "bili", cookie=COOKIE, client=Flaky(), poll_interval=0.01)
    await adapter.start()
    await wait_until(lambda: len(begins) >= 2)
    await adapter.stop()
    assert begins[1] == begins[0]  # 失败那一轮没有把窗口推走


# ---------- 启用条件 ----------


def _build(config: dict):
    return BILIBILI_SPEC.factory("bili", BILIBILI_SPEC.validate_config(config), make_agent())


def test_requires_risk_acknowledgement_and_safe_poll_interval():
    with pytest.raises(ValueError, match="确认风险"):
        _build({"cookie": COOKIE})
    with pytest.raises(ValueError, match="6 秒"):
        _build({"cookie": COOKIE, "acknowledge_risk": True, "poll_interval": 3})
    adapter = _build({"cookie": COOKIE, "acknowledge_risk": True})
    assert adapter._read_only is True  # 默认只收不发
    assert BILIBILI_SPEC.validate_config({"cookie": "x", "acknowledge_risk": True})["ai_label"] == "（AI 自动回复）"
    assert "封禁" in BILIBILI_SPEC.risk


def test_rate_limits_and_ai_label_cannot_be_configured_away():
    """限速与 AI 标识是安全底线：填得再激进也按底线执行。"""
    adapter = _build(
        {
            "cookie": COOKIE,
            "acknowledge_risk": True,
            "send_interval": 0.1,
            "max_per_minute": 9999,
            "ai_label": "   ",
        }
    )
    assert adapter._limiter._min_interval == 5.0
    assert adapter._limiter._max_per_minute == 2
    assert adapter._ai_label == "（AI 自动回复）"


async def test_send_limiter_is_atomic_under_concurrency():
    """并发调用也必须排队：检查 → 等待 → 记账不能被别的调用插进来。"""
    now = [0.0]
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    limiter = SendLimiter(5.0, 2, clock=lambda: now[0], sleep=sleep)
    await asyncio.gather(limiter.wait("a"), limiter.wait("a"), limiter.wait("a"))

    assert slept == [5.0, 55.0]  # 第二笔等会话间隔，第三笔等第一条满 60 秒
    assert limiter._recent == [0.0, 5.0, 60.0]


async def test_send_stops_on_risk_control():
    """发送路径撞上风控同样要立刻停：通道摘掉，不能等下一条消息再打一次接口。"""
    from edream.adapters.bilibili import BilibiliDMAdapter, BilibiliDMError

    agent = make_agent()
    client = FakeClient(send_error=BilibiliDMError(-352, "风控"))
    adapter = BilibiliDMAdapter(agent, "bili", cookie=COOKIE, read_only=False, client=client)

    await adapter.start()
    with pytest.raises(BilibiliDMError):
        await adapter.send(ReplyTarget("private", "2222"), "你好")

    assert adapter.running is False
    assert adapter.detail.startswith("触发风控")
    assert "bili" not in agent._reply_handlers
    await adapter.stop()
