"""事件存储：入站事件落盘、去重与证据链查询（0.7.1）。

只记录需要追溯/恢复的事件：正文截断到 512 字，不存大媒体；去重键优先
``(platform, platform_event_id)``，平台没给事件 id 时回退 ``dedup_hash``。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from edream.memory.migrations import run_migrations

if TYPE_CHECKING:  # 避免 core -> memory -> core 的运行时循环导入
    from edream.core.events import MessageEvent

# 事件正文只留短文本，完整内容以平台侧为准
MAX_CONTENT_CHARS: int = 512
# 处理状态：received 入站 / processed 已决策 / failed 失败 / skipped 跳过
PROCESSING_STATUSES: tuple[str, ...] = ("received", "processed", "failed", "skipped")


def dedup_hash(
    platform: str,
    platform_event_id: str,
    space_id: str,
    source_principal_id: str,
    occurred_at: float,
    content: str,
) -> str:
    """稳定去重哈希：platform + 平台事件 id + space + source + occurred_at + 正文哈希。"""
    content_hash = hashlib.sha256((content or "").encode("utf-8")).hexdigest()
    raw = (
        f"{platform}|{platform_event_id}|{space_id}|{source_principal_id}"
        f"|{float(occurred_at):.6f}|{content_hash}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _new_event_id() -> str:
    return f"ev-{uuid.uuid4().hex}"


def _event_type_of(event: MessageEvent) -> str:
    if event.images or event.videos:
        return "media"
    return "message"


class EventStore:
    """SQLite 事件表：入站去重、处理状态回写、保留期清理与证据反查。"""

    def __init__(self, db_path: str | Path) -> None:
        self._path = Path(db_path).expanduser()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        run_migrations(self._conn)

    # ---------- 写入 ----------

    def record(
        self,
        event: MessageEvent,
        principal_id: str = "",
        space_id: str = "",
    ) -> str | None:
        """记录一条入站事件；新事件返回 ``ev-...``，去重命中返回 None。"""
        platform = str(event.platform or "")
        platform_event_id = str(getattr(event, "platform_event_id", "") or "")
        source = str(principal_id or event.user_id or "")
        occurred_at = float(event.timestamp)
        received_at = time.time()
        content = event.content or ""
        digest = dedup_hash(
            platform, platform_event_id, space_id, source, occurred_at, content
        )
        if platform_event_id:
            existing = self._conn.execute(
                "SELECT event_id FROM events WHERE platform = ? AND platform_event_id = ?",
                (platform, platform_event_id),
            ).fetchone()
        else:
            existing = self._conn.execute(
                "SELECT event_id FROM events WHERE dedup_hash = ?",
                (digest,),
            ).fetchone()
        if existing is not None:
            return None
        event_id = _new_event_id()
        metadata = {
            "sender_name": event.sender_name,
            "chat_type": event.chat_type or ("group" if event.group_id else "private"),
        }
        try:
            self._conn.execute(
                "INSERT INTO events "
                "(event_id, platform, platform_event_id, event_type, source_principal_id, "
                " participant_ids, space_id, occurred_at, received_at, content, "
                " content_reference, metadata, processing_status, dedup_hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, 'received', ?)",
                (
                    event_id,
                    platform,
                    platform_event_id,
                    _event_type_of(event),
                    source,
                    json.dumps([source] if source else [], ensure_ascii=False),
                    str(space_id or ""),
                    occurred_at,
                    received_at,
                    content[:MAX_CONTENT_CHARS],
                    json.dumps(metadata, ensure_ascii=False),
                    digest,
                ),
            )
            self._conn.commit()
        except sqlite3.IntegrityError:
            # 并发重复入库：唯一索引兜底，按去重命中处理
            self._conn.rollback()
            return None
        return event_id

    def mark_processed(self, event_id: str, status: str = "processed") -> bool:
        """更新处理状态；返回是否命中记录。"""
        if status not in PROCESSING_STATUSES:
            raise ValueError(f"非法的事件处理状态: {status!r}")
        if not event_id:
            return False
        cursor = self._conn.execute(
            "UPDATE events SET processing_status = ? WHERE event_id = ?",
            (status, event_id),
        )
        self._conn.commit()
        return bool(cursor.rowcount)

    # ---------- 清理与查询 ----------

    def prune(self, retention_days: int = 30) -> int:
        """删除超过保留期且未被记忆证据引用的事件；``retention_days <= 0`` 不清理。"""
        if retention_days <= 0:
            return 0
        cutoff = time.time() - float(retention_days) * 86400.0
        cursor = self._conn.execute(
            "DELETE FROM events WHERE received_at < ? "
            "AND event_id NOT IN (SELECT event_id FROM memory_evidence WHERE event_id IS NOT NULL)",
            (cutoff,),
        )
        self._conn.commit()
        return int(cursor.rowcount or 0)

    def get(self, event_id: str) -> dict | None:
        """按 event_id 取一条事件（含解析后的 metadata / participant_ids）。"""
        row = self._conn.execute(
            "SELECT event_id, platform, platform_event_id, event_type, source_principal_id, "
            "participant_ids, space_id, occurred_at, received_at, content, content_reference, "
            "metadata, processing_status, dedup_hash FROM events WHERE event_id = ?",
            (event_id,),
        ).fetchone()
        return self._row_to_dict(row) if row else None

    def evidence_for(self, memory_id: str | int) -> list[dict]:
        """按 memory_id 反查记忆证据（含来源事件摘要）。

        0.7.2 起 memory_id 是 ``mr_...`` 字符串；旧整型 id 仍按字符串匹配，兼容历史行。
        """
        target = str(memory_id)
        rows = self._conn.execute(
            "SELECT e.evidence_id, e.memory_id, e.event_id, e.evidence_type, "
            "e.evidence_strength, e.created_at, "
            "ev.platform, ev.platform_event_id, ev.event_type, ev.source_principal_id, "
            "ev.space_id, ev.occurred_at, ev.content "
            "FROM memory_evidence e LEFT JOIN events ev ON ev.event_id = e.event_id "
            "WHERE CAST(e.memory_id AS TEXT) = ? ORDER BY e.created_at, e.evidence_id",
            (target,),
        ).fetchall()
        return [
            {
                "evidence_id": row[0],
                "memory_id": str(row[1]),
                "event_id": row[2],
                "evidence_type": row[3],
                "evidence_strength": float(row[4]),
                "created_at": float(row[5]),
                "event": None
                if row[6] is None
                else {
                    "event_id": row[2],
                    "platform": row[6],
                    "platform_event_id": row[7],
                    "event_type": row[8],
                    "source_principal_id": row[9],
                    "space_id": row[10],
                    "occurred_at": float(row[11]),
                    "content": row[12],
                },
            }
            for row in rows
        ]

    @staticmethod
    def _row_to_dict(row: tuple) -> dict:
        return {
            "event_id": row[0],
            "platform": row[1],
            "platform_event_id": row[2],
            "event_type": row[3],
            "source_principal_id": row[4],
            "participant_ids": _load_json(row[5], []),
            "space_id": row[6],
            "occurred_at": float(row[7]),
            "received_at": float(row[8]),
            "content": row[9],
            "content_reference": row[10],
            "metadata": _load_json(row[11], {}),
            "processing_status": row[12],
            "dedup_hash": row[13],
        }

    def close(self) -> None:
        self._conn.close()


def _load_json(raw: object, default: object) -> object:
    try:
        data = json.loads(str(raw))
    except (TypeError, ValueError):
        return default
    return data if isinstance(data, type(default)) else default
