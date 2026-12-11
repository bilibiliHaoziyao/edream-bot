"""QQ 官方 Bot：签名校验、事件解析、Webhook 端到端、出站客户端。"""

import base64
import hashlib
import json

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from edream.adapters.official import (
    QQOfficialClient,
    build_validation_response,
    parse_inbound,
    verify_webhook_signature,
)
from edream.config import QQOfficialConfig

SECRET = "b" * 32


def _seed(secret: str) -> bytes:
    raw = secret.encode()
    return raw if len(raw) == 32 else hashlib.sha256(raw).digest()


def _sign(secret: str, content: str) -> str:
    key = Ed25519PrivateKey.from_private_bytes(_seed(secret))
    return base64.b64encode(key.sign(content.encode())).decode()


def test_verify_signature_valid():
    body = '{"op":0,"t":"GROUP_AT_MESSAGE_CREATE"}'
    timestamp = "1700000000"
    signature = _sign(SECRET, timestamp + body)
    assert verify_webhook_signature(SECRET, timestamp, signature, body) is True


def test_verify_signature_rejects_tampering():
    body = '{"op":0,"t":"GROUP_AT_MESSAGE_CREATE"}'
    timestamp = "1700000000"
    signature = _sign(SECRET, timestamp + body)
    assert verify_webhook_signature(SECRET, timestamp, signature, body + "x") is False
    assert verify_webhook_signature(SECRET, "1700000001", signature, body) is False
    assert verify_webhook_signature(SECRET, timestamp, "bm90LXZhbGlk", body) is False
    assert verify_webhook_signature(SECRET, timestamp, "", body) is False


def test_verify_signature_accepts_non_32_byte_secret():
    short_secret = "short-secret"
    body = "payload"
    timestamp = "1700000000"
    signature = _sign(short_secret, timestamp + body)
    assert verify_webhook_signature(short_secret, timestamp, signature, body) is True


def test_build_validation_response():
    payload = {"op": 13, "d": {"plain_token": "tok", "challenge": "chal"}}
    resp = build_validation_response(payload, SECRET)
    assert resp is not None
    assert resp["op"] == 13
    assert resp["d"]["plain_token"] == "tok"
    assert resp["d"]["signature"]
    # 签名可被平台复现验证
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    pub = Ed25519PrivateKey.from_private_bytes(_seed(SECRET)).public_key()
    pub.verify(bytes.fromhex(resp["d"]["signature"]), b"tok" + b"chal")
    assert build_validation_response({"op": 0}, SECRET) is None


def test_parse_group_at_message():
    payload = {
        "op": 0,
        "t": "GROUP_AT_MESSAGE_CREATE",
        "id": "msgid-1",
        "d": {
            "id": "msgid-1",
            "group_openid": "G123",
            "content": "<@!MEMBER_ABC> 今天天气怎么样",
            "author": {"member_openid": "U456"},
        },
    }
    parsed = parse_inbound(payload)
    assert parsed is not None
    assert parsed.chat_type == "group"
    assert parsed.chat_id == "G123"
    assert parsed.sender_id == "U456"
    assert parsed.content == "今天天气怎么样"
    assert parsed.msg_id == "msgid-1"


def test_parse_c2c_message():
    payload = {
        "op": 0,
        "t": "C2C_MESSAGE_CREATE",
        "d": {"id": "m2", "user_openid": "U1", "content": "私聊消息"},
    }
    parsed = parse_inbound(payload)
    assert parsed is not None
    assert parsed.chat_type == "private"
    assert parsed.chat_id == parsed.sender_id == "U1"


def test_parse_unknown_event_returns_none():
    assert parse_inbound({"op": 0, "t": "HEARTBEAT"}) is None
    assert parse_inbound({"op": 0, "t": "GROUP_AT_MESSAGE_CREATE", "d": {}}) is None


def _make_agent_and_adapter():
    from edream.adapters.official import QQOfficialAdapter
    from edream.config import AppConfig
    from edream.config import MemoryConfig
    from edream.core import AgentCore
    from edream.llm import MockProvider

    config = AppConfig(memory=MemoryConfig(enabled=False))
    agent = AgentCore(config=config, llm=MockProvider())
    adapter = QQOfficialAdapter(
        QQOfficialConfig(enabled=False, app_id="app", secret=SECRET), agent
    )
    return agent, adapter


def test_webhook_end_to_end_dispatch_and_validation():
    from fastapi.testclient import TestClient

    agent, adapter = _make_agent_and_adapter()
    app = adapter.build_app()
    client = TestClient(app)

    # 回调校验（op=13）
    validation_payload = {"op": 13, "d": {"plain_token": "t", "challenge": "c"}}
    body = json.dumps(validation_payload)
    resp = client.post(
        "/qq/webhook",
        content=body,
        headers={
            "X-Signature-Ed25519": _sign(SECRET, "1700000000" + body),
            "X-Signature-Timestamp": "1700000000",
            "Content-Type": "application/json",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["d"]["plain_token"] == "t"

    # 正常群消息
    event_payload = {
        "op": 0,
        "t": "GROUP_AT_MESSAGE_CREATE",
        "d": {
            "id": "m1",
            "group_openid": "G1",
            "content": "<@!M> 你好",
            "author": {"member_openid": "U1"},
        },
    }
    body = json.dumps(event_payload)
    resp = client.post(
        "/qq/webhook",
        content=body,
        headers={
            "X-Signature-Ed25519": _sign(SECRET, "1700000001" + body),
            "X-Signature-Timestamp": "1700000001",
        },
    )
    assert resp.status_code == 200
    assert len(agent.queue) == 1
    event = agent.queue.snapshot()[0]
    assert event.platform == "qq_official"
    assert event.content == "你好"

    # 篡改签名被拒绝，消息不入队
    tampered = json.dumps({**event_payload, "d": {**event_payload["d"], "id": "m2"}})
    resp = client.post(
        "/qq/webhook",
        content=tampered,
        headers={
            "X-Signature-Ed25519": _sign(SECRET, "1700000001" + body),
            "X-Signature-Timestamp": "1700000001",
        },
    )
    assert resp.status_code == 401
    assert len(agent.queue) == 1


def test_webhook_rejects_missing_signature():
    from fastapi.testclient import TestClient

    _, adapter = _make_agent_and_adapter()
    client = TestClient(adapter.build_app())
    resp = client.post("/qq/webhook", content='{"op":0}', headers={"X-Signature-Timestamp": "1"})
    assert resp.status_code == 401


async def test_official_client_token_refresh_and_payload():
    refresh_calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "bots.qq.com":
            refresh_calls["count"] += 1
            return httpx.Response(200, json={"access_token": f"tok{refresh_calls['count']}", "expires_in": 7200})
        if "/v2/groups/" in request.url.path:
            assert request.headers["Authorization"].startswith("QQBot ")
            return httpx.Response(200, json={"ret": 0})
        return httpx.Response(500)

    transport = httpx.MockTransport(handler)
    config = QQOfficialConfig(enabled=False, app_id="app", secret=SECRET)
    client = QQOfficialClient(config, client=httpx.AsyncClient(transport=transport, base_url="https://api.sgroup.qq.com"))

    token = await client.get_access_token()
    assert token == "tok1"
    # 未过期时复用 token，不重复刷新
    assert await client.get_access_token() == "tok1"
    assert refresh_calls["count"] == 1

    result = await client.send_group_message("G1", "你好", msg_id="m1")
    assert result == {"ret": 0}
    await client.close()


def test_outbound_payload_builders():
    from edream.adapters.official import build_c2c_message_payload, build_group_message_payload

    group_payload = build_group_message_payload("你好", msg_id="m1", msg_seq=2)
    assert group_payload == {"content": "你好", "msg_type": 0, "msg_seq": 2, "msg_id": "m1"}
    c2c_payload = build_c2c_message_payload("在吗", msg_id=None)
    assert c2c_payload == {"content": "在吗", "msg_type": 0, "msg_seq": 1}
