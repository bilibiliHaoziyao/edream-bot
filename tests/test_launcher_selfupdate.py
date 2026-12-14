"""启动器自更新检查：识别 launcher-v* tag、版本比较、给出安装程序下载地址。"""

from __future__ import annotations

from launcher.core import downloader, releases, selfupdate
from launcher.core.bootstrap import version_tuple


def _latest(tag: str):
    return lambda *, accept, what, timeout=8.0, cancel=None: (
        (tag, "") if accept(tag) else ("", "规则不符")
    )


def test_is_launcher_tag():
    assert selfupdate.is_launcher_tag("launcher-v1.0.0.1")
    assert selfupdate.is_launcher_tag("launcher-v1.0.0")
    assert not selfupdate.is_launcher_tag("v0.5.0")
    assert not selfupdate.is_launcher_tag("launcher-v")
    assert not selfupdate.is_launcher_tag("launcher")
    assert not selfupdate.is_launcher_tag("")


def test_tag_version_strips_only_the_prefix():
    assert selfupdate.tag_version("launcher-v1.0.0.1") == "1.0.0.1"
    assert selfupdate.tag_version("1.0.0.1") == "1.0.0.1"


def test_version_tuple_compares_four_part_versions():
    assert version_tuple("1.0.0.1") > version_tuple("1.0.0")
    assert version_tuple("1.0.0.2") > version_tuple("1.0.0.1")
    assert version_tuple("1.0.1") > version_tuple("1.0.0.9")
    assert version_tuple("1.0.0.1") == version_tuple("1.0.0.1")


def test_needs_update():
    assert selfupdate.LauncherStatus(version="1.0.0", latest="1.0.0.1").needs_update is True
    assert selfupdate.LauncherStatus(version="1.0.0.1", latest="1.0.0.1").needs_update is False
    assert selfupdate.LauncherStatus(version="1.0.0.2", latest="1.0.0.1").needs_update is False
    assert selfupdate.LauncherStatus(version="1.0.0.1", latest="1.0.1").needs_update is True
    assert selfupdate.LauncherStatus().needs_update is False  # 没查到最新版


def test_check_up_to_date_does_not_look_up_assets(monkeypatch):
    monkeypatch.setattr(releases, "latest_tag", _latest(f"launcher-v{selfupdate.LAUNCHER_VERSION}"))

    def fail(*_args, **_kwargs):
        raise AssertionError("已是最新时不该再查资产")

    monkeypatch.setattr(releases, "assets", fail)

    status = selfupdate.check()
    assert status.needs_update is False
    assert status.latest == status.version
    assert status.url == ""
    assert status.error == ""


def test_check_returns_installer_download_url(monkeypatch):
    monkeypatch.setattr(releases, "latest_tag", _latest("launcher-v9.9.9"))
    monkeypatch.setattr(
        releases,
        "assets",
        lambda tag, timeout=10.0: [
            releases.Asset(
                "edream-launcher-9.9.9-win64.zip",
                "https://github.com/x/y/releases/download/launcher-v9.9.9/edream-launcher-9.9.9-win64.zip",
                1,
            ),
            releases.Asset(
                "edream-launcher-setup-9.9.9.exe",
                "https://github.com/x/y/releases/download/launcher-v9.9.9/edream-launcher-setup-9.9.9.exe",
                2,
            ),
        ],
    )

    status = selfupdate.check()
    assert status.needs_update is True
    assert status.tag == "launcher-v9.9.9"
    assert status.latest == "9.9.9"
    assert status.url.endswith("/launcher-v9.9.9/edream-launcher-setup-9.9.9.exe")
    assert status.size == 2


def test_check_falls_back_to_release_page(monkeypatch):
    monkeypatch.setattr(releases, "latest_tag", _latest("launcher-v9.9.9"))

    def unreachable(tag, timeout=10.0):
        raise downloader.DownloadError("被限流")

    monkeypatch.setattr(releases, "assets", unreachable)
    status = selfupdate.check()
    assert status.needs_update is True
    assert status.url == releases.page_url("launcher-v9.9.9")
    assert status.size == 0

    # Release 里没有安装程序（只有别的资产）时同样退回页面
    monkeypatch.setattr(
        releases, "assets", lambda tag, timeout=10.0: [releases.Asset("notes.txt", "https://github.com/x/y/notes.txt", 1)]
    )
    assert selfupdate.check().url == releases.page_url("launcher-v9.9.9")


def test_check_reports_error_when_unreachable(monkeypatch):
    monkeypatch.setattr(
        releases,
        "latest_tag",
        lambda *, accept, what, timeout=8.0, cancel=None: ("", "api 被限流"),
    )

    status = selfupdate.check()
    assert status.error == "api 被限流"
    assert status.needs_update is False
    assert status.url == ""


def test_check_ignores_core_releases(monkeypatch):
    """最新一条是核心 Release 时不能当成启动器更新：交给 latest_tag 的规则过滤。"""
    monkeypatch.setattr(
        downloader,
        "fetch_json",
        lambda url, timeout=10.0: (
            {"tag_name": "v0.6.0"}
            if url.endswith("/releases/latest")
            else [
                {"tag_name": "v0.6.0", "draft": False, "prerelease": False},
                {"tag_name": "launcher-v1.0.0", "draft": False, "prerelease": False},
            ]
        ),
    )
    status = selfupdate.check()
    assert status.tag == "launcher-v1.0.0"
    assert status.needs_update is False
