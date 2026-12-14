"""抖音私信（官方 IM）：签名校验、Webhook 端到端、回复与令牌刷新、出站文本裁剪。"""

import hashlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from edream.adapters.base import ReplyTarget
from edream.adapters.douyin import (
    DouyinAdapter,
    DouyinClient,
    DOUYIN_SPEC,
    parse_inbound,
    prepare_text,
    verify_signature,
)
from edream.config import AppConfig, MemoryConfig
from edream.core import AgentCore
from edream.llm import MockProvider

SECRET = "client-secret"
OPEN_ID = "operator-open-id"


def make_agent() -> AgentCore:
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=":memory:"))
    return AgentCore(config=config, llm=MockProvider())


def sign(body: str) -> str:
    return hashlib.sha1((SECRET + body).encode("utf-8")).hexdigest()


def receive_event(text: str = "你好，抖音", *, msg_id: str = "MSG1") -> dict:
    return {
        "event": "im_receive_msg",
        "client_key": "ck",
        "from_user_id": "user-open-id",
        "to_user_id": OPEN_ID,
        "log_id": "LOG1",
        "content": {
            "conversation_short_id": "CONV1",
            "server_message_id": msg_id,
            "conversation_type": 1,
            "create_time": 1656571939562,
            "message_type": "text",
            "text": text,
            "user_infos": [{"open_id": "user-open-id", "nick_name": "小明"}],
        },
    }


def make_adapter(client: DouyinClient | None = None) -> tuple[AgentCore, DouyinAdapter]:
    agent = make_agent()
    adapter = DouyinAdapter(
        agent,
        "dy",
        client_key="ck",
        client_secret=SECRET,
        access_token="tok",
        refresh_token="rft",
        open_id=OPEN_ID,
        client=client,
    )
    return agent, adapter


# ---------- 签名 ----------


def test_verify_signature_matches_official_algorithm():
    body = '{"event":"verify_webhook","client_key":"abc","content":{"challenge":12345}}'
    assert verify_signature(SECRET, body, sign(body)) is True
    assert verify_signature(SECRET, body, sign(body).upper()) is True
    assert verify_signature(SECRET, body + "x", sign(body)) is False
    assert verify_signature(SECRET, body, "") is False
    assert verify_signature("", body, sign(body)) is False


# ---------- 解析 ----------


def test_parse_text_message():
    parsed = parse_inbound(receive_event(), OPEN_ID)
    assert parsed is not None
    assert (parsed.chat_type, parsed.chat_id, parsed.sender_id) == ("private", "user-open-id", "user-open-id")
    assert parsed.content == "你好，抖音"
    assert parsed.sender_name == "小明"
    assert parsed.meta == {"msg_id": "MSG1", "conversation_id": "CONV1"}


@pytest.mark.parametrize(
    "payload",
    [
        {**receive_event(), "event": "im_send_msg"},
        {**receive_event(), "from_user_id": OPEN_ID},  # 自己发的
        {**receive_event(), "content": {**receive_event()["content"], "message_type": "image"}},
        {**receive_event(), "content": {**receive_event()["content"], "server_message_id": ""}},  # 无法回复
        {**receive_event(), "content": {**receive_event()["content"], "text": "  "}},
        {"event": "im_receive_msg", "content": "不是对象"},
    ],
)
def test_parse_rejects_unsupported_events(payload):
    assert parse_inbound(payload, OPEN_ID) is None


# ---------- Webhook ----------


def test_webhook_challenge_signature_and_dedup():
    agent, adapter = make_adapter()
    client = TestClient(adapter.build_app())

    challenge_body = json.dumps({"event": "verify_webhook", "client_key": "ck", "content": {"challenge": 12345}})
    resp = client.post(
        "/douyin/webhook", content=challenge_body, headers={"X-Douyin-Signature": sign(challenge_body)}
    )
    assert resp.status_code == 200
    assert resp.json() == {"challenge": 12345}

    body = json.dumps(receive_event())
    headers = {"X-Douyin-Signature": sign(body), "Msg-Id": "m-1"}
    assert client.post("/douyin/webhook", content=body, headers=headers).status_code == 200
    assert len(agent.queue) == 1
    event = agent.queue.snapshot()[0]
    assert (event.platform, event.platform_type) == ("dy", "douyin")
    assert event.content == "你好，抖音"

    # 平台重试：同一份请求体不再入队（去重键在签名覆盖的请求体里，换 Msg-Id 也骗不过）
    replay = client.post(
        "/douyin/webhook", content=body, headers={"X-Douyin-Signature": sign(body), "Msg-Id": "m-2"}
    )
    assert replay.status_code == 200
    assert len(agent.queue) == 1

    # 缺签名 / 签名被篡改 / 其它事件：拒绝或忽略
    assert client.post("/douyin/webhook", content=body, headers={"Msg-Id": "m-2"}).status_code == 401
    tampered = json.dumps(receive_event("篡改"))
    assert client.post(
        "/douyin/webhook", content=tampered, headers={"X-Douyin-Signature": sign(body), "Msg-Id": "m-3"}
    ).status_code == 401
    other = json.dumps({**receive_event(), "event": "new_follow_action"})
    assert client.post(
        "/douyin/webhook", content=other, headers={"X-Douyin-Signature": sign(other), "Msg-Id": "m-4"}
    ).status_code == 200
    assert len(agent.queue) == 1


def test_webhook_rejects_oversized_body():
    _, adapter = make_adapter()
    client = TestClient(adapter.build_app())
    body = json.dumps({"event": "im_receive_msg", "content": {"text": "x" * (1024 * 1024 + 10)}})
    resp = client.post("/douyin/webhook", content=body, headers={"X-Douyin-Signature": sign(body)})
    assert resp.status_code == 413


def test_webhook_rejects_oversized_chunked_body():
    """没有 Content-Length 的分块请求同样限长：不能先把整个请求体读进内存。"""
    _, adapter = make_adapter()
    client = TestClient(adapter.build_app())

    def chunks():
        yield b'{"event":"im_receive_msg","content":{"text":"'
        for _ in range(12):
            yield b"x" * (100 * 1024)
        yield b'"}}'

    resp = client.post("/douyin/webhook", content=chunks(), headers={"X-Douyin-Signature": "x"})
    assert resp.status_code == 413


# ---------- 出站 ----------


def test_prepare_text_strips_links_and_clamps():
    assert prepare_text("看看 https://example.com/a 这个") == "看看  这个"
    assert len(prepare_text("字" * 1500)) == 1000
    assert prepare_text("正常文本") == "正常文本"


async def test_send_text_request_shape():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["token"] = request.headers["access-token"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"data": {"error_code": 0}, "msg_id": "out-1"})

    client = DouyinClient(
        client_key="ck", client_secret=SECRET, access_token="tok", refresh_token="rft",
        open_id=OPEN_ID, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    _, adapter = make_adapter(client)
    await adapter.send(
        ReplyTarget("private", "user-open-id", meta={"msg_id": "MSG1", "conversation_id": "CONV1"}),
        "回复 https://example.com",
    )
    await client.close()

    assert seen["url"] == f"https://open.douyin.com/im/send/msg/?open_id={OPEN_ID}"
    assert seen["token"] == "tok"
    assert seen["body"] == {
        "scene": "im_reply_msg",
        "msg_id": "MSG1",
        "conversation_id": "CONV1",
        "to_user_id": "user-open-id",
        "content": {"msg_type": 1, "text": {"text": "回复"}},
    }


async def test_send_without_context_is_rejected():
    _, adapter = make_adapter()
    with pytest.raises(RuntimeError, match="24 小时"):
        await adapter.send(ReplyTarget("private", "user-open-id"), "你好")


async def test_expired_token_is_refreshed_once():
    tokens: list[str] = []
    calls = {"send": 0, "refresh": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth/refresh_token/":
            calls["refresh"] += 1
            assert request.headers["content-type"].startswith("application/x-www-form-urlencoded")
            assert b"grant_type=refresh_token" in request.content
            return httpx.Response(200, json={"data": {"error_code": 0, "access_token": "new-token"}})
        calls["send"] += 1
        tokens.append(request.headers["access-token"])
        if calls["send"] == 1:
            return httpx.Response(200, json={"data": {"error_code": 2190008, "description": "access_token过期"}})
        return httpx.Response(200, json={"data": {"error_code": 0}})

    client = DouyinClient(
        client_key="ck", client_secret=SECRET, access_token="old", refresh_token="rft",
        open_id=OPEN_ID, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    await client.send_text(to_user_id="u", conversation_id="c", msg_id="m", text="hi")
    await client.close()
    assert tokens == ["old", "new-token"]
    assert calls == {"send": 2, "refresh": 1}


async def test_business_error_raises_with_description():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"error_code": 2190001, "description": "当日额度用完"}})

    client = DouyinClient(
        client_key="ck", client_secret=SECRET, access_token="tok", refresh_token="",
        open_id=OPEN_ID, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(RuntimeError, match="当日额度用完"):
        await client.send_text(to_user_id="u", conversation_id="c", msg_id="m", text="hi")
    await client.close()


def test_spec_fields_and_callback():
    with pytest.raises(ValueError, match="Client Key"):
        DOUYIN_SPEC.validate_config({})
    config = DOUYIN_SPEC.validate_config(
        {"client_key": "ck", "client_secret": "s", "access_token": "t", "open_id": OPEN_ID}
    )
    assert config["webhook_port"] == 8081
    assert DOUYIN_SPEC.callback(config)["url"] == "http://127.0.0.1:8081/douyin/webhook"
    assert DOUYIN_SPEC.secret_fields() == ("client_secret", "access_token", "refresh_token")


def test_verify_signature_rejects_non_ascii_header_without_error():
    """非 ASCII 的签名头只能判为不通过，不能抛异常把公开回调打成 500。"""
    from edream.adapters.douyin import verify_signature

    assert verify_signature(SECRET, "{}", "签名") is False
    assert verify_signature(SECRET, "{}", "") is False
