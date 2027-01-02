"""长期记忆：SQLite 落盘 + 向量检索。

0.7.2 起所有读写都走新表 ``memory_records``（+ ``memory_subjects`` / ``memory_evidence``），
旧 ``memories`` 表保留在库里但不再读、不再写，只作回滚冗余。

- ``search_scoped``：按 ``AccessContext`` 在候选层先过滤作用域 / 敏感度 / 有效期，再打分。
- ``search`` / ``search_global``：旧路径，仅保留兼容（DEPRECATED），新代码不要再用。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import sqlite3
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from edream.memory.embedder import Embedder, HashingEmbedder
from edream.memory.migrations import run_migrations

if TYPE_CHECKING:  # 避免 core -> memory -> core 的运行时循环导入
    from edream.core.access import AccessContext
    from edream.core.events import MessageEvent

logger = logging.getLogger("edream.memory")

MAX_GLOBAL_SCAN_ROWS: int = 50_000
WARN_GLOBAL_SCAN_ROWS: int = 20_000
DEFAULT_RECALL_WINDOW_DAYS: int = 90
# 单条记忆的正文上限：超长文本截断后再嵌入，避免一条消息把向量化和上下文撑爆
MAX_MEMORY_TEXT_CHARS: int = 4000

_VERSION_KEY = "version"
# 反思要点累计上限：常驻 system prompt，太多会挤占上下文
MAX_INSIGHTS = 100

_METADATA_FIELDS = ("sender_name", "chat_type", "group_id")

# 检索用的完整列（16 列）：前 6 列与旧格式兼容，其余为访问策略字段
_RECORD_COLUMNS = (
    "memory_id, content, metadata, vector, created_at, source_principal_id, "
    "scope_type, scope_id, sensitivity, subject_ids, status, expires_at, valid_until, "
    "memory_type, epistemic_status, confidence"
)
# 管理侧列表 / 详情用的 5 列（与旧 _admin_hit 行格式一致）
_ADMIN_COLUMNS = "memory_id, content, metadata, created_at, source_principal_id"


def same_group_hits(hits: list[MemoryHit], group_id: str) -> list[MemoryHit]:
    """只保留本群产生的记忆。

    群里的回复所有人都看得见：私聊里说过的话（哪怕是锚点本人的）一旦被带进群聊，
    就等于把私聊内容群发。共享群与按人隔离的群会话都适用。
    """
    return [
        hit
        for hit in hits
        if hit.metadata.get("chat_type") == "group"
        and str(hit.metadata.get("group_id") or "") == group_id
    ]


class MemoryDimensionError(RuntimeError):
    """记忆库里的向量维度与当前嵌入器不一致：检索与写入都已停用，等用户处理。"""


@dataclass(frozen=True)
class MemoryHit:
    """一条检索命中的长期记忆（两条召回路径都填 user_id / sender_name）。

    ``id`` 即 ``memory_id``（``mr_...`` 字符串），``memory_id`` 属性作为别名供访问策略读取。
    """

    text: str
    score: float
    metadata: dict = field(default_factory=dict)
    created_at: float = 0.0
    user_id: str = ""
    sender_name: str = ""
    id: str = ""
    memory_type: str = "fact"
    source_principal_id: str = ""
    subject_ids: tuple[str, ...] = ()
    scope_type: str = "principal"
    scope_id: str = ""
    epistemic_status: str = "SELF_REPORTED"
    confidence: float = 0.5
    sensitivity: str = "private"
    status: str = "active"
    expires_at: float | None = None
    valid_until: float | None = None

    @property
    def memory_id(self) -> str:
        return str(self.id or "")


def build_memory_metadata(
    event: MessageEvent, memory_type: str = "user_message"
) -> dict:
    """从事件生成完整来源 metadata；memory_type 只能是三种既定类型。"""
    if memory_type not in ("user_message", "assistant_reply", "proactive"):
        raise ValueError(f"非法的记忆类型: {memory_type!r}")
    return {
        "user_id": event.user_id,
        "sender_name": event.sender_name,
        "chat_type": event.chat_type or "private",
        "group_id": event.group_id,
        "type": memory_type,
    }


def _prepare_metadata(metadata: dict | None, user_id: str) -> dict:
    """入站边界校验：metadata=None 归一为 legacy 版本；否则四个字段必须齐全。"""
    if metadata is None:
        return {
            "sender_name": "",
            "chat_type": "private",
            "group_id": "",
            "schema_version": 0,
        }
    if "schema_version" in metadata:
        raise ValueError("memory.metadata.schema_version 由 store 写入，调用方不得传")
    # B4 兼容：M2 只有 type/platform/event_id 的旧 metadata 按 legacy 版本归一；
    # 一旦出现任一新版身份字段，则四个字段必须齐全。
    new_style = any(name in metadata for name in ("user_id", *_METADATA_FIELDS))
    if not new_style:
        legacy = dict(metadata)
        legacy.update(
            {
                "sender_name": "",
                "chat_type": "private",
                "group_id": "",
                "schema_version": 0,
            }
        )
        return legacy
    for name in ("user_id", *_METADATA_FIELDS):
        if name not in metadata:
            raise ValueError(f"memory.metadata 缺少: {name}")
        if not isinstance(metadata[name], str):
            raise ValueError(f"memory.metadata.{name} 必须是 str")  # noqa: TRY004 — 保持元数据校验统一抛出 ValueError
    if metadata["user_id"] != user_id:
        raise ValueError("memory.metadata.user_id 与归属 user_id 不一致")
    if metadata["chat_type"] not in ("private", "group"):
        raise ValueError("memory.metadata.chat_type 只能是 private / group")
    prepared = dict(metadata)
    prepared["schema_version"] = 1
    return prepared


def _read_metadata(raw: str) -> dict:
    """SQLite 读取边界：坏 JSON 归一为空字典，不把解析异常带进决策链。"""
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        logger.warning("记忆 metadata 解析失败，按空字典处理")
        return {}
    if not isinstance(data, dict):
        return {}
    normalized = dict(data)
    for name, default in (
        ("sender_name", ""),
        ("chat_type", "private"),
        ("group_id", ""),
        ("schema_version", 0),
    ):
        normalized.setdefault(name, default)
    return normalized


def _read_subject_ids(raw: str) -> tuple[str, ...]:
    """解析 memory_subjects 冗余列里的 subject_ids（坏数据按空处理）。"""
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return ()
    if not isinstance(data, list):
        return ()
    return tuple(str(item) for item in data if item)


class LongTermMemory:
    """可插拔嵌入向量的长期记忆库；检索统一走新表 memory_records。"""

    def __init__(self, db_path: str | Path, embedder: Embedder | None = None) -> None:
        self._path = Path(db_path).expanduser()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._embedder = embedder if embedder is not None else HashingEmbedder()
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        run_migrations(self._conn)
        self._last_scan_log_at = 0.0
        self._last_truncation_log_at = 0.0
        self._dim_mismatch = False
        self._recall_latencies: deque[float] = deque(maxlen=1000)  # 毫秒，用于报 P95

    # ---------- 嵌入器维度 ----------

    def _latest_dim(self) -> int:
        """最新一条记忆的向量维度（0 表示库里还没有记忆）。"""
        row = self._conn.execute(
            "SELECT dim, length(vector) FROM memory_records "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1"
        ).fetchone()
        if not row:
            return 0
        if row[0]:
            return int(row[0])
        return int(row[1]) // 4 if row[1] else 0

    def _mark_dim_mismatch(self, stored: int, current: int) -> None:
        if not self._dim_mismatch:
            logger.error(
                "记忆库向量维度 %d 与当前嵌入器维度 %d 不一致：检索与写入已停用。"
                "换过嵌入器的话请换回原嵌入器，或备份后删除记忆库文件重建。",
                stored,
                current,
            )
        self._dim_mismatch = True

    async def add(
        self,
        text: str,
        user_id: str,
        metadata: dict | None = None,
        evidence_event_ids: list[str] | None = None,
        *,
        scope_type: str | None = None,
        scope_id: str | None = None,
        sensitivity: str | None = None,
        subject_ids: list[str] | None = None,
        expires_at: float | None = None,
        valid_until: float | None = None,
        epistemic_status: str | None = None,
        confidence: float | None = None,
    ) -> str:
        """写入一条长期记忆，返回 ``mr_...`` 形式的 memory_id。

        作用域 / 敏感度缺省按来源推导：群（chat_type=group 且有 group_id）→
        ``space`` 作用域、``normal`` 敏感度；私聊 → ``principal`` 作用域、``private`` 敏感度。
        ``epistemic_status`` / ``confidence`` 缺省按来源推导，候选审核等上层可显式传入。
        """
        if not isinstance(text, str) or not text.strip():
            raise ValueError("记忆文本不能为空")
        if not user_id:
            raise ValueError("user_id 不能为空")
        if self._dim_mismatch:
            raise MemoryDimensionError("记忆库向量维度与当前嵌入器不一致，写入已停用")
        if len(text) > MAX_MEMORY_TEXT_CHARS:
            text = text[:MAX_MEMORY_TEXT_CHARS] + "…（内容过长，已截断）"
        prepared = _prepare_metadata(metadata, user_id)
        vector = np.asarray(await self._embedder.embed(text), dtype=np.float32)
        # 换过嵌入器后继续写会把两种维度的向量混在一起，之后每一轮检索都报错：
        # 宁可停写，也不能让记忆库变成永远查不动的状态
        stored = self._latest_dim()
        if stored and stored != int(vector.shape[0]):
            self._mark_dim_mismatch(stored, int(vector.shape[0]))
            raise MemoryDimensionError("记忆库向量维度与当前嵌入器不一致，写入已停用")

        in_group = prepared.get("chat_type") == "group" and bool(
            prepared.get("group_id")
        )
        resolved_scope_type = scope_type or ("space" if in_group else "principal")
        resolved_scope_id = (
            scope_id
            if scope_id is not None
            else (prepared.get("group_id") or user_id if in_group else user_id)
        )
        resolved_sensitivity = sensitivity or ("normal" if in_group else "private")
        resolved_subjects = [
            str(item)
            for item in (subject_ids if subject_ids is not None else [user_id])
            if item
        ]
        memory_type = str(prepared.get("type") or "")
        source_type = (
            "user_message" if memory_type in ("", "user_message") else memory_type
        )
        resolved_epistemic = epistemic_status or (
            "SELF_REPORTED" if source_type == "user_message" else "INFERRED"
        )
        resolved_confidence = 0.5 if confidence is None else float(confidence)
        now = time.time()
        memory_id = f"mr_{uuid.uuid4().hex}"
        clean_evidence = [
            str(item) for item in dict.fromkeys(evidence_event_ids or []) if item
        ]
        self._conn.execute(
            "INSERT INTO memory_records "
            "(memory_id, memory_type, content, source_principal_id, subject_ids, "
            "source_event_ids, scope_type, scope_id, epistemic_status, confidence, "
            "sensitivity, importance, occurred_at, learned_at, valid_until, expires_at, "
            "status, created_at, updated_at, vector, dim, embedding_model, metadata) "
            "VALUES (:memory_id, :memory_type, :content, :source, :subjects, :events, "
            ":scope_type, :scope_id, :epistemic, :confidence, :sensitivity, 0.5, NULL, :now, "
            ":valid_until, :expires_at, 'active', :now, :now, :vector, :dim, :model, :metadata)",
            {
                "memory_id": memory_id,
                "memory_type": "fact"
                if source_type == "user_message"
                else "experience",
                "content": text,
                "source": user_id,
                "subjects": json.dumps(resolved_subjects, ensure_ascii=False),
                "events": json.dumps(clean_evidence, ensure_ascii=False),
                "scope_type": resolved_scope_type,
                "scope_id": resolved_scope_id,
                "epistemic": resolved_epistemic,
                "confidence": resolved_confidence,
                "sensitivity": resolved_sensitivity,
                "now": now,
                "valid_until": valid_until,
                "expires_at": expires_at,
                "vector": vector.tobytes(),
                "dim": int(vector.shape[0]),
                "model": str(getattr(self._embedder, "name", "")),
                "metadata": json.dumps(prepared, ensure_ascii=False),
            },
        )
        for principal_id in resolved_subjects:
            self._conn.execute(
                "INSERT OR IGNORE INTO memory_subjects (memory_id, principal_id) VALUES (?, ?)",
                (memory_id, principal_id),
            )
        self._write_evidence(memory_id, evidence_event_ids)
        self._conn.commit()
        self._bump_version()
        return memory_id

    def _write_evidence(self, memory_id: str, event_ids: list[str] | None) -> None:
        """同事务写入记忆证据链；事件 id 为空则跳过（旧数据不伪造来源）。"""
        if not event_ids or not memory_id:
            return
        now = time.time()
        for event_id in dict.fromkeys(event_ids):
            if not event_id:
                continue
            self._conn.execute(
                "INSERT INTO memory_evidence "
                "(evidence_id, memory_id, event_id, evidence_type, evidence_strength, created_at) "
                "VALUES (?, ?, ?, 'quoted', 1.0, ?)",
                (f"me-{uuid.uuid4().hex}", memory_id, event_id, now),
            )

    # ---------- 版本号（记忆有更新时递增，供 system prompt 重注入） ----------

    def version(self) -> int:
        """记忆库版本号：任何写入 / 编辑 / 删除 / 反思要点变化都会 +1。"""
        row = self._conn.execute(
            "SELECT value FROM memory_meta WHERE key = ?", (_VERSION_KEY,)
        ).fetchone()
        return int(row[0]) if row else 0

    def _bump_version(self) -> int:
        next_version = self.version() + 1
        self._conn.execute(
            "INSERT INTO memory_meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (_VERSION_KEY, str(next_version)),
        )
        self._conn.commit()
        return next_version

    # ---------- 管理侧增删改查（WebUI 用） ----------

    def get(self, memory_id: str | int) -> MemoryHit | None:
        row = self._conn.execute(
            f"SELECT {_ADMIN_COLUMNS} FROM memory_records WHERE memory_id = ?",
            (str(memory_id),),
        ).fetchone()
        return self._admin_hit(row) if row else None

    @staticmethod
    def _admin_hit(row: tuple) -> MemoryHit:
        memory_id, content, metadata_json, created_at, source = row
        metadata = _read_metadata(metadata_json)
        return MemoryHit(
            text=content,
            score=0.0,
            metadata=metadata,
            created_at=float(created_at),
            user_id=str(metadata.get("user_id") or source or ""),
            sender_name=str(metadata.get("sender_name", "")),
            id=str(memory_id),
            source_principal_id=str(source or ""),
        )

    def list(
        self, limit: int = 50, offset: int = 0, user_id: str | None = None
    ) -> list[MemoryHit]:
        """按时间倒序列出记忆（管理页用，带 id）。"""
        if limit <= 0:
            return []
        base = f"SELECT {_ADMIN_COLUMNS} FROM memory_records"
        if user_id:
            rows = self._conn.execute(
                base + " WHERE source_principal_id = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                (user_id, limit, max(0, offset)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                base + " ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                (limit, max(0, offset)),
            ).fetchall()
        return [self._admin_hit(row) for row in rows]

    async def update(self, memory_id: str | int, text: str) -> MemoryHit | None:
        """编辑记忆正文并重新嵌入；返回更新后的记忆，不存在时返回 None。"""
        cleaned = str(text or "").strip()
        if not cleaned:
            raise ValueError("记忆文本不能为空")
        if self._dim_mismatch:
            raise MemoryDimensionError("记忆库向量维度与当前嵌入器不一致，写入已停用")
        if len(cleaned) > MAX_MEMORY_TEXT_CHARS:
            cleaned = cleaned[:MAX_MEMORY_TEXT_CHARS] + "…（内容过长，已截断）"
        target = str(memory_id)
        existing = self.get(target)
        if existing is None:
            return None
        vector = np.asarray(await self._embedder.embed(cleaned), dtype=np.float32)
        stored = self._latest_dim()
        if stored and stored != int(vector.shape[0]):
            self._mark_dim_mismatch(stored, int(vector.shape[0]))
            raise MemoryDimensionError("记忆库向量维度与当前嵌入器不一致，写入已停用")
        self._conn.execute(
            "UPDATE memory_records SET content = ?, vector = ?, dim = ?, updated_at = ? "
            "WHERE memory_id = ?",
            (cleaned, vector.tobytes(), int(vector.shape[0]), time.time(), target),
        )
        self._conn.commit()
        self._bump_version()
        return self.get(target)

    def delete(self, memory_id: str | int) -> bool:
        """删除一条记忆及其主体 / 证据关联；返回是否真的删掉了。"""
        target = str(memory_id)
        cursor = self._conn.execute(
            "DELETE FROM memory_records WHERE memory_id = ?", (target,)
        )
        if not cursor.rowcount:
            self._conn.commit()
            return False
        self._conn.execute("DELETE FROM memory_subjects WHERE memory_id = ?", (target,))
        self._conn.execute("DELETE FROM memory_evidence WHERE memory_id = ?", (target,))
        self._conn.commit()
        self._bump_version()
        return True

    async def search_admin(self, query: str, top_k: int = 20) -> list[MemoryHit]:
        """管理页搜索：全库按向量相似度召回（不受作用域 / 敏感度限制）。"""
        if not query.strip() or top_k <= 0 or self._dim_mismatch:
            return []
        query_vec = np.asarray(await self._embedder.embed(query), dtype=np.float32)
        rows = self._conn.execute(
            f"SELECT {_RECORD_COLUMNS} FROM memory_records "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (MAX_GLOBAL_SCAN_ROWS,),
        ).fetchall()
        return self._hits_from_rows(list(rows), query_vec)[:top_k]

    # ---------- 反思要点（常驻 system prompt） ----------

    def add_insight(self, text: str) -> bool:
        """写入一条反思要点；已存在或空白时返回 False（不重复、不触发版本变化）。"""
        cleaned = " ".join(str(text or "").split())
        if not cleaned:
            return False
        if len(cleaned) > MAX_MEMORY_TEXT_CHARS:
            cleaned = cleaned[:MAX_MEMORY_TEXT_CHARS]
        cursor = self._conn.execute(
            "INSERT OR IGNORE INTO memory_insights (text, created_at) VALUES (?, ?)",
            (cleaned, time.time()),
        )
        if not cursor.rowcount:
            return False
        # 只保留最新的 MAX_INSIGHTS 条
        self._conn.execute(
            "DELETE FROM memory_insights WHERE id NOT IN "
            "(SELECT id FROM memory_insights ORDER BY id DESC LIMIT ?)",
            (MAX_INSIGHTS,),
        )
        self._conn.commit()
        self._bump_version()
        return True

    def list_insights(self, limit: int | None = None) -> list[str]:
        """按写入顺序返回全部反思要点（最多 MAX_INSIGHTS 条）。"""
        rows = self._conn.execute(
            "SELECT text FROM memory_insights ORDER BY id ASC"
        ).fetchall()
        texts = [str(row[0]) for row in rows]
        if limit is not None and limit > 0:
            return texts[-limit:]
        return texts

    def delete_insight(self, text: str) -> bool:
        """按正文删除一条反思要点。"""
        cursor = self._conn.execute(
            "DELETE FROM memory_insights WHERE text = ?", (text,)
        )
        self._conn.commit()
        if cursor.rowcount:
            self._bump_version()
            return True
        return False

    def _hits_from_rows(
        self,
        rows: list[tuple],
        query_vec: np.ndarray,
    ) -> list[MemoryHit]:
        """一次矩阵乘算出全部相似度，禁止逐条 embed 或逐条点积。

        行格式：
        - 16 列：``(memory_id, content, metadata, vector, created_at, source_principal_id,
          scope_type, scope_id, sensitivity, subject_ids, status, expires_at, valid_until,
          memory_type, epistemic_status, confidence)``；
        - 6 列旧格式：``(id, text, metadata, vector, created_at, user_id)``；
        - 5 列旧格式：``(text, metadata, vector, created_at, user_id)``（id 记空）。
        """
        if not rows:
            return []
        normalized: list[tuple] = []
        for row in rows:
            if len(row) == 16:
                normalized.append(tuple(row))
            elif len(row) == 6:
                row_id, text, metadata_json, blob, created_at, row_user_id = row
                normalized.append(
                    (
                        str(row_id or ""),
                        text,
                        metadata_json,
                        blob,
                        created_at,
                        row_user_id,
                        "principal",
                        str(row_user_id or ""),
                        "private",
                        "[]",
                        "active",
                        None,
                        None,
                        "fact",
                        "SELF_REPORTED",
                        0.5,
                    )
                )
            elif len(row) == 5:
                text, metadata_json, blob, created_at, row_user_id = row
                normalized.append(
                    (
                        "",
                        text,
                        metadata_json,
                        blob,
                        created_at,
                        row_user_id,
                        "principal",
                        str(row_user_id or ""),
                        "private",
                        "[]",
                        "active",
                        None,
                        None,
                        "fact",
                        "SELF_REPORTED",
                        0.5,
                    )
                )
            else:
                raise ValueError("记忆行格式不正确（需要 5、6 或 16 列）")
        for index, row in enumerate(normalized):
            blob = row[3]
            if not isinstance(blob, (bytes, bytearray)) or len(blob) % 4 != 0:
                raise ValueError(
                    f"第 {index} 条记忆的向量数据损坏（长度不是 float32 的整数倍）"
                )
        vectors = [np.frombuffer(row[3], dtype=np.float32) for row in normalized]
        dim = len(vectors[0])
        if dim == 0 or any(len(vec) != dim for vec in vectors):
            self._dim_mismatch = True
            raise ValueError("记忆向量维度不一致，已中止本轮检索")
        if query_vec.shape[0] != dim:
            self._mark_dim_mismatch(dim, int(query_vec.shape[0]))
            raise ValueError(
                f"查询向量维度 {query_vec.shape[0]} 与记忆库维度 {dim} 不一致："
                "换过嵌入器的话需要重建向量库"
            )
        # 一次性拼成连续矩阵：np.stack 再 astype 会多复制一份（5 万行 × 1536 维约 300MB）
        matrix = np.frombuffer(b"".join(row[3] for row in normalized), dtype=np.float32)
        matrix = matrix.reshape(len(normalized), dim)
        norms = np.linalg.norm(matrix, axis=1)
        q_norm = float(np.linalg.norm(query_vec))
        denom = norms * q_norm
        scores = (matrix @ np.asarray(query_vec, dtype=np.float32)) / np.where(
            denom > 0, denom, 1.0
        )
        scores = np.where(denom > 0, scores, 0.0)
        hits: list[MemoryHit] = []
        for row, score in zip(normalized, scores):
            (
                memory_id,
                content,
                metadata_json,
                _blob,
                created_at,
                source_principal_id,
                scope_type,
                scope_id,
                sensitivity,
                subject_ids_raw,
                status,
                expires_at,
                valid_until,
                memory_type,
                epistemic_status,
                confidence,
            ) = row
            metadata = _read_metadata(metadata_json)
            hits.append(
                MemoryHit(
                    text=content,
                    score=float(score),
                    metadata=metadata,
                    created_at=float(created_at),
                    user_id=str(metadata.get("user_id") or source_principal_id or ""),
                    sender_name=str(metadata.get("sender_name", "")),
                    id=str(memory_id or ""),
                    memory_type=str(memory_type or "fact"),
                    source_principal_id=str(source_principal_id or ""),
                    subject_ids=_read_subject_ids(subject_ids_raw),
                    scope_type=str(scope_type or "principal"),
                    scope_id=str(scope_id or ""),
                    epistemic_status=str(epistemic_status or "SELF_REPORTED"),
                    confidence=float(confidence if confidence is not None else 0.5),
                    sensitivity=str(sensitivity or "private"),
                    status=str(status or "active"),
                    expires_at=float(expires_at) if expires_at is not None else None,
                    valid_until=float(valid_until) if valid_until is not None else None,
                )
            )
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits

    # ---------- 作用域内检索（0.7.2 主链路） ----------

    def _scoped_where(self, ctx: AccessContext, now: float) -> tuple[str, list]:
        """按访问上下文拼候选层 SQL 过滤条件，返回 ``(where, params)``。

        过滤在打分之前：先缩小候选集（作用域 / 敏感度 / 第三方主体 / 有效期），
        再算相似度，避免把无权访问的记忆向量读进打分矩阵。
        """
        requester = str(ctx.requester_principal_id or "")
        clauses = [
            "status = 'active'",
            "(expires_at IS NULL OR expires_at > ?)",
            "(valid_until IS NULL OR valid_until > ?)",
        ]
        params: list = [now, now]
        # 群 / 共享空间里只能看本空间记忆（私聊个人记忆绝不带进群里）；
        # 私聊只能看自己的个人记忆。global 作用域两边都可见（0.7.2 尚无写入方）。
        is_private_space = ctx.space_type == "private" or not ctx.space_id
        if is_private_space:
            scope_sql = "((scope_type = 'principal' AND scope_id = ?) OR scope_type = 'shared')"
            scope_params: list = [requester]
        else:
            scope_sql = "(scope_type = 'space' AND scope_id = ?)"
            scope_params = [str(ctx.space_id)]
        scope_sql = f"({scope_sql} OR scope_type = 'global' OR scope_type = 'shared')"
        clauses.append(scope_sql)
        params.extend(scope_params)
        if is_private_space:
            clauses.append(
                "(scope_type <> 'shared' OR source_principal_id=? OR EXISTS (SELECT 1 FROM sharing_grants g "
                "WHERE g.memory_id=memory_records.memory_id AND g.grantor_principal_id=memory_records.source_principal_id "
                "AND g.recipient_principal_id=? AND g.category='self_reported_fact' "
                "AND g.purpose=? AND g.status='active' AND g.granted_at<=? AND g.expires_at>?))"
            )
            params.extend([requester, requester, ctx.purpose, now, now])
        else:
            clauses.append("scope_type <> 'shared'")
        # 敏感度（与 access.PolicyService 规则表一致）：
        # - 私聊：normal 全取；private 仅本人记录；sensitive 仅本人在 reply 场景；
        # - 群 / 共享空间：只取 normal（空间里的 private / sensitive 记忆不得带出）。
        if is_private_space:
            allowed_levels = (
                "sensitivity = 'normal' OR "
                "(sensitivity = 'private' AND (source_principal_id = ? OR "
                "(scope_type = 'shared' AND EXISTS (SELECT 1 FROM sharing_grants g "
                "WHERE g.memory_id=memory_records.memory_id AND g.grantor_principal_id=memory_records.source_principal_id "
                "AND g.recipient_principal_id=? AND g.category='self_reported_fact' "
                "AND g.purpose=? AND g.status='active' AND g.granted_at<=? AND g.expires_at>?))))"
            )
            if ctx.purpose == "reply":
                allowed_levels += (
                    " OR (sensitivity = 'sensitive' AND source_principal_id = ?)"
                )
                params.extend([requester, requester, ctx.purpose, now, now, requester])
            else:
                params.extend([requester, requester, ctx.purpose, now, now])
        else:
            allowed_levels = "sensitivity = 'normal'"
        clauses.append(f"({allowed_levels})")
        # 受众：还有别的听众时，个人作用域记忆不得带出（与策略的 audience_restricted 对齐）
        if any(a and a != requester for a in ctx.audience_principal_ids):
            clauses.append("scope_type != 'principal'")
        # 第三方主体：space 记忆豁免（群内空间记忆不因主体含他人被拒），其余一律拒绝含他人的主体
        clauses.append(
            "(scope_type IN ('space', 'shared') OR NOT EXISTS ("
            "SELECT 1 FROM memory_subjects ms "
            "WHERE ms.memory_id = memory_records.memory_id AND ms.principal_id <> ?))"
        )
        params.append(requester)
        return " AND ".join(clauses), params

    async def search_scoped(
        self,
        ctx: AccessContext,
        query: str,
        *,
        limit: int = 3,
        window_days: int | None = None,
        top_k_scan: int = MAX_GLOBAL_SCAN_ROWS,
    ) -> list[MemoryHit]:
        """按访问上下文检索：候选层 SQL 预过滤 → 批式余弦 → 取前 limit 条。"""
        if not query.strip() or limit <= 0 or self._dim_mismatch:
            return []
        requester = str(ctx.requester_principal_id or "")
        if not requester:
            return []
        if top_k_scan <= 0:
            raise ValueError("top_k_scan 必须大于 0")
        if window_days is not None and window_days <= 0:
            raise ValueError("window_days 必须大于 0")
        started = time.perf_counter()
        now = float(ctx.now or time.time())
        where, params = self._scoped_where(ctx, now)
        total = int(
            self._conn.execute(
                f"SELECT COUNT(*) FROM memory_records WHERE {where}", params
            ).fetchone()[0]
        )
        columns = f"SELECT {_RECORD_COLUMNS} FROM memory_records"
        if total > top_k_scan:
            days = (
                window_days if window_days is not None else DEFAULT_RECALL_WINDOW_DAYS
            )
            threshold = now - days * 86400
            rows = self._conn.execute(
                columns + f" WHERE {where} AND created_at >= ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                [*params, threshold, top_k_scan],
            ).fetchall()
            self._log_global_truncation(total, len(rows))
        else:
            rows = self._conn.execute(
                columns
                + f" WHERE {where} ORDER BY created_at DESC, rowid DESC LIMIT ?",
                [*params, top_k_scan],
            ).fetchall()
            if total > WARN_GLOBAL_SCAN_ROWS:
                self._log_global_scan(total)
        query_vec = np.asarray(await self._embedder.embed(query), dtype=np.float32)
        hits = self._hits_from_rows(list(rows), query_vec)[:limit]
        self._recall_latencies.append((time.perf_counter() - started) * 1000.0)
        return hits

    # ---------- 旧检索路径（DEPRECATED，仅保留兼容） ----------

    async def search(self, query: str, user_id: str, top_k: int = 3) -> list[MemoryHit]:
        """DEPRECATED：仅按归属过滤的旧语义；新代码请用 :meth:`search_scoped`。

        仍保持 M2 语义不变：只检索指定归属键的记忆（带行数上限，避免把整段历史读进内存）。
        """
        if not query.strip() or top_k <= 0 or self._dim_mismatch:
            return []
        query_vec = np.asarray(await self._embedder.embed(query), dtype=np.float32)
        rows = self._conn.execute(
            f"SELECT {_RECORD_COLUMNS} FROM memory_records "
            "WHERE source_principal_id = ? AND status = 'active' "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (user_id, MAX_GLOBAL_SCAN_ROWS),
        ).fetchall()
        return self._hits_from_rows(list(rows), query_vec)[:top_k]

    async def search_global(
        self,
        query: str,
        top_k: int = 3,
        max_rows: int = MAX_GLOBAL_SCAN_ROWS,
        window_days: int | None = None,
    ) -> list[MemoryHit]:
        """DEPRECATED：全局召回旧路径；新代码请用 :meth:`search_scoped`（不受作用域过滤）。

        双阈值 + 时间窗预筛 + 计数日志，不静默截断。
        """
        if not query.strip() or top_k <= 0 or self._dim_mismatch:
            return []
        if max_rows <= 0:
            raise ValueError("max_rows 必须大于 0")
        if window_days is not None and window_days <= 0:
            raise ValueError("window_days 必须大于 0")
        started = time.perf_counter()
        total = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM memory_records WHERE status = 'active'"
            ).fetchone()[0]
        )
        columns = f"SELECT {_RECORD_COLUMNS} FROM memory_records"
        if total > max_rows:
            days = (
                window_days if window_days is not None else DEFAULT_RECALL_WINDOW_DAYS
            )
            threshold = time.time() - days * 86400
            rows = self._conn.execute(
                columns + " WHERE status = 'active' AND created_at >= ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (threshold, max_rows),
            ).fetchall()
            self._log_global_truncation(total, len(rows))
        else:
            rows = self._conn.execute(
                columns
                + " WHERE status = 'active' ORDER BY created_at DESC, rowid DESC"
            ).fetchall()
            if total > WARN_GLOBAL_SCAN_ROWS:
                self._log_global_scan(total)
        query_vec = np.asarray(await self._embedder.embed(query), dtype=np.float32)
        hits = self._hits_from_rows(list(rows), query_vec)[:top_k]
        self._recall_latencies.append((time.perf_counter() - started) * 1000.0)
        return hits

    def recall_p95_ms(self) -> float:
        """近期全局召回的 P95（只报 P95，不报平均值）。"""
        if not self._recall_latencies:
            return 0.0
        ordered = sorted(self._recall_latencies)
        index = min(len(ordered) - 1, int(len(ordered) * 0.95))
        return ordered[index]

    def _log_global_scan(self, rows: int) -> None:
        now = time.time()
        if now - self._last_scan_log_at < 3600:
            return
        self._last_scan_log_at = now
        logger.info("global recall scan: rows=%d", rows)
        logger.info("global recall latency: p95_ms=%.1f", self.recall_p95_ms())

    def _log_global_truncation(self, scanned: int, kept: int) -> None:
        now = time.time()
        if now - self._last_truncation_log_at < 3600:
            return
        self._last_truncation_log_at = now
        logger.warning("global recall truncated: scanned=%d, kept=%d", scanned, kept)
        logger.info("global recall latency: p95_ms=%.1f", self.recall_p95_ms())

    def count(self, user_id: str | None = None) -> int:
        """记录数（可按归属过滤），供测试与诊断。"""
        if user_id is None:
            row = self._conn.execute("SELECT COUNT(*) FROM memory_records").fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM memory_records WHERE source_principal_id = ?",
                (user_id,),
            ).fetchone()
        return int(row[0]) if row else 0

    def recent_users(self, limit: int = 50) -> list[str]:
        """近期有可用自述记忆的用户（按最近活跃倒序），只返回归属 id、不读任何正文。

        只统计「可用于画像的本人自述」：active、未过期、私聊本人作用域、来源为本人消息。
        """
        if limit <= 0:
            return []
        now = time.time()
        rows = self._conn.execute(
            "SELECT source_principal_id, MAX(created_at) AS last_at FROM memory_records r "
            "WHERE source_principal_id != '' "
            "AND status = 'active' "
            "AND (expires_at IS NULL OR expires_at > ?) "
            "AND (valid_until IS NULL OR valid_until > ?) "
            "AND scope_type = 'principal' "
            "AND memory_type = 'fact' AND epistemic_status = 'SELF_REPORTED' "
            "AND scope_id = source_principal_id AND sensitivity IN ('private', 'normal') "
            "AND json_extract(metadata, '$.chat_type') = 'private' "
            "AND NOT EXISTS (SELECT 1 FROM memory_subjects s "
            "  WHERE s.memory_id = r.memory_id AND s.principal_id != r.source_principal_id) "
            "GROUP BY source_principal_id "
            "ORDER BY last_at DESC, source_principal_id ASC LIMIT ?",
            (now, now, limit),
        ).fetchall()
        return [str(row[0]) for row in rows]

    def recent(self, limit: int = 50, user_id: str | None = None) -> list[MemoryHit]:
        """按时间倒序取近期记忆，最多 limit 条。

        用于反思时只取「可用于画像的本人自述」：active、未过期、私聊本人作用域、
        来源为本人消息且主体只有本人；其它记录（已撤销/过期/群空间/他人主体/机器人回复）
        一律不取。
        """
        if limit <= 0:
            return []
        now = time.time()
        filters = (
            "status = 'active' "
            "AND (expires_at IS NULL OR expires_at > ?) "
            "AND (valid_until IS NULL OR valid_until > ?) "
            "AND scope_type = 'principal' "
            "AND memory_type = 'fact' AND epistemic_status = 'SELF_REPORTED' "
            "AND scope_id = source_principal_id AND sensitivity IN ('private', 'normal') "
            "AND json_extract(metadata, '$.chat_type') = 'private' "
            "AND NOT EXISTS (SELECT 1 FROM memory_subjects s "
            "  WHERE s.memory_id = memory_records.memory_id "
            "  AND s.principal_id != memory_records.source_principal_id)"
        )
        base = f"SELECT {_ADMIN_COLUMNS} FROM memory_records"
        if user_id is None:
            rows = self._conn.execute(
                base + f" WHERE {filters} ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (now, now, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                base + f" WHERE source_principal_id = ? AND {filters} "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (user_id, now, now, limit),
            ).fetchall()
        return [self._admin_hit(row) for row in rows]

    def recent_count(self, seconds: float = 86400.0, user_id: str | None = None) -> int:
        """统计最近 seconds 秒内的记忆条数（可按归属过滤）。"""
        if seconds <= 0:
            return 0
        threshold = time.time() - seconds
        if user_id is None:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM memory_records WHERE created_at >= ?",
                (threshold,),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM memory_records "
                "WHERE created_at >= ? AND source_principal_id = ?",
                (threshold, user_id),
            ).fetchone()
        return int(row[0]) if row else 0

    def close(self) -> None:
        self._conn.close()
        # 嵌入器可能持有 httpx 连接：异步 close 交给正在运行的事件循环收尾
        closer = getattr(self._embedder, "close", None)
        if closer is None:
            return
        try:
            result = closer()
        except Exception:
            logger.warning("关闭嵌入器失败", exc_info=True)
            return
        if not inspect.isawaitable(result):
            return
        try:
            asyncio.get_running_loop().create_task(result)
        except RuntimeError:
            result.close()  # 没有事件循环：关掉协程，避免「never awaited」告警
