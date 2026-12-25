"""OneBot v11：事件解析、出站 payload、WebSocket 会话（mock，无真实网络）。"""

import asyncio
import json

from edream.adapters.base import ReplyTarget
from edream.adapters.onebot import (
    OneBotAdapter,
    build_send_group_msg,
    build_send_private_msg,
    in_robot_uin_ranges,
    parse_onebot_event,
    parse_onebot_message,
    parse_robot_uin_ranges,
)
from edream.config import AppConfig, MemoryConfig, QQOneBotConfig
from edream.llm import MockProvider


def _make_agent() -> object:
    from edream.core import AgentCore

    config = AppConfig(memory=MemoryConfig(enabled=False))
    return AgentCore(config=config, llm=MockProvider())


def _make_adapter(config: QQOneBotConfig | None = None, connect_factory=None) -> OneBotAdapter:
    return OneBotAdapter(
        config=config or QQOneBotConfig(ws_url="ws://fake"),
        agent=_make_agent(),  # type: ignore[arg-type]
        connect_factory=connect_factory,
    )


def test_parse_message_variants():
    assert parse_onebot_message("纯文本") == ("纯文本", False)
    segments = [
        {"type": "text", "data": {"text": "你好"}},
        {"type": "image", "data": {"file": "a.jpg"}},
        {"type": "text", "data": {"text": "世界"}},
    ]
    assert parse_onebot_message(segments) == ("你好世界", False)
    assert parse_onebot_message(None) == ("", False)
    assert parse_onebot_message(12345) == ("", False)


def test_parse_message_detects_at_self():
    # 消息段形态：@ 自己才算点名，@ 别人 / @ 全体不算
    def segments(qq: str) -> list[dict]:
        return [
            {"type": "at", "data": {"qq": qq}},
            {"type": "text", "data": {"text": "在吗"}},
        ]

    assert parse_onebot_message(segments("10001"), "10001") == ("在吗", True)
    assert parse_onebot_message(segments("10002"), "10001") == ("在吗", False)
    assert parse_onebot_message(segments("all"), "10001") == ("在吗", False)
    # CQ 串形态：@ 段从正文里去掉，其余 CQ 码原样保留
    assert parse_onebot_message("[CQ:at,qq=10001] 在吗", "10001")[0].strip() == "在吗"
    assert parse_onebot_message("[CQ:at,qq=10001] 在吗", "10001")[1] is True
    assert parse_onebot_message("[CQ:at,qq=10002] 在吗", "10001")[1] is False
    assert parse_onebot_message("[CQ:face,id=14]你好", "10001") == ("[CQ:face,id=14]你好", False)
    # 拿不到 self_id 时保守认为有 @ 就是在叫机器人
    assert parse_onebot_message(segments("10002"))[1] is True


def test_parse_private_message():
    data = {"post_type": "message", "message_type": "private", "user_id": 10001, "message": "早上好"}
    parsed = parse_onebot_event(data)
    assert parsed is not None
    assert parsed.chat_type == "private"
    assert parsed.chat_id == parsed.sender_id == "10001"
    assert parsed.content == "早上好"
    assert parsed.is_at is False


def test_parse_group_message_with_segments():
    data = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 555,
        "user_id": 10002,
        "message": [{"type": "text", "data": {"text": "  群聊消息  "}}],
    }
    parsed = parse_onebot_event(data)
    assert parsed is not None
    assert parsed.chat_id == "555"
    assert parsed.content == "群聊消息"
    assert parsed.is_at is False


def test_parse_group_message_at_self():
    data = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 555,
        "user_id": 10002,
        "self_id": 10001,
        "message": [{"type": "at", "data": {"qq": "10001"}}, {"type": "text", "data": {"text": "在吗"}}],
    }
    parsed = parse_onebot_event(data)
    assert parsed is not None
    assert parsed.content == "在吗"
    assert parsed.is_at is True


def test_parse_rejects_non_message_events():
    assert parse_onebot_event({"post_type": "meta_event", "meta_event_type": "heartbeat"}) is None
    assert parse_onebot_event({"post_type": "message", "message_type": "private"}) is None  # 缺 user_id
    assert parse_onebot_event(
        {"post_type": "message", "message_type": "private", "user_id": 1, "message": "   "}
    ) is None  # 空文本
    assert parse_onebot_event(
        {"post_type": "message", "message_type": "group", "user_id": 1, "message": "hi"}
    ) is None  # 缺 group_id


def test_robot_uin_ranges_parsing_and_membership():
    """官方机器人 QQ 号段：解析 minUin/maxUin，命中即视为官方机器人。"""
    ranges = parse_robot_uin_ranges(
        [{"minUin": "3328144510", "maxUin": "3328144510"}, {"minUin": 2854196301, "maxUin": 2854196400}]
    )
    assert ranges == [(3328144510, 3328144510), (2854196301, 2854196400)]
    assert in_robot_uin_ranges(3328144510, ranges) is True
    assert in_robot_uin_ranges("2854196301", ranges) is True
    assert in_robot_uin_ranges(10001, ranges) is False
    # 协议端返回乱序 / 缺字段时不算号段，不能把普通用户误判成机器人
    assert parse_robot_uin_ranges([{"minUin": 5, "maxUin": 1}, {"minUin": "x"}, "junk"]) == []
    assert in_robot_uin_ranges("not-a-number", ranges) is False


async def test_official_bot_messages_are_ignored():
    """QQ 官方机器人发来的消息直接忽略：不入队、不唤醒、不回复。"""
    adapter = _make_adapter()
    adapter._robot_uin_ranges = [(3328144510, 3328144510)]
    adapter._dispatch_frame(
        {
            "post_type": "message",
            "message_type": "group",
            "group_id": 555,
            "user_id": 3328144510,
            "self_id": 10001,
            "message": "[CQ:at,qq=10001] /ba 十连",
        }
    )
    assert len(adapter._agent.queue) == 0  # type: ignore[attr-defined]
    # 普通群友的同一条消息照常入队
    adapter._dispatch_frame(
        {
            "post_type": "message",
            "message_type": "group",
            "group_id": 555,
            "user_id": 10002,
            "self_id": 10001,
            "message": "你好",
        }
    )
    assert len(adapter._agent.queue) == 1  # type: ignore[attr-defined]


def test_outbound_payload_builders():
    assert build_send_private_msg("10001", "你好", "e1") == {
        "action": "send_private_msg",
        "params": {"user_id": 10001, "message": "你好"},
        "echo": "e1",
    }
    assert build_send_group_msg("555", "群消息", "e2") == {
        "action": "send_group_msg",
        "params": {"group_id": 555, "message": "群消息"},
        "echo": "e2",
    }


class FakeWebSocket:
    """可编程 mock：recv 按脚本回放，send 记录出站帧并自动应答成功。"""

    def __init__(self, incoming: list[str], responder=None) -> None:
        self.incoming = list(incoming)
        self.sent: list[str] = []
        self.responder = responder  # 出站帧的应答回调，默认塞回 recv 队列
        self._queue: asyncio.Queue = asyncio.Queue()
        for item in self.incoming:
            self._queue.put_nowait(item)

    async def recv(self) -> str:
        item = await self._queue.get()
        self._queue.task_done()
        return item

    async def send(self, raw: str) -> None:
        self.sent.append(raw)
        # 自动回一个成功响应，模拟协议端
        frame = json.loads(raw)
        response = {"status": "ok", "retcode": 0, "echo": frame.get("echo")}
        if self.responder is not None:
            self.responder(response)
        else:
            self._queue.put_nowait(json.dumps(response))

    async def close(self) -> None:
        self._queue.put_nowait(None)  # type: ignore[arg-type]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


async def test_ingest_and_reply_flow():
    agent = _make_agent()
    adapter = OneBotAdapter(
        config=QQOneBotConfig(ws_url="ws://fake"),
        agent=agent,  # type: ignore[arg-type]
    )
    adapter.register()
    ws = FakeWebSocket([], responder=adapter._dispatch_frame)
    adapter._ws = ws

    # 入站群消息
    parsed = parse_onebot_event(
        {"post_type": "message", "message_type": "group", "group_id": 42, "user_id": 7, "message": "你好"}
    )
    event = adapter.ingest(parsed)  # type: ignore[arg-type]
    assert event.platform == "qq_onebot"
    assert len(agent.queue) == 1

    # 出站：模拟 AgentCore 的回复分发（需先接入 mock ws）
    adapter._ws = ws
    await adapter._handle_reply(event, "嗨，我在")
    assert len(ws.sent) == 1
    frame = json.loads(ws.sent[0])
    assert frame["action"] == "send_group_msg"
    assert frame["params"] == {"group_id": 42, "message": "嗨，我在"}
    assert frame["echo"].startswith("edream-")


async def test_dispatch_resolves_pending_api_call():
    adapter = _make_adapter()
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    adapter._pending["edream-1"] = future
    adapter._dispatch_frame({"status": "ok", "retcode": 0, "echo": "edream-1"})
    assert await asyncio.wait_for(future, timeout=1) == {"status": "ok", "retcode": 0, "echo": "edream-1"}
    assert "edream-1" not in adapter._pending


async def test_connected_only_while_websocket_is_up():
    """断线后会在后台重连：接入在跑不等于可连接。"""
    adapter = _make_adapter(connect_factory=lambda: FakeWebSocket([]))
    assert adapter.connected is False
    await adapter.start()
    for _ in range(100):
        if adapter.connected:
            break
        await asyncio.sleep(0)
    assert adapter.running is True
    assert adapter.connected is True
    await adapter.stop()
    assert adapter.connected is False


async def test_heartbeat_event_ignored():
    adapter = _make_adapter()
    adapter._dispatch_frame({"post_type": "meta_event", "meta_event_type": "heartbeat", "interval": 5000})
    assert len(adapter._agent.queue) == 0  # type: ignore[attr-defined]


async def test_send_raises_when_not_connected():
    import pytest

    adapter = _make_adapter()
    with pytest.raises(RuntimeError):
        await adapter.send(ReplyTarget("private", "10001"), "hi")


async def test_recv_loop_ingests_events_and_ignores_bad_json():
    ws = FakeWebSocket(
        [
            "not-json{{{",
            json.dumps({"post_type": "meta_event", "meta_event_type": "heartbeat"}),
            json.dumps(
                {"post_type": "message", "message_type": "private", "user_id": 9, "message": "在吗"}
            ),
        ]
    )
    adapter = _make_adapter()
    adapter._running = True
    # recv 循环消费完 3 帧后队列为空会挂起，用 stop 触发收尾
    task = asyncio.create_task(adapter._recv_loop(ws))
    await asyncio.sleep(0.05)
    adapter._running = False
    await ws.close()
    try:
        await asyncio.wait_for(task, timeout=2)
    except asyncio.TimeoutError:
        task.cancel()
    assert len(adapter._agent.queue) == 1  # type: ignore[attr-defined]


async def test_send_roundtrip_via_mock_ws():
    agent = _make_agent()
    ws = FakeWebSocket([])
    adapter = OneBotAdapter(
        config=QQOneBotConfig(ws_url="ws://fake"),
        agent=agent,  # type: ignore[arg-type]
        connect_factory=lambda: ws,
    )
    adapter._ws = ws
    adapter._running = True
    recv_task = asyncio.create_task(adapter._recv_loop(ws))
    await adapter.send(ReplyTarget("private", "10001"), "晚安")
    assert len(ws.sent) == 1
    frame = json.loads(ws.sent[0])
    assert frame["action"] == "send_private_msg"
    adapter._running = False
    await ws.close()
    await asyncio.wait_for(recv_task, timeout=2)


async def test_start_stop_lifecycle_with_mock_ws():
    agent = _make_agent()
    ws = FakeWebSocket([])
    adapter = OneBotAdapter(
        config=QQOneBotConfig(ws_url="ws://fake", reconnect_interval=0.1),
        agent=agent,  # type: ignore[arg-type]
        connect_factory=lambda: ws,
    )
    await adapter.start()
    assert adapter._running
    assert adapter._session_task is not None
    await asyncio.sleep(0.05)
    await adapter.stop()
    assert not adapter._running
    assert adapter._session_task is None


async def test_non_object_frame_does_not_kill_the_connection():
    """合法 JSON 但不是对象的帧：忽略这一帧，后面的正常消息照常入队。"""
    import contextlib

    agent = _make_agent()
    adapter = OneBotAdapter(
        config=QQOneBotConfig(ws_url="ws://fake"),
        agent=agent,  # type: ignore[arg-type]
    )
    adapter.register()
    adapter._running = True  # 接收循环只在运行态下收帧
    event = {
        "post_type": "message",
        "message_type": "private",
        "user_id": 10001,
        "message": "你好",
    }
    ws = FakeWebSocket(["[1, 2, 3]", json.dumps(event)], responder=adapter._dispatch_frame)
    adapter._ws = ws

    task = asyncio.create_task(adapter._recv_loop(ws))
    for _ in range(100):
        if agent.queue.snapshot():
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    assert [item.content for item in agent.queue.snapshot()] == ["你好"]
