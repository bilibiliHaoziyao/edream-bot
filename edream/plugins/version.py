"""插件版本号：语义化版本的解析与比较（纯字符串运算，不碰插件代码）。

比较规则遵循 SemVer 2.0 的要点：
- 主 / 次 / 修订号按整数比较，缺省补 0（``1.2`` 等价 ``1.2.0``）；
- 预发布后缀（``1.0.0-beta.1``）低于同版本的正式版；
- 预发布标识按 ``.`` 分段，数字段按数值比较且小于字母段。
解析不了的版本号不抛异常，而是退化成「按字符串比较」，避免一个写错版本号的
插件把整个更新流程炸掉。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import total_ordering

_VERSION_RE = re.compile(
    r"^v?(\d{1,20})(?:\.(\d{1,20}))?(?:\.(\d{1,20}))?"
    r"(?:-([0-9A-Za-z.\-]+))?(?:\+([0-9A-Za-z.\-]+))?$"
)
# 单个预发布分段的最大长度：防止 int() 撞上解释器的字符串转整数位数上限
_MAX_PRE_PART = 64


@total_ordering
@dataclass(frozen=True)
class Version:
    """解析后的版本号；``pre`` 为预发布标识（不含 ``-`` 前缀），正式版为空串。"""

    major: int = 0
    minor: int = 0
    patch: int = 0
    pre: str = ""
    raw: str = ""

    @property
    def is_prerelease(self) -> bool:
        return bool(self.pre)

    def __lt__(self, other: "Version") -> bool:
        if (self.major, self.minor, self.patch) != (other.major, other.minor, other.patch):
            return (self.major, self.minor, self.patch) < (other.major, other.minor, other.patch)
        return _compare_pre(self.pre, other.pre) < 0

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return (self.major, self.minor, self.patch, self.pre) == (
            other.major,
            other.minor,
            other.patch,
            other.pre,
        )

    def __str__(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        return f"{base}-{self.pre}" if self.pre else base


def parse_version(text: str | None) -> Version | None:
    """解析版本号；无法解析时返回 None（永不抛异常）。"""
    if text is None:
        return None
    try:
        raw = str(text).strip()
        match = _VERSION_RE.match(raw)
        if match is None:
            return None
        major, minor, patch, pre, _build = match.groups()
        return Version(
            major=int(major),
            minor=int(minor or 0),
            patch=int(patch or 0),
            pre=pre or "",  # 构建元数据（+build）不参与比较
            raw=raw,
        )
    except (ValueError, TypeError, RecursionError):
        return None


def _pre_key(part: str) -> tuple[int, int, str]:
    """预发布分段排序键：数字段 (0, 数值)，字母段 (1, 0, 文本)，数字段更小。"""
    if part.isdigit() and len(part) <= _MAX_PRE_PART:
        try:
            return (0, int(part), "")
        except ValueError:  # pragma: no cover — 长度上限已兜住
            return (1, 0, part)
    return (1, 0, part)


def _compare_pre(left: str, right: str) -> int:
    if left == right:
        return 0
    if not left:
        return 1  # 正式版 > 预发布
    if not right:
        return -1
    left_parts = left.split(".")
    right_parts = right.split(".")
    for index in range(max(len(left_parts), len(right_parts))):
        lp = left_parts[index] if index < len(left_parts) else ""
        rp = right_parts[index] if index < len(right_parts) else ""
        if lp == rp:
            continue
        if not lp:
            return -1  # 字段更多的一方更大
        if not rp:
            return 1
        lk, rk = _pre_key(lp), _pre_key(rp)
        return -1 if lk < rk else 1
    return 0


def compare_versions(left: str | None, right: str | None) -> int:
    """比较两个版本号：``left`` 更大返回 1，相等返回 0，更小返回 -1。

    任一侧无法解析时退化为字符串比较（大小写不敏感），保证不抛异常。
    """
    lv = parse_version(left)
    rv = parse_version(right)
    if lv is None or rv is None:
        a = (left or "").strip().lower()
        b = (right or "").strip().lower()
        return (a > b) - (a < b)
    return (lv > rv) - (lv < rv)


def is_newer(candidate: str | None, current: str | None) -> bool:
    """``candidate`` 是否比 ``current`` 新。"""
    return compare_versions(candidate, current) > 0
