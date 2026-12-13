"""启动器引导：镜像候选、测速排序、下载回退、核心包解压切换与更新。"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from launcher.core import bootstrap, downloader, paths
from launcher.core.bootstrap import BootstrapError, CoreManager
from launcher.core.settings import DEFAULT_MIRRORS, LauncherSettings

ASSET = "https://github.com/bilibiliHaoziyao/edream-bot/releases/download/v0.3.0/edream-core-win64.zip"


def make_core_zip(version: str, *, exe_name: str = "edream") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(exe_name, "binary")
        zf.writestr("_internal/python.dll", "lib")
        zf.writestr("core.json", json.dumps({"version": version, "python": "3.11"}))
    return buffer.getvalue()


def make_core_zip_with_exec_bit(version: str, exe_name: str = "edream") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        info = zipfile.ZipInfo(exe_name)
        info.external_attr = 0o755 << 16  # zip 里带可执行位
        zf.writestr(info, "binary")
        zf.writestr("core.json", json.dumps({"version": version}))
    return buffer.getvalue()


def serve_downloads(monkeypatch, routes: dict[str, bytes]) -> list[str]:
    """把 downloader.download 换成查表，记录实际用到的地址。"""
    used: list[str] = []

    def fake_download(url: str, dest: Path, *, progress=None, timeout=60.0) -> int:
        if url not in routes:
            raise downloader.DownloadError(f"{url} 下载失败: 404")
        data = routes[url]
        if progress is not None:
            progress(len(data), len(data))
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(data)
        used.append(url)
        return len(data)

    monkeypatch.setattr(downloader, "download", fake_download)
    monkeypatch.setattr(downloader, "probe", lambda url, timeout=6.0: 0.1 if url in routes else None)
    return used


# ---------- 设置 ----------

def test_settings_defaults_and_normalize(tmp_path):
    assert LauncherSettings().mirrors == list(DEFAULT_MIRRORS)
    settings = LauncherSettings(mirrors=[" https://a.example ", "ftp://x", "https://a.example/", ""])
    settings.normalize()
    assert settings.mirrors == ["https://a.example/"]

    target = tmp_path / "settings.json"
    settings.direct_first = True
    settings.save(target)
    loaded = LauncherSettings.load(target)
    assert loaded.mirrors == ["https://a.example/"]
    assert loaded.direct_first is True


def test_settings_load_tolerates_garbage(tmp_path):
    broken = tmp_path / "settings.json"
    broken.write_text("{not json", encoding="utf-8")
    assert LauncherSettings.load(broken).mirrors == list(DEFAULT_MIRRORS)
    assert LauncherSettings.load(tmp_path / "missing.json").auto_update is True


# ---------- 下载器 ----------

def test_candidate_urls_order():
    mirrors = ["https://m1/", "https://m2/"]
    mirrored = downloader.candidate_urls(ASSET, mirrors)
    assert mirrored[0] == "https://m1/" + ASSET
    assert mirrored[-1] == ASSET  # 直连兜底在最后

    direct = downloader.candidate_urls(ASSET, mirrors, direct_first=True)
    assert direct[0] == ASSET
    assert direct[1] == "https://m1/" + ASSET

    # 镜像列表为空时只剩直连
    assert downloader.candidate_urls(ASSET, []) == [ASSET]


def test_rank_urls_orders_by_latency_and_keeps_unreachable_last(monkeypatch):
    latency = {"https://slow": 0.9, "https://fast": 0.05, "https://dead": None}
    monkeypatch.setattr(downloader, "probe", lambda url, timeout=6.0: latency[url])
    ranked = downloader.rank_urls(["https://slow", "https://dead", "https://fast"])
    assert ranked == ["https://fast", "https://slow", "https://dead"]
    assert downloader.rank_urls([]) == []


def test_download_with_fallback_tries_next_on_failure(tmp_path, monkeypatch):
    used = serve_downloads(monkeypatch, {"https://good": b"payload"})
    dest = tmp_path / "core.zip"
    url, size = downloader.download_with_fallback(["https://bad", "https://good"], dest)
    assert url == "https://good"
    assert size == len(b"payload")
    assert dest.read_bytes() == b"payload"
    assert used == ["https://good"]

    with pytest.raises(downloader.DownloadError):
        downloader.download_with_fallback(["https://bad"], dest)


def test_download_streams_and_cleans_partial(tmp_path, monkeypatch):
    class FakeResponse:
        headers = {"Content-Length": "6"}

        def __init__(self) -> None:
            self._chunks = [b"abc", b"def"]

        def read(self, _size: int) -> bytes:
            return self._chunks.pop(0) if self._chunks else b""

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(downloader.urllib.request, "urlopen", lambda req, timeout=None: FakeResponse())
    seen: list[tuple[int, int]] = []
    dest = tmp_path / "a.bin"
    assert downloader.download("https://x", dest, progress=lambda d, t: seen.append((d, t))) == 6
    assert seen == [(3, 6), (6, 6)]
    assert not (tmp_path / "a.bin.part").exists()

    monkeypatch.setattr(
        downloader.urllib.request,
        "urlopen",
        lambda req, timeout=None: (_ for _ in ()).throw(OSError("reset")),
    )
    with pytest.raises(downloader.DownloadError):
        downloader.download("https://x", dest)
    assert not (tmp_path / "a.bin.part").exists()


# ---------- 核心包引导 ----------

def test_asset_url_and_pinned_tag():
    assert bootstrap.asset_url("v1.2.3").endswith("/v1.2.3/edream-core-win64.zip")
    assert bootstrap.pinned_tag().startswith("v")
    assert bootstrap.CORE_ASSET == "edream-core-win64.zip"


def _boom(_timeout: float):
    raise downloader.DownloadError("不可达")


def test_detect_latest_tries_api_then_redirect_then_atom(monkeypatch):
    calls: list[str] = []

    def api(timeout: float) -> str:
        calls.append("api")
        raise downloader.DownloadError("api 被限流")

    def redirect(timeout: float) -> str:
        calls.append("redirect")
        return "v9.9.9"

    def atom(timeout: float) -> str:
        calls.append("atom")
        return "v0.0.1"

    monkeypatch.setattr(bootstrap, "_latest_via_api", api)
    monkeypatch.setattr(bootstrap, "_latest_via_redirect", redirect)
    monkeypatch.setattr(bootstrap, "_latest_via_atom", atom)

    assert bootstrap.detect_latest() == ("v9.9.9", "")
    assert calls == ["api", "redirect"]  # 命中即止，不再问 Atom
    assert bootstrap.latest_tag() == "v9.9.9"


def test_latest_tag_falls_back_to_pinned_when_all_probes_fail(monkeypatch):
    for name in ("_latest_via_api", "_latest_via_redirect", "_latest_via_atom"):
        monkeypatch.setattr(bootstrap, name, _boom)

    tag, error = bootstrap.detect_latest()
    assert tag == ""
    assert "不可达" in error
    assert bootstrap.latest_tag() == bootstrap.pinned_tag()


def test_latest_via_redirect_and_atom_parse_tag(monkeypatch):
    monkeypatch.setattr(
        downloader,
        "fetch_final_url",
        lambda url, timeout=10.0: "https://github.com/x/y/releases/tag/v1.2.3",
    )
    monkeypatch.setattr(
        downloader,
        "fetch_text",
        lambda url, timeout=10.0: (
            '<feed><entry><link href="https://github.com/x/y/releases/tag/v2.0.0"/></entry>'
            '<entry><link href="https://github.com/x/y/releases/tag/v1.9.0"/></entry></feed>'
        ),
    )
    assert bootstrap._latest_via_redirect(1.0) == "v1.2.3"
    assert bootstrap._latest_via_atom(1.0) == "v2.0.0"  # 订阅第一条就是最新


def test_fetch_text_and_final_url(monkeypatch):
    class FakeResponse:
        def __init__(self, payload: bytes, final: str) -> None:
            self._payload = payload
            self._final = final

        def read(self) -> bytes:
            return self._payload

        def geturl(self) -> str:
            return self._final

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(
        downloader.urllib.request,
        "urlopen",
        lambda req, timeout=None: FakeResponse("你好".encode("utf-8"), "https://x/releases/tag/v1"),
    )
    assert downloader.fetch_text("https://x") == "你好"
    assert downloader.fetch_final_url("https://x") == "https://x/releases/tag/v1"

    monkeypatch.setattr(
        downloader.urllib.request,
        "urlopen",
        lambda req, timeout=None: (_ for _ in ()).throw(OSError("reset")),
    )
    with pytest.raises(downloader.DownloadError):
        downloader.fetch_text("https://x")
    with pytest.raises(downloader.DownloadError):
        downloader.fetch_final_url("https://x")


def test_install_extracts_and_switches(tmp_path, monkeypatch):
    exe_name = "edream.exe" if paths.sys.platform == "win32" else "edream"
    routes = {"https://m1/" + ASSET: make_core_zip("0.3.0", exe_name=exe_name)}
    used = serve_downloads(monkeypatch, routes)

    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)
    assert manager.is_ready() is False
    assert manager.installed_version() == ""

    messages: list[str] = []
    result = manager.install(tag="v0.3.0", report=messages.append)
    assert result["version"] == "0.3.0"
    assert result["url"] == "https://m1/" + ASSET
    assert used == ["https://m1/" + ASSET]
    assert manager.is_ready() is True
    assert manager.installed_version() == "0.3.0"
    assert (manager.core_dir / "_internal" / "python.dll").is_file()
    assert not (tmp_path / "core.zip").exists()  # 压缩包用完即删
    assert not (tmp_path / "core.new").exists()
    assert any("下载" in message for message in messages)

    status = manager.status()
    assert status.installed is True and status.version == "0.3.0" and status.needs_update is False


def test_update_replaces_old_core(tmp_path, monkeypatch):
    exe_name = "edream.exe" if paths.sys.platform == "win32" else "edream"
    routes = {"https://m1/" + ASSET: make_core_zip("0.3.0", exe_name=exe_name)}
    serve_downloads(monkeypatch, routes)
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)
    manager.install(tag="v0.3.0")

    routes["https://m1/" + bootstrap.asset_url("v0.4.0")] = make_core_zip("0.4.0", exe_name=exe_name)
    result = manager.install(tag="v0.4.0")
    assert result["version"] == "0.4.0"
    assert manager.installed_version() == "0.4.0"
    assert not (tmp_path / "core.old").exists()  # 旧核心切换后清掉


def test_status_reports_remote_version(tmp_path, monkeypatch):
    monkeypatch.setattr(bootstrap, "detect_latest", lambda timeout=8.0: ("v0.4.0", ""))
    manager = CoreManager(LauncherSettings(), root=tmp_path)
    status = manager.status(check_remote=True)
    assert status.installed is False
    assert status.latest == "0.4.0"
    assert status.tag == "v0.4.0"
    assert status.needs_update is False  # 没装就不算「需要更新」


def test_status_reports_error_when_remote_unreachable(tmp_path, monkeypatch):
    """查不到最新版本时必须带错误原因，不能把探测失败当成「已是最新」。"""
    monkeypatch.setattr(bootstrap, "detect_latest", lambda timeout=8.0: ("", "api 被限流"))
    manager = CoreManager(LauncherSettings(), root=tmp_path)
    status = manager.status(check_remote=True)
    assert status.latest == ""
    assert status.error == "api 被限流"
    assert status.needs_update is False


def test_install_warns_and_uses_pinned_when_remote_unreachable(tmp_path, monkeypatch):
    exe_name = "edream.exe" if paths.sys.platform == "win32" else "edream"
    pinned = bootstrap.pinned_tag()
    routes = {bootstrap.asset_url(pinned): make_core_zip("9.9.9", exe_name=exe_name)}
    serve_downloads(monkeypatch, routes)
    monkeypatch.setattr(bootstrap, "detect_latest", lambda timeout=8.0: ("", "api 被限流"))

    manager = CoreManager(LauncherSettings(mirrors=[]), root=tmp_path)
    messages: list[str] = []
    result = manager.install(report=messages.append)
    assert result["tag"] == pinned
    assert any("无法查询最新版本" in message for message in messages)


def test_install_rejects_unsafe_zip(tmp_path, monkeypatch):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("../evil.txt", "boom")
    routes = {"https://m1/" + ASSET: buffer.getvalue()}
    serve_downloads(monkeypatch, routes)
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)

    with pytest.raises(BootstrapError, match="非法路径"):
        manager.install(tag="v0.3.0")
    assert not (tmp_path / "core.new").exists()  # 失败不留半成品
    assert manager.is_ready() is False


def test_install_requires_manifest(tmp_path, monkeypatch):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("edream.exe", "binary")
    serve_downloads(monkeypatch, {"https://m1/" + ASSET: buffer.getvalue()})
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)

    with pytest.raises(BootstrapError, match="core.json"):
        manager.install(tag="v0.3.0")


def test_install_keeps_old_core_when_download_fails(tmp_path, monkeypatch):
    exe_name = "edream.exe" if paths.sys.platform == "win32" else "edream"
    routes = {"https://m1/" + ASSET: make_core_zip("0.3.0", exe_name=exe_name)}
    serve_downloads(monkeypatch, routes)
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)
    manager.install(tag="v0.3.0")

    routes.clear()  # 所有地址都不可达
    with pytest.raises(downloader.DownloadError):
        manager.install(tag="v0.4.0")
    assert manager.installed_version() == "0.3.0"  # 旧核心原样保留
    assert manager.is_ready() is True


def test_install_preserves_executable_bit(tmp_path, monkeypatch):
    exe_name = "edream.exe" if paths.sys.platform == "win32" else "edream"
    serve_downloads(
        monkeypatch,
        {"https://m1/" + ASSET: make_core_zip_with_exec_bit("0.3.0", exe_name=exe_name)},
    )
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)
    manager.install(tag="v0.3.0")
    assert manager.is_ready() is True
    if paths.sys.platform != "win32":
        assert (manager.core_dir / exe_name).stat().st_mode & 0o111


def test_settings_persist_through_manager(tmp_path):
    manager = CoreManager(LauncherSettings(), root=tmp_path)
    manager.update_settings(LauncherSettings(mirrors=["https://m2/"], direct_first=True))
    assert (tmp_path / "settings.json").is_file()
    reloaded = CoreManager(root=tmp_path)
    assert reloaded.settings.mirrors == ["https://m2/"]
    assert reloaded.settings.direct_first is True
