"""SQLite schema 版本与迁移骨架。

版本记录在 ``schema_migrations`` 表，并与 ``PRAGMA user_version`` 保持同步。
每个迁移版本包在单个事务里执行：全部步骤成功才写版本号，任一步失败整体回滚。
迁移只加不删；基准版（版本 1）用 ``CREATE TABLE IF NOT EXISTS`` 描述 0.6.1 的全部表，
旧库首次运行视为空迁移，只登记版本、不改数据。
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("edream.memory")

Step = str | Callable[[sqlite3.Connection], None]

# 与 conversation.py 的魔法值保持一致（此处不导入 core，避免存储层反向依赖）
_SHARED_UID = "__shared__"
_LEGACY_SESSION_KEY = "legacy:global"
# 旧库里属于「共享/全局」而非真实用户的标识，迁移时归到同一个 system principal
_SYSTEM_PRINCIPAL_ID = "pr_legacy_system"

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
    """一个 schema 版本；``steps`` 里的 SQL 字符串或可调用对象按顺序执行。

    ``backup_tag`` 非空时，应用该版本前先把整库备份为 ``<库文件>.pre-<tag>.bak``。
    """

    version: int
    name: str
    steps: Sequence[Step]
    down: Sequence[Step] | None = None
    backup_tag: str = ""


# 版本 2（身份域）：principals / identity_bindings / chat_spaces / space_memberships
_IDENTITY_DDL_SQL = """
CREATE TABLE IF NOT EXISTS principals (
    principal_id   TEXT PRIMARY KEY,
    principal_type TEXT NOT NULL DEFAULT 'person',
    display_name   TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'active',
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS identity_bindings (
    binding_id          TEXT PRIMARY KEY,
    principal_id        TEXT NOT NULL,
    platform            TEXT NOT NULL,
    adapter_instance_id TEXT NOT NULL,
    platform_account_id TEXT NOT NULL,
    verified_at         REAL,
    status              TEXT NOT NULL DEFAULT 'active',
    created_at          REAL NOT NULL,
    revoked_at          REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_binding_active
    ON identity_bindings(platform, adapter_instance_id, platform_account_id)
    WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_bindings_principal ON identity_bindings(principal_id);
CREATE TABLE IF NOT EXISTS chat_spaces (
    space_id            TEXT PRIMARY KEY,
    platform            TEXT NOT NULL,
    adapter_instance_id TEXT NOT NULL,
    external_space_id   TEXT NOT NULL,
    space_type          TEXT NOT NULL DEFAULT 'group',
    policy_id           TEXT,
    retention_policy    TEXT,
    created_at          REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_space
    ON chat_spaces(platform, adapter_instance_id, external_space_id);
CREATE TABLE IF NOT EXISTS space_memberships (
    space_id        TEXT NOT NULL,
    principal_id    TEXT NOT NULL,
    membership_role TEXT NOT NULL DEFAULT 'member',
    joined_at       REAL,
    left_at         REAL,
    PRIMARY KEY (space_id, principal_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_membership ON space_memberships(space_id, principal_id);
"""


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return row is not None


def _add_column_if_missing(
    conn: sqlite3.Connection, table: str, column: str, column_ddl: str
) -> None:
    """幂等加列：旧库可能只有部分表，缺表时直接跳过。"""
    if not _table_exists(conn, table):
        return
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column in columns:
        return
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column_ddl}")


def _add_identity_columns(conn: sqlite3.Connection) -> None:
    _add_column_if_missing(conn, "memories", "principal_id", "principal_id TEXT")
    _add_column_if_missing(conn, "user_profiles", "principal_id", "principal_id TEXT")
    # 唯一索引排除 system principal（共享/全局标识可能多行共用），其余 principal 一行对应一画像
    if _table_exists(conn, "user_profiles"):
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_user_profiles_principal "
            "ON user_profiles(principal_id) "
            f"WHERE principal_id IS NOT NULL AND principal_id <> '{_SYSTEM_PRINCIPAL_ID}'"
        )


def _legacy_principal_id(user_id: str) -> str:
    """旧 user_id 对应的 legacy principal 主键（确定性，保证迁移幂等）。"""
    if user_id in (_SHARED_UID, _LEGACY_SESSION_KEY):
        return _SYSTEM_PRINCIPAL_ID
    name = uuid.uuid5(uuid.NAMESPACE_URL, f"edream:legacy-principal:{user_id}").hex
    return f"pr_{name}"


def _legacy_binding_id(user_id: str) -> str:
    name = uuid.uuid5(uuid.NAMESPACE_URL, f"edream:legacy-binding:{user_id}").hex
    return f"ib_{name}"


def _legacy_nickname(conn: sqlite3.Connection, user_id: str) -> str:
    if not _table_exists(conn, "user_profiles"):
        return ""
    row = conn.execute(
        "SELECT profile FROM user_profiles WHERE user_id = ?", (user_id,)
    ).fetchone()
    if not row or not row[0]:
        return ""
    try:
        data = json.loads(row[0])
    except (TypeError, ValueError):
        return ""
    nickname = data.get("nickname") if isinstance(data, dict) else ""
    return str(nickname).strip() if nickname else ""


def _backfill_legacy_identity(conn: sqlite3.Connection) -> None:
    """把旧 user_id 归入 legacy principal 并回填两表 principal_id；幂等、不删旧列。

    - 普通旧 user_id：建 person principal（display_name 前缀 [legacy]）+ status='legacy' 的 binding；
    - ``__shared__`` / ``legacy:global``：共用 system principal，不建 binding；
    - 不自动合并不同平台账号；旧 user_id 列原样保留。
    """
    user_ids: set[str] = set()
    for table in ("memories", "user_profiles"):
        if _table_exists(conn, table):
            rows = conn.execute(
                f"SELECT DISTINCT user_id FROM {table} WHERE user_id IS NOT NULL AND user_id != ''"
            )
            user_ids.update(str(row[0]) for row in rows)
    if not user_ids:
        return
    now = time.time()
    if any(uid in (_SHARED_UID, _LEGACY_SESSION_KEY) for uid in user_ids):
        conn.execute(
            "INSERT OR IGNORE INTO principals "
            "(principal_id, principal_type, display_name, status, created_at, updated_at) "
            "VALUES (?, 'system', ?, 'active', ?, ?)",
            (_SYSTEM_PRINCIPAL_ID, "[legacy] shared/global", now, now),
        )
    for user_id in sorted(user_ids):
        if user_id in (_SHARED_UID, _LEGACY_SESSION_KEY):
            principal_id = _SYSTEM_PRINCIPAL_ID
        else:
            principal_id = _legacy_principal_id(user_id)
            display = _legacy_nickname(conn, user_id) or user_id
            conn.execute(
                "INSERT OR IGNORE INTO principals "
                "(principal_id, principal_type, display_name, status, created_at, updated_at) "
                "VALUES (?, 'person', ?, 'active', ?, ?)",
                (principal_id, f"[legacy] {display}", now, now),
            )
            conn.execute(
                "INSERT OR IGNORE INTO identity_bindings "
                "(binding_id, principal_id, platform, adapter_instance_id, "
                " platform_account_id, verified_at, status, created_at, revoked_at) "
                "VALUES (?, ?, 'legacy', 'legacy', ?, NULL, 'legacy', ?, NULL)",
                (_legacy_binding_id(user_id), principal_id, user_id, now),
            )
        for table in ("memories", "user_profiles"):
            if _table_exists(conn, table):
                conn.execute(
                    f"UPDATE {table} SET principal_id = ? "
                    "WHERE user_id = ? AND principal_id IS NULL",
                    (principal_id, user_id),
                )


# 版本 3（事件域）：events / memory_evidence（0.7.1）
_EVENTS_DDL_SQL = """
CREATE TABLE IF NOT EXISTS events (
    event_id            TEXT PRIMARY KEY,
    platform            TEXT NOT NULL DEFAULT '',
    platform_event_id   TEXT NOT NULL DEFAULT '',
    event_type          TEXT NOT NULL DEFAULT 'message',
    source_principal_id TEXT NOT NULL DEFAULT '',
    participant_ids     TEXT NOT NULL DEFAULT '[]',
    space_id            TEXT NOT NULL DEFAULT '',
    occurred_at         REAL NOT NULL,
    received_at         REAL NOT NULL,
    content             TEXT,
    content_reference   TEXT,
    metadata            TEXT NOT NULL DEFAULT '{}',
    processing_status   TEXT NOT NULL DEFAULT 'received',
    dedup_hash          TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_events_dedup
    ON events(platform, platform_event_id)
    WHERE platform_event_id != '';
CREATE UNIQUE INDEX IF NOT EXISTS ux_events_hash ON events(dedup_hash);
CREATE INDEX IF NOT EXISTS idx_events_space_time ON events(space_id, occurred_at);
CREATE TABLE IF NOT EXISTS memory_evidence (
    evidence_id       TEXT PRIMARY KEY,
    memory_id         INTEGER NOT NULL,
    event_id          TEXT,
    evidence_type     TEXT NOT NULL DEFAULT 'quoted',
    evidence_strength REAL NOT NULL DEFAULT 1.0,
    created_at        REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memory_evidence_memory ON memory_evidence(memory_id);
CREATE INDEX IF NOT EXISTS idx_memory_evidence_event ON memory_evidence(event_id);
"""


# 版本 4（记忆域）：memory_records / memory_subjects / memory_versions（0.7.2）
# 旧 memories 表保留但不读不写（不导入旧数据、不删除）
_MEMORY_RECORDS_DDL_SQL = """
CREATE TABLE IF NOT EXISTS memory_records (
    memory_id           TEXT PRIMARY KEY,
    memory_type         TEXT NOT NULL DEFAULT 'fact',
    content             TEXT NOT NULL,
    source_principal_id TEXT NOT NULL DEFAULT '',
    subject_ids         TEXT NOT NULL DEFAULT '[]',
    source_event_ids    TEXT NOT NULL DEFAULT '[]',
    scope_type          TEXT NOT NULL DEFAULT 'principal',
    scope_id            TEXT NOT NULL DEFAULT '',
    epistemic_status    TEXT NOT NULL DEFAULT 'SELF_REPORTED',
    confidence          REAL NOT NULL DEFAULT 0.5,
    sensitivity         TEXT NOT NULL DEFAULT 'private',
    importance          REAL NOT NULL DEFAULT 0.5,
    occurred_at         REAL,
    learned_at          REAL NOT NULL,
    valid_until         REAL,
    expires_at          REAL,
    status              TEXT NOT NULL DEFAULT 'active',
    created_at          REAL NOT NULL,
    updated_at          REAL NOT NULL,
    vector              BLOB NOT NULL,
    dim                 INTEGER NOT NULL DEFAULT 0,
    embedding_model     TEXT NOT NULL DEFAULT '',
    metadata            TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_mr_scope ON memory_records(scope_type, scope_id, status);
CREATE INDEX IF NOT EXISTS idx_mr_valid ON memory_records(valid_until);
CREATE INDEX IF NOT EXISTS idx_mr_expires ON memory_records(expires_at);
CREATE INDEX IF NOT EXISTS idx_mr_created ON memory_records(created_at);
CREATE INDEX IF NOT EXISTS idx_mr_source ON memory_records(source_principal_id);
CREATE TABLE IF NOT EXISTS memory_subjects (
    memory_id    TEXT NOT NULL,
    principal_id TEXT NOT NULL,
    PRIMARY KEY (memory_id, principal_id)
);
CREATE INDEX IF NOT EXISTS idx_ms_principal ON memory_subjects(principal_id);
CREATE TABLE IF NOT EXISTS memory_versions (
    version_id           TEXT PRIMARY KEY,
    memory_id            TEXT NOT NULL,
    change_type          TEXT NOT NULL,
    old_content          TEXT,
    new_content          TEXT,
    reason               TEXT,
    changed_at           REAL NOT NULL,
    actor_principal_id   TEXT
);
CREATE INDEX IF NOT EXISTS idx_mv_memory ON memory_versions(memory_id, changed_at);
"""


# 版本 5（观察域）：group_observations / memory_candidates（0.7.3）
# 观察表短期可过期，不是长期记忆；候选表默认 pending，需 Policy 审核后才写 memory_records
_OBSERVER_DDL_SQL = """
CREATE TABLE IF NOT EXISTS group_observations (
    obs_id       TEXT PRIMARY KEY,
    space_id     TEXT NOT NULL DEFAULT '',
    event_id     TEXT NOT NULL DEFAULT '',
    principal_id TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL DEFAULT '',
    summary      TEXT NOT NULL DEFAULT '',
    observed_at  REAL NOT NULL,
    expires_at   REAL NOT NULL,
    status       TEXT NOT NULL DEFAULT 'buffered'
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_go_hash ON group_observations(content_hash);
CREATE INDEX IF NOT EXISTS idx_go_expires ON group_observations(expires_at);
CREATE INDEX IF NOT EXISTS idx_go_space_time ON group_observations(space_id, observed_at);
CREATE TABLE IF NOT EXISTS memory_candidates (
    cand_id             TEXT PRIMARY KEY,
    obs_id              TEXT NOT NULL DEFAULT '',
    target_principal_id TEXT NOT NULL DEFAULT '',
    content             TEXT NOT NULL DEFAULT '',
    candidate_type      TEXT NOT NULL DEFAULT 'fact',
    epistemic_status    TEXT NOT NULL DEFAULT 'INFERRED',
    score               REAL NOT NULL DEFAULT 0.0,
    status              TEXT NOT NULL DEFAULT 'pending',
    created_at          REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mc_status ON memory_candidates(status, created_at);
CREATE INDEX IF NOT EXISTS idx_mc_obs ON memory_candidates(obs_id);
"""


# 版本 6（观察域）：group_observe_state —— 群观察运行时开关持久化（0.7.3.1）
# /observe off 关闭后重启不失效；默认无记录 = 跟随配置 observe_enabled
_OBSERVE_STATE_DDL_SQL = """
CREATE TABLE IF NOT EXISTS group_observe_state (
    space_id    TEXT PRIMARY KEY,
    observe_off INTEGER NOT NULL DEFAULT 0,
    updated_at  REAL NOT NULL,
    updated_by  TEXT NOT NULL DEFAULT ''
);
"""


MIGRATIONS: tuple[Migration, ...] = (
    Migration(version=1, name="baseline", steps=(_BASELINE_SQL,)),
    Migration(
        version=2,
        name="identity",
        steps=(
            _IDENTITY_DDL_SQL,
            _add_identity_columns,
            _backfill_legacy_identity,
        ),
        backup_tag="0.7.0",
    ),
    Migration(
        version=3,
        name="events",
        steps=(_EVENTS_DDL_SQL,),
    ),
    Migration(
        version=4,
        name="memory_records",
        steps=(_MEMORY_RECORDS_DDL_SQL,),
        backup_tag="0.7.2",
    ),
    Migration(
        version=5,
        name="passive_observer",
        steps=(_OBSERVER_DDL_SQL,),
        backup_tag="0.7.3",
    ),
    Migration(
        version=6,
        name="observe_state",
        steps=(_OBSERVE_STATE_DDL_SQL,),
        backup_tag="0.7.3.1",
    ),
    Migration(
        version=7,
        name="social_relations",
        backup_tag="0.7.4",
        steps=(
            """
CREATE TABLE relations (
    relation_id TEXT PRIMARY KEY,
    source_principal_id TEXT NOT NULL REFERENCES principals(principal_id),
    target_principal_id TEXT NOT NULL REFERENCES principals(principal_id),
    perspective_principal_id TEXT NOT NULL REFERENCES principals(principal_id),
    relation_type TEXT NOT NULL,
    confidence REAL NOT NULL CHECK(confidence BETWEEN 0 AND 1),
    valid_from REAL NOT NULL,
    valid_until REAL CHECK(valid_until > valid_from),
    space_id TEXT NOT NULL REFERENCES chat_spaces(space_id),
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','revoked')),
    CHECK(source_principal_id <> target_principal_id),
    CHECK(perspective_principal_id IN (source_principal_id, target_principal_id))
);
CREATE INDEX relations_scope ON relations(space_id, status, valid_from DESC);
CREATE TABLE relation_evidence (
    relation_id TEXT NOT NULL REFERENCES relations(relation_id),
    evidence_id TEXT NOT NULL,
    PRIMARY KEY (relation_id, evidence_id)
);
""",
        ),
    ),
    Migration(
        version=8,
        name="shared_experiences",
        backup_tag="0.7.4-v8",
        steps=(
            """
CREATE TABLE shared_experiences (
    experience_id TEXT PRIMARY KEY,
    space_id TEXT NOT NULL REFERENCES chat_spaces(space_id),
    title TEXT NOT NULL,
    occurred_at REAL NOT NULL CHECK(occurred_at > 0),
    valid_until REAL CHECK(valid_until > occurred_at),
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','revoked'))
);
CREATE INDEX experiences_scope ON shared_experiences(space_id, status, occurred_at DESC);
CREATE TABLE experience_participants (
    experience_id TEXT NOT NULL REFERENCES shared_experiences(experience_id),
    principal_id TEXT NOT NULL REFERENCES principals(principal_id),
    PRIMARY KEY (experience_id, principal_id)
);
CREATE TABLE experience_evidence (
    experience_id TEXT NOT NULL,
    principal_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    PRIMARY KEY (experience_id, principal_id),
    FOREIGN KEY (experience_id, principal_id) REFERENCES experience_participants(experience_id, principal_id)
);
""",
        ),
    ),
    Migration(
        version=9,
        name="sharing_grants",
        backup_tag="0.7.5",
        steps=(
            """
CREATE TABLE sharing_grants (
    grant_id TEXT PRIMARY KEY,
    grantor_principal_id TEXT NOT NULL,
    recipient_principal_id TEXT NOT NULL,
    memory_id TEXT NOT NULL REFERENCES memory_records(memory_id),
    category TEXT NOT NULL,
    purpose TEXT NOT NULL CHECK(purpose IN ('reply','proactive')),
    granted_at REAL NOT NULL,
    expires_at REAL NOT NULL CHECK(expires_at > granted_at),
    revoked_at REAL,
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','revoked')),
    CHECK(grantor_principal_id <> recipient_principal_id)
);
CREATE INDEX sharing_grants_lookup ON sharing_grants
    (grantor_principal_id, recipient_principal_id, memory_id, purpose, status, expires_at);
CREATE TABLE sharing_audit (
    audit_id TEXT PRIMARY KEY,
    grant_id TEXT NOT NULL,
    actor_principal_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('granted','revoked','denied')),
    reason TEXT NOT NULL,
    occurred_at REAL NOT NULL
);
""",
        ),
    ),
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


def _main_db_path(conn: sqlite3.Connection) -> str:
    """主库文件路径；内存库 / 临时库返回空串。"""
    for row in conn.execute("PRAGMA database_list").fetchall():
        if row[1] == "main":
            return str(row[2] or "")
    return ""


def _has_business_tables(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%' AND name <> 'schema_migrations' LIMIT 1"
    ).fetchone()
    return row is not None


def _backup_before_migration(conn: sqlite3.Connection, tag: str) -> str:
    """迁移前把整库备份为 ``<库文件>.pre-<tag>.bak``（已存在则保留最早那份，不覆盖）。

    调用方保证库里已有业务表（新建空库无需备份）；备份失败只告警不阻断迁移。
    """
    path = _main_db_path(conn)
    if not path:
        return ""
    target = Path(f"{path}.pre-{tag}.bak")
    if target.exists():
        return str(target)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        dest = sqlite3.connect(target)
        try:
            conn.backup(dest)
        finally:
            dest.close()
    except (sqlite3.Error, OSError):
        logger.warning("迁移前备份失败，继续执行迁移: %s", target, exc_info=True)
        return ""
    logger.info("迁移前已备份数据库: %s", target)
    return str(target)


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
    target = (
        max((m.version for m in migrations), default=0)
        if target is None
        else int(target)
    )
    has_existing_data = _has_business_tables(conn)
    conn.execute(_MIGRATIONS_TABLE_SQL)
    conn.commit()
    current = _current_version(conn)
    pending = [
        migration
        for migration in sorted(migrations, key=lambda m: m.version)
        if current < migration.version <= target
    ]
    for migration in pending:
        if migration.backup_tag and has_existing_data:
            _backup_before_migration(conn, migration.backup_tag)
        _apply_migration(conn, migration)
        logger.info("已应用数据库迁移 %d: %s", migration.version, migration.name)
    return _current_version(conn)


def resolve_principal_id(conn: sqlite3.Connection, owner: str) -> str | None:
    """运行时写 ``principal_id`` 列用：归属键本身是已登记的 principal 时返回它，否则 None。

    0.7.0 命名空间模式下归属键（owner）就是 principal_id；默认模式下归属键是原始平台
    账号，这里不臆造 principal（旧数据由 v2 迁移回填），返回 None 让列保持 NULL。
    """
    if not owner:
        return None
    row = conn.execute(
        "SELECT 1 FROM principals WHERE principal_id = ?", (owner,)
    ).fetchone()
    return owner if row else None
