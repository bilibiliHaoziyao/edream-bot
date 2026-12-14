"""启动器引导：镜像候选、测速排序、下载回退、sha256 校验、核心包解压切换与更新。"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest

from launcher.core import bootstrap, downloader, paths
from launcher.core.bootstrap import BootstrapError, CoreManager, CoreTooNewError
from launcher.core.settings import DEFAULT_MIRRORS, LauncherSettings

ASSET = "https://github.com/bilibiliHaoziyao/edream-bot/releases/download/v0.3.0/edream-core-win64.zip"
EXE_NAME = "edream.exe" if paths.sys.platform == "win32" else "edream"


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """默认不联网：urlopen 一律失败（用例自己 patch urlopen 时以用例为准）。

    取不到校验值时安装结果标记为「未校验」，正好覆盖被墙用户的路径。
    """

    def _unreachable(request, timeout=None):
        raise OSError("测试环境不联网")

    monkeypatch.setattr(downloader.urllib.request, "urlopen", _unreachable)


def make_core_zip(version: str, *, exe_name: str = EXE_NAME, extra: str = "") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(exe_name, "binary")
        zf.writestr("_internal/python.dll", "lib")
        zf.writestr("core.json", json.dumps({"version": version, "python": "3.11"}))
        if extra:
            zf.writestr("extra.txt", extra)
    return buffer.getvalue()


def make_core_zip_with_exec_bit(version: str, exe_name: str = EXE_NAME) -> bytes:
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

    def fake_download(
        url: str,
        dest: Path,
        *,
        progress=None,
        timeout=60.0,
        max_bytes=None,
        cancel=None,
    ) -> int:
        if cancel is not None and cancel():
            raise downloader.DownloadCancelled(f"{url} 下载已取消")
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


def leftovers(root: Path) -> list[str]:
    """安装过程中应被清理掉的临时文件（压缩包 / staging 目录）。"""
    return [p.name for p in root.glob("core-*.zip")] + [p.name for p in root.glob("core.new*")]


# ---------- 设置 ----------

def test_settings_defaults_and_normalize(tmp_path):
    assert LauncherSettings().mirrors == list(DEFAULT_MIRRORS)
    settings = LauncherSettings(mirrors=[" https://a.example ", "ftp://x", "https://a.example/", ""])
    settings.normalize()
    assert settings.mirrors == ["https://a.example/"]
    assert settings.dropped == ["ftp://x"]

    target = tmp_path / "settings.json"
    settings.direct_first = True
    settings.save(target)
    loaded = LauncherSettings.load(target)
    assert loaded.mirrors == ["https://a.example/"]
    assert loaded.direct_first is True


def test_settings_rejects_plain_http_mirrors():
    """http:// 镜像可被中间人替换核心包，必须拒绝并回显被丢弃的行。"""
    settings = LauncherSettings(mirrors=["http://insecure.example/", "https://ok.example/"])
    settings.normalize()
    assert settings.mirrors == ["https://ok.example/"]
    assert settings.dropped == ["http://insecure.example/"]


def test_settings_load_requires_real_booleans(tmp_path):
    """字符串 "false" 用 bool() 会得到 True：必须按类型判，否则直连优先被悄悄打开。"""
    target = tmp_path / "settings.json"
    target.write_text(
        json.dumps({"mirrors": [], "direct_first": "false", "auto_update": "false"}),
        encoding="utf-8",
    )
    loaded = LauncherSettings.load(target)
    assert loaded.direct_first is False
    assert loaded.auto_update is True  # 非布尔值退回默认值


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


def test_download_with_fallback_does_not_retry_after_cancel(tmp_path, monkeypatch):
    """取消不是「这个源不行」，不能退到下一个源继续下载。"""
    used = serve_downloads(monkeypatch, {"https://good": b"payload"})
    with pytest.raises(downloader.DownloadCancelled):
        downloader.download_with_fallback(
            ["https://good"], tmp_path / "core.zip", cancel=lambda: True
        )
    assert used == []


class _FakeResponse:
    def __init__(self, chunks: list[bytes], content_length: str | None = "6") -> None:
        self._chunks = chunks
        self.headers = {} if content_length is None else {"Content-Length": content_length}

    def read(self, _size: int) -> bytes:
        return self._chunks.pop(0) if self._chunks else b""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_download_streams_and_cleans_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(
        downloader.urllib.request,
        "urlopen",
        lambda req, timeout=None: _FakeResponse([b"abc", b"def"]),
    )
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


def test_download_rejects_oversized_content_length(tmp_path, monkeypatch):
    """Content-Length 声明超限时直接拒绝，不写盘。"""
    monkeypatch.setattr(
        downloader.urllib.request,
        "urlopen",
        lambda req, timeout=None: _FakeResponse([b"abc"], content_length="999"),
    )
    dest = tmp_path / "a.bin"
    with pytest.raises(downloader.DownloadError, match="超过上限"):
        downloader.download("https://x", dest, max_bytes=10)
    assert not dest.exists()
    assert not (tmp_path / "a.bin.part").exists()


def test_download_rejects_oversized_body_without_content_length(tmp_path, monkeypatch):
    """响应体实际超过上限（且没有 Content-Length 预检）时也要中断。"""
    monkeypatch.setattr(
        downloader.urllib.request,
        "urlopen",
        lambda req, timeout=None: _FakeResponse([b"a" * 8, b"b" * 8], content_length=None),
    )
    dest = tmp_path / "a.bin"
    with pytest.raises(downloader.DownloadError, match="超过上限"):
        downloader.download("https://x", dest, max_bytes=10)
    assert not dest.exists()
    assert not (tmp_path / "a.bin.part").exists()


def test_download_cancel_cleans_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(
        downloader.urllib.request,
        "urlopen",
        lambda req, timeout=None: _FakeResponse([b"abc", b"def"]),
    )
    dest = tmp_path / "a.bin"
    with pytest.raises(downloader.DownloadCancelled):
        downloader.download("https://x", dest, cancel=lambda: True)
    assert not dest.exists()
    assert not (tmp_path / "a.bin.part").exists()


# ---------- 核心包引导 ----------

def test_asset_url_and_pinned_tag():
    assert bootstrap.asset_url("v1.2.3").endswith("/v1.2.3/edream-core-win64.zip")
    assert bootstrap.pinned_tag() == f"v{bootstrap.PINNED_CORE_VERSION}"
    assert bootstrap.CORE_ASSET == "edream-core-win64.zip"
    assert bootstrap.CHECKSUM_ASSET == "edream-core-win64.zip.sha256"
    assert bootstrap.checksum_url("v1").endswith("/v1/edream-core-win64.zip.sha256")


def test_launcher_and_core_versions_are_independent():
    """0.5.0 起启动器与核心各自编号：内置的核心版本不是启动器版本，两者也不相等。"""
    import edream

    assert bootstrap.LAUNCHER_VERSION != edream.__version__
    assert bootstrap.PINNED_CORE_VERSION != bootstrap.LAUNCHER_VERSION
    assert bootstrap.pinned_tag() == f"v{edream.__version__}"


def test_is_core_tag():
    assert bootstrap.is_core_tag("v0.5.0")
    assert bootstrap.is_core_tag("v1.2.3-rc1")
    assert bootstrap.is_core_tag(" v2.0.0 ")
    assert not bootstrap.is_core_tag("launcher-v1.0.0")
    assert not bootstrap.is_core_tag("nightly")
    assert not bootstrap.is_core_tag("v")
    assert not bootstrap.is_core_tag("")


def test_tag_version_only_strips_one_leading_v():
    """lstrip("v") 会把 vv1 / v0.4.0-beta 弄坏。"""
    assert bootstrap.tag_version("v0.4.0") == "0.4.0"
    assert bootstrap.tag_version("0.4.0") == "0.4.0"
    assert bootstrap.tag_version("v0.4.0-beta") == "0.4.0-beta"
    assert bootstrap.tag_version("vv1") == "v1"


def _boom(_timeout: float):
    raise downloader.DownloadError("不可达")


def test_detect_latest_tries_api_then_list_then_redirect_then_atom(monkeypatch):
    calls: list[str] = []

    def api(timeout: float) -> str:
        calls.append("api")
        raise downloader.DownloadError("api 被限流")

    def api_list(timeout: float) -> str:
        calls.append("list")
        return ""

    def redirect(timeout: float) -> str:
        calls.append("redirect")
        return "v9.9.9"

    def atom(timeout: float) -> str:
        calls.append("atom")
        return "v0.0.1"

    monkeypatch.setattr(bootstrap, "_latest_via_api", api)
    monkeypatch.setattr(bootstrap, "_latest_via_api_list", api_list)
    monkeypatch.setattr(bootstrap, "_latest_via_redirect", redirect)
    monkeypatch.setattr(bootstrap, "_latest_via_atom", atom)

    assert bootstrap.detect_latest() == ("v9.9.9", "")
    assert calls == ["api", "list", "redirect"]  # 命中即止，不再问 Atom
    assert bootstrap.latest_tag() == "v9.9.9"


def test_latest_tag_falls_back_to_pinned_when_all_probes_fail(monkeypatch):
    for name in ("_latest_via_api", "_latest_via_api_list", "_latest_via_redirect", "_latest_via_atom"):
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


def test_latest_ignores_launcher_releases(monkeypatch):
    """最新一条是启动器自己的 Release 时，要绕过去找到核心版本。"""
    monkeypatch.setattr(
        downloader,
        "fetch_json",
        lambda url, timeout=10.0: (
            {"tag_name": "launcher-v1.0.0"}
            if url.endswith("/releases/latest")
            else [
                {"tag_name": "launcher-v1.0.0", "draft": False, "prerelease": False},
                {"tag_name": "v0.6.0-rc1", "draft": False, "prerelease": True},
                {"tag_name": "v0.5.0", "draft": False, "prerelease": False},
            ]
        ),
    )
    monkeypatch.setattr(
        downloader,
        "fetch_final_url",
        lambda url, timeout=10.0: "https://github.com/x/y/releases/tag/launcher-v1.0.0",
    )
    monkeypatch.setattr(
        downloader,
        "fetch_text",
        lambda url, timeout=10.0: (
            '<feed><entry><link href="https://github.com/x/y/releases/tag/launcher-v1.0.0"/></entry>'
            '<entry><link href="https://github.com/x/y/releases/tag/v0.4.7"/></entry></feed>'
        ),
    )
    # API latest 指向启动器 → 列表里取最近一条正式的核心版本（跳过预发布）
    with pytest.raises(downloader.DownloadError, match="不是核心版本"):
        bootstrap._latest_via_api(1.0)
    assert bootstrap._latest_via_api_list(1.0) == "v0.5.0"
    with pytest.raises(downloader.DownloadError, match="不是核心版本"):
        bootstrap._latest_via_redirect(1.0)
    assert bootstrap._latest_via_atom(1.0) == "v0.4.7"  # 订阅里第一条核心版本
    assert bootstrap.detect_latest() == ("v0.5.0", "")
    assert bootstrap.latest_tag() == "v0.5.0"


def test_latest_via_api_list_skips_draft_and_non_core(monkeypatch):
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
    assert bootstrap._latest_via_api_list(1.0) == "v0.5.0"
    monkeypatch.setattr(downloader, "fetch_json", lambda url, timeout=10.0: {"tag_name": "v1"})
    assert bootstrap._latest_via_api_list(1.0) == ""  # 不是数组：交给下一个来源


def test_api_probes_reject_unexpected_json_shapes(monkeypatch):
    """fetch_json 也接受数组：按对象解析的两个调用方必须自己挡住，不能抛 AttributeError。"""
    monkeypatch.setattr(downloader, "fetch_json", lambda url, timeout=10.0: [{"tag_name": "v1"}])
    with pytest.raises(downloader.DownloadError, match="不是对象"):
        bootstrap._latest_via_api(1.0)
    with pytest.raises(downloader.DownloadError, match="格式不对"):
        bootstrap._sha256_via_api("v1.0.0", 1.0)


class _TextResponse:
    def __init__(self, payload: bytes, final: str) -> None:
        self._payload = payload
        self._final = final

    def read(self, _size: int | None = None) -> bytes:
        return self._payload

    def geturl(self) -> str:
        return self._final

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_fetch_text_and_final_url(monkeypatch):
    monkeypatch.setattr(
        downloader.urllib.request,
        "urlopen",
        lambda req, timeout=None: _TextResponse("你好".encode("utf-8"), "https://x/releases/tag/v1"),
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


def test_fetch_helpers_reject_oversized_body(monkeypatch):
    """响应体超上限直接报错，不把整个响应拉进内存。"""
    payload = b"x" * (downloader.MAX_TEXT_BYTES + 1)
    monkeypatch.setattr(
        downloader.urllib.request,
        "urlopen",
        lambda req, timeout=None: _TextResponse(payload, "https://x"),
    )
    for fetch in (downloader.fetch_text, downloader.fetch_json, downloader.fetch_final_url):
        with pytest.raises(downloader.DownloadError):
            fetch("https://x")


# ---------- sha256 校验值来源 ----------

def test_parse_sha256():
    digest = "a" * 64
    assert bootstrap._parse_sha256(f"{digest}  {bootstrap.CORE_ASSET}\n") == digest
    assert bootstrap._parse_sha256(f"{digest.upper()} *{bootstrap.CORE_ASSET}") == digest
    assert bootstrap._parse_sha256("not-a-digest") == ""
    assert bootstrap._parse_sha256("") == ""
    # 只有哈希没有文件名、或文件名对不上：不能当成本资产的校验值
    assert bootstrap._parse_sha256(digest) == ""
    assert bootstrap._parse_sha256(f"{digest}  other.zip") == ""


def test_expected_sha256_prefers_official_api_asset(monkeypatch):
    calls: list[tuple[str, str]] = []
    digest = "b" * 64

    def fake_fetch_json(url, timeout=10.0):
        calls.append(("json", url))
        return {
            "assets": [
                {
                    "name": bootstrap.CHECKSUM_ASSET,
                    "browser_download_url": "https://github.com/x/y/releases/download/v1/"
                    + bootstrap.CHECKSUM_ASSET,
                }
            ]
        }

    def fake_fetch_text(url, timeout=10.0):
        calls.append(("text", url))
        return f"{digest}  {bootstrap.CORE_ASSET}\n"

    monkeypatch.setattr(downloader, "fetch_json", fake_fetch_json)
    monkeypatch.setattr(downloader, "fetch_text", fake_fetch_text)

    assert bootstrap.expected_sha256("v1") == (digest, "")
    assert calls[0][1] == "https://api.github.com/repos/bilibiliHaoziyao/edream-bot/releases/tags/v1"
    assert calls[1][1].startswith("https://github.com/")  # 校验值只从官方域名取


def test_expected_sha256_falls_back_to_github_direct(monkeypatch):
    digest = "c" * 64
    monkeypatch.setattr(
        downloader,
        "fetch_json",
        lambda url, timeout=10.0: (_ for _ in ()).throw(downloader.DownloadError("被限流")),
    )
    monkeypatch.setattr(downloader, "fetch_text", lambda url, timeout=10.0: f"{digest}  {bootstrap.CORE_ASSET}")
    assert bootstrap.expected_sha256("v1") == (digest, "")


def test_expected_sha256_rejects_non_github_asset_url(monkeypatch):
    """API 返回的资产地址不在 github.com 时不能信任，退回官方直连地址。"""
    digest = "d" * 64
    monkeypatch.setattr(
        downloader,
        "fetch_json",
        lambda url, timeout=10.0: {
            "assets": [
                {
                    "name": bootstrap.CHECKSUM_ASSET,
                    "browser_download_url": "https://evil.example/" + bootstrap.CHECKSUM_ASSET,
                }
            ]
        },
    )
    seen: list[str] = []

    def fake_fetch_text(url, timeout=10.0):
        seen.append(url)
        return f"{digest}  {bootstrap.CORE_ASSET}"

    monkeypatch.setattr(downloader, "fetch_text", fake_fetch_text)
    assert bootstrap.expected_sha256("v1") == (digest, "")
    assert seen == [bootstrap.checksum_url("v1")]


def test_expected_sha256_reports_error_when_unavailable(monkeypatch):
    monkeypatch.setattr(
        downloader,
        "fetch_json",
        lambda url, timeout=10.0: (_ for _ in ()).throw(downloader.DownloadError("被限流")),
    )
    monkeypatch.setattr(
        downloader,
        "fetch_text",
        lambda url, timeout=10.0: (_ for _ in ()).throw(downloader.DownloadError("404")),
    )
    digest, error = bootstrap.expected_sha256("v1")
    assert digest == ""
    assert "被限流" in error and "404" in error


# ---------- 安装 ----------

def test_install_extracts_and_switches(tmp_path, monkeypatch):
    routes = {"https://m1/" + ASSET: make_core_zip("0.3.0")}
    used = serve_downloads(monkeypatch, routes)

    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)
    assert manager.is_ready() is False
    assert manager.installed_version() == ""

    messages: list[str] = []
    result = manager.install(tag="v0.3.0", report=messages.append)
    assert result["version"] == "0.3.0"
    assert result["url"] == "https://m1/" + ASSET
    assert result["verified"] is False  # 测试环境取不到校验值
    assert used == ["https://m1/" + ASSET]
    assert manager.is_ready() is True
    assert manager.installed_version() == "0.3.0"
    assert (manager.core_dir / "_internal" / "python.dll").is_file()
    assert leftovers(tmp_path) == []
    assert any("下载" in message for message in messages)
    assert any("未校验" in message for message in messages)

    status = manager.status()
    assert status.installed is True and status.version == "0.3.0" and status.needs_update is False


def test_install_verifies_sha256_before_extracting(tmp_path, monkeypatch):
    """校验通过才解压；结果标记为已校验。"""
    payload = make_core_zip("0.3.0")
    digest = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(bootstrap, "expected_sha256", lambda tag, timeout=10.0: (digest, ""))
    serve_downloads(monkeypatch, {"https://m1/" + ASSET: payload})
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)

    messages: list[str] = []
    result = manager.install(tag="v0.3.0", report=messages.append)
    assert result["verified"] is True
    assert manager.installed_version() == "0.3.0"
    assert any("sha256" in message for message in messages)


def test_install_switches_source_when_sha256_mismatch(tmp_path, monkeypatch):
    """镜像给的是被篡改的包：校验失败必须换下一个源，而不是装上去。"""
    good = make_core_zip("0.3.0")
    tampered = make_core_zip("0.3.0", extra="evil")
    digest = hashlib.sha256(good).hexdigest()
    monkeypatch.setattr(bootstrap, "expected_sha256", lambda tag, timeout=10.0: (digest, ""))
    used = serve_downloads(
        monkeypatch, {"https://m1/" + ASSET: tampered, ASSET: good}
    )
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)

    result = manager.install(tag="v0.3.0")
    assert result["url"] == ASSET
    assert result["verified"] is True
    assert used == ["https://m1/" + ASSET, ASSET]
    assert manager.installed_version() == "0.3.0"
    assert not (manager.core_dir / "extra.txt").exists()  # 毒包没有落盘
    assert leftovers(tmp_path) == []


def test_install_fails_when_every_source_fails_sha256(tmp_path, monkeypatch):
    monkeypatch.setattr(
        bootstrap, "expected_sha256", lambda tag, timeout=10.0: ("e" * 64, "")
    )
    serve_downloads(monkeypatch, {"https://m1/" + ASSET: make_core_zip("0.3.0")})
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)

    with pytest.raises(BootstrapError, match="sha256") as excinfo:
        manager.install(tag="v0.3.0")
    assert manager.is_ready() is False
    assert leftovers(tmp_path) == []
    # 失败信息要列出已尝试过的源
    assert "https://m1/" + ASSET in str(excinfo.value)
    assert ASSET in str(excinfo.value)


def test_install_marks_unverified_when_checksum_unavailable(tmp_path, monkeypatch):
    """取不到校验值不能静默放行：结果标记未校验，状态里给出警告。"""
    monkeypatch.setattr(
        bootstrap, "expected_sha256", lambda tag, timeout=10.0: ("", "api 被限流")
    )
    serve_downloads(monkeypatch, {"https://m1/" + ASSET: make_core_zip("0.3.0")})
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)

    messages: list[str] = []
    result = manager.install(tag="v0.3.0", report=messages.append)
    assert result["verified"] is False
    assert any("未校验" in message and "api 被限流" in message for message in messages)


def test_install_switches_source_when_manifest_version_mismatch(tmp_path, monkeypatch):
    """解压后清单版本与目标 tag 不一致：换源，不装错版本。"""
    good = make_core_zip("0.3.0")
    wrong = make_core_zip("0.2.9")
    used = serve_downloads(monkeypatch, {"https://m1/" + ASSET: wrong, ASSET: good})
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)

    result = manager.install(tag="v0.3.0")
    assert used == ["https://m1/" + ASSET, ASSET]
    assert result["version"] == "0.3.0"
    assert manager.installed_version() == "0.3.0"


def test_install_rejects_core_requiring_newer_launcher(tmp_path, monkeypatch):
    """版本握手：核心包要求的启动器版本更新时拒绝切换并提示升级启动器。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(EXE_NAME, "binary")
        zf.writestr("core.json", json.dumps({"version": "0.3.0", "launcher_version": "99.0.0"}))
    serve_downloads(monkeypatch, {"https://m1/" + ASSET: buffer.getvalue()})
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)

    with pytest.raises(CoreTooNewError, match="请升级启动器"):
        manager.install(tag="v0.3.0")
    assert manager.is_ready() is False
    assert leftovers(tmp_path) == []


def test_install_accepts_core_for_same_or_older_launcher(tmp_path, monkeypatch):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(EXE_NAME, "binary")
        zf.writestr(
            "core.json",
            json.dumps({"version": "0.3.0", "launcher_version": bootstrap.LAUNCHER_VERSION}),
        )
    serve_downloads(monkeypatch, {"https://m1/" + ASSET: buffer.getvalue()})
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)

    assert manager.install(tag="v0.3.0")["version"] == "0.3.0"
    assert manager.is_ready() is True


def test_install_cancel_leaves_nothing_behind(tmp_path, monkeypatch):
    serve_downloads(monkeypatch, {"https://m1/" + ASSET: make_core_zip("0.3.0")})
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)

    with pytest.raises(downloader.DownloadCancelled):
        manager.install(tag="v0.3.0", cancel=lambda: True)
    assert manager.is_ready() is False
    assert leftovers(tmp_path) == []


def test_update_replaces_old_core(tmp_path, monkeypatch):
    routes = {"https://m1/" + ASSET: make_core_zip("0.3.0")}
    serve_downloads(monkeypatch, routes)
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)
    manager.install(tag="v0.3.0")

    routes["https://m1/" + bootstrap.asset_url("v0.4.0")] = make_core_zip("0.4.0")
    result = manager.install(tag="v0.4.0")
    assert result["version"] == "0.4.0"
    assert manager.installed_version() == "0.4.0"
    assert list(tmp_path.glob("core.old*")) == []  # 旧核心切换后清掉


def test_status_reports_remote_version(tmp_path, monkeypatch):
    monkeypatch.setattr(bootstrap, "detect_latest", lambda timeout=8.0: ("v0.4.0", ""))
    manager = CoreManager(LauncherSettings(), root=tmp_path)
    status = manager.status(check_remote=True)
    assert status.installed is False
    assert status.latest == "0.4.0"
    assert status.tag == "v0.4.0"
    assert status.needs_update is False  # 没装就不算「需要更新」


def test_status_keeps_prerelease_tag_intact(tmp_path, monkeypatch):
    monkeypatch.setattr(bootstrap, "detect_latest", lambda timeout=8.0: ("v0.4.0-beta", ""))
    manager = CoreManager(LauncherSettings(), root=tmp_path)
    assert manager.status(check_remote=True).latest == "0.4.0-beta"


def test_status_reports_error_when_remote_unreachable(tmp_path, monkeypatch):
    """查不到最新版本时必须带错误原因，不能把探测失败当成「已是最新」。"""
    monkeypatch.setattr(bootstrap, "detect_latest", lambda timeout=8.0: ("", "api 被限流"))
    manager = CoreManager(LauncherSettings(), root=tmp_path)
    status = manager.status(check_remote=True)
    assert status.latest == ""
    assert status.error == "api 被限流"
    assert status.needs_update is False


def test_install_warns_and_uses_pinned_when_remote_unreachable(tmp_path, monkeypatch):
    pinned = bootstrap.pinned_tag()
    routes = {bootstrap.asset_url(pinned): make_core_zip(bootstrap.tag_version(pinned))}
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
    serve_downloads(monkeypatch, {"https://m1/" + ASSET: buffer.getvalue()})
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)

    with pytest.raises(BootstrapError, match="非法路径"):
        manager.install(tag="v0.3.0")
    assert leftovers(tmp_path) == []  # 失败不留半成品
    assert manager.is_ready() is False


def test_install_requires_manifest(tmp_path, monkeypatch):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(EXE_NAME, "binary")
    serve_downloads(monkeypatch, {"https://m1/" + ASSET: buffer.getvalue()})
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)

    with pytest.raises(BootstrapError, match="core.json"):
        manager.install(tag="v0.3.0")
    assert leftovers(tmp_path) == []


def test_install_keeps_old_core_when_download_fails(tmp_path, monkeypatch):
    routes = {"https://m1/" + ASSET: make_core_zip("0.3.0")}
    serve_downloads(monkeypatch, routes)
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)
    manager.install(tag="v0.3.0")

    routes.clear()  # 所有地址都不可达
    with pytest.raises(downloader.DownloadError):
        manager.install(tag="v0.4.0")
    assert manager.installed_version() == "0.3.0"  # 旧核心原样保留
    assert manager.is_ready() is True
    assert leftovers(tmp_path) == []


def test_install_rolls_back_when_switch_fails(tmp_path, monkeypatch):
    """切换失败必须把旧核心放回去，不能留下一个没有 core 的启动器。"""
    routes = {"https://m1/" + ASSET: make_core_zip("0.3.0")}
    serve_downloads(monkeypatch, routes)
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)
    manager.install(tag="v0.3.0")

    routes["https://m1/" + bootstrap.asset_url("v0.4.0")] = make_core_zip("0.4.0")
    real_replace = Path.replace
    state = {"fail": True}

    def flaky_replace(self: Path, target):
        if state["fail"] and self.name.startswith("core.new"):
            raise OSError("模拟切换失败")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)
    with pytest.raises(BootstrapError, match="切换核心目录失败"):
        manager.install(tag="v0.4.0")

    state["fail"] = False
    assert manager.is_ready() is True
    assert manager.installed_version() == "0.3.0"
    assert leftovers(tmp_path) == []


def test_recover_restores_interrupted_switch(tmp_path, monkeypatch):
    """切换中途被杀（只剩 core.old-*）时，下次启动必须自动回滚。"""
    serve_downloads(monkeypatch, {"https://m1/" + ASSET: make_core_zip("0.3.0")})
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)
    manager.install(tag="v0.3.0")

    manager.core_dir.replace(tmp_path / "core.old-1700000000-1")
    assert manager.is_ready() is False

    recovered = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)
    assert recovered.is_ready() is True
    assert recovered.installed_version() == "0.3.0"
    assert list(tmp_path.glob("core.old*")) == []


def test_recover_ignores_incomplete_old_core(tmp_path):
    broken = tmp_path / "core.old-1700000000-1"
    broken.mkdir(parents=True)
    (broken / "core.json").write_text("{}", encoding="utf-8")  # 缺可执行文件
    manager = CoreManager(LauncherSettings(), root=tmp_path)
    assert manager.is_ready() is False
    assert manager.core_dir.exists() is False


def test_install_preserves_executable_bit(tmp_path, monkeypatch):
    serve_downloads(
        monkeypatch, {"https://m1/" + ASSET: make_core_zip_with_exec_bit("0.3.0")}
    )
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)
    manager.install(tag="v0.3.0")
    assert manager.is_ready() is True
    if paths.sys.platform != "win32":
        assert (manager.core_dir / EXE_NAME).stat().st_mode & 0o111


def test_install_uses_unique_staging_per_call(tmp_path, monkeypatch):
    """staging 带 PID/随机后缀：双实例不会互踩，失败也不留半成品。"""
    names: list[str] = []
    serve_downloads(monkeypatch, {"https://m1/" + ASSET: make_core_zip("0.3.0")})
    fake_download = downloader.download

    def spy_download(url, dest, **kwargs):
        names.append(Path(dest).name)
        return fake_download(url, dest, **kwargs)

    monkeypatch.setattr(downloader, "download", spy_download)
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)
    manager.install(tag="v0.3.0")
    manager.install(tag="v0.3.0")
    assert len(set(names)) == 2
    assert all(name.startswith("core-") and name.endswith(".zip") for name in names)
    assert leftovers(tmp_path) == []


def test_settings_persist_through_manager(tmp_path):
    manager = CoreManager(LauncherSettings(), root=tmp_path)
    manager.update_settings(LauncherSettings(mirrors=["https://m2/"], direct_first=True))
    assert (tmp_path / "settings.json").is_file()
    reloaded = CoreManager(root=tmp_path)
    assert reloaded.settings.mirrors == ["https://m2/"]
    assert reloaded.settings.direct_first is True


def test_settings_save_is_atomic_and_leaves_no_temp_file(tmp_path):
    target = tmp_path / "settings.json"
    LauncherSettings(mirrors=["https://a.example/"]).save(target)
    LauncherSettings(mirrors=["https://b.example/"]).save(target)
    assert [item.name for item in tmp_path.iterdir()] == ["settings.json"]
    assert LauncherSettings.load(target).mirrors == ["https://b.example/"]


def test_needs_update_only_when_remote_is_newer():
    from launcher.core.bootstrap import CoreStatus

    assert CoreStatus(installed=True, version="0.4.6", latest="0.4.7").needs_update is True
    assert CoreStatus(installed=True, version="0.4.7", latest="0.4.7").needs_update is False
    # 本地比远端新（预发布 / 手装的 tag / release 被删）：不能判成有更新，否则一点就降级
    assert CoreStatus(installed=True, version="0.4.8", latest="0.4.7").needs_update is False
    # 字符串比较会把 0.9.0 当成比 0.10.0 新
    assert CoreStatus(installed=True, version="0.9.0", latest="0.10.0").needs_update is True
    assert CoreStatus(installed=False, version="0.4.6", latest="0.4.7").needs_update is False
    assert CoreStatus(installed=True, version="0.4.6", latest="").needs_update is False


def test_extract_drops_setuid_and_setgid_bits(tmp_path):
    """恶意 zip 里的 setuid / setgid 位不能跟着可执行文件落盘。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        info = zipfile.ZipInfo(EXE_NAME)
        info.external_attr = 0o6755 << 16  # setuid + setgid + 可执行
        zf.writestr(info, "binary")
    archive = tmp_path / "core.zip"
    archive.write_bytes(buffer.getvalue())
    target = tmp_path / "out"
    bootstrap._extract(archive, target)
    if paths.sys.platform != "win32":
        mode = (target / EXE_NAME).stat().st_mode
        assert mode & 0o111  # 可执行位保留
        assert mode & 0o6000 == 0  # setuid / setgid 被剥掉


def test_install_is_rejected_while_another_one_runs(tmp_path, monkeypatch):
    serve_downloads(monkeypatch, {"https://m1/" + ASSET: make_core_zip("0.3.0")})
    manager = CoreManager(LauncherSettings(mirrors=["https://m1/"]), root=tmp_path)

    manager._busy.acquire()  # 模拟另一个安装正在进行
    try:
        with pytest.raises(BootstrapError, match="正在安装"):
            manager.install(tag="v0.3.0")
        with pytest.raises(BootstrapError, match="正在安装"):
            manager.uninstall()
    finally:
        manager._busy.release()

    assert manager.install(tag="v0.3.0")["version"] == "0.3.0"  # 锁释放后照常
