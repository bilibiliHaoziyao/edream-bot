"""用户画像存储：SQLite 持久化，按 user_id 一份画像 JSON。"""

from __future__ import annotations

import copy
import json
import logging
import sqlite3
import time
from pathlib import Path

from edream.memory.migrations import resolve_principal_id, run_migrations

logger = logging.getLogger("edream.memory")

# 画像默认结构（M2 反思任务在此基础上蒸馏更新）
DEFAULT_PROFILE: dict = {
    "nickname": "",
    "avatar": "",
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
        run_migrations(self._conn)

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
        try:
            stored = json.loads(row[0])
        except (json.JSONDecodeError, TypeError):
            # 库文件损坏时不能让关系引擎整轮抛错：按默认画像继续，并留一条告警
            logger.warning("用户画像解析失败，按默认画像处理: user_id=%s", user_id)
            return merged
        if isinstance(stored, dict):
            merged.update(stored)
        return merged

    def update(self, user_id: str, patch: dict) -> dict:
        """合并更新画像并返回更新后的完整画像（未知键丢弃并告警）。"""
        if not isinstance(patch, dict):
            raise ValueError("画像 patch 必须是 dict")
        unknown = [key for key in patch if key not in DEFAULT_PROFILE]
        if unknown:
            logger.warning("画像更新丢弃未知字段: %s", ",".join(sorted(map(str, unknown))))
        profile = self.get(user_id)
        profile.update({key: value for key, value in patch.items() if key in DEFAULT_PROFILE})
        self._conn.execute(
            "INSERT INTO user_profiles (user_id, profile, updated_at, principal_id) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET profile = excluded.profile, "
            "updated_at = excluded.updated_at, "
            "principal_id = COALESCE(excluded.principal_id, user_profiles.principal_id)",
            (
                user_id,
                json.dumps(profile, ensure_ascii=False),
                time.time(),
                resolve_principal_id(self._conn, user_id),
            ),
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
        *,
        last_scored_at: float | None = None,
    ) -> dict:
        """一个写边界：六字段一次落盘；同步函数内无 await，单循环内不可交错。

        ``last_scored_at`` 单独给：规则兜底只改分数，不该把 LLM 打分的冷却时间续上。
        """
        return self.update(
            user_id,
            {
                "affinity": float(affinity),
                "trust": float(trust),
                "score": float(score),
                "tier": tier,
                "last_scored_at": float(scored_at if last_scored_at is None else last_scored_at),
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

    def remember_identity(self, user_id: str, nickname: str = "", avatar: str = "") -> None:
        """记录平台里看到的昵称 / 头像（只在有变化时写盘，避免每条消息都落库）。"""
        if not user_id:
            return
        patch: dict = {}
        current = self.get(user_id)
        clean_name = str(nickname or "").strip()
        clean_avatar = str(avatar or "").strip()
        if clean_name and clean_name != current.get("nickname"):
            patch["nickname"] = clean_name
        if clean_avatar and clean_avatar != current.get("avatar"):
            patch["avatar"] = clean_avatar
        if patch:
            self.update(user_id, patch)

    def all_user_ids(self, limit: int | None = None) -> list[str]:
        """全部已建画像的用户 id（自动投喂遍历用）；limit 给定时在 SQL 层截断。"""
        if limit is not None and limit <= 0:
            return []
        if limit is None:
            rows = self._conn.execute(
                "SELECT user_id FROM user_profiles ORDER BY user_id"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT user_id FROM user_profiles ORDER BY user_id LIMIT ?", (limit,)
            ).fetchall()
        return [str(row[0]) for row in rows]

    def close(self) -> None:
        self._conn.close()
