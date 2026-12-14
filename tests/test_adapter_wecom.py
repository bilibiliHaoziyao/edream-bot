"""企业微信智能机器人（长连接）：帧解析、回复 / 推送帧、订阅鉴权、被踢下线。"""

import asyncio
import json
from contextlib import asynccontextmanager

import pytest

from edream.adapters.base import ReplyTarget
from edream.adapters.wecom import (
    WeComAdapter,
    WECOM_SPEC,
    build_ping_frame,
    build_push_frame,
    build_reply_frame,
    parse_inbound,
    strip_mention,
)
from edream.config import AppConfig, MemoryConfig
from edream.core import AgentCore
from edream.llm import MockProvider


def make_agent() -> AgentCore:
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=":memory:"))
    return AgentCore(config=config, llm=MockProvider())


def callback(body: dict, req_id: str = "cb-1", cmd: str = "aibot_msg_callback") -> dict:
    return {"cmd": cmd, "headers": {"req_id": req_id}, "body": body}


def text_body(content: str, *, chattype: str = "single", chatid: str = "", userid: str = "zhangsan") -> dict:
    body = {
        "msgid": "MSG1",
        "aibotid": "BOT",
        "chattype": chattype,
        "from": {"userid": userid},
        "msgtype": "text",
        "text": {"content": content},
    }
    if chatid:
        body["chatid"] = chatid
    return body


class FakeWS:
    """按已发出的帧自动回执（订阅 / 回复 / 推送 / 心跳），没有新帧时挂起等消息。"""

    def __init__(self, incoming: list[dict] | None = None, *, auth_errcode: int = 0, ack_errcode: int = 0) -> None:
        self.incoming = list(incoming or [])
        self.sent: list[dict] = []
        self.closed = False
        self._auth_errcode = auth_errcode
        self._ack_errcode = ack_errcode
        self._acked: set[str] = set()
        self._woken: asyncio.Queue[None] = asyncio.Queue()

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))
        self._woken.put_nowait(None)  # 唤醒 recv：真实连接的接收循环一直在收帧

    def _next_ack(self) -> dict | None:
        for frame in self.sent:
            req_id = frame["headers"]["req_id"]
            if req_id in self._acked:
                continue
            self._acked.add(req_id)
            if frame["cmd"] == "aibot_subscribe":
                return {"headers": {"req_id": req_id}, "errcode": self._auth_errcode, "errmsg": "x"}
            if frame["cmd"] == "ping":
                return {"headers": {"req_id": req_id}, "errcode": 0, "errmsg": "ok"}
            return {"headers": {"req_id": req_id}, "errcode": self._ack_errcode, "errmsg": "发送失败"}
        return None

    async def recv(self) -> str:
        while True:
            ack = self._next_ack()
            if ack is not None:
                return json.dumps(ack)
            if self.incoming:
                return json.dumps(self.incoming.pop(0))
            await self._woken.get()

    async def close(self) -> None:
        self.closed = True
        self._woken.put_nowait(None)


def make_adapter(ws: FakeWS, agent: AgentCore | None = None) -> WeComAdapter:
    @asynccontextmanager
    async def factory():
        yield ws

    return WeComAdapter(
        agent or make_agent(), "wecom-1", bot_id="BOT", secret="SECRET", connect_factory=factory
    )


async def wait_until(condition, *, tries: int = 300) -> None:
    for _ in range(tries):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("等待条件超时")


# ---------- 解析 ----------


def test_parse_single_chat_text():
    parsed = parse_inbound(callback(text_body("你好")))
    assert parsed is not None
    assert (parsed.chat_type, parsed.chat_id, parsed.sender_id) == ("private", "zhangsan", "zhangsan")
    assert parsed.content == "你好"
    assert parsed.is_at is False
    assert parsed.meta == {"req_id": "cb-1"}  # 回复必须透传回调的 req_id


def test_parse_group_message_is_at_and_strips_mention():
    parsed = parse_inbound(callback(text_body("@RobotA hello robot", chattype="group", chatid="CHAT1")))
    assert parsed is not None
    assert (parsed.chat_type, parsed.chat_id, parsed.sender_id) == ("group", "CHAT1", "zhangsan")
    assert parsed.content == "hello robot"
    assert parsed.is_at is True  # 群里只有 @ 了机器人才会回调


def test_strip_mention_with_bot_name():
    assert strip_mention("@小助手 在吗", "小助手") == " 在吗"
    assert strip_mention("@别人 在吗 @小助手", "小助手") == "@别人 在吗 "


def test_parse_voice_transcript():
    body = text_body("")
    body["msgtype"] = "voice"
    body["voice"] = {"text": "语音转文字"}
    parsed = parse_inbound(callback(body))
    assert parsed is not None and parsed.content == "语音转文字"


@pytest.mark.parametrize(
    "frame",
    [
        callback(text_body("你好"), cmd="aibot_event_callback"),
        callback({**text_body("你好"), "compat_info": {"source": "ai_assistant"}}),  # 非普通用户消息
        callback({**text_body("你好"), "msgtype": "image", "image": {"url": "u"}}),
        callback(text_body("   ")),
        callback(text_body("你好", chattype="group")),  # 群消息没有 chatid 无法回复
        {"cmd": "aibot_msg_callback", "headers": {}, "body": "不是对象"},
    ],
)
def test_parse_rejects_unsupported_frames(frame):
    assert parse_inbound(frame) is None


# ---------- 出站帧 ----------


def test_reply_and_push_frame_shapes():
    reply = build_reply_frame("cb-1", "你好")
    assert reply["cmd"] == "aibot_respond_msg"
    assert reply["headers"]["req_id"] == "cb-1"
    assert reply["body"]["msgtype"] == "stream"
    assert reply["body"]["stream"]["finish"] is True
    assert reply["body"]["stream"]["content"] == "你好"

    push = build_push_frame("zhangsan", "提醒")
    assert push["cmd"] == "aibot_send_msg"
    assert push["body"] == {"chatid": "zhangsan", "msgtype": "markdown", "markdown": {"content": "提醒"}}
    assert build_ping_frame()["cmd"] == "ping"


# ---------- 长连接 ----------


async def test_subscribe_then_reply_with_callback_req_id():
    agent = make_agent()
    ws = FakeWS([callback(text_body("你好"))])
    adapter = make_adapter(ws, agent)
    await adapter.start()
    assert adapter.running is True
    assert adapter.connected is True
    assert adapter.detail == "已连接（长连接）"
    assert ws.sent[0]["cmd"] == "aibot_subscribe"
    assert ws.sent[0]["body"] == {"bot_id": "BOT", "secret": "SECRET"}
    assert "wecom-1" in agent._reply_handlers  # 出站通道已挂上，回复才送得出去

    await wait_until(lambda: len(agent.queue) == 1)
    event = agent.queue.snapshot()[0]
    assert (event.platform, event.platform_type) == ("wecom-1", "wecom")

    # 走 AgentCore 的真实出站路径（不直接调适配器内部方法）
    assert await agent._dispatch_reply(event, "在的") is True
    reply = ws.sent[-1]
    assert reply["cmd"] == "aibot_respond_msg"
    assert reply["headers"]["req_id"] == "cb-1"
    assert reply["body"]["stream"]["content"] == "在的"
    await adapter.stop()
    assert adapter.running is False
    assert adapter.connected is False


async def test_reply_is_not_delivered_without_outbound_handler():
    """没有挂出站通道时 AgentCore 只会记日志——启动必须自己挂上。"""
    agent = make_agent()
    adapter = make_adapter(FakeWS([callback(text_body("你好"))]), agent)
    await adapter.start()
    await wait_until(lambda: len(agent.queue) == 1)
    event = agent.queue.snapshot()[0]
    agent.unregister_reply_handler("wecom-1")
    assert await agent._dispatch_reply(event, "在的") is False
    await adapter.stop()


async def test_proactive_send_uses_push_frame():
    ws = FakeWS()
    adapter = make_adapter(ws)
    await adapter.start()
    await adapter.send(ReplyTarget("group", "CHAT1"), "群提醒")
    assert ws.sent[-1]["cmd"] == "aibot_send_msg"
    assert ws.sent[-1]["body"]["chatid"] == "CHAT1"
    await adapter.stop()


async def test_send_raises_on_ack_error():
    ws = FakeWS(ack_errcode=45009)
    adapter = make_adapter(ws)
    await adapter.start()
    with pytest.raises(RuntimeError, match="45009"):
        await adapter.send(ReplyTarget("private", "zhangsan", meta={"req_id": "cb-1"}), "你好")
    await adapter.stop()


async def test_send_without_connection_raises():
    adapter = make_adapter(FakeWS())
    adapter._running = True  # 跳过「已停止」检查，单测连接没建立时的报错
    with pytest.raises(RuntimeError, match="未建立"):
        await adapter.send(ReplyTarget("private", "zhangsan", meta={"req_id": "cb-1"}), "你好")


async def test_auth_failure_fails_start_with_reason():
    agent = make_agent()
    adapter = make_adapter(FakeWS(auth_errcode=1001), agent)
    with pytest.raises(RuntimeError, match="认证失败"):
        await adapter.start()
    assert adapter.running is False
    assert "wecom-1" not in agent._reply_handlers  # 认证失败不能留下能发消息的幽灵


async def test_kicked_by_new_connection_does_not_reconnect():
    kicked = callback({"msgtype": "event", "event": {"eventtype": "disconnected_event"}}, cmd="aibot_event_callback")
    ws = FakeWS([kicked])
    agent = make_agent()
    adapter = make_adapter(ws, agent)
    await adapter.start()
    await wait_until(lambda: not adapter.running)
    assert adapter.connected is False
    assert "踢下线" in adapter.detail
    assert "wecom-1" not in agent._reply_handlers
    with pytest.raises(RuntimeError, match="已停止"):
        await adapter.send(ReplyTarget("private", "zhangsan"), "你好")
    await adapter.stop()
    assert len(ws.sent) == 1  # 只订阅过一次：没有抢回去


async def test_duplicate_callback_is_ignored():
    agent = make_agent()
    frame = callback(text_body("你好"))
    adapter = make_adapter(FakeWS([frame, frame]), agent)
    await adapter.start()
    await wait_until(lambda: len(agent.queue) == 1)
    await asyncio.sleep(0.05)
    await adapter.stop()
    assert len(agent.queue) == 1


def test_spec_requires_credentials():
    with pytest.raises(ValueError, match="Bot ID"):
        WECOM_SPEC.validate_config({"secret": "s"})
    config = WECOM_SPEC.validate_config({"bot_id": "b", "secret": "s"})
    assert config["ws_url"] == "wss://openws.work.weixin.qq.com"
    assert config["heartbeat_interval"] == 30.0


class _HangingWS(FakeWS):
    """订阅帧发出去后一直不回执：让 start() 停在等待里。"""

    async def recv(self) -> str:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


async def test_cancelled_start_leaves_no_orphan():
    """启动被取消时后台连接任务必须一起停掉，否则它之后会把新实例的通道摘掉。"""
    agent = make_agent()
    adapter = make_adapter(_HangingWS(), agent)

    task = asyncio.create_task(adapter.start())
    for _ in range(5):
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert adapter._task is None
    assert adapter.running is False
    assert "wecom-1" not in agent._reply_handlers


def test_kicked_orphan_cannot_unregister_new_instance():
    from edream.adapters.wecom import CMD_EVENT_CALLBACK

    agent = make_agent()
    old = make_adapter(FakeWS(), agent)
    new = make_adapter(FakeWS(), agent)
    old.register()
    new.register()  # 新实例接管同一个路由键

    old._handle_frame(
        callback({"event": {"eventtype": "disconnected_event"}}, cmd=CMD_EVENT_CALLBACK)
    )

    assert agent._reply_handlers["wecom-1"].__self__ is new
