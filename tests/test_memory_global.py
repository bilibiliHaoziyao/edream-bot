"""记忆层：全局召回与来源、过滤语义保留、超限降级计数、metadata 边界。"""

import logging

import pytest

from edream.core.events import MessageEvent
from edream.memory.store import LongTermMemory, build_memory_metadata


def _metadata(user_id: str, name: str, group_id: str = "") -> dict:
    return build_memory_metadata(
        MessageEvent("qq", user_id, "x", group_id=group_id, sender_name=name, chat_type="group" if group_id else "private")
    )


async def test_search_global_hits_carry_source(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    await store.add("小明说他喜欢天文摄影", user_id="u2", metadata=_metadata("u2", "小明"))
    await store.add("我喜欢吃苹果", user_id="u1", metadata=_metadata("u1", "小寒"))

    hits = await store.search_global("天文摄影", top_k=3)
    assert hits and "天文摄影" in hits[0].text
    assert hits[0].user_id == "u2"
    assert hits[0].sender_name == "小明"
    assert hits[0].metadata["schema_version"] == 1
    assert store.recall_p95_ms() >= 0  # 只报 P95 埋点


async def test_search_keeps_user_filter_semantics(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    await store.add("我在北京工作", user_id="alice", metadata=_metadata("alice", "甲"))
    await store.add("我在上海工作", user_id="bob", metadata=_metadata("bob", "乙"))

    alice = await store.search("工作地点", user_id="alice", top_k=5)
    assert len(alice) == 1 and alice[0].user_id == "alice"
    assert "上海" not in alice[0].text
    assert await store.search("工作地点", user_id="nobody", top_k=3) == []
    # 余弦路径同样回填 user_id / sender_name
    assert alice[0].sender_name == "甲"


async def test_search_global_argument_validation(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    assert await store.search_global("  ", top_k=3) == []
    assert await store.search_global("x", top_k=0) == []
    with pytest.raises(ValueError, match="max_rows 必须大于 0"):
        await store.search_global("x", max_rows=0)
    with pytest.raises(ValueError, match="window_days 必须大于 0"):
        await store.search_global("x", window_days=0)


async def test_search_global_truncation_logs_counts(tmp_path, caplog):
    store = LongTermMemory(tmp_path / "mem.db")
    for i in range(5):
        await store.add(f"第{i}条关于月亮的记忆", user_id=f"u{i}", metadata=_metadata(f"u{i}", f"用户{i}"))
    with caplog.at_level(logging.WARNING, logger="edream.memory"):
        hits = await store.search_global("月亮", top_k=3, max_rows=2, window_days=90)
    assert len(hits) == 2
    assert any("global recall truncated: scanned=5, kept=2" in rec.getMessage() for rec in caplog.records)


async def test_metadata_boundary_validation(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    with pytest.raises(ValueError, match="memory.metadata 缺少: sender_name"):
        await store.add("x", user_id="u1", metadata={"user_id": "u1", "chat_type": "private", "group_id": ""})
    with pytest.raises(ValueError, match="schema_version"):
        await store.add("x", user_id="u1", metadata={**_metadata("u1", "甲"), "schema_version": 1})
    # B4：M2 旧 metadata 归一为 schema_version=0
    await store.add("旧记忆", user_id="u1", metadata={"type": "user_message"})
    hits = await store.search("旧记忆", "u1")
    assert hits[0].metadata["schema_version"] == 0
    assert hits[0].sender_name == ""


async def test_group_recall_excludes_private_memories(tmp_path):
    """群会话只认本群产生的记忆：私聊里说的话不能被带进群聊回复（群友都看得见）。"""
    from edream.config import AppConfig, MemoryConfig
    from edream.core import AgentCore
    from edream.llm import MockProvider

    store = LongTermMemory(tmp_path / "mem.db")
    agent = AgentCore(
        config=AppConfig(memory=MemoryConfig(db_path=str(tmp_path / "mem.db"))),
        llm=MockProvider(),
        memory=store,
    )
    u1 = agent._owner_of(MessageEvent("qq", "u1", "x"))
    u2 = agent._owner_of(MessageEvent("qq", "u2", "x"))
    g1 = agent._space_key_for(MessageEvent("qq", "u1", "x", group_id="G1", chat_type="group"))
    g2 = agent._space_key_for(MessageEvent("qq", "u2", "x", group_id="G2", chat_type="group"))
    await store.add("我的银行卡密码是 888888", user_id=u1, metadata=_metadata(u1, "小寒"))
    await store.add(
        "我在群里说过喜欢天文", user_id=u1, metadata=_metadata(u1, "小寒", group_id=g1)
    )
    await store.add(
        "我在别的群说过喜欢地理", user_id=u2, metadata=_metadata(u2, "小明", group_id=g2)
    )

    group_events = [MessageEvent("qq", "u1", "密码是多少", group_id="G1", chat_type="group")]
    hits = await agent._recall_grouped(group_events, "group:G1")
    assert [hit.text for hit in hits] == ["我在群里说过喜欢天文"]

    private_hits = await agent._recall_grouped([MessageEvent("qq", "u1", "密码是多少")], "private:u1")
    assert any("888888" in hit.text for hit in private_hits)
