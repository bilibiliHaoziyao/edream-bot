"""人格状态持久化：persona_state 表（SQLite），反思任务写入、重启恢复读取。

复用记忆库文件（与 memories / user_profiles 同库不同表），单一状态文件便于备份。
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS persona_state (
    key        TEXT PRIMARY KEY,
    prompt     TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""

_KEY = "default"


class PersonaStore:
    """人格进化结果的落盘点：get / save。"""

    def __init__(self, db_path: str | Path) -> None:
        self._path = Path(db_path).expanduser()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def get(self) -> str | None:
        """读取当前人格 prompt；从未写过时返回 None（用配置默认人格）。"""
        row = self._conn.execute(
            "SELECT prompt FROM persona_state WHERE key = ?", (_KEY,)
        ).fetchone()
        return str(row[0]) if row else None

    def save(self, prompt: str) -> None:
        if not prompt.strip():
            raise ValueError("人格 prompt 不能为空")
        self._conn.execute(
            "INSERT INTO persona_state (key, prompt, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET prompt = excluded.prompt, updated_at = excluded.updated_at",
            (_KEY, prompt, time.time()),
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()
