"""长期记忆：SQLite 落盘 + 向量检索。

search 保持按 user_id 过滤的 M2 语义；search_global 走全局批式召回并带来源身份。
新字段进 metadata JSON，memories 表不加列（无破坏性迁移）。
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
from edream.memory.migrations import resolve_principal_id, run_migrations

if TYPE_CHECKING:  # 避免 core -> memory -> core 的运行时循环导入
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


def same_group_hits(hits: list["MemoryHit"], group_id: str) -> list["MemoryHit"]:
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
    """一条检索命中的长期记忆（两条召回路径都填 user_id / sender_name）。"""

    text: str
    score: float
    metadata: dict = field(default_factory=dict)
    created_at: float = 0.0
    user_id: str = ""
    sender_name: str = ""
    id: int = 0


def build_memory_metadata(event: MessageEvent, memory_type: str = "user_message") -> dict:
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
            {"sender_name": "", "chat_type": "private", "group_id": "", "schema_version": 0}
        )
        return legacy
    for name in ("user_id", *_METADATA_FIELDS):
        if name not in metadata:
            raise ValueError(f"memory.metadata 缺少: {name}")
        if not isinstance(metadata[name], str):
            raise ValueError(f"memory.metadata.{name} 必须是 str")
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
        ("sender_name", ""), ("chat_type", "private"), ("group_id", ""), ("schema_version", 0)
    ):
        normalized.setdefault(name, default)
    return normalized


class LongTermMemory:
    """可插拔嵌入向量的长期记忆库；两条检索路径共用一次批式余弦。"""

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
            "SELECT length(vector) FROM memories ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return int(row[0]) // 4 if row and row[0] else 0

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
    ) -> int:
        """写入一条长期记忆，返回记录 id。"""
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
        cursor = self._conn.execute(
            "INSERT INTO memories (user_id, text, metadata, vector, created_at, principal_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                user_id,
                text,
                json.dumps(prepared, ensure_ascii=False),
                vector.tobytes(),
                time.time(),
                resolve_principal_id(self._conn, user_id),
            ),
        )
        memory_id = int(cursor.lastrowid or 0)
        self._write_evidence(memory_id, evidence_event_ids)
        self._conn.commit()
        self._bump_version()
        return memory_id

    def _write_evidence(self, memory_id: int, event_ids: list[str] | None) -> None:
        """同事务写入记忆证据链；事件 id 为空则跳过（旧数据不伪造来源）。"""
        if not event_ids or memory_id <= 0:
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

    def get(self, memory_id: int) -> MemoryHit | None:
        row = self._conn.execute(
            "SELECT id, text, metadata, created_at, user_id FROM memories WHERE id = ?",
            (int(memory_id),),
        ).fetchone()
        return self._admin_hit(row) if row else None

    @staticmethod
    def _admin_hit(row: tuple) -> MemoryHit:
        row_id, text, metadata_json, created_at, user_id = row
        metadata = _read_metadata(metadata_json)
        return MemoryHit(
            text=text,
            score=0.0,
            metadata=metadata,
            created_at=float(created_at),
            user_id=str(user_id),
            sender_name=str(metadata.get("sender_name", "")),
            id=int(row_id),
        )

    def list(
        self, limit: int = 50, offset: int = 0, user_id: str | None = None
    ) -> list[MemoryHit]:
        """按时间倒序列出记忆（管理页用，带 id）。"""
        if limit <= 0:
            return []
        base = "SELECT id, text, metadata, created_at, user_id FROM memories"
        if user_id:
            rows = self._conn.execute(
                base + " WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                (user_id, limit, max(0, offset)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                base + " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                (limit, max(0, offset)),
            ).fetchall()
        return [self._admin_hit(row) for row in rows]

    async def update(self, memory_id: int, text: str) -> MemoryHit | None:
        """编辑记忆正文并重新嵌入；返回更新后的记忆，不存在时返回 None。"""
        cleaned = str(text or "").strip()
        if not cleaned:
            raise ValueError("记忆文本不能为空")
        if self._dim_mismatch:
            raise MemoryDimensionError("记忆库向量维度与当前嵌入器不一致，写入已停用")
        if len(cleaned) > MAX_MEMORY_TEXT_CHARS:
            cleaned = cleaned[:MAX_MEMORY_TEXT_CHARS] + "…（内容过长，已截断）"
        existing = self.get(memory_id)
        if existing is None:
            return None
        vector = np.asarray(await self._embedder.embed(cleaned), dtype=np.float32)
        stored = self._latest_dim()
        if stored and stored != int(vector.shape[0]):
            self._mark_dim_mismatch(stored, int(vector.shape[0]))
            raise MemoryDimensionError("记忆库向量维度与当前嵌入器不一致，写入已停用")
        self._conn.execute(
            "UPDATE memories SET text = ?, vector = ? WHERE id = ?",
            (cleaned, vector.tobytes(), int(memory_id)),
        )
        self._conn.commit()
        self._bump_version()
        return self.get(memory_id)

    def delete(self, memory_id: int) -> bool:
        """删除一条记忆；返回是否真的删掉了。"""
        cursor = self._conn.execute("DELETE FROM memories WHERE id = ?", (int(memory_id),))
        self._conn.commit()
        if cursor.rowcount:
            self._bump_version()
            return True
        return False

    async def search_admin(self, query: str, top_k: int = 20) -> list[MemoryHit]:
        """管理页搜索：全库按向量相似度召回（不受用户 / 群隔离限制）。"""
        if not query.strip() or top_k <= 0 or self._dim_mismatch:
            return []
        query_vec = np.asarray(await self._embedder.embed(query), dtype=np.float32)
        rows = self._conn.execute(
            "SELECT id, text, metadata, vector, created_at, user_id FROM memories "
            "ORDER BY created_at DESC LIMIT ?",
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

        行格式：``(id, text, metadata, vector, created_at, user_id)``；
        旧式 5 元组 ``(text, metadata, vector, created_at, user_id)`` 也兼容（id 记 0）。
        """
        if not rows:
            return []
        normalized: list[tuple[int, str, str, bytes, float, str]] = []
        for row in rows:
            if len(row) == 6:
                normalized.append(tuple(row))  # type: ignore[arg-type]
            elif len(row) == 5:
                normalized.append((0, *row))  # type: ignore[arg-type]
            else:
                raise ValueError("记忆行格式不正确（需要 5 或 6 列）")
        for index, row in enumerate(normalized):
            blob = row[3]
            if not isinstance(blob, (bytes, bytearray)) or len(blob) % 4 != 0:
                raise ValueError(f"第 {index} 条记忆的向量数据损坏（长度不是 float32 的整数倍）")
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
        scores = (matrix @ np.asarray(query_vec, dtype=np.float32)) / np.where(denom > 0, denom, 1.0)
        scores = np.where(denom > 0, scores, 0.0)
        hits: list[MemoryHit] = []
        for row, score in zip(normalized, scores):
            row_id, text, metadata_json, _blob, created_at, row_user_id = row
            metadata = _read_metadata(metadata_json)
            hits.append(
                MemoryHit(
                    text=text,
                    score=float(score),
                    metadata=metadata,
                    created_at=float(created_at),
                    user_id=str(row_user_id),
                    sender_name=str(metadata.get("sender_name", "")),
                    id=int(row_id),
                )
            )
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits

    async def search(self, query: str, user_id: str, top_k: int = 3) -> list[MemoryHit]:
        """M2 语义不变：只检索指定用户的记忆（带行数上限，避免把整段历史读进内存）。"""
        if not query.strip() or top_k <= 0 or self._dim_mismatch:
            return []
        query_vec = np.asarray(await self._embedder.embed(query), dtype=np.float32)
        rows = self._conn.execute(
            "SELECT id, text, metadata, vector, created_at, user_id FROM memories "
            "WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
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
        """全局召回：双阈值 + 时间窗预筛 + 计数日志，不静默截断。"""
        if not query.strip() or top_k <= 0 or self._dim_mismatch:
            return []
        if max_rows <= 0:
            raise ValueError("max_rows 必须大于 0")
        if window_days is not None and window_days <= 0:
            raise ValueError("window_days 必须大于 0")
        started = time.perf_counter()
        total = int(self._conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0])
        columns = "SELECT id, text, metadata, vector, created_at, user_id FROM memories"
        if total > max_rows:
            days = window_days if window_days is not None else DEFAULT_RECALL_WINDOW_DAYS
            threshold = time.time() - days * 86400
            rows = self._conn.execute(
                columns + " WHERE created_at >= ? ORDER BY created_at DESC LIMIT ?",
                (threshold, max_rows),
            ).fetchall()
            self._log_global_truncation(total, len(rows))
        else:
            rows = self._conn.execute(columns).fetchall()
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
        """记录数（可按用户过滤），供测试与诊断。"""
        if user_id is None:
            row = self._conn.execute("SELECT COUNT(*) FROM memories").fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM memories WHERE user_id = ?", (user_id,)
            ).fetchone()
        return int(row[0]) if row else 0

    def recent(self, limit: int = 50, user_id: str | None = None) -> list[MemoryHit]:
        """按时间倒序取近期记忆（反思任务与会话历史用），最多 limit 条。"""
        if limit <= 0:
            return []
        if user_id is None:
            rows = self._conn.execute(
                "SELECT id, text, metadata, created_at, user_id FROM memories "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT id, text, metadata, created_at, user_id FROM memories WHERE user_id = ? "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        return [self._admin_hit(row) for row in rows]

    def recent_count(self, seconds: float = 86400.0, user_id: str | None = None) -> int:
        """统计最近 seconds 秒内的记忆条数（可按用户过滤）。"""
        if seconds <= 0:
            return 0
        threshold = time.time() - seconds
        if user_id is None:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM memories WHERE created_at >= ?", (threshold,)
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM memories WHERE created_at >= ? AND user_id = ?",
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
        except Exception:  # noqa: BLE001 — 关闭嵌入器失败不影响停机
            logger.warning("关闭嵌入器失败", exc_info=True)
            return
        if not inspect.isawaitable(result):
            return
        try:
            asyncio.get_running_loop().create_task(result)
        except RuntimeError:
            result.close()  # 没有事件循环：关掉协程，避免「never awaited」告警
