"""SQLite schema 版本与迁移骨架。

版本记录在 ``schema_migrations`` 表，并与 ``PRAGMA user_version`` 保持同步。
每个迁移版本包在单个事务里执行：全部步骤成功才写版本号，任一步失败整体回滚。
迁移只加不删；基准版（版本 1）用 ``CREATE TABLE IF NOT EXISTS`` 描述 0.6.1 的全部表，
旧库首次运行视为空迁移，只登记版本、不改数据。
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

logger = logging.getLogger("edream.memory")

Step = str | Callable[[sqlite3.Connection], None]

_MIGRATIONS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    applied_at REAL NOT NULL
);
"""

# 版本 1（基准）：0.6.1 的全部表，与旧库 CREATE TABLE IF NOT EXISTS 完全一致
_BASELINE_SQL = """
CREATE TABLE IF NOT EXISTS memories (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    TEXT    NOT NULL,
    text       TEXT    NOT NULL,
    metadata   TEXT    NOT NULL DEFAULT '{}',
    vector     BLOB    NOT NULL,
    created_at REAL    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memories_user ON memories(user_id);
CREATE INDEX IF NOT EXISTS idx_memories_created ON memories(created_at);
CREATE TABLE IF NOT EXISTS memory_meta (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_insights (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    text       TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS user_profiles (
    user_id    TEXT PRIMARY KEY,
    profile    TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS persona_state (
    key        TEXT PRIMARY KEY,
    prompt     TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pushed_videos (
    bvid       TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    pushed_at  REAL NOT NULL,
    PRIMARY KEY (bvid, user_id)
);
CREATE TABLE IF NOT EXISTS feed_state (
    user_id      TEXT PRIMARY KEY,
    last_push_at REAL NOT NULL DEFAULT 0
);
"""


@dataclass(frozen=True)
class Migration:
    """一个 schema 版本；``steps`` 里的 SQL 字符串或可调用对象按顺序执行。"""

    version: int
    name: str
    steps: Sequence[Step]
    down: Sequence[Step] | None = None


MIGRATIONS: tuple[Migration, ...] = (
    Migration(version=1, name="baseline", steps=(_BASELINE_SQL,)),
)

LATEST_VERSION: int = max(migration.version for migration in MIGRATIONS)


def _current_version(conn: sqlite3.Connection) -> int:
    """当前版本：以 schema_migrations 最高版本为准，无记录时回退 PRAGMA user_version。"""
    row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
    recorded = int(row[0]) if row and row[0] is not None else 0
    if recorded:
        return recorded
    pragma = conn.execute("PRAGMA user_version").fetchone()
    return int(pragma[0]) if pragma else 0


def _execute_sql(conn: sqlite3.Connection, sql: str) -> None:
    """逐条执行 SQL（不用 executescript：它会隐式 COMMIT，破坏迁移事务）。"""
    buffer = ""
    for line in sql.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            statement = buffer.strip()
            buffer = ""
            if statement:
                conn.execute(statement)
    if buffer.strip():
        raise ValueError("迁移 SQL 存在未闭合的语句")


def _apply_steps(conn: sqlite3.Connection, steps: Sequence[Step]) -> None:
    for step in steps:
        if callable(step):
            step(conn)
        else:
            _execute_sql(conn, step)


def _apply_migration(conn: sqlite3.Connection, migration: Migration) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        _apply_steps(conn, migration.steps)
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
            (migration.version, migration.name, time.time()),
        )
        # PRAGMA 不支持参数绑定；version 来自内部 Migration 定义，已转为 int
        conn.execute(f"PRAGMA user_version = {int(migration.version)}")
        conn.commit()
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise


def run_migrations(
    conn: sqlite3.Connection,
    target: int | None = None,
    *,
    migrations: Sequence[Migration] = MIGRATIONS,
) -> int:
    """把连接上的库迁移到 ``target``（默认最新版），返回迁移后的版本号。

    幂等：已登记的版本不会重复执行；失败时该版本整体回滚且不写版本号。
    """
    target = max((m.version for m in migrations), default=0) if target is None else int(target)
    conn.execute(_MIGRATIONS_TABLE_SQL)
    conn.commit()
    current = _current_version(conn)
    pending = [
        migration
        for migration in sorted(migrations, key=lambda m: m.version)
        if current < migration.version <= target
    ]
    for migration in pending:
        _apply_migration(conn, migration)
        logger.info("已应用数据库迁移 %d: %s", migration.version, migration.name)
    return _current_version(conn)
