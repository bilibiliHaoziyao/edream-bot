"""表情包库：本地图片目录 + 文件名关键词匹配。

约定：表情包目录下的 png / jpg / jpeg / gif / webp 文件就是表情，文件名（不含后缀）
即表情名；文件名里用 ``_`` / ``-`` / 空格 / 逗号分隔的部分当作触发词。
早到先按模型回复里的 ``[表情:名字]`` 点名附带，没点名时可按 auto_probability 随机附一张。
"""

from __future__ import annotations

import logging
import random
import re
from pathlib import Path

from edream.config import StickersConfig

logger = logging.getLogger("edream.stickers")

_EXTENSIONS = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
# 回复里的表情占位：[表情:名字] / [sticker:名字]
_MARK_RE = re.compile(r"\[\s*(?:表情|sticker)\s*[:：]\s*([^\[\]\n]{1,40})\s*\]", re.IGNORECASE)
_SPLIT_RE = re.compile(r"[_\-,\s，]+")


def mime_of(path: Path) -> str:
    return _EXTENSIONS.get(path.suffix.lower(), "application/octet-stream")


class StickerStore:
    """扫描表情包目录；文件名作名字，便于按名查找与关键词匹配。"""

    def __init__(self, config: StickersConfig) -> None:
        self._config = config

    @property
    def directory(self) -> Path:
        return Path(self._config.dir).expanduser()

    def list(self) -> list[dict]:
        """列出全部可用表情（跳过超限文件与非图片）。"""
        root = self.directory
        if not root.is_dir():
            return []
        limit = int(self._config.max_size_kb) * 1024
        items: list[dict] = []
        try:
            entries = sorted(root.iterdir(), key=lambda p: p.name)
        except OSError:
            return []
        for path in entries:
            if not path.is_file() or path.suffix.lower() not in _EXTENSIONS:
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size > limit:
                logger.warning("表情 %s 超过大小上限，已跳过", path.name)
                continue
            name = path.stem.strip()
            keywords = [part for part in _SPLIT_RE.split(name) if part and part != name]
            items.append(
                {
                    "name": name,
                    "file": path.name,
                    "keywords": keywords,
                    "size": size,
                    "mime": mime_of(path),
                }
            )
        return items

    def find(self, name: str) -> Path | None:
        target = str(name or "").strip().lower()
        if not target:
            return None
        for item in self.list():
            if item["name"].lower() == target or item["file"].lower() == target:
                return self.directory / item["file"]
        return None

    def match_text(self, text: str) -> list[dict]:
        """按回复文本里的 [表情:名字] 占位找表情；找不到时按触发词再做一次匹配。"""
        found: list[dict] = []
        for match in _MARK_RE.finditer(text or ""):
            name = match.group(1).strip()
            path = self.find(name)
            if path is None:
                continue
            hit = {
                "name": path.stem.strip(),
                "file": path.name,
                "path": str(path),
                "mime": mime_of(path),
            }
            if all(item["file"] != hit["file"] for item in found):
                found.append(hit)
        return found

    def pick_by_keywords(self, text: str) -> dict | None:
        """回复文本里出现表情文件名关键词时优先返回命中项。"""
        lowered = (text or "").lower()
        for item in self.list():
            for keyword in item["keywords"]:
                if keyword and keyword.lower() in lowered:
                    path = self.directory / item["file"]
                    return {
                        "name": item["name"],
                        "file": item["file"],
                        "path": str(path),
                        "mime": item["mime"],
                    }
        return None

    def random_pick(self, rng: random.Random | None = None) -> dict | None:
        items = self.list()
        if not items:
            return None
        chosen = (rng or random).choice(items)
        return {
            "name": chosen["name"],
            "file": chosen["file"],
            "path": str(self.directory / chosen["file"]),
            "mime": chosen["mime"],
        }


def strip_marks(text: str) -> str:
    """去掉回复里的 [表情:名字] 占位，避免把内部标记发给用户。"""
    return _MARK_RE.sub("", text or "").strip()


def choose_sticker(
    store: StickerStore, reply: str, *, rng: random.Random | None = None
) -> dict | None:
    """按优先级挑一张表情：明确点名 → 关键词命中 → 随机（给定了概率）。"""
    explicit = store.match_text(reply)
    if explicit:
        return explicit[0]
    keyword = store.pick_by_keywords(reply)
    if keyword is not None:
        return keyword
    # 明确要求才在没命中时随机；阈值由调用方（AgentCore）判定
    return None
