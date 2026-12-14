"""微信个人号（官方 iLink / ClawBot）：消息解析、接口请求形状、长轮询循环、扫码登录。"""

import asyncio
import base64
import json

import httpx
import pytest

from edream.adapters.base import ReplyTarget
from edream.adapters.wechat import (
    ILinkClient,
    ILinkLogin,
    WeChatILinkAdapter,
    WECHAT_ILINK_SPEC,
    extract_text,
    parse_inbound,
)
from edream.config import AppConfig, MemoryConfig
from edream.core import AgentCore
from edream.llm import MockProvider


def make_agent() -> AgentCore:
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=":memory:"))
    return AgentCore(config=config, llm=MockProvider())


def user_message(text: str = "你好", *, msg_id: str = "101", context_token: str = "ctx-1") -> dict:
    return {
        "message_id": msg_id,
        "from_user_id": "wxid_friend",
        "to_user_id": "wxid_bot",
        "message_type": 1,
        "item_list": [{"type": 1, "text_item": {"text": text}}],
        "context_token": context_token,
    }


async def wait_until(condition, *, tries: int = 300) -> None:
    for _ in range(tries):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("等待条件超时")


# ---------- 解析 ----------


def test_parse_user_text_message():
    parsed = parse_inbound(user_message("  在吗  "))
    assert parsed is not None
    assert (parsed.chat_type, parsed.chat_id, parsed.sender_id) == ("private", "wxid_friend", "wxid_friend")
    assert parsed.content == "在吗"
    assert parsed.msg_id == "101"
    assert parsed.meta == {"context_token": "ctx-1"}  # 回复时必须原样带回


def test_parse_uses_voice_transcript():
    message = user_message()
    message["item_list"] = [{"type": 3, "voice_item": {"text": "语音转的文字"}}]
    parsed = parse_inbound(message)
    assert parsed is not None and parsed.content == "语音转的文字"


@pytest.mark.parametrize(
    "message",
    [
        {**user_message(), "message_type": 2},  # 机器人自己发的
        {**user_message(), "from_user_id": ""},
        {**user_message(), "item_list": [{"type": 2, "image_item": {}}]},  # 图片没有文本
        {**user_message("   ")},  # 空文本
        {"message_type": 1, "item_list": "不是数组"},
    ],
)
def test_parse_rejects_non_text_messages(message):
    assert parse_inbound(message) is None


def test_extract_text_ignores_unknown_items():
    assert extract_text([{"type": 1, "text_item": {"text": "a"}}, "x", {"type": 9}, {"type": 1, "text_item": {"text": "b"}}]) == "ab"


# ---------- 接口请求形状 ----------


async def test_send_text_request_shape_and_error():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = request.headers
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"ret": 0, "message_id": "999"})

    client = ILinkClient("tok", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await client.send_text("wxid_friend", "你好", "ctx-1")
    await client.close()

    assert seen["url"] == "https://ilinkai.weixin.qq.com/ilink/bot/sendmessage"
    headers = seen["headers"]
    assert headers["authorization"] == "Bearer tok"
    assert headers["authorizationtype"] == "ilink_bot_token"
    assert headers["ilink-app-id"] == "bot"
    assert base64.b64decode(headers["x-wechat-uin"]).decode().isdigit()
    msg = seen["body"]["msg"]
    assert msg["to_user_id"] == "wxid_friend"
    assert msg["context_token"] == "ctx-1"
    assert (msg["message_type"], msg["message_state"]) == (2, 2)
    assert msg["item_list"] == [{"type": 1, "text_item": {"text": "你好"}}]
    assert seen["body"]["base_info"]["channel_version"].startswith("3.0.0")


async def test_send_text_raises_on_business_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ret": -2, "errmsg": "超出 24 小时窗口"})

    client = ILinkClient("tok", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(RuntimeError, match="超出 24 小时窗口"):
        await client.send_text("u", "hi", "ctx")
    await client.close()


async def test_get_updates_sends_cursor():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"ret": 0, "msgs": [], "get_updates_buf": "next"})

    client = ILinkClient("tok", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert (await client.get_updates("cursor-1", timeout=5))["get_updates_buf"] == "next"
    await client.close()
    assert seen["body"]["get_updates_buf"] == "cursor-1"


# ---------- 长轮询循环 ----------


async def test_poll_loop_ingests_messages_once_and_persists_cursor(tmp_path):
    agent = make_agent()
    calls: list[dict] = []
    hold = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return httpx.Response(
                200,
                json={
                    "ret": 0,
                    "msgs": [user_message("第一条"), {**user_message("自己发的"), "message_type": 2}],
                    "get_updates_buf": "cursor-1",
                },
            )
        await hold.wait()
        return httpx.Response(200, json={"ret": 0, "msgs": [], "get_updates_buf": "cursor-2"})

    client = ILinkClient("tok", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    cursor_path = tmp_path / "state" / "wx.cursor"
    adapter = WeChatILinkAdapter(agent, "wx", token="tok", client=client, cursor_path=cursor_path)
    await adapter.start()
    assert adapter.connected is False  # 第一轮长轮询还没回来：还连没上
    await wait_until(lambda: len(agent.queue) == 1)

    event = agent.queue.snapshot()[0]
    assert (event.platform, event.platform_type) == ("wx", "wechat_ilink")  # 路由键是实例 id
    assert event.content == "第一条"
    assert adapter.detail == "已连接（长轮询）"
    assert adapter.connected is True
    assert cursor_path.read_text(encoding="utf-8") == "cursor-1"
    assert calls[1]["get_updates_buf"] == "cursor-1"  # 第二次轮询带上游标

    hold.set()
    await adapter.stop()
    assert adapter.running is False
    assert len(agent.queue) == 1  # 机器人自己发的消息不回灌


async def test_poll_loop_dedups_replayed_message(tmp_path):
    agent = make_agent()
    calls: list[dict] = []
    hold = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        if len(calls) <= 2:
            return httpx.Response(200, json={"ret": 0, "msgs": [user_message()], "get_updates_buf": "c"})
        await hold.wait()
        return httpx.Response(200, json={"ret": 0, "msgs": []})

    client = ILinkClient("tok", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    adapter = WeChatILinkAdapter(agent, "wx", token="tok", client=client, cursor_path=tmp_path / "c")
    await adapter.start()
    await wait_until(lambda: len(calls) >= 2)
    hold.set()
    await adapter.stop()
    assert len(agent.queue) == 1


async def test_expired_session_stops_polling_and_sending(tmp_path):
    agent = make_agent()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ret": -14, "errcode": -14, "errmsg": "session timeout"})

    client = ILinkClient("tok", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    adapter = WeChatILinkAdapter(agent, "wx", token="tok", client=client, cursor_path=tmp_path / "c")
    await adapter.start()
    await wait_until(lambda: not adapter.running)
    assert adapter.connected is False
    assert "重新" in adapter.detail and "扫码" in adapter.detail
    assert "wx" not in agent._reply_handlers  # 会话过期后不能再往外发
    with pytest.raises(RuntimeError, match="已停止"):
        await adapter.send(ReplyTarget("private", "wxid_friend", meta={"context_token": "ctx"}), "你好")
    await adapter.stop()


async def test_send_requires_context_token(tmp_path):
    agent = make_agent()
    sent: list[tuple] = []

    class FakeClient:
        async def send_text(self, to_user_id, text, context_token):
            sent.append((to_user_id, text, context_token))

        async def close(self):
            return None

    adapter = WeChatILinkAdapter(agent, "wx", token="tok", client=FakeClient(), cursor_path=tmp_path / "c")
    adapter._running = True  # 单测出站校验，不经过长轮询
    with pytest.raises(RuntimeError, match="24 小时"):
        await adapter.send(ReplyTarget("private", "wxid_friend"), "你好")
    await adapter.send(ReplyTarget("private", "wxid_friend", meta={"context_token": "ctx"}), "你好")
    assert sent == [("wxid_friend", "你好", "ctx")]


# ---------- 扫码登录 ----------


async def test_login_fetches_qrcode_and_polls_status():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("get_bot_qrcode"):
            return httpx.Response(200, json={"qrcode": "QR", "qrcode_img_content": "https://example.com/qr"})
        if request.url.params.get("verify_code") == "123456":
            return httpx.Response(200, json={"status": "confirmed", "bot_token": "tok", "ilink_bot_id": "bot"})
        return httpx.Response(200, json={"status": "need_verifycode"})

    login = ILinkLogin(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert await login.fetch_qrcode() == ("QR", "https://example.com/qr")
    assert (await login.poll("QR"))["status"] == "need_verifycode"
    assert (await login.poll("QR", "123456"))["bot_token"] == "tok"
    await login.close()

    qr_request, poll_request, _ = seen
    assert qr_request.url.params["bot_type"] == "3"
    assert json.loads(qr_request.content) == {"local_token_list": []}
    assert "authorization" not in qr_request.headers  # 取二维码不需要 token
    assert "authorization" not in poll_request.headers
    assert poll_request.url.params["qrcode"] == "QR"


async def test_login_poll_treats_network_error_as_waiting():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    login = ILinkLogin(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert (await login.poll("QR"))["status"] == "wait"
    await login.close()


def test_spec_requires_bot_token():
    with pytest.raises(ValueError, match="Bot Token"):
        WECHAT_ILINK_SPEC.validate_config({})
    assert WECHAT_ILINK_SPEC.validate_config({"bot_token": "t"})["poll_timeout"] == 35
    assert "群聊" in WECHAT_ILINK_SPEC.risk
