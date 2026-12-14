"""GitHub Release 查询：按 tag 规则找最新版、取资产地址。"""

from __future__ import annotations

import pytest

from launcher.core import downloader, releases
from launcher.core.bootstrap import is_core_tag


def _boom(_timeout: float, _accept, _what: str):
    raise downloader.DownloadError("不可达")


def test_latest_tag_tries_api_then_list_then_redirect_then_atom(monkeypatch):
    calls: list[str] = []

    def api(timeout: float, accept, what: str) -> str:
        calls.append("api")
        raise downloader.DownloadError("api 被限流")

    def api_list(timeout: float, accept, what: str) -> str:
        calls.append("list")
        return ""

    def redirect(timeout: float, accept, what: str) -> str:
        calls.append("redirect")
        return "v9.9.9"

    def atom(timeout: float, accept, what: str) -> str:
        calls.append("atom")
        return "v0.0.1"

    monkeypatch.setattr(releases, "_latest_via_api", api)
    monkeypatch.setattr(releases, "_latest_via_api_list", api_list)
    monkeypatch.setattr(releases, "_latest_via_redirect", redirect)
    monkeypatch.setattr(releases, "_latest_via_atom", atom)

    assert releases.latest_tag(accept=is_core_tag, what="核心") == ("v9.9.9", "")
    assert calls == ["api", "list", "redirect"]  # 命中即止，不再问 Atom


def test_latest_tag_reports_error_when_all_probes_fail(monkeypatch):
    for name in ("_latest_via_api", "_latest_via_api_list", "_latest_via_redirect", "_latest_via_atom"):
        monkeypatch.setattr(releases, name, _boom)

    tag, error = releases.latest_tag(accept=is_core_tag, what="核心")
    assert tag == ""
    assert "不可达" in error


def test_redirect_and_atom_parse_tag(monkeypatch):
    monkeypatch.setattr(
        downloader,
        "fetch_final_url",
        lambda url, timeout=10.0: "https://github.com/x/y/releases/tag/v1.2.3?from=feed",
    )
    monkeypatch.setattr(
        downloader,
        "fetch_text",
        lambda url, timeout=10.0: (
            '<feed><entry><link href="https://github.com/x/y/releases/tag/v2.0.0"/></entry>'
            '<entry><link href="https://github.com/x/y/releases/tag/v1.9.0"/></entry></feed>'
        ),
    )
    assert releases._latest_via_redirect(1.0, is_core_tag, "核心") == "v1.2.3"
    assert releases._latest_via_atom(1.0, is_core_tag, "核心") == "v2.0.0"  # 订阅第一条就是最新


def test_latest_ignores_the_other_partys_releases(monkeypatch):
    """最新一条是启动器自己的 Release 时，要绕过去找到核心版本。"""
    monkeypatch.setattr(
        downloader,
        "fetch_json",
        lambda url, timeout=10.0: (
            {"tag_name": "launcher-v1.0.0.1"}
            if url.endswith("/releases/latest")
            else [
                {"tag_name": "launcher-v1.0.0.1", "draft": False, "prerelease": False},
                {"tag_name": "v0.6.0-rc1", "draft": False, "prerelease": True},
                {"tag_name": "v0.5.0", "draft": False, "prerelease": False},
            ]
        ),
    )
    monkeypatch.setattr(
        downloader,
        "fetch_final_url",
        lambda url, timeout=10.0: "https://github.com/x/y/releases/tag/launcher-v1.0.0.1",
    )
    monkeypatch.setattr(
        downloader,
        "fetch_text",
        lambda url, timeout=10.0: (
            '<feed><entry><link href="https://github.com/x/y/releases/tag/launcher-v1.0.0.1"/></entry>'
            '<entry><link href="https://github.com/x/y/releases/tag/v0.4.7"/></entry></feed>'
        ),
    )
    # API latest 指向启动器 → 列表里取最近一条正式的核心版本（跳过预发布）
    with pytest.raises(downloader.DownloadError, match="不是核心版本"):
        releases._latest_via_api(1.0, is_core_tag, "核心")
    assert releases._latest_via_api_list(1.0, is_core_tag, "核心") == "v0.5.0"
    with pytest.raises(downloader.DownloadError, match="不是核心版本"):
        releases._latest_via_redirect(1.0, is_core_tag, "核心")
    assert releases._latest_via_atom(1.0, is_core_tag, "核心") == "v0.4.7"  # 订阅里第一条核心版本
    assert releases.latest_tag(accept=is_core_tag, what="核心") == ("v0.5.0", "")


def test_latest_via_api_list_skips_draft_and_unaccepted(monkeypatch):
    monkeypatch.setattr(
        downloader,
        "fetch_json",
        lambda url, timeout=10.0: [
            {"tag_name": "v0.7.0", "draft": True, "prerelease": False},
            "不是对象",
            {"tag_name": "nightly", "draft": False, "prerelease": False},
            {"tag_name": "v0.5.0", "draft": False, "prerelease": False},
        ],
    )
    assert releases._latest_via_api_list(1.0, is_core_tag, "核心") == "v0.5.0"
    monkeypatch.setattr(downloader, "fetch_json", lambda url, timeout=10.0: {"tag_name": "v1"})
    assert releases._latest_via_api_list(1.0, is_core_tag, "核心") == ""  # 不是数组：交给下一个来源


def test_latest_via_api_rejects_unexpected_json_shape(monkeypatch):
    monkeypatch.setattr(downloader, "fetch_json", lambda url, timeout=10.0: [{"tag_name": "v1"}])
    with pytest.raises(downloader.DownloadError, match="不是对象"):
        releases._latest_via_api(1.0, is_core_tag, "核心")


def test_latest_tag_stops_between_probes_when_cancelled(monkeypatch):
    """用户要退出时不必等所有来源都超时：cancel() 在来源之间生效。"""
    calls: list[str] = []

    def api(timeout: float, accept, what: str) -> str:
        calls.append("api")
        raise downloader.DownloadError("被限流")

    for name in ("_latest_via_api", "_latest_via_api_list", "_latest_via_redirect", "_latest_via_atom"):
        monkeypatch.setattr(releases, name, api)

    assert releases.latest_tag(accept=is_core_tag, what="核心", cancel=lambda: True) == ("", "已取消")
    assert calls == []  # 第一个来源之前就被取消
    calls.clear()
    assert releases.latest_tag(accept=is_core_tag, what="核心", cancel=lambda: len(calls) >= 1) == (
        "",
        "已取消",
    )
    assert calls == ["api"]  # 第二个来源之前停下


def test_assets_only_from_github(monkeypatch):
    monkeypatch.setattr(
        downloader,
        "fetch_json",
        lambda url, timeout=10.0: {
            "assets": [
                {"name": "a.zip", "browser_download_url": "https://github.com/x/y/a.zip", "size": 12},
                {"name": "b.zip", "browser_download_url": "https://github.com/x/y/b.zip"},
                "不是对象",
            ]
        },
    )
    listed = releases.assets("v1")
    assert [(a.name, a.url, a.size) for a in listed] == [
        ("a.zip", "https://github.com/x/y/a.zip", 12),
        ("b.zip", "https://github.com/x/y/b.zip", 0),
    ]

    monkeypatch.setattr(
        downloader,
        "fetch_json",
        lambda url, timeout=10.0: {
            "assets": [{"name": "a.zip", "browser_download_url": "https://evil.example/a.zip"}]
        },
    )
    with pytest.raises(downloader.DownloadError, match="不在 github.com"):
        releases.assets("v1")

    monkeypatch.setattr(downloader, "fetch_json", lambda url, timeout=10.0: [{"assets": []}])
    with pytest.raises(downloader.DownloadError, match="格式不对"):
        releases.assets("v1")


def test_page_url():
    assert releases.page_url("launcher-v1.0.0.1") == (
        "https://github.com/bilibiliHaoziyao/edream-bot/releases/tag/launcher-v1.0.0.1"
    )
