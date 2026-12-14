"""启动器设置：镜像列表、直连优先、自动更新。

内置若干公开的 GitHub 加速前缀；用户可在「核心」页改写，保存在
``runtime/settings.json``。前缀统一要求以 ``/`` 结尾，拼接方式是
``前缀 + 原始 GitHub 链接``。
"""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MIRRORS: tuple[str, ...] = (
    "https://gh-proxy.com/",
    "https://ghfast.top/",
    "https://gh.llkk.cc/",
    "https://github.moeyy.xyz/",
    "https://ghproxy.net/",
)


def _as_bool(value: object, default: bool) -> bool:
    """只认真正的布尔值：字符串 "false" 用 bool() 会得到 True，必须按类型判。"""
    return value if isinstance(value, bool) else default


@dataclass
class LauncherSettings:
    mirrors: list[str] = field(default_factory=lambda: list(DEFAULT_MIRRORS))
    direct_first: bool = False  # True：先试 GitHub 直连，再走镜像
    auto_update: bool = True  # 启动时顺带检查核心更新
    dropped: list[str] = field(default_factory=list)  # normalize 丢弃的原始行（界面回显用）

    def normalize(self) -> "LauncherSettings":
        """清洗镜像列表：去空白、只留 https、统一补尾斜杠、去重且保序。

        http:// 一律拒绝：明文传输的核心包可被中间人替换，而启动器只对 https
        来源做 sha256 校验之外的信任。被丢弃的行记在 ``dropped`` 里，由界面回显，
        不能静默丢弃（否则用户以为自己写的镜像生效了）。
        """
        cleaned: list[str] = []
        dropped: list[str] = []
        for item in self.mirrors:
            text = str(item).strip()
            if not text:
                continue
            if not text.lower().startswith("https://"):
                dropped.append(text)
                continue
            if not text.endswith("/"):
                text += "/"
            if text not in cleaned:
                cleaned.append(text)
        self.mirrors = cleaned
        self.dropped = dropped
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
            direct_first=_as_bool(data.get("direct_first"), False),
            auto_update=_as_bool(data.get("auto_update"), True),
        ).normalize()

    def save(self, path: Path) -> None:
        """原子落盘：先写临时文件再 os.replace，写到一半被读到会得到半截 JSON。"""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {
                "mirrors": self.mirrors,
                "direct_first": self.direct_first,
                "auto_update": self.auto_update,
            },
            ensure_ascii=False,
            indent=2,
        )
        temp = target.with_name(f".{target.name}.{os.getpid()}-{secrets.token_hex(4)}.tmp")
        try:
            temp.write_text(payload, encoding="utf-8")
            os.replace(temp, target)
        except OSError:
            temp.unlink(missing_ok=True)
            raise
