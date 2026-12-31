"""数据库迁移骨架：旧库升级、幂等、失败回滚。"""

import sqlite3

import pytest

from edream.memory.migrations import (
    LATEST_VERSION,
    MIGRATIONS,
    Migration,
    run_migrations,
)
from edream.memory.persona import PersonaStore
from edream.memory.profile import UserProfileStore
from edream.memory.store import LongTermMemory
from edream.plugins.feed_video.feed import FeedDedupStore

# 0.6.1 旧版：各存储自己 executescript 的建表语句（不含 schema_migrations）
_OLD_STORE = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    text TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}',
    vector BLOB NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memories_user ON memories(user_id);
CREATE INDEX IF NOT EXISTS idx_memories_created ON memories(created_at);
CREATE TABLE IF NOT EXISTS memory_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS memory_insights (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL
);
"""
_OLD_PROFILE = """
CREATE TABLE IF NOT EXISTS user_profiles (
    user_id TEXT PRIMARY KEY,
    profile TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""
_OLD_PERSONA = """
CREATE TABLE IF NOT EXISTS persona_state (
    key TEXT PRIMARY KEY,
    prompt TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""
_OLD_FEED = """
CREATE TABLE IF NOT EXISTS pushed_videos (
    bvid TEXT NOT NULL,
    user_id TEXT NOT NULL,
    pushed_at REAL NOT NULL,
    PRIMARY KEY (bvid, user_id)
);
CREATE TABLE IF NOT EXISTS feed_state (
    user_id TEXT PRIMARY KEY,
    last_push_at REAL NOT NULL DEFAULT 0
);
"""


def _build_old_db(path):
    """按 0.6.1 的建表方式造一份旧库，并写入少量行。"""
    conn = sqlite3.connect(path)
    conn.executescript(_OLD_STORE)
    conn.executescript(_OLD_PROFILE)
    conn.executescript(_OLD_PERSONA)
    conn.executescript(_OLD_FEED)
    conn.execute(
        "INSERT INTO memories (user_id, text, metadata, vector, created_at) VALUES (?, ?, ?, ?, ?)",
        ("alice", "旧记忆", "{}", b"\x00\x00\x00\x00", 1.0),
    )
    conn.execute(
        "INSERT INTO memory_meta (key, value) VALUES (?, ?)", ("version", "3")
    )
    conn.execute(
        "INSERT INTO user_profiles (user_id, profile, updated_at) VALUES (?, ?, ?)",
        ("alice", '{"nickname": "小慕"}', 1.0),
    )
    conn.execute(
        "INSERT INTO persona_state (key, prompt, updated_at) VALUES (?, ?, ?)",
        ("default", "旧人格", 1.0),
    )
    conn.execute(
        "INSERT INTO pushed_videos (bvid, user_id, pushed_at) VALUES (?, ?, ?)",
        ("BV1xx", "alice", 1.0),
    )
    conn.execute(
        "INSERT INTO feed_state (user_id, last_push_at) VALUES (?, ?)", ("alice", 1.0)
    )
    conn.commit()
    conn.close()


def _table_names(conn):
    return {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def _counts(conn):
    return {
        table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in (
            "memories",
            "memory_meta",
            "memory_insights",
            "user_profiles",
            "persona_state",
            "pushed_videos",
            "feed_state",
        )
    }


def test_old_db_upgrades_to_latest(tmp_path):
    db = tmp_path / "memory.db"
    _build_old_db(db)

    conn = sqlite3.connect(db)
    before = _counts(conn)
    version = run_migrations(conn)

    assert version == LATEST_VERSION
    assert conn.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION
    rows = conn.execute(
        "SELECT version, name FROM schema_migrations ORDER BY version"
    ).fetchall()
    assert rows == [(1, "baseline")]
    assert _counts(conn) == before
    assert _table_names(conn) == {
        "memories",
        "memory_meta",
        "memory_insights",
        "user_profiles",
        "persona_state",
        "pushed_videos",
        "feed_state",
        "schema_migrations",
    }
    conn.close()


def test_fresh_db_created_at_latest(tmp_path):
    db = tmp_path / "memory.db"
    conn = sqlite3.connect(db)
    version = run_migrations(conn)

    assert version == LATEST_VERSION
    assert conn.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION
    assert _table_names(conn) == {
        "memories",
        "memory_meta",
        "memory_insights",
        "user_profiles",
        "persona_state",
        "pushed_videos",
        "feed_state",
        "schema_migrations",
    }
    conn.close()


def test_run_migrations_is_idempotent(tmp_path):
    db = tmp_path / "memory.db"
    _build_old_db(db)

    conn = sqlite3.connect(db)
    assert run_migrations(conn) == LATEST_VERSION
    first = conn.execute(
        "SELECT version, name, applied_at FROM schema_migrations"
    ).fetchall()
    assert run_migrations(conn) == LATEST_VERSION
    again = conn.execute(
        "SELECT version, name, applied_at FROM schema_migrations"
    ).fetchall()
    assert again == first
    assert len(again) == len(MIGRATIONS)
    conn.close()


def test_migration_failure_rolls_back(tmp_path):
    db = tmp_path / "memory.db"
    conn = sqlite3.connect(db)
    assert run_migrations(conn) == LATEST_VERSION

    broken = MIGRATIONS + (
        Migration(
            version=LATEST_VERSION + 1,
            name="broken",
            steps=(
                "CREATE TABLE should_not_exist (id INTEGER PRIMARY KEY);",
                "INSERT INTO no_such_table VALUES (1);",
            ),
        ),
    )
    with pytest.raises(sqlite3.OperationalError):
        run_migrations(conn, migrations=broken)

    assert conn.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION
    assert "should_not_exist" not in _table_names(conn)
    versions = [
        row[0] for row in conn.execute("SELECT version FROM schema_migrations")
    ]
    assert versions == [1]
    conn.close()


def test_stores_share_version_on_same_db(tmp_path):
    db = tmp_path / "memory.db"
    _build_old_db(db)

    profile_store = UserProfileStore(db)
    persona_store = PersonaStore(db)
    feed_store = FeedDedupStore(db)
    memory_store = LongTermMemory(db)

    conn = sqlite3.connect(db)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == len(MIGRATIONS)
    conn.close()

    profile_store.close()
    persona_store.close()
    feed_store.close()
    memory_store.close()


def test_old_data_still_readable_after_upgrade(tmp_path):
    db = tmp_path / "memory.db"
    _build_old_db(db)

    profile_store = UserProfileStore(db)
    persona_store = PersonaStore(db)
    memory_store = LongTermMemory(db)

    assert profile_store.get("alice")["nickname"] == "小慕"
    assert persona_store.get() == "旧人格"
    assert memory_store.count() == 1
    assert memory_store.version() == 3  # memory_meta.version 属业务版本，迁移不动它

    profile_store.close()
    persona_store.close()
    memory_store.close()
