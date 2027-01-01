from edream.config import AppConfig, MemoryConfig, ReplyConfig
from edream.core import AgentCore, MessageEvent
from edream.llm import MockProvider


def make_agent() -> AgentCore:
    # 本文件断言的是「一次决策一条消息」，分段规则见 test_reply_segments.py
    return AgentCore(config=AppConfig(reply=ReplyConfig(segmented=False)), llm=MockProvider())


async def test_run_once_replies_and_remembers():
    agent = make_agent()
    replies: list[str] = []

    async def handler(event, reply):
        replies.append(reply)

    agent.register_reply_handler("qq", handler)
    agent.submit(MessageEvent(platform="qq", user_id="u", content="你好"))
    decision = await agent.run_once()

    assert decision is not None and decision.action == "reply"
    assert len(replies) == 1
    roles = [m["role"] for m in agent.history]
    assert roles == ["user", "assistant"]


async def test_run_once_noop_on_empty_queue():
    agent = make_agent()
    assert await agent.run_once() is None
    assert agent.history == []


async def test_reply_dropped_without_handler():
    agent = make_agent()
    agent.submit(MessageEvent(platform="unknown_platform", user_id="u", content="hi"))
    decision = await agent.run_once()
    assert decision is not None and decision.action == "reply"
    assert agent.history == []  # 未送达不写入记忆


async def test_reset_memory():
    agent = make_agent()
    collected: list[tuple[object, str]] = []

    async def handler(event, reply):
        collected.append((event, reply))

    agent.register_reply_handler("qq", handler)
    agent.submit(MessageEvent(platform="qq", user_id="u", content="你好"))
    await agent.run_once()
    assert agent.history
    agent.reset_memory()
    assert agent.history == []


async def test_persona_update_changes_system_prompt():
    agent = make_agent()
    old_prompt = agent.decision_engine._system_prompt
    agent.set_persona_prompt("新的进阶人格")
    assert agent.decision_engine._system_prompt != old_prompt
    assert "新的进阶人格" in agent.decision_engine._system_prompt


async def test_memory_write_carries_evidence_event_ids(tmp_path):
    """记忆写入要把持久化事件 id 作为 evidence_event_ids 传给记忆库（0.7.1）。"""
    seen: list[list[str]] = []

    class RecordingMemory:
        async def search(self, *args, **kwargs):
            return []

        async def add(self, text, user_id, metadata=None, evidence_event_ids=None):
            seen.append(list(evidence_event_ids or []))

    config = AppConfig(
        reply=ReplyConfig(segmented=False),
        memory=MemoryConfig(enabled=True, db_path=str(tmp_path / "mem.db")),
    )
    agent = AgentCore(
        config=config,
        llm=MockProvider(),
        memory=RecordingMemory(),  # type: ignore[arg-type]
    )

    async def handler(event, reply):
        pass

    agent.register_reply_handler("qq", handler)
    agent.submit(MessageEvent(platform="qq", user_id="u1", content="你好", platform_event_id="msg-1"))
    decision = await agent.run_once()

    assert decision is not None and decision.action == "reply"
    assert len(seen) == 2  # 用户消息 + 回复各写一条
    store = agent.event_store
    assert store is not None
    for ids in seen:
        assert len(ids) == 1 and ids[0].startswith("ev-")
        stored = store.get(ids[0])
        assert stored is not None and stored["platform_event_id"] == "msg-1"
    store.close()
