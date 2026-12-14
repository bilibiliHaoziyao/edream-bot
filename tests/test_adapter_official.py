"""QQ 官方 Bot：签名校验、事件解析、Webhook 端到端、出站客户端。

签名实现以官方文档为准（bot.q.qq.com「安全和授权」/「Webhook 方式」）：
- seed = secret 重复拼接至 >= 32 字节后截断；
- X-Signature-Ed25519 是十六进制；
- 签名体是 timestamp + body；
- op=13 回调校验签的是 event_ts + plain_token，响应是扁平的 {plain_token, signature}。
官方 DEMO 向量直接写进断言，防止实现再跑偏。
"""

import json
import time

import httpx
import pytest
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
    seed = secret.encode()
    while len(seed) < 32:
        seed = seed * 2
    return seed[:32]


def _sign(secret: str, content: str) -> str:
    """按官方算法签名并做十六进制编码（与平台发来的头部格式一致）。"""
    key = Ed25519PrivateKey.from_private_bytes(_seed(secret))
    return key.sign(content.encode()).hex()


def _now() -> str:
    return str(int(time.time()))


def test_seed_matches_official_demo_vector():
    """官方 DEMO：secret 30 字节 → 公钥逐字节一致。"""
    secret = "naOC0ocQE3shWLAfffVLB1rhYPG7"
    public = Ed25519PrivateKey.from_private_bytes(_seed(secret)).public_key().public_bytes_raw()
    expected = bytes(
        [
            215, 195, 98, 254, 120, 174, 248, 31, 242, 50, 135, 180, 147, 98, 139, 93,
            176, 42, 60, 79, 227, 11, 33, 94, 77, 25, 96, 155, 93, 118, 103, 58,
        ]
    )
    assert public == expected


def test_verify_signature_valid():
    body = '{"op":0,"t":"GROUP_AT_MESSAGE_CREATE"}'
    timestamp = _now()
    signature = _sign(SECRET, timestamp + body)
    assert verify_webhook_signature(SECRET, timestamp, signature, body) is True


def test_verify_signature_rejects_tampering():
    body = '{"op":0,"t":"GROUP_AT_MESSAGE_CREATE"}'
    timestamp = _now()
    signature = _sign(SECRET, timestamp + body)
    assert verify_webhook_signature(SECRET, timestamp, signature, body + "x") is False
    assert verify_webhook_signature(SECRET, str(int(timestamp) - 1), signature, body) is False
    assert verify_webhook_signature(SECRET, timestamp, "bm90LXZhbGlk", body) is False
    assert verify_webhook_signature(SECRET, timestamp, "", body) is False


def test_verify_signature_rejects_base64_header():
    """官方文档明确是 hex：base64 头部一律拒绝，不能两种都收。"""
    import base64

    body = "payload"
    timestamp = _now()
    raw = Ed25519PrivateKey.from_private_bytes(_seed(SECRET)).sign(
        (timestamp + body).encode()
    )
    assert verify_webhook_signature(SECRET, timestamp, base64.b64encode(raw).decode(), body) is False
    assert verify_webhook_signature(SECRET, timestamp, raw.hex(), body) is True


def test_verify_signature_rejects_stale_timestamp():
    """签名体带时间戳却不校验新鲜度 = 抓包即可无限重放。"""
    body = "payload"
    stale = str(int(time.time()) - 3600)
    signature = _sign(SECRET, stale + body)
    assert verify_webhook_signature(SECRET, stale, signature, body) is False
    # 5 分钟内的偏差仍然接受
    recent = str(int(time.time()) - 120)
    assert verify_webhook_signature(SECRET, recent, _sign(SECRET, recent + body), body) is True


def test_verify_signature_accepts_non_32_byte_secret():
    short_secret = "short-secret"
    body = "payload"
    timestamp = _now()
    signature = _sign(short_secret, timestamp + body)
    assert verify_webhook_signature(short_secret, timestamp, signature, body) is True


def test_build_validation_response_matches_official_vector():
    """官方 DEMO：appid 11111111 / secret DG5g3B4j9X2KOErG 的回调校验响应。"""
    payload = {
        "op": 13,
        "d": {"plain_token": "Arq0D5A61EgUu4OxUvOp", "event_ts": "1725442341"},
    }
    resp = build_validation_response(payload, "DG5g3B4j9X2KOErG")
    assert resp == {
        "plain_token": "Arq0D5A61EgUu4OxUvOp",
        "signature": (
            "87befc99c42c651b3aac0278e71ada338433ae26fcb24307bdc5ad38c1adc2d"
            "01bcfcadc0842edac85e85205028a1132afe09280305f13aa6909ffc2d652c706"
        ),
    }


def test_build_validation_response_requires_event_ts():
    assert build_validation_response({"op": 13, "d": {"plain_token": "t"}}, SECRET) is None
    assert build_validation_response({"op": 13, "d": {"event_ts": "1"}}, SECRET) is None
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


def test_parse_inbound_clamps_overlong_content():
    payload = {
        "op": 0,
        "t": "C2C_MESSAGE_CREATE",
        "d": {"id": "m3", "user_openid": "U1", "content": "字" * 9000},
    }
    parsed = parse_inbound(payload)
    assert parsed is not None
    assert len(parsed.content) < 9000
    assert parsed.content.endswith("（消息过长，已截断）")


def _make_agent_and_adapter():
    from edream.adapters.official import QQOfficialAdapter
    from edream.config import AppConfig
    from edream.config import MemoryConfig
    from edream.core import AgentCore
    from edream.llm import MockProvider

    config = AppConfig(memory=MemoryConfig(enabled=False))
    agent = AgentCore(config=config, llm=MockProvider())
    adapter = QQOfficialAdapter(
        QQOfficialConfig(app_id="app", secret=SECRET), agent
    )
    return agent, adapter


def _post(client, path, payload, timestamp=None):
    body = json.dumps(payload)
    ts = timestamp or _now()
    return client.post(
        path,
        content=body,
        headers={
            "X-Signature-Ed25519": _sign(SECRET, ts + body),
            "X-Signature-Timestamp": ts,
            "Content-Type": "application/json",
        },
    )


def test_webhook_end_to_end_dispatch_and_validation():
    from fastapi.testclient import TestClient

    agent, adapter = _make_agent_and_adapter()
    client = TestClient(adapter.build_app())

    # 回调校验（op=13）：响应是扁平的 plain_token + signature
    resp = _post(
        client, "/qq/webhook", {"op": 13, "d": {"plain_token": "t", "event_ts": "1725442341"}}
    )
    assert resp.status_code == 200
    assert resp.json()["plain_token"] == "t"
    assert resp.json()["signature"]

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
    resp = _post(client, "/qq/webhook", event_payload)
    assert resp.status_code == 200
    assert len(agent.queue) == 1
    event = agent.queue.snapshot()[0]
    assert event.platform == "qq_official"
    assert event.content == "你好"

    # 同一条事件重放：不再入队
    resp = _post(client, "/qq/webhook", event_payload)
    assert resp.status_code == 200
    assert len(agent.queue) == 1

    # 篡改签名被拒绝，消息不入队
    tampered = {**event_payload, "d": {**event_payload["d"], "id": "m2"}}
    body = json.dumps(tampered)
    ts = _now()
    resp = client.post(
        "/qq/webhook",
        content=body,
        headers={
            "X-Signature-Ed25519": _sign(SECRET, ts + json.dumps(event_payload)),
            "X-Signature-Timestamp": ts,
            "Content-Type": "application/json",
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


def test_webhook_rejects_oversized_body():
    from fastapi.testclient import TestClient

    _, adapter = _make_agent_and_adapter()
    client = TestClient(adapter.build_app())
    body = json.dumps({"op": 0, "t": "C2C_MESSAGE_CREATE", "d": {"content": "x" * (1024 * 1024 + 10)}})
    ts = _now()
    resp = client.post(
        "/qq/webhook",
        content=body,
        headers={
            "X-Signature-Ed25519": _sign(SECRET, ts + body),
            "X-Signature-Timestamp": ts,
            "Content-Type": "application/json",
        },
    )
    assert resp.status_code == 413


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
    config = QQOfficialConfig(app_id="app", secret=SECRET)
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


async def test_manual_token_is_used_without_refresh():
    """手动填的 Access Token 原样使用：不能一上来就拿 app_id + secret 把它覆盖掉。"""
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "bots.qq.com":
            return httpx.Response(500)  # 手动 token 模式下不该来刷新
        assert request.headers["Authorization"] == "QQBot manual-token"
        return httpx.Response(200, json={"ret": 0})

    client = QQOfficialClient(
        QQOfficialConfig(token="manual-token"),
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url="https://api.sgroup.qq.com"
        ),
    )
    assert await client.get_access_token() == "manual-token"
    assert await client.send_c2c_message("U1", "你好") == {"ret": 0}
    assert "bots.qq.com" not in hosts
    await client.close()


async def test_expired_manual_token_without_credentials_gives_clear_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    client = QQOfficialClient(
        QQOfficialConfig(token="manual-token"),
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url="https://api.sgroup.qq.com"
        ),
    )
    with pytest.raises(RuntimeError, match="Access Token 已失效"):
        await client.send_c2c_message("U1", "你好")
    await client.close()
