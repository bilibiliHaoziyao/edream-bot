"""GitHub Release 查询：按 tag 规则找最新发布、取资产地址。

启动器与核心各自独立发布（核心 ``v*``、启动器 ``launcher-v*``），仓库的「最新
Release」可能属于另一方，所以查某一方的最新版时要按 tag 规则过滤。来源依次是：
API latest → API 列表（跳过草稿与预发布）→ releases/latest 重定向 → Atom 订阅。
只用其中一个时，「查不到」会被误当成「已是最新」，于是永远停在旧版本。
"""

from __future__ import annotations

import dataclasses
import re
from typing import Callable

from launcher.core import downloader

REPO = "bilibiliHaoziyao/edream-bot"

# releases/latest 重定向地址与 Atom 订阅里的 tag
_TAG_RE = re.compile(r"/releases/tag/([^\"'<>?#]+)")

TagRule = Callable[[str], bool]


@dataclasses.dataclass(frozen=True)
class Asset:
    """Release 里的一个资产（地址必定在 github.com）。"""

    name: str
    url: str
    size: int


def _latest_via_api(timeout: float, accept: TagRule, what: str) -> str:
    """GitHub API：最准，但未登录时经常被限流或连不上。"""
    data = downloader.fetch_json(
        f"https://api.github.com/repos/{REPO}/releases/latest", timeout=timeout
    )
    if not isinstance(data, dict):
        raise downloader.DownloadError("releases/latest 返回的不是对象")
    tag = str(data.get("tag_name") or "").strip()
    if tag and not accept(tag):
        raise downloader.DownloadError(f"最新 Release {tag} 不是{what}版本（另一方独立发布）")
    return tag


def _latest_via_api_list(timeout: float, accept: TagRule, what: str) -> str:
    """GitHub API 的 Release 列表：最新一条不是要找的一方时，取最近一条正式版本。

    草稿与预发布跳过——它们不能被当成「最新版」推给用户。
    """
    data = downloader.fetch_json(
        f"https://api.github.com/repos/{REPO}/releases?per_page=10", timeout=timeout
    )
    if not isinstance(data, list):
        return ""
    for release in data:
        if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
            continue
        tag = str(release.get("tag_name") or "").strip()
        if accept(tag):
            return tag
    return ""


def _latest_via_redirect(timeout: float, accept: TagRule, what: str) -> str:
    """`/releases/latest` 会 302 到具体 tag 页，比 API 更容易连通。"""
    final = downloader.fetch_final_url(f"https://github.com/{REPO}/releases/latest", timeout=timeout)
    match = _TAG_RE.search(final)
    tag = match.group(1) if match else ""
    if tag and not accept(tag):
        raise downloader.DownloadError(f"最新 Release {tag} 不是{what}版本（另一方独立发布）")
    return tag


def _latest_via_atom(timeout: float, accept: TagRule, what: str) -> str:
    """Release 的 Atom 订阅：第一条满足规则的 tag 就是最新发布的。"""
    text = downloader.fetch_text(f"https://github.com/{REPO}/releases.atom", timeout=timeout)
    for match in _TAG_RE.finditer(text):
        if accept(match.group(1)):
            return match.group(1)
    return ""


def latest_tag(
    *,
    accept: TagRule,
    what: str,
    timeout: float = 8.0,
    cancel: Callable[[], bool] | None = None,
) -> tuple[str, str]:
    """查满足 ``accept`` 的最新正式 Release tag，返回 ``(tag, 错误原因)``。

    全部探测失败时 tag 为空；``what`` 只用于错误文案（「不是核心版本」/「不是启动器版本」）。
    ``cancel()`` 在每个来源之间检查一次：用户要退出时不必等所有来源都超时。
    """
    errors: list[str] = []
    for name, probe in (
        ("api", _latest_via_api),
        ("list", _latest_via_api_list),
        ("redirect", _latest_via_redirect),
        ("atom", _latest_via_atom),
    ):
        if cancel is not None and cancel():
            return "", "已取消"
        try:
            tag = probe(timeout, accept, what).strip()
        except downloader.DownloadError as exc:
            errors.append(f"{name}: {exc}")
            continue
        if tag:
            return tag, ""
    return "", "；".join(errors) or "无法查询最新版本"


def assets(tag: str, timeout: float = 10.0) -> list[Asset]:
    """某个 Release 的资产列表；地址不在 github.com 的直接拒绝。"""
    data = downloader.fetch_json(
        f"https://api.github.com/repos/{REPO}/releases/tags/{tag}", timeout=timeout
    )
    if not isinstance(data, dict):
        raise downloader.DownloadError(f"release {tag} 的资产列表格式不对")
    result: list[Asset] = []
    for item in data.get("assets") or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("browser_download_url") or "")
        if not url.startswith("https://github.com/"):
            raise downloader.DownloadError(f"资产地址不在 github.com：{url}")
        size = item.get("size")
        result.append(Asset(str(item.get("name") or ""), url, size if isinstance(size, int) else 0))
    return result


def page_url(tag: str) -> str:
    """Release 页面地址：取不到资产直链时给用户的兜底。"""
    return f"https://github.com/{REPO}/releases/tag/{tag}"
