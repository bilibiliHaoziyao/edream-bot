"""核心包引导：检查 / 下载 / 解压 / 切换 / 更新。

启动器本体不含任何 edream 代码。首次进入时从 GitHub Release 拉取预打包的核心
（``edream-core-win64.zip``：Python + edream + 全部依赖），解压到 ``runtime/core``
后由它提供 ``edream start`` 服务。更新走同一条路：下新包 → 解到临时目录 →
原子切换，旧目录留作 ``core.old`` 以便失败时回退。
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from launcher import __version__ as LAUNCHER_VERSION
from launcher.core import downloader, paths
from launcher.core.settings import LauncherSettings

logger = logging.getLogger("launcher.core")

REPO = "bilibiliHaoziyao/edream-bot"
CORE_ASSET = "edream-core-win64.zip"
MAX_CORE_BYTES = 2 * 1024 * 1024 * 1024  # 压缩包上限 2GB，防止被恶意大文件撑爆磁盘

StatusCallback = Callable[[str], None]


class BootstrapError(Exception):
    """核心包下载 / 解压 / 切换失败。"""


@dataclass(frozen=True)
class CoreStatus:
    installed: bool
    version: str
    latest: str = ""
    tag: str = ""
    error: str = ""

    @property
    def needs_update(self) -> bool:
        return bool(self.installed and self.latest and self.latest != self.version)


def pinned_tag() -> str:
    """与启动器同版本的 tag：GitHub API 不可达时的已知可用版本。"""
    return f"v{LAUNCHER_VERSION}"


def asset_url(tag: str) -> str:
    return f"https://github.com/{REPO}/releases/download/{tag}/{CORE_ASSET}"


def _latest_via_api(timeout: float) -> str:
    """GitHub API：最准，但未登录时经常被限流或连不上。"""
    data = downloader.fetch_json(
        f"https://api.github.com/repos/{REPO}/releases/latest", timeout=timeout
    )
    return str(data.get("tag_name") or "").strip()


def _latest_via_redirect(timeout: float) -> str:
    """`/releases/latest` 会 302 到具体 tag 页，比 API 更容易连通。"""
    final = downloader.fetch_final_url(f"https://github.com/{REPO}/releases/latest", timeout=timeout)
    match = re.search(r"/releases/tag/([^/?#]+)", final)
    return match.group(1) if match else ""


def _latest_via_atom(timeout: float) -> str:
    """Release 的 Atom 订阅：第一条就是最新发布的版本。"""
    text = downloader.fetch_text(f"https://github.com/{REPO}/releases.atom", timeout=timeout)
    match = re.search(r"/releases/tag/([^\"'<>]+)", text)
    return match.group(1) if match else ""


def detect_latest(timeout: float = 8.0) -> tuple[str, str]:
    """查最新 Release tag，返回 ``(tag, 错误原因)``；全部探测失败时 tag 为空。

    三个来源依次尝试：API → releases/latest 重定向 → Atom 订阅。只用其中一个时，
    启动器会把「查不到」误当成「已是最新」，于是永远停在启动器自带版本。
    """
    errors: list[str] = []
    for name, probe in (
        ("api", _latest_via_api),
        ("redirect", _latest_via_redirect),
        ("atom", _latest_via_atom),
    ):
        try:
            tag = probe(timeout).strip()
        except downloader.DownloadError as exc:
            errors.append(f"{name}: {exc}")
            continue
        if tag:
            return tag, ""
    return "", "；".join(errors) or "无法查询最新版本"


def latest_tag(timeout: float = 8.0) -> str:
    """查 GitHub 最新 Release tag；全部查不到才退回启动器自带的版本。"""
    tag, _error = detect_latest(timeout)
    return tag or pinned_tag()


def _extract(zip_path: Path, target: Path) -> None:
    """解压到目标目录；拒绝绝对路径与 ``..``，并限制总大小。"""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
            total = sum(info.file_size for info in infos)
            if total > MAX_CORE_BYTES:
                raise BootstrapError(f"核心包解压后超过 {MAX_CORE_BYTES // 1024 // 1024}MB")
            root = target.resolve()
            for info in infos:
                name = info.filename
                if name.startswith("/") or ".." in Path(name).parts:
                    raise BootstrapError(f"核心包含非法路径 {name!r}")
                if not (root / name).resolve().is_relative_to(root):
                    raise BootstrapError(f"核心包含越界路径 {name!r}")
            zf.extractall(target)
            # zipfile 不保留可执行位；核心入口在 Linux / macOS 上需要它才能直接运行
            for info in infos:
                mode = info.external_attr >> 16
                if mode & 0o111:
                    extracted = target / info.filename
                    if extracted.is_file():
                        extracted.chmod(mode | 0o700)
    except zipfile.BadZipFile as exc:
        raise BootstrapError(f"核心包不是合法的 zip: {exc}") from exc


def _read_manifest(directory: Path) -> dict:
    try:
        data = json.loads((directory / paths.CORE_MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BootstrapError(f"核心包缺少 {paths.CORE_MANIFEST_NAME}: {exc}") from exc
    if not isinstance(data, dict):
        raise BootstrapError(f"{paths.CORE_MANIFEST_NAME} 格式不对")
    return data


class CoreManager:
    def __init__(self, settings: LauncherSettings | None = None, root: Path | None = None) -> None:
        self._root = Path(root) if root is not None else paths.runtime_dir()
        self._settings = settings or LauncherSettings.load(self._root / paths.SETTINGS_NAME)

    @property
    def settings(self) -> LauncherSettings:
        return self._settings

    def update_settings(self, settings: LauncherSettings) -> None:
        self._settings = settings.normalize()
        self._settings.save(self._root / paths.SETTINGS_NAME)

    # ---------- 状态 ----------

    @property
    def core_dir(self) -> Path:
        return self._root / paths.CORE_DIRNAME

    def installed_version(self) -> str:
        manifest = self.core_dir / paths.CORE_MANIFEST_NAME
        if not manifest.is_file():
            return ""
        try:
            return str(_read_manifest(self.core_dir).get("version") or "")
        except BootstrapError:
            return ""

    def is_ready(self) -> bool:
        exe = self.core_dir / ("edream.exe" if sys.platform == "win32" else "edream")
        return exe.is_file() and (self.core_dir / paths.CORE_MANIFEST_NAME).is_file()

    def status(self, *, check_remote: bool = False) -> CoreStatus:
        version = self.installed_version()
        installed = self.is_ready()
        if not check_remote:
            return CoreStatus(installed=installed, version=version)
        tag, error = detect_latest()
        if not tag:
            # 查不到就老实说查不到，不能把「探测失败」显示成「已是最新」
            logger.warning("查询最新版本失败: %s", error)
            return CoreStatus(installed=installed, version=version, error=error)
        return CoreStatus(
            installed=installed,
            version=version,
            latest=tag.lstrip("v"),
            tag=tag,
        )

    # ---------- 安装 / 更新 ----------

    def install(
        self,
        *,
        tag: str = "",
        progress: downloader.ProgressCallback | None = None,
        report: StatusCallback | None = None,
    ) -> dict:
        """下载并切换到指定 tag 的核心包；返回 ``{tag, version, url, bytes}``。"""
        say = report or (lambda _message: None)
        if tag:
            target_tag = tag
        else:
            detected, error = detect_latest()
            if detected:
                target_tag = detected
            else:
                target_tag = pinned_tag()
                say(f"无法查询最新版本（{error}），改用启动器自带版本 {target_tag}")
        url = asset_url(target_tag)
        candidates = downloader.candidate_urls(
            url, self._settings.mirrors, direct_first=self._settings.direct_first
        )
        say("正在测速并选择下载源…")
        ranked = downloader.rank_urls(candidates)
        archive = self._root / "core.zip"
        say(f"正在下载核心包（{target_tag}）…")
        used_url, size = downloader.download_with_fallback(ranked, archive, progress=progress)

        staging = self._root / "core.new"
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)
        say("正在解压核心包…")
        try:
            _extract(archive, staging)
            manifest = _read_manifest(staging)
        except BootstrapError:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        finally:
            archive.unlink(missing_ok=True)

        say("正在切换到新核心…")
        previous = self._root / "core.old"
        if previous.exists():
            shutil.rmtree(previous, ignore_errors=True)
        if self.core_dir.exists():
            self.core_dir.replace(previous)
        try:
            staging.replace(self.core_dir)
        except OSError as exc:  # 切换失败时把旧核心放回去，绝不留空
            if previous.exists() and not self.core_dir.exists():
                previous.replace(self.core_dir)
            raise BootstrapError(f"切换核心目录失败: {exc}") from exc
        shutil.rmtree(previous, ignore_errors=True)
        return {
            "tag": target_tag,
            "version": str(manifest.get("version") or ""),
            "url": used_url,
            "bytes": size,
        }

    def uninstall(self) -> None:
        """删除核心目录（配置与启动器本身不动）。"""
        if self.core_dir.exists():
            shutil.rmtree(self.core_dir, ignore_errors=True)
