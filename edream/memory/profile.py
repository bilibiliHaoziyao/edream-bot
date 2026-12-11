"""用户画像存储：SQLite 持久化，按 user_id 一份画像 JSON。"""

from __future__ import annotations

import copy
import json
import sqlite3
import time
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_profiles (
    user_id    TEXT PRIMARY KEY,
    profile    TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""

# 画像默认结构（M2 反思任务在此基础上蒸馏更新）
DEFAULT_PROFILE: dict = {
    "nickname": "",
    "preferences": [],
    "interactions": 0,
    "relation": "",
    "affinity": 50.0,
    "trust": 50.0,
    "score": 50.0,
    "tier": "familiar",
    "last_scored_at": 0.0,
    "last_delta_at": 0.0,
}

# get_relation 的九个字段：关系标签、双维度、综合分、档位、两个时间戳、互动与兴趣。
_RELATION_FIELDS = (
    "relation", "affinity", "trust", "score", "tier",
    "last_scored_at", "last_delta_at", "interactions", "preferences",
)


class UserProfileStore:
    """按用户隔离的画像库：get / update / increment_interaction。"""

    def __init__(self, db_path: str | Path) -> None:
        self._path = Path(db_path).expanduser()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def get(self, user_id: str) -> dict:
        """读取画像；不存在时返回默认画像副本。"""
        if not user_id:
            raise ValueError("user_id 不能为空")
        row = self._conn.execute(
            "SELECT profile FROM user_profiles WHERE user_id = ?", (user_id,)
        ).fetchone()
        if row is None:
            return copy.deepcopy(DEFAULT_PROFILE)
        merged = copy.deepcopy(DEFAULT_PROFILE)
        merged.update(json.loads(row[0]))
        return merged

    def update(self, user_id: str, patch: dict) -> dict:
        """合并更新画像并返回更新后的完整画像。"""
        profile = self.get(user_id)
        profile.update(patch)
        self._conn.execute(
            "INSERT INTO user_profiles (user_id, profile, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET profile = excluded.profile, updated_at = excluded.updated_at",
            (user_id, json.dumps(profile, ensure_ascii=False), time.time()),
        )
        self._conn.commit()
        return profile

    def get_relation(self, user_id: str) -> dict:
        """只返回关系相关字段；缺省值由 DEFAULT_PROFILE 合并补出。"""
        profile = self.get(user_id)
        return {name: profile[name] for name in _RELATION_FIELDS}

    def apply_relation_delta(
        self,
        user_id: str,
        affinity: float,
        trust: float,
        score: float,
        tier: str,
        scored_at: float,
    ) -> dict:
        """一个写边界：六字段一次落盘；同步函数内无 await，单循环内不可交错。"""
        return self.update(
            user_id,
            {
                "affinity": float(affinity),
                "trust": float(trust),
                "score": float(score),
                "tier": tier,
                "last_scored_at": float(scored_at),
                "last_delta_at": float(scored_at),
            },
        )

    def increment_interaction(self, user_id: str, step: int = 1) -> int:
        """互动计数自增，返回自增后的总数。"""
        if step <= 0:
            raise ValueError("step 必须大于 0")
        profile = self.get(user_id)
        profile["interactions"] = int(profile.get("interactions", 0)) + step
        self.update(user_id, profile)
        return int(profile["interactions"])

    def all_user_ids(self) -> list[str]:
        """全部已建画像的用户 id（自动投喂遍历用）。"""
        rows = self._conn.execute("SELECT user_id FROM user_profiles ORDER BY user_id").fetchall()
        return [str(row[0]) for row in rows]

    def close(self) -> None:
        self._conn.close()
