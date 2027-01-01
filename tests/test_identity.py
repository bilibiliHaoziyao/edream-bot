"""0.7.0 身份域 + 会话键平台命名空间：跨平台同 id 不碰撞、legacy 迁移、端到端归属隔离。"""

import sqlite3
import time

from edream.config import (
    AppConfig,
    ConversationConfig,
    CoreConfig,
    GroupConversationConfig,
    MemoryConfig,
    ReplyConfig,
)
from edream.core import AgentCore, MessageEvent
from edream.core.identity import Binding, IdentityStore
from edream.core.relation import ScoreDelta
from edream.llm import MockProvider
from edream.memory.migrations import LATEST_VERSION, run_migrations
from edream.memory.profile import UserProfileStore
from edream.memory.store import LongTermMemory

# 0.6.1 旧版建表语句（不含 schema_migrations / principal_id）
_OLD_MEMORIES = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    text TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}',
    vector BLOB NOT NULL,
    created_at REAL NOT NULL
);
"""
_OLD_PROFILES = """
CREATE TABLE IF NOT EXISTS user_profiles (
    user_id TEXT PRIMARY KEY,
    profile TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""


# ---------- IdentityStore：binding / principal ----------


def test_same_account_id_on_two_platforms_gets_two_principals():
    store = IdentityStore(":memory:")
    a = store.get_or_create_binding("qq_onebot", "qq_onebot", "10001")
    b = store.get_or_create_binding("qq_official", "qq_official", "10001")

    assert isinstance(a, Binding) and isinstance(b, Binding)
    assert a.binding_id != b.binding_id
    assert a.principal_id != b.principal_id
    # 平台列存类型、adapter_instance_id 存实例
    assert (a.platform, a.adapter_instance_id) == ("qq_onebot", "qq_onebot")
    assert (b.platform, b.adapter_instance_id) == ("qq_official", "qq_official")
    assert len(store.list_principals()) == 2
    assert len(store.list_bindings()) == 2
    store.close()


def test_same_platform_same_account_reuses_binding():
    store = IdentityStore(":memory:")
    first = store.get_or_create_binding("qq-1", "qq_onebot", "10001")
    again = store.get_or_create_binding("qq-1", "qq_onebot", "10001")

    assert again.binding_id == first.binding_id
    assert again.principal_id == first.principal_id
    assert len(store.list_principals()) == 1
    assert len(store.list_bindings()) == 1
    store.close()


def test_revoked_binding_creates_new_binding_and_principal_on_rejoin():
    store = IdentityStore(":memory:")
    old = store.get_or_create_binding("qq-1", "qq_onebot", "10001")
    revoked = store.revoke(old.binding_id)
    assert revoked is not None and revoked.status == "revoked"
    assert revoked.revoked_at is not None
    # 撤销后查不到有效 binding
    assert store.find_active_binding("qq-1", "qq_onebot", "10001") is None

    fresh = store.get_or_create_binding("qq-1", "qq_onebot", "10001")
    assert fresh.binding_id != old.binding_id
    assert fresh.principal_id != old.principal_id
    assert fresh.status == "active"
    # 旧 binding 保留为 revoked，不被复用
    kept = store.get_binding(old.binding_id)
    assert kept is not None and kept.status == "revoked"
    assert len(store.list_principals()) == 2
    store.close()


def test_bind_merge_and_space_membership():
    store = IdentityStore(":memory:")
    a = store.get_or_create_binding("qq_onebot", "qq_onebot", "10001")
    other = store.get_or_create_binding("qq_onebot", "qq_onebot", "10002")
    # bind 把 second binding 指向 first 的 principal（同平台不同账号确认是同一个人）
    bound = store.bind(other.binding_id, a.principal_id, verified_by="manual")
    assert bound.principal_id == a.principal_id
    assert bound.verified_at is not None
    assert store.resolve_principal(bound).principal_id == a.principal_id

    # 显式合并：other 的 binding 改指 primary，other 标记 merged
    c = store.get_or_create_binding("qq_official", "qq_official", "10003")
    merged = store.merge_principals(a.principal_id, c.principal_id)
    assert merged.principal_id == a.principal_id
    assert store.get_principal(c.principal_id).status == "merged"
    assert {b.binding_id for b in store.list_bindings(a.principal_id)} == {
        a.binding_id,
        other.binding_id,
        c.binding_id,
    }

    # Space + Membership：同群跨平台各自独立，join/leave/active 过滤
    space_a = store.get_or_create_space("qq_onebot", "qq_onebot", "555")
    space_b = store.get_or_create_space("qq_official", "qq_official", "555")
    assert space_a.space_id != space_b.space_id
    assert store.get_or_create_space("qq_onebot", "qq_onebot", "555").space_id == space_a.space_id
    assert store.get_space(space_a.space_id).external_space_id == "555"

    store.join_space(space_a.space_id, a.principal_id, "admin")
    store.join_space(space_a.space_id, other.principal_id)
    assert len(store.list_members(space_a.space_id)) == 2
    assert store.get_membership(space_a.space_id, a.principal_id).membership_role == "admin"

    left = store.leave_space(space_a.space_id, other.principal_id)
    assert left is not None and left.left_at is not None
    assert [m.principal_id for m in store.list_members(space_a.space_id)] == [a.principal_id]
    assert len(store.list_members(space_a.space_id, active_only=False)) == 2
    # 重新加入清掉离开时间
    rejoined = store.join_space(space_a.space_id, other.principal_id)
    assert rejoined.left_at is None
    store.close()


# ---------- legacy 迁移回填 ----------


def test_legacy_backfill_is_idempotent_and_keeps_memory_count(tmp_path):
    db = tmp_path / "memory.db"
    conn = sqlite3.connect(db)
    conn.executescript(_OLD_MEMORIES)
    conn.executescript(_OLD_PROFILES)
    conn.execute(
        "INSERT INTO memories (user_id, text, metadata, vector, created_at) VALUES (?, ?, ?, ?, ?)",
        ("alice", "旧记忆一", "{}", b"\x00\x00\x00\x00", 1.0),
    )
    conn.execute(
        "INSERT INTO memories (user_id, text, metadata, vector, created_at) VALUES (?, ?, ?, ?, ?)",
        ("__shared__", "共享记忆", "{}", b"\x00\x00\x00\x00", 2.0),
    )
    conn.execute(
        "INSERT INTO user_profiles (user_id, profile, updated_at) VALUES (?, ?, ?)",
        ("alice", '{"nickname": "小慕"}', 1.0),
    )
    conn.commit()
    before = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]

    assert run_migrations(conn) == LATEST_VERSION
    assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == before

    principals = {
        row[0]: (row[1], row[2], row[3])
        for row in conn.execute(
            "SELECT principal_id, principal_type, display_name, status FROM principals"
        )
    }
    shared_pid = principals["pr_legacy_system"][0]
    assert shared_pid == "system"
    assert principals["pr_legacy_system"][1] == "[legacy] shared/global"
    alice_pid = next(pid for pid in principals if pid != "pr_legacy_system")
    assert principals[alice_pid][0] == "person"
    assert principals[alice_pid][1].startswith("[legacy] ")
    assert "小慕" in principals[alice_pid][1]
    assert principals[alice_pid][2] == "active"

    bindings = conn.execute(
        "SELECT binding_id, principal_id, platform, adapter_instance_id, "
        "platform_account_id, status FROM identity_bindings"
    ).fetchall()
    assert len(bindings) == 1  # shared 共用 system principal，不建 binding
    assert bindings[0][1] == alice_pid
    assert bindings[0][2:5] == ("legacy", "legacy", "alice")
    assert bindings[0][5] == "legacy"

    backfilled = dict(
        conn.execute("SELECT text, principal_id FROM memories").fetchall()
    )
    assert backfilled["旧记忆一"] == alice_pid
    assert backfilled["共享记忆"] == "pr_legacy_system"
    profile_pid = conn.execute(
        "SELECT principal_id FROM user_profiles WHERE user_id = 'alice'"
    ).fetchone()[0]
    assert profile_pid == alice_pid

    # 再跑一次迁移：不新增任何行，principal / binding 主键稳定
    snapshot = (
        conn.execute("SELECT COUNT(*) FROM principals").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM identity_bindings").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0],
    )
    assert run_migrations(conn) == LATEST_VERSION
    assert (
        conn.execute("SELECT COUNT(*) FROM principals").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM identity_bindings").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0],
    ) == snapshot
    conn.close()

    # 之后 IdentityStore / 记忆库打开同一文件，legacy 数据仍可查
    store = IdentityStore(db)
    assert len(store.list_principals()) == 2
    assert store.find_active_binding("legacy", "legacy", "alice") is None  # legacy 不是 active
    memory = LongTermMemory(db)
    # 0.7.2：旧 memories 不导入新表（旧记忆视为干扰），新表为空但旧表数据仍在
    assert memory.count() == 0
    memory.close()
    store.close()


# ---------- 端到端：双平台同 user_id 入站互不干扰 ----------


def _make_namespaced_agent(tmp_path):
    db = tmp_path / "memory.db"
    config = AppConfig(
        memory=MemoryConfig(enabled=True, db_path=str(db)),
        core=CoreConfig(session_key_namespace=True),
        reply=ReplyConfig(segmented=False),
    )
    # 生产环境画像与记忆共用同一库文件（start.py），这里保持一致才能验证 principal_id 列
    profiles = UserProfileStore(db)
    agent = AgentCore(config=config, llm=MockProvider(), profiles=profiles)
    sent: list[tuple[str, str]] = []
    return agent, profiles, sent


async def test_two_platforms_same_user_id_are_isolated(tmp_path):
    agent, profiles, sent = _make_namespaced_agent(tmp_path)
    assert agent.identity is not None
    a = MessageEvent(
        "qq_onebot", "10001", "A平台消息", chat_type="private", platform_type="qq_onebot"
    )
    b = MessageEvent(
        "qq_official", "10001", "B平台消息", chat_type="private", platform_type="qq_official"
    )

    # 会话键带平台命名空间，不碰撞
    key_a = agent._key_for(a)
    key_b = agent._key_for(b)
    assert key_a == "p:qq_onebot:qq_onebot:10001"
    assert key_b == "p:qq_official:qq_official:10001"
    assert key_a != key_b

    # 同 user_id 不同平台 → 两个 principal；同平台重复解析复用缓存 / binding
    pid_a = agent._owner_of(a)
    pid_b = agent._owner_of(b)
    assert pid_a != pid_b
    assert pid_a.startswith("pr_") and pid_b.startswith("pr_")
    assert agent._owner_of(a) == pid_a

    async def handler_a(event, reply):
        sent.append((event.platform, reply))

    async def handler_b(event, reply):
        sent.append((event.platform, reply))

    agent.register_reply_handler("qq_onebot", handler_a)
    agent.register_reply_handler("qq_official", handler_b)

    agent.submit(a)
    agent.submit(b)
    decision = await agent.run_once()
    assert decision is not None and decision.action == "reply"
    assert {platform for platform, _ in sent} == {"qq_onebot", "qq_official"}

    # 短窗口会话互不串线
    assert set(agent.conversation_store.keys()) == {key_a, key_b}
    hist_a = agent.conversation_store.get_history(key_a)
    hist_b = agent.conversation_store.get_history(key_b)
    assert any("A平台消息" in m["content"] for m in hist_a)
    assert not any("B平台消息" in m["content"] for m in hist_a)
    assert any("B平台消息" in m["content"] for m in hist_b)
    assert not any("A平台消息" in m["content"] for m in hist_b)

    # 关系状态 / 画像归属：各自只累计各自的互动
    assert profiles.get(pid_a)["interactions"] == 1
    assert profiles.get(pid_b)["interactions"] == 1
    # 只给 A 提关系分，B 的关系状态不受影响
    agent.relation_engine.apply(
        pid_a,
        ScoreDelta(affinity_delta=20.0, trust_delta=20.0, reason="test", source="rule"),
        time.time(),
    )
    assert agent.relation_engine.get(pid_a).score > agent.relation_engine.get(pid_b).score

    # 记忆归属：各自只写各自 principal 名下
    memory = agent.memory
    assert memory is not None
    assert memory.count(user_id=pid_a) == 2
    assert memory.count(user_id=pid_b) == 2
    assert memory.count(user_id="10001") == 0  # 原始 user_id 不再作为归属键
    hits_a = await memory.search("A平台消息", user_id=pid_a, top_k=5)
    assert hits_a and all(hit.user_id == pid_a for hit in hits_a)

    # 运行时写入落到新表的归属列（不只是迁移回填）
    rows = memory._conn.execute(
        "SELECT DISTINCT source_principal_id, scope_id FROM memory_records"
    ).fetchall()
    assert set(rows) == {(pid_a, pid_a), (pid_b, pid_b)}
    prof_rows = profiles._conn.execute(
        "SELECT user_id, principal_id FROM user_profiles"
    ).fetchall()
    assert set(prof_rows) == {(pid_a, pid_a), (pid_b, pid_b)}

    await agent.stop()
    profiles.close()
    memory.close()
    agent.identity.close()


async def test_principal_id_not_written_for_unregistered_owner(tmp_path):
    """默认模式（开关关闭）：归属键是原始 user_id，不臆造 principal。"""
    db = tmp_path / "memory.db"
    memory = LongTermMemory(db)
    await memory.add("普通模式消息", user_id="10001")
    row = memory._conn.execute(
        "SELECT source_principal_id, scope_type, scope_id FROM memory_records "
        "WHERE source_principal_id = '10001'"
    ).fetchone()
    assert row == ("10001", "principal", "10001")
    assert memory._conn.execute("SELECT COUNT(*) FROM principals").fetchone()[0] == 0
    memory.close()

    profiles = UserProfileStore(db)
    profiles.increment_interaction("10001")
    assert profiles._conn.execute(
        "SELECT principal_id FROM user_profiles WHERE user_id = '10001'"
    ).fetchone()[0] is None
    profiles.close()


async def test_principal_id_written_for_registered_principal(tmp_path):
    """归属键能在 principals 表查到（含 legacy principal）时按 principal 落库。"""
    db = tmp_path / "memory.db"
    conn = sqlite3.connect(db)
    run_migrations(conn)
    conn.close()

    identity = IdentityStore(db)
    binding = identity.get_or_create_binding("qq_onebot", "qq_onebot", "20001")
    pid = binding.principal_id

    memory = LongTermMemory(db)
    await memory.add("身份模式消息", user_id=pid)
    row = memory._conn.execute(
        "SELECT source_principal_id, scope_id FROM memory_records "
        "WHERE source_principal_id = ?",
        (pid,),
    ).fetchone()
    assert row == (pid, pid)
    # 未登记的原始 user_id 仍按原样归属，不臆造 principal
    await memory.add("旧归属消息", user_id="20001")
    row = memory._conn.execute(
        "SELECT source_principal_id FROM memory_records WHERE source_principal_id = '20001'"
    ).fetchone()
    assert row == ("20001",)
    memory.close()

    profiles = UserProfileStore(db)
    profiles.increment_interaction(pid)
    assert profiles._conn.execute(
        "SELECT principal_id FROM user_profiles WHERE user_id = ?", (pid,)
    ).fetchone()[0] == pid
    profiles.close()
    identity.close()


def test_namespace_switch_off_keeps_old_keys_and_no_identity(tmp_path):
    config = AppConfig(
        memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "memory.db")),
        core=CoreConfig(session_key_namespace=False),
    )
    agent = AgentCore(config=config, llm=MockProvider())
    event = MessageEvent(
        "qq_onebot", "10001", "你好", chat_type="private", platform_type="qq_onebot"
    )

    assert agent.identity is None
    assert agent._key_for(event) == "private:10001"
    assert agent._owner_of(event) == "10001"
    # 默认关闭时不打开身份库文件
    assert not (tmp_path / "memory.db").exists()


def test_group_keys_namespaced_across_platforms(tmp_path):
    config = AppConfig(
        memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "memory.db")),
        core=CoreConfig(session_key_namespace=True),
        conversation=ConversationConfig(
            groups={"555": GroupConversationConfig(isolated=False, context_window=6)}
        ),
    )
    agent = AgentCore(config=config, llm=MockProvider())
    a = MessageEvent(
        "qq_onebot", "10001", "hi", group_id="555", chat_type="group",
        platform_type="qq_onebot", is_at=True,
    )
    b = MessageEvent(
        "qq_official", "10001", "hi", group_id="555", chat_type="group",
        platform_type="qq_official", is_at=True,
    )
    key_a = agent._key_for(a)
    key_b = agent._key_for(b)
    assert key_a == "g:qq_onebot:qq_onebot:555"
    assert key_b == "g:qq_official:qq_official:555"
    assert key_a != key_b
    assert agent.conversation_store.window_for(key_a) == 6
    assert agent.conversation_store.window_for(key_b) == 6
    assert agent._owner_of(a) != agent._owner_of(b)
    agent.identity.close()
