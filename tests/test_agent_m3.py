"""AgentCore M3：按会话分组决策、群共享单条回复与 B5 锚点去重、B4 兼容。"""

import asyncio

from edream.adapters.base import ParsedInbound, QQAdapter, ReplyTarget
from edream.config import (
    AppConfig,
    ConversationConfig,
    GroupConversationConfig,
    MemoryConfig,
    ReplyConfig,
)
from edream.core import AgentCore, MessageEvent
from edream.llm import LLMProvider, MockProvider
from edream.memory.profile import UserProfileStore


class FakeAdapter(QQAdapter):
    platform = "qq"

    def __init__(self, agent):
        super().__init__(agent)
        self.sent: list[tuple[ReplyTarget, str]] = []

    async def send(self, target: ReplyTarget, text: str) -> None:
        self.sent.append((target, text))

    async def start(self) -> None:
        self.register()

    async def stop(self) -> None:
        return None


def _make_agent(conversation=None):
    config = AppConfig(
        memory=MemoryConfig(enabled=False),
        conversation=conversation or ConversationConfig(),
        # 本文件按「一次决策一条消息」计数，分段规则见 test_reply_segments.py
        reply=ReplyConfig(segmented=False),
    )
    agent = AgentCore(config=config, llm=MockProvider())
    adapter = FakeAdapter(agent)
    adapter.register()
    return agent, adapter


async def test_private_sessions_are_isolated_in_one_heartbeat():
    agent, adapter = _make_agent()
    adapter.ingest(ParsedInbound("private", "u1", "u1", "A的猫", msg_id="m1"))
    adapter.ingest(ParsedInbound("private", "u2", "u2", "B的狗", msg_id="m2"))

    decision = await agent.run_once()
    assert decision is not None and decision.action == "reply"
    assert len(adapter.sent) == 2
    a_history = agent.history_for("private:u1")
    b_history = agent.history_for("private:u2")
    assert "A的猫" in a_history[0]["content"] and "B的狗" not in a_history[0]["content"]
    assert "B的狗" in b_history[0]["content"] and "A的猫" not in b_history[0]["content"]
    assert agent.conversation_store.size() == 2


async def test_shared_group_sends_once_with_earliest_anchor():
    config = ConversationConfig(
        groups={"555": GroupConversationConfig(isolated=False, context_window=10)}
    )
    agent, adapter = _make_agent(config)
    # 群里三条消息都点名了忆梦（唤醒门控默认只让被 @ 的消息进决策）
    e1 = adapter.ingest(ParsedInbound("group", "555", "u1", "第一条", msg_id="m1", is_at=True))
    e2 = adapter.ingest(ParsedInbound("group", "555", "u2", "第二条", msg_id="m2", is_at=True))
    e3 = adapter.ingest(ParsedInbound("group", "555", "u3", "第三条", msg_id="m3", is_at=True))
    # 锚点由 (timestamp, event_id) 决定，与队列顺序无关
    object.__setattr__(e1, "timestamp", 30.0)
    object.__setattr__(e2, "timestamp", 10.0)
    object.__setattr__(e3, "timestamp", 20.0)

    assert agent.history_for("group:555") == []
    await agent.run_once()
    assert len(adapter.sent) == 1
    target, _ = adapter.sent[0]
    assert target.chat_type == "group" and target.chat_id == "555" and target.msg_id == "m2"
    # 非锚点目标已清除，不会二次投递
    assert e1.event_id not in adapter._targets
    assert e3.event_id not in adapter._targets
    assert e2.event_id not in adapter._targets
    assert len(agent.history_for("group:555")) == 2


async def test_isolated_group_does_not_dedup_across_keys():
    config = ConversationConfig(
        groups={"456": GroupConversationConfig(isolated=True, context_window=10)}
    )
    agent, adapter = _make_agent(config)
    adapter.ingest(ParsedInbound("group", "456", "u1", "甲发言", msg_id="m1", is_at=True))
    adapter.ingest(ParsedInbound("group", "456", "u2", "乙发言", msg_id="m2", is_at=True))

    await agent.run_once()
    assert len(adapter.sent) == 2
    assert agent.conversation_store.keys() == ["group:456:u1", "group:456:u2"]


async def test_stop_waits_for_background_relation_scoring(tmp_path):
    class SlowProvider(LLMProvider):
        name = "slow"

        async def chat(self, messages, **kwargs):
            await asyncio.sleep(0.05)
            return '{"affinity_delta": 1.0, "trust_delta": 0.0, "reason": "不错"}'

    from edream.config import AppConfig, MemoryConfig

    config = AppConfig(memory=MemoryConfig(enabled=False))
    profiles = UserProfileStore(tmp_path / "profiles.db")
    agent = AgentCore(config=config, llm=SlowProvider(), profiles=profiles)

    async def handler(event, reply):
        return None

    agent.register_reply_handler("qq", handler)
    agent.submit(MessageEvent("qq", "u1", "今天很开心"))
    await agent.run_once()
    assert agent._bg_tasks  # 打分任务已挂起
    await agent.stop()
    assert not agent._bg_tasks
    assert profiles.get("u1")["last_scored_at"] > 0


async def test_b4_compat_mode_broadcast_and_reset():
    config = ConversationConfig(enabled=False)
    agent, adapter = _make_agent(config)
    adapter.ingest(ParsedInbound("private", "u1", "u1", "你好", msg_id="m1"))
    adapter.ingest(ParsedInbound("private", "u2", "u2", "在吗", msg_id="m2"))

    decision = await agent.run_once()
    assert decision is not None and decision.action == "reply"
    assert len(adapter.sent) == 2  # 兼容模式一条回复广播给该批所有事件
    assert agent.conversation_store.keys() == ["legacy:global"]
    assert len(agent.history) == 4
    agent.reset_memory()
    assert agent.history == []
    assert await agent.run_once() is None
