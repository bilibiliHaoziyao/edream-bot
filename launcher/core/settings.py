"""启动器设置：镜像列表、直连优先、自动更新。

内置若干公开的 GitHub 加速前缀；用户可在「核心」页改写，保存在
``runtime/settings.json``。前缀统一要求以 ``/`` 结尾，拼接方式是
``前缀 + 原始 GitHub 链接``。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MIRRORS: tuple[str, ...] = (
    "https://gh-proxy.com/",
    "https://ghfast.top/",
    "https://gh.llkk.cc/",
    "https://github.moeyy.xyz/",
    "https://ghproxy.net/",
)


@dataclass
class LauncherSettings:
    mirrors: list[str] = field(default_factory=lambda: list(DEFAULT_MIRRORS))
    direct_first: bool = False  # True：先试 GitHub 直连，再走镜像
    auto_update: bool = True  # 启动时顺带检查核心更新

    def normalize(self) -> "LauncherSettings":
        """清洗镜像列表：去空白、只留 http(s)、统一补尾斜杠、去重且保序。"""
        cleaned: list[str] = []
        for item in self.mirrors:
            text = str(item).strip()
            if not text or not text.lower().startswith(("http://", "https://")):
                continue
            if not text.endswith("/"):
                text += "/"
            if text not in cleaned:
                cleaned.append(text)
        self.mirrors = cleaned
        return self

    @classmethod
    def load(cls, path: Path) -> "LauncherSettings":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            return cls()
        if not isinstance(data, dict):
            return cls()
        mirrors = data.get("mirrors")
        return cls(
            mirrors=[str(item) for item in mirrors] if isinstance(mirrors, list) else list(DEFAULT_MIRRORS),
            direct_first=bool(data.get("direct_first", False)),
            auto_update=bool(data.get("auto_update", True)),
        ).normalize()

    def save(self, path: Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(
                {
                    "mirrors": self.mirrors,
                    "direct_first": self.direct_first,
                    "auto_update": self.auto_update,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
