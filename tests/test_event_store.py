"""事件存储与证据链（0.7.1）。"""

from __future__ import annotations

from edream.config import AppConfig, EventsConfig, MemoryConfig, ReplyConfig
from edream.core import AgentCore, MessageEvent
from edream.core.event_store import EventStore, dedup_hash
from edream.llm import MockProvider
from edream.memory import HashingEmbedder, LongTermMemory


def _event(**kwargs) -> MessageEvent:
    payload = {
        "platform": "qq",
        "user_id": "u1",
        "content": "你好",
        "sender_name": "小明",
        "chat_type": "private",
    }
    payload.update(kwargs)
    return MessageEvent(**payload)


def test_record_returns_event_id_and_dedups_by_platform_event_id(tmp_path):
    store = EventStore(tmp_path / "mem.db")
    event = _event(platform_event_id="msg-1")

    first = store.record(event, principal_id="pr_1", space_id="g1")
    assert first is not None and first.startswith("ev-")
    assert store.record(event, principal_id="pr_1", space_id="g1") is None

    stored = store.get(first)
    assert stored is not None
    assert stored["platform_event_id"] == "msg-1"
    assert stored["processing_status"] == "received"
    assert stored["source_principal_id"] == "pr_1"
    assert stored["space_id"] == "g1"
    store.close()


def test_dedup_survives_restart(tmp_path):
    path = tmp_path / "mem.db"
    store = EventStore(path)
    event = _event(platform_event_id="msg-1")
    assert store.record(event) is not None
    store.close()

    rebooted = EventStore(path)
    assert rebooted.record(event) is None
    rebooted.close()


def test_record_falls_back_to_dedup_hash_without_platform_event_id(tmp_path):
    store = EventStore(tmp_path / "mem.db")
    event = _event(timestamp=1700000000.0)

    first = store.record(event)
    second = store.record(event)
    assert first is not None and second is None

    # 同一事件内容的哈希算法稳定，便于跨进程复算
    stored = store.get(first)
    assert stored is not None
    assert stored["dedup_hash"] == dedup_hash("qq", "", "", "u1", 1700000000.0, "你好")
    store.close()


def test_dedup_hash_distinguishes_space_and_source():
    base = dedup_hash("qq", "", "g1", "u1", 1.0, "hi")
    assert dedup_hash("qq", "", "g2", "u1", 1.0, "hi") != base
    assert dedup_hash("qq", "", "g1", "u2", 1.0, "hi") != base
    assert dedup_hash("qq", "", "g1", "u1", 1.0, "hello") != base


def test_content_truncated_to_512_chars(tmp_path):
    store = EventStore(tmp_path / "mem.db")
    event = _event(content="字" * 2000, platform_event_id="msg-big")
    event_id = store.record(event)
    assert event_id is not None
    stored = store.get(event_id)
    assert stored is not None and len(stored["content"]) == 512
    store.close()


def test_mark_processed_updates_status_and_rejects_unknown(tmp_path):
    store = EventStore(tmp_path / "mem.db")
    event_id = store.record(_event(platform_event_id="msg-1"))
    assert event_id is not None

    assert store.mark_processed(event_id, "processed") is True
    assert store.get(event_id)["processing_status"] == "processed"
    assert store.mark_processed(event_id, "skipped") is True
    assert store.mark_processed("ev-missing", "processed") is False
    try:
        store.mark_processed(event_id, "bogus")
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("非法状态应报错")
    store.close()


def test_prune_removes_expired_events_and_keeps_evidence(tmp_path):
    store = EventStore(tmp_path / "mem.db")
    old = _event(platform_event_id="msg-old")
    old_id = store.record(old)
    kept_id = store.record(_event(platform_event_id="msg-new"))
    assert old_id is not None and kept_id is not None
    # 把旧事件的时间改到 60 天前
    store._conn.execute(
        "UPDATE events SET received_at = received_at - 60 * 86400 WHERE event_id = ?",
        (old_id,),
    )
    store._conn.execute(
        "INSERT INTO memory_evidence "
        "(evidence_id, memory_id, event_id, evidence_type, evidence_strength, created_at) "
        "VALUES ('me-kept', 1, ?, 'quoted', 1.0, 0)",
        (old_id,),
    )
    store._conn.commit()

    assert store.prune(0) == 0  # 0 表示不清理
    assert store.prune(30) == 0  # 被证据引用的事件不删
    assert store.get(old_id) is not None

    keep_free = _event(platform_event_id="msg-free")
    free_id = store.record(keep_free)
    store._conn.execute(
        "UPDATE events SET received_at = received_at - 60 * 86400 WHERE event_id = ?",
        (free_id,),
    )
    store._conn.commit()
    assert store.prune(30) == 1
    assert store.get(free_id) is None
    store.close()


def test_event_store_failure_still_queues_message(tmp_path):
    class BrokenStore:
        def record(self, *args, **kwargs):
            raise RuntimeError("db locked")

    agent = _agent(tmp_path)
    agent.event_store = BrokenStore()  # type: ignore[assignment]
    event = _event(platform_event_id="msg-1")
    agent.submit(event)
    assert agent.queue.snapshot() == [event]


def test_duplicate_inbound_is_not_queued_twice(tmp_path):
    agent = _agent(tmp_path)
    event = _event(platform_event_id="msg-1")
    agent.submit(event)
    agent.submit(event)
    assert len(agent.queue.snapshot()) == 1


async def test_duplicate_inbound_decides_and_writes_memory_once(tmp_path):
    memory = LongTermMemory(tmp_path / "mem.db", embedder=HashingEmbedder())
    config = AppConfig(
        reply=ReplyConfig(segmented=False),
        memory=MemoryConfig(enabled=True, db_path=str(tmp_path / "mem.db")),
    )
    agent = AgentCore(config=config, llm=MockProvider(), memory=memory)
    calls: list[str] = []

    async def handler(event, reply):
        calls.append(reply)

    agent.register_reply_handler("qq", handler)
    event = _event(platform_event_id="msg-1")
    agent.submit(event)
    agent.submit(event)
    decision = await agent.run_once()
    assert decision is not None and decision.action == "reply"
    assert len(calls) == 1
    owner = agent._owner_of(_event())
    assert owner.startswith("pr_")
    assert memory.count(user_id=owner) == 2  # 用户消息 + 回复各一条

    # 第二轮队列为空：重复事件已被去重，不会再触发决策
    assert await agent.run_once() is None
    assert memory.count(user_id=owner) == 2


async def test_memory_evidence_links_memory_to_source_event(tmp_path):
    memory = LongTermMemory(tmp_path / "mem.db", embedder=HashingEmbedder())
    config = AppConfig(
        reply=ReplyConfig(segmented=False),
        memory=MemoryConfig(enabled=True, db_path=str(tmp_path / "mem.db")),
    )
    agent = AgentCore(config=config, llm=MockProvider(), memory=memory)

    async def handler(event, reply):
        pass

    agent.register_reply_handler("qq", handler)
    agent.submit(_event(platform_event_id="msg-1", content="我住在广州"))
    await agent.run_once()

    store = agent.event_store
    assert store is not None
    memories = memory.list(user_id=agent._owner_of(_event()))
    assert len(memories) == 2
    for item in memories:
        evidence = store.evidence_for(item.id)
        assert len(evidence) == 1
        assert evidence[0]["evidence_type"] == "quoted"
        assert evidence[0]["event_id"] == evidence[0]["event"]["event_id"]
        assert evidence[0]["event"]["platform_event_id"] == "msg-1"
        assert "我住在广州" in evidence[0]["event"]["content"]
    store.close()


async def test_persist_disabled_skips_event_store(tmp_path):
    agent = AgentCore(
        config=AppConfig(
            reply=ReplyConfig(segmented=False),
            memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")),
            events=EventsConfig(persist=False),
        ),
        llm=MockProvider(),
    )
    assert agent.event_store is None
    agent.submit(_event(platform_event_id="msg-1"))
    assert len(agent.queue.snapshot()) == 1


def _agent(tmp_path) -> AgentCore:
    return AgentCore(
        config=AppConfig(
            reply=ReplyConfig(segmented=False),
            memory=MemoryConfig(enabled=True, db_path=str(tmp_path / "mem.db")),
        ),
        llm=MockProvider(),
    )
