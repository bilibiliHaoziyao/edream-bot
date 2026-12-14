"""视频投喂插件：按用户兴趣给 B 站候选视频打分，主动推送（去重 + 频率控制）。

链路：到期检查 -> 拉取候选（热门 + 按兴趣关键词搜索，失败降级为部分结果）
-> 打分排序 -> 去重过滤 -> 经 AgentCore.deliver_proactive 投递 -> 记录已推。
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from pathlib import Path

from edream.config import FeedConfig
from edream.memory.profile import UserProfileStore
from edream.plugins.base import Plugin
from edream.plugins.feed_video.bilibili import BilibiliClient, VideoInfo

logger = logging.getLogger("edream.plugins.feed_video")

_SCHEMA = """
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

# 单次投喂最多参与搜索的关键词数（控制请求量）
_MAX_SEARCH_KEYWORDS = 3


class FeedDedupStore:
    """投喂去重与频率状态（SQLite，与记忆库同文件不同表）。"""

    def __init__(self, db_path: str | Path) -> None:
        self._path = Path(db_path).expanduser()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def already_pushed(self, bvid: str, user_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM pushed_videos WHERE bvid = ? AND user_id = ?", (bvid, user_id)
        ).fetchone()
        return row is not None

    def record(self, bvid: str, user_id: str) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO pushed_videos (bvid, user_id, pushed_at) VALUES (?, ?, ?)",
            (bvid, user_id, time.time()),
        )
        self._conn.commit()

    def last_push_at(self, user_id: str) -> float:
        row = self._conn.execute(
            "SELECT last_push_at FROM feed_state WHERE user_id = ?", (user_id,)
        ).fetchone()
        return float(row[0]) if row else 0.0

    def set_last_push(self, user_id: str, ts: float) -> None:
        self._conn.execute(
            "INSERT INTO feed_state (user_id, last_push_at) VALUES (?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET last_push_at = excluded.last_push_at",
            (user_id, ts),
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()


class FeedVideoPlugin(Plugin):
    """B 站视频主动投喂。"""

    name = "feed_video"
    description = "按用户兴趣画像从 B 站挑选视频，主动投喂给用户（去重 + 频率控制）"

    def __init__(
        self,
        config: FeedConfig,
        profiles: UserProfileStore,
        dedup: FeedDedupStore,
        client: BilibiliClient,
        agent=None,  # AgentCore（duck-typing，避免 plugins -> core 硬依赖）
        platform: str = "console",
    ) -> None:
        self._config = config
        self._profiles = profiles
        self._dedup = dedup
        self._client = client
        self._agent = agent
        self._platform = platform
        self._task: asyncio.Task[None] | None = None
        # 「检查到期 → 投递 → 记录」整轮互斥：并发 feed 不会把同一条视频推两次
        self._feed_lock = asyncio.Lock()

    # ---------- 兴趣与打分 ----------

    def keywords_for(self, user_id: str) -> list[str]:
        """用户兴趣关键词：画像 preferences 优先，config.keywords 兜底。"""
        profile = self._profiles.get(user_id)
        prefs = [kw for kw in profile.get("preferences", []) if isinstance(kw, str) and kw.strip()]
        return prefs or list(self._config.keywords)

    @staticmethod
    def score(video: VideoInfo, keywords: list[str]) -> int:
        """标题+描述命中关键词计数（大小写不敏感）。"""
        text = f"{video.title} {video.desc}".lower()
        return sum(1 for kw in keywords if kw.strip() and kw.strip().lower() in text)

    # ---------- 候选拉取 ----------

    async def fetch_candidates(self, keywords: list[str]) -> list[VideoInfo]:
        """热门列表 + 按兴趣关键词搜索，按 bvid 去重；接口失败降级为已有结果。"""
        # 配置热更后同步 Cookie 到客户端；第三方注入的 client 可能无此方法，容忍缺失
        set_cookie = getattr(self._client, "set_cookie", None)
        if callable(set_cookie):
            set_cookie(self._config.cookie)
        candidates: dict[str, VideoInfo] = {}
        try:
            for video in await self._client.popular():
                candidates.setdefault(video.bvid, video)
        except Exception as exc:  # noqa: BLE001 — 热门失败继续尝试搜索
            logger.warning("B 站热门列表拉取失败: %s", exc)
        for keyword in keywords[:_MAX_SEARCH_KEYWORDS]:
            try:
                for video in await self._client.search(keyword):
                    candidates.setdefault(video.bvid, video)
            except Exception as exc:  # noqa: BLE001 — 单词搜索失败不影响其余
                logger.warning("B 站搜索 %r 失败: %s", keyword, exc)
        return list(candidates.values())

    # ---------- 投喂 ----------

    def _due(self, user_id: str) -> bool:
        if self._config.interval_minutes <= 0:
            return True
        last = self._dedup.last_push_at(user_id)
        return (time.time() - last) >= self._config.interval_minutes * 60

    def render(self, video: VideoInfo) -> str:
        desc = f"：{video.desc[:80]}" if video.desc else ""
        return f"刷到一个你可能感兴趣的视频：《{video.title}》（UP 主：{video.author}）{desc}"

    async def feed(self, user_id: str, force: bool = False) -> list[VideoInfo]:
        """为指定用户投喂一轮；返回本次实际送达的视频列表。"""
        async with self._feed_lock:
            if not force and not self._due(user_id):
                logger.info("用户 %s 未到投喂间隔，跳过", user_id)
                return []
            keywords = self.keywords_for(user_id)
            if not keywords:
                logger.info("用户 %s 无兴趣关键词，跳过投喂", user_id)
                return []
            candidates = await self.fetch_candidates(keywords)
            scored = [(self.score(video, keywords), i, video) for i, video in enumerate(candidates)]
            scored = [s for s in scored if s[0] > 0]
            scored.sort(key=lambda s: (-s[0], s[1]))
            picked = [
                video
                for _, _, video in scored
                if not self._dedup.already_pushed(video.bvid, user_id)
            ][: self._config.max_push]
            delivered: list[VideoInfo] = []
            for video in picked:
                ok = True
                if self._agent is not None:
                    # 一次投喂里连发多条：不受主动层的最小间隔限制（否则只送达第一条）
                    ok = await self._agent.deliver_proactive(
                        self._platform, user_id, self.render(video), bypass_gap=True
                    )
                if ok:
                    self._dedup.record(video.bvid, user_id)
                    delivered.append(video)
                else:
                    logger.warning(
                        "用户 %s 平台 %s 未注册投递通道，本条投喂丢弃", user_id, self._platform
                    )
            if delivered:
                self._dedup.set_last_push(user_id, time.time())
            return delivered

    # ---------- 自动调度 ----------

    async def auto_check(self) -> None:
        """对已知用户做一次到期检查投喂（force=False，按间隔控制频率）。"""
        for user_id in self._profiles.all_user_ids():
            try:
                await self.feed(user_id, force=False)
            except Exception:  # noqa: BLE001 — 单用户失败不阻断其余用户
                logger.exception("自动投喂用户 %s 失败", user_id)

    async def run_loop(self) -> None:
        """自动投喂主循环；interval_minutes <= 0 时不应被启动。"""
        interval = max(self._config.interval_minutes, 1) * 60
        while True:
            try:
                await self.auto_check()
            except Exception:  # noqa: BLE001 — 循环永不中断
                logger.exception("自动投喂轮次异常")
            await asyncio.sleep(interval)

    def start(self) -> None:
        """启动自动投喂循环（interval_minutes > 0 才启动；幂等）。"""
        if self._config.interval_minutes <= 0:
            logger.info("自动投喂已关闭（feed.interval_minutes <= 0），仅保留手动触发")
            return
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self.run_loop())

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    async def aclose(self) -> None:
        """释放底层 HTTP 连接池与去重库连接。"""
        await self._client.aclose()
        self._dedup.close()
