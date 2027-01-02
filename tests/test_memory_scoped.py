"""0.7.2 新表检索：作用域过滤、敏感度、群 / 私聊隔离、有效期与维度校验。"""

from __future__ import annotations

import sqlite3
import time

import pytest

from edream.core.access import AccessContext
from edream.core.events import MessageEvent
from edream.memory.embedder import HashingEmbedder
from edream.memory.store import (
    LongTermMemory,
    MemoryDimensionError,
    build_memory_metadata,
)


def _meta(user_id: str, name: str = "", group_id: str = "") -> dict:
    return build_memory_metadata(
        MessageEvent(
            "qq",
            user_id,
            "x",
            group_id=group_id,
            sender_name=name or user_id,
            chat_type="group" if group_id else "private",
        )
    )


def _private(user_id: str) -> AccessContext:
    return AccessContext(requester_principal_id=user_id, space_type="private", purpose="reply")


def _group(user_id: str, group_id: str) -> AccessContext:
    return AccessContext(
        requester_principal_id=user_id, space_id=group_id, space_type="group", purpose="reply"
    )


async def test_add_writes_new_table_only_and_old_table_stays_empty(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    memory_id = await store.add("我喜欢吃苹果", user_id="alice", metadata=_meta("alice", "甲"))
    assert isinstance(memory_id, str) and memory_id.startswith("mr_")
    rows = store._conn.execute(
        "SELECT source_principal_id, scope_type, scope_id, sensitivity, memory_type, "
        "epistemic_status, status, subject_ids, dim FROM memory_records"
    ).fetchall()
    assert rows == [("alice", "principal", "alice", "private", "fact", "SELF_REPORTED", "active", '["alice"]', 256)]
    subjects = store._conn.execute("SELECT principal_id FROM memory_subjects").fetchall()
    assert subjects == [("alice",)]
    assert store._conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 0
    assert store._conn.execute("SELECT COUNT(*) FROM memory_versions").fetchone()[0] == 0
    store.close()


async def test_group_memory_goes_to_space_scope_with_normal_sensitivity(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    await store.add("群里聊到天文", user_id="u1", metadata=_meta("u1", "小寒", group_id="G1"))
    row = store._conn.execute(
        "SELECT scope_type, scope_id, sensitivity, subject_ids FROM memory_records"
    ).fetchone()
    assert row == ("space", "G1", "normal", '["u1"]')
    store.close()


async def test_private_recall_only_own_memories(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    await store.add("我在北京工作", user_id="alice", metadata=_meta("alice", "甲"))
    await store.add("我在北京工作", user_id="bob", metadata=_meta("bob", "乙"))
    hits = await store.search_scoped(_private("alice"), "工作地点", limit=5)
    assert [hit.user_id for hit in hits] == ["alice"]
    assert await store.search_scoped(_private("carol"), "工作地点", limit=5) == []
    store.close()


async def test_group_recall_never_leaks_private_memories(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    await store.add("我的银行卡密码是 888888", user_id="u1", metadata=_meta("u1", "小寒"))
    await store.add(
        "我在群里说过喜欢天文", user_id="u1", metadata=_meta("u1", "小寒", group_id="G1")
    )
    await store.add(
        "我在别的群说过喜欢地理", user_id="u2", metadata=_meta("u2", "小明", group_id="G2")
    )
    hits = await store.search_scoped(_group("u1", "G1"), "密码 天文 地理", limit=5)
    assert [hit.text for hit in hits] == ["我在群里说过喜欢天文"]
    # 私聊只拿到自己的个人记忆
    private_hits = await store.search_scoped(_private("u1"), "密码 天文", limit=5)
    assert [hit.text for hit in private_hits] == ["我的银行卡密码是 888888"]
    store.close()


async def test_sensitive_only_returned_to_owner_in_private_reply(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    await store.add(
        "我的身份证号是 123",
        user_id="alice",
        metadata=_meta("alice", "甲"),
        sensitivity="sensitive",
    )
    own = await store.search_scoped(_private("alice"), "身份证", limit=5)
    assert len(own) == 1
    proactive = await store.search_scoped(
        AccessContext(
            requester_principal_id="alice", space_type="private", purpose="proactive"
        ),
        "身份证",
        limit=5,
    )
    assert proactive == []
    other = await store.search_scoped(_private("bob"), "身份证", limit=5)
    assert other == []
    store.close()


async def test_third_party_subject_blocks_private_but_not_space(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    await store.add(
        "alice 和 bob 一起旅行",
        user_id="alice",
        metadata=_meta("alice", "甲"),
        subject_ids=["alice", "bob"],
        sensitivity="normal",
    )
    assert await store.search_scoped(_private("alice"), "一起旅行", limit=5) == []
    assert await store.search_scoped(_group("alice", "G1"), "一起旅行", limit=5) == []
    # space 记忆对主体规则豁免
    await store.add(
        "群里提到 bob 在学日语",
        user_id="u1",
        metadata=_meta("u1", "小寒", group_id="G1"),
        subject_ids=["bob"],
    )
    hits = await store.search_scoped(_group("u1", "G1"), "日语", limit=5)
    assert [hit.text for hit in hits] == ["群里提到 bob 在学日语"]
    store.close()


async def test_expired_and_invalid_memories_are_filtered(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    now = time.time()
    await store.add("已经过期的记忆", user_id="alice", metadata=_meta("alice", "甲"), expires_at=now - 10)
    await store.add("已经失效的记忆", user_id="alice", metadata=_meta("alice", "甲"), valid_until=now - 10)
    await store.add("仍然有效的记忆", user_id="alice", metadata=_meta("alice", "甲"), expires_at=now + 600)
    hits = await store.search_scoped(_private("alice"), "记忆", limit=10)
    assert [hit.text for hit in hits] == ["仍然有效的记忆"]
    store.close()


async def test_inactive_status_is_filtered(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    memory_id = await store.add("已被软删除的记忆", user_id="alice", metadata=_meta("alice", "甲"))
    store._conn.execute(
        "UPDATE memory_records SET status = 'deleted' WHERE memory_id = ?", (memory_id,)
    )
    store._conn.commit()
    assert await store.search_scoped(_private("alice"), "记忆", limit=5) == []
    store.close()


async def test_global_scope_visible_in_both_private_and_group(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    memory_id = await store.add(
        "公共知识：地球是圆的",
        user_id="system",
        metadata=_meta("system", "system"),
        subject_ids=[],
    )
    store._conn.execute(
        "UPDATE memory_records SET scope_type = 'global', scope_id = '', sensitivity = 'normal' "
        "WHERE memory_id = ?",
        (memory_id,),
    )
    store._conn.commit()
    assert len(await store.search_scoped(_private("alice"), "地球", limit=5)) == 1
    assert len(await store.search_scoped(_group("alice", "G1"), "地球", limit=5)) == 1
    store.close()


async def test_space_private_memory_not_returned_to_group_members(tmp_path):
    """群空间里标成 private 的记忆，同群成员检索也拿不到（0.7.3.1 权限补强）。"""
    store = LongTermMemory(tmp_path / "mem.db")
    await store.add(
        "我在群里私下说过一件事",
        user_id="alice",
        metadata=_meta("alice", "甲", group_id="G1"),
        sensitivity="private",
    )
    await store.add(
        "群里公开聊到的天文",
        user_id="alice",
        metadata=_meta("alice", "甲", group_id="G1"),
        scope_type="space",
        scope_id="G1",
        sensitivity="normal",
    )
    hits = await store.search_scoped(_group("bob", "G1"), "私下 天文", limit=5)
    assert [hit.text for hit in hits] == ["群里公开聊到的天文"]
    # 写这条 private 记忆的本人，在群里也拿不到别人空间里标 private 的记录
    hits_owner = await store.search_scoped(_group("alice", "G1"), "私下 天文", limit=5)
    assert [hit.text for hit in hits_owner] == ["群里公开聊到的天文"]
    store.close()


async def test_audience_blocks_principal_memory_in_shared_context(tmp_path):
    """还有别的听众时，个人作用域记忆不被检索出来（与策略 audience_restricted 对齐）。"""
    store = LongTermMemory(tmp_path / "mem.db")
    await store.add("alice 的个人秘密", user_id="alice", metadata=_meta("alice", "甲"))
    await store.add(
        "群里公开的天文话题",
        user_id="alice",
        metadata=_meta("alice", "甲", group_id="G1"),
        scope_type="space",
        scope_id="G1",
        sensitivity="normal",
    )
    ctx = AccessContext(
        requester_principal_id="alice",
        space_id="G1",
        space_type="group",
        audience_principal_ids=("bob",),
        purpose="reply",
    )
    hits = await store.search_scoped(ctx, "秘密 天文", limit=5)
    assert [hit.text for hit in hits] == ["群里公开的天文话题"]
    store.close()


async def test_epistemic_and_confidence_written_from_add_kwargs(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    await store.add(
        "候选审核通过的记忆",
        user_id="alice",
        metadata=_meta("alice", "甲"),
        epistemic_status="SELF_REPORTED",
        confidence=0.9,
    )
    row = store._conn.execute(
        "SELECT epistemic_status, confidence FROM memory_records"
    ).fetchone()
    assert row == ("SELF_REPORTED", 0.9)
    store.close()


async def test_embedder_dimension_change_disables_scoped_search(tmp_path):
    path = tmp_path / "mem.db"
    store = LongTermMemory(path)
    await store.add("旧嵌入器写的记忆", user_id="alice", metadata=_meta("alice", "甲"))
    store.close()

    switched = LongTermMemory(path, embedder=HashingEmbedder(dim=64))
    with pytest.raises(MemoryDimensionError):
        await switched.add("新嵌入器写的记忆", user_id="alice", metadata=_meta("alice", "甲"))
    assert await switched.search_scoped(_private("alice"), "记忆", limit=5) == []
    switched.close()


def test_migration_creates_backup_and_keeps_old_table(tmp_path):
    """v4 迁移对已有业务库做备份，旧 memories 表数据原样保留。"""
    db = tmp_path / "memory.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            text TEXT NOT NULL,
            metadata TEXT NOT NULL DEFAULT '{}',
            vector BLOB NOT NULL,
            created_at REAL NOT NULL
        );
        INSERT INTO memories (user_id, text, metadata, vector, created_at)
        VALUES ('alice', '旧记忆', '{}', x'00000000', 1.0);
        """
    )
    conn.commit()
    conn.close()

    store = LongTermMemory(db)
    try:
        assert store.count() == 0
        assert store._conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 1
        assert (tmp_path / "memory.db.pre-0.7.2.bak").exists()
    finally:
        store.close()


def test_prefilter_default_on_and_hot_reloadable():
    from edream.config import AppConfig, MemoryConfig

    assert MemoryConfig().prefilter is True
    config = AppConfig()
    result = config.apply_runtime_patch({"memory": {"prefilter": False}})
    assert "memory.prefilter" in result.reloaded
    assert result.restart_required == []
    assert config.memory.prefilter is False


async def test_prefilter_off_still_blocks_cross_user_private_recall(tmp_path):
    """回退旧路径时私聊跨用户召回也不能恢复：只能拿到自己的记忆。"""
    from edream.config import AppConfig, MemoryConfig
    from edream.core import AgentCore
    from edream.llm import MockProvider

    store = LongTermMemory(tmp_path / "mem.db")
    agent = AgentCore(
        config=AppConfig(memory=MemoryConfig(db_path=str(tmp_path / "mem.db"), prefilter=False)),
        llm=MockProvider(),
        memory=store,
    )
    alice_owner = agent._owner_of(MessageEvent("qq", "alice", "x"))
    bob_owner = agent._owner_of(MessageEvent("qq", "bob", "x"))
    await store.add("alice 的秘密", user_id=alice_owner, metadata=_meta(alice_owner, "甲"))
    await store.add("bob 的秘密", user_id=bob_owner, metadata=_meta(bob_owner, "乙"))
    private_hits = await agent._recall_grouped([MessageEvent("qq", "alice", "秘密")], "private:alice")
    assert [hit.user_id for hit in private_hits] == [alice_owner]
    assert all("bob" not in hit.text for hit in private_hits)
    store.close()


async def test_prefilter_off_group_recall_stays_in_group(tmp_path):
    from edream.config import AppConfig, MemoryConfig
    from edream.core import AgentCore
    from edream.llm import MockProvider

    store = LongTermMemory(tmp_path / "mem.db")
    agent = AgentCore(
        config=AppConfig(memory=MemoryConfig(db_path=str(tmp_path / "mem.db"), prefilter=False)),
        llm=MockProvider(),
        memory=store,
    )
    u1 = agent._owner_of(MessageEvent("qq", "u1", "x"))
    u2 = agent._owner_of(MessageEvent("qq", "u2", "x"))
    g1 = agent._space_key_for(MessageEvent("qq", "u1", "x", group_id="G1", chat_type="group"))
    g2 = agent._space_key_for(MessageEvent("qq", "u2", "x", group_id="G2", chat_type="group"))
    await store.add("私聊秘密", user_id=u1, metadata=_meta(u1, "小寒"))
    await store.add("G1 群聊记忆", user_id=u1, metadata=_meta(u1, "小寒", group_id=g1))
    await store.add("G2 群聊记忆", user_id=u2, metadata=_meta(u2, "小明", group_id=g2))
    hits = await agent._recall_grouped(
        [MessageEvent("qq", "u1", "秘密 群聊记忆", group_id="G1", chat_type="group")], "group:G1"
    )
    assert [hit.text for hit in hits] == ["G1 群聊记忆"]
    store.close()
