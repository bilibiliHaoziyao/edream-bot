"""核心包引导：检查 / 下载 / 校验 / 解压 / 切换 / 更新。

启动器本体不含任何 edream 代码。首次进入时从 GitHub Release 拉取预打包的核心
（``edream-core-win64.zip``：Python + edream + 全部依赖），解压到 ``runtime/core``
后由它提供 ``edream start`` 服务。更新走同一条路：下新包 → 校验 sha256 → 解到
带 PID/随机后缀的临时目录 → 原子切换，旧目录留作 ``core.old-*`` 以便失败时回退。

安全约束：sha256 校验值只从 GitHub 官方来源（API 资产列表 / github.com 直连）
获取，绝不从镜像取——镜像正是被投毒的对象。校验值取不到时不静默放行，而是把
安装结果标记为「未校验」，由界面显示警告。

0.5.0 起启动器与核心各自独立编号：启动器自己的 Release 用 ``launcher-v*`` tag，
核心用 ``v*`` tag。查最新核心时必须把启动器的 Release 排除掉（见
:mod:`launcher.core.releases`），GitHub 查不到时退回启动器内置的
:data:`PINNED_CORE_VERSION`（不再是启动器自己的版本号）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from launcher import PINNED_CORE_VERSION
from launcher import __version__ as LAUNCHER_VERSION
from launcher.core import downloader, paths, releases
from launcher.core.settings import LauncherSettings

logger = logging.getLogger("launcher.core")

CORE_ASSET = "edream-core-win64.zip"
CHECKSUM_ASSET = f"{CORE_ASSET}.sha256"
MAX_CORE_BYTES = 2 * 1024 * 1024 * 1024  # 压缩包与解压后累计大小上限 2GB，防止被恶意大文件撑爆磁盘
MAX_CORE_ENTRIES = 100_000  # 解压条目数上限，防止 zip 炸弹用海量小文件耗尽磁盘与时间
EXTRACT_CHUNK = 1024 * 1024

StatusCallback = Callable[[str], None]

# 核心版本 tag：v 后面紧跟数字（v0.5.0、v1.2.3-rc1）；启动器的 tag 是 launcher-v*
_CORE_TAG_RE = re.compile(r"^v\d")


class BootstrapError(Exception):
    """核心包下载 / 校验 / 解压 / 切换失败。"""


class CoreTooNewError(BootstrapError):
    """核心包要求的启动器版本比当前启动器新：拒绝切换，提示升级启动器。"""


@dataclass(frozen=True)
class CoreStatus:
    installed: bool
    version: str
    latest: str = ""
    tag: str = ""
    error: str = ""

    @property
    def needs_update(self) -> bool:
        """远端比本地新才算有更新。

        字符串比较会把「本地比远端新」（预发布、手动装的 tag、release 被删）判成
        有更新，界面一点就降级；``0.10.0`` 与 ``0.9.0`` 也会比反。
        """
        return bool(
            self.installed
            and self.latest
            and version_tuple(self.latest) > version_tuple(self.version)
        )


def pinned_tag() -> str:
    """启动器内置的核心 tag：GitHub 查不到最新核心时的已知可用版本。

    与启动器版本无关——两者从 0.5.0 起各自独立编号。
    """
    return f"v{PINNED_CORE_VERSION}"


def is_core_tag(tag: str) -> bool:
    """是否是核心版本的 tag（``v`` + 数字开头）。

    启动器自己的 Release 是 ``launcher-v*``，查最新核心时不能把它当成核心版本。
    """
    return bool(_CORE_TAG_RE.match(str(tag).strip()))


def asset_url(tag: str) -> str:
    return f"https://github.com/{releases.REPO}/releases/download/{tag}/{CORE_ASSET}"


def checksum_url(tag: str) -> str:
    return f"https://github.com/{releases.REPO}/releases/download/{tag}/{CHECKSUM_ASSET}"


def tag_version(tag: str) -> str:
    """tag → 版本号：只去掉开头的单个 ``v``（``lstrip("v")`` 会把 ``vv1`` / ``v0.4.0-beta`` 弄坏）。"""
    text = str(tag).strip()
    return text[1:] if text.startswith("v") else text


def version_tuple(version: str) -> tuple[int, ...]:
    """版本号 → 可比较的整数元组；四段式（1.0.0.1）也按段比较。"""
    parts: list[int] = []
    for chunk in str(version).split("."):
        digits = "".join(char for char in chunk if char.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(EXTRACT_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _parse_sha256(text: str) -> str:
    """解析 ``<64 位 hex>  edream-core-win64.zip`` 形式的校验清单。

    必须带文件名：release 页面 HTML 里也会出现 64 位十六进制串，只认「哈希 + 资产名」
    这一行，避免把页面上别的摘要当成校验值。
    """
    for line in text.splitlines():
        tokens = line.strip().split()
        if len(tokens) < 2 or tokens[1].lstrip("*") != CORE_ASSET:
            continue
        token = tokens[0]
        if len(token) == 64 and all(char in "0123456789abcdefABCDEF" for char in token):
            return token.lower()
    return ""


def _sha256_via_api(tag: str, timeout: float) -> str:
    """GitHub API 的 release 资产列表 → 官方资产下载地址（必须是 github.com）。"""
    for asset in releases.assets(tag, timeout=timeout):
        if asset.name == CHECKSUM_ASSET:
            return _parse_sha256(downloader.fetch_text(asset.url, timeout=timeout))
    return ""


def _sha256_via_direct(tag: str, timeout: float) -> str:
    return _parse_sha256(downloader.fetch_text(checksum_url(tag), timeout=timeout))


def expected_sha256(tag: str, timeout: float = 10.0) -> tuple[str, str]:
    """从 GitHub 官方来源取核心包 sha256，返回 ``(校验值, 错误原因)``。

    顺序：API 资产列表 → github.com 直连资产地址。**绝不从镜像取校验值**。
    取不到时校验值为空串，调用方必须把安装标记为「未校验」而不是静默放行。
    """
    errors: list[str] = []
    for name, probe in (("api", _sha256_via_api), ("direct", _sha256_via_direct)):
        try:
            digest = probe(tag, timeout)
        except downloader.DownloadError as exc:
            errors.append(f"{name}: {exc}")
            continue
        if digest:
            return digest, ""
    return "", "；".join(errors) or f"release {tag} 没有发布 {CHECKSUM_ASSET}"


def detect_latest(
    timeout: float = 8.0, *, cancel: Callable[[], bool] | None = None
) -> tuple[str, str]:
    """查最新核心 Release tag，返回 ``(tag, 错误原因)``；全部探测失败时 tag 为空。

    只认核心的 ``v*`` tag：最新一条是启动器自己的 Release 时要能绕过去找到核心。
    ``cancel()`` 让四个来源之间可被打断（否则最坏要等 4×8 秒，退出都会被卡住）。
    """
    return releases.latest_tag(accept=is_core_tag, what="核心", timeout=timeout, cancel=cancel)


def latest_tag(timeout: float = 8.0) -> str:
    """查 GitHub 最新核心 Release tag；全部查不到才退回启动器内置的核心版本。"""
    tag, _error = detect_latest(timeout)
    return tag or pinned_tag()


def _extract(
    zip_path: Path,
    target: Path,
    *,
    cancel: downloader.CancelCallback | None = None,
) -> None:
    """解压到目标目录；拒绝绝对路径与 ``..``，并按**实际写入字节**与条目数限流。

    不信 zip 头里的 ``file_size``（zip 炸弹可以谎报），逐块累计真实字节数。
    """
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_CORE_ENTRIES:
                raise BootstrapError(f"核心包条目数超过 {MAX_CORE_ENTRIES}")
            root = target.resolve()
            written = 0
            for info in infos:
                name = info.filename
                if name.startswith("/") or ".." in Path(name).parts:
                    raise BootstrapError(f"核心包含非法路径 {name!r}")
                destination = (root / name).resolve()
                if not destination.is_relative_to(root):
                    raise BootstrapError(f"核心包含越界路径 {name!r}")
                if info.is_dir():
                    destination.mkdir(parents=True, exist_ok=True)
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as source, open(destination, "wb") as fh:
                    while True:
                        if cancel is not None and cancel():
                            raise downloader.DownloadCancelled("核心包解压已取消")
                        chunk = source.read(EXTRACT_CHUNK)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > MAX_CORE_BYTES:
                            raise BootstrapError(
                                f"核心包解压后超过 {MAX_CORE_BYTES // 1024 // 1024}MB"
                            )
                        fh.write(chunk)
                # zipfile 不保留可执行位；核心入口在 Linux / macOS 上需要它才能直接运行。
                # 只保留 rwx 位：恶意 zip 里的 setuid / setgid 位不能跟着落盘。
                mode = info.external_attr >> 16
                if mode & 0o111:
                    destination.chmod((mode & 0o777) | 0o700)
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


def _check_manifest(manifest: dict, target_tag: str) -> None:
    """清单一致性：核心版本必须等于目标 tag；核心要求的最低启动器版本不能比当前启动器新。"""
    version = str(manifest.get("version") or "")
    expected = tag_version(target_tag)
    if version != expected:
        raise BootstrapError(f"核心包版本 {version or '未知'} 与目标 {target_tag} 不一致")
    required = str(manifest.get("launcher_version") or "")
    if required and version_tuple(required) > version_tuple(LAUNCHER_VERSION):
        raise CoreTooNewError(
            f"核心包需要启动器 {required} 或更新版本（当前 {LAUNCHER_VERSION}），请升级启动器"
        )


def _remove_tree(path: Path) -> bool:
    """删目录；重试仍失败就改名带时间戳挪开并返回 False，绝不静默失败。"""
    last: OSError | None = None
    for _ in range(2):
        try:
            shutil.rmtree(path)
            return True
        except OSError as exc:
            last = exc
            time.sleep(0.2)
    logger.warning("删除 %s 失败: %s", path, last)
    try:
        path.replace(path.with_name(f"{path.name}.stale-{int(time.time())}"))
    except OSError as exc:
        logger.warning("挪开 %s 失败: %s", path, exc)
    return False


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _install_failure(errors: list[tuple[str, Exception]]) -> Exception:
    """汇总「已尝试过的源」；全部是下载错误时保持 DownloadError，其余归为 BootstrapError。"""
    detail = "；".join(f"{url}（{exc}）" for url, exc in errors)
    message = f"已尝试以下下载源均失败：{detail}" if detail else "没有可用的下载地址"
    if errors and all(isinstance(exc, downloader.DownloadError) for _url, exc in errors):
        return downloader.DownloadError(message)
    return BootstrapError(message)


class CoreManager:
    def __init__(self, settings: LauncherSettings | None = None, root: Path | None = None) -> None:
        self._root = Path(root) if root is not None else paths.runtime_dir()
        self._settings = settings or LauncherSettings.load(self._root / paths.SETTINGS_NAME)
        self._busy = threading.Lock()  # 安装 / 卸载互斥：并发切换会互相把核心目录搬走
        self.recover()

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
        return paths.core_files_ready(self.core_dir)

    def status(
        self,
        *,
        check_remote: bool = False,
        cancel: Callable[[], bool] | None = None,
    ) -> CoreStatus:
        version = self.installed_version()
        installed = self.is_ready()
        if not check_remote:
            return CoreStatus(installed=installed, version=version)
        tag, error = detect_latest(cancel=cancel)
        if not tag:
            # 查不到就老实说查不到，不能把「探测失败」显示成「已是最新」
            logger.warning("查询最新版本失败: %s", error)
            return CoreStatus(installed=installed, version=version, error=error)
        return CoreStatus(
            installed=installed,
            version=version,
            latest=tag_version(tag),
            tag=tag,
        )

    def recover(self) -> Path | None:
        """启动自愈：核心目录缺失而某个 ``core.old*`` 完整时，把它改回核心目录。

        切换是「旧核心挪走 → 新核心就位」两步，中途被杀会留下没有 core 的窗口；
        下次启动必须自动回滚，否则启动器会以为核心没装、让用户重新下载。
        """
        if self.core_dir.exists():
            return None
        if not self._root.is_dir():
            return None
        for candidate in sorted(self._root.glob("core.old*"), key=_mtime, reverse=True):
            if not paths.core_files_ready(candidate):
                continue
            try:
                candidate.replace(self.core_dir)
            except OSError as exc:
                logger.warning("回滚旧核心失败: %s", exc)
                return None
            logger.warning("核心目录缺失，已从 %s 回滚", candidate.name)
            return candidate
        return None

    # ---------- 安装 / 更新 ----------

    def install(
        self,
        *,
        tag: str = "",
        progress: downloader.ProgressCallback | None = None,
        report: StatusCallback | None = None,
        cancel: downloader.CancelCallback | None = None,
    ) -> dict:
        """下载并切换到指定 tag 的核心包；返回 ``{tag, version, url, bytes, verified}``。

        同一时间只允许一个安装 / 卸载：两个安装交错会在切换那一步互相把核心目录
        搬走，用户只看到一句莫名的失败。
        """
        if not self._busy.acquire(blocking=False):
            raise BootstrapError("核心包正在安装或卸载中，请等待当前操作结束")
        try:
            return self._install(tag=tag, progress=progress, report=report, cancel=cancel)
        finally:
            self._busy.release()

    def _install(
        self,
        *,
        tag: str,
        progress: downloader.ProgressCallback | None,
        report: StatusCallback | None,
        cancel: downloader.CancelCallback | None,
    ) -> dict:
        """「下载 + sha256 校验 + 解压 + 清单校验」在同一个回退循环里：任何一步失败
        都换下一个下载源重试，全部失败才报错（并列出已尝试过的源）。
        """
        say = report or (lambda _message: None)
        if tag:
            target_tag = tag
        else:
            detected, error = detect_latest(cancel=cancel)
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

        expected, checksum_error = expected_sha256(target_tag)
        if expected:
            say("已从 GitHub 官方来源获取 sha256 校验值")
        else:
            say(f"警告：取不到官方 sha256 校验值（{checksum_error}），本次安装未校验")

        suffix = f"{os.getpid()}-{secrets.token_hex(4)}"
        archive = self._root / f"core-{suffix}.zip"
        staging = self._root / f"core.new-{suffix}"
        errors: list[tuple[str, Exception]] = []
        manifest: dict = {}
        used_url = ""
        size = 0
        try:
            for candidate in ranked:
                if cancel is not None and cancel():
                    raise downloader.DownloadCancelled("核心包安装已取消")
                try:
                    say(f"正在下载核心包（{target_tag}）：{candidate}")
                    size = downloader.download(
                        candidate,
                        archive,
                        progress=progress,
                        max_bytes=MAX_CORE_BYTES,
                        cancel=cancel,
                    )
                    if expected:
                        digest = _sha256_file(archive)
                        if digest != expected:
                            raise BootstrapError(
                                f"sha256 校验失败（期望 {expected[:12]}…，实际 {digest[:12]}…）"
                            )
                    say("正在解压核心包…")
                    _extract(archive, staging, cancel=cancel)
                    manifest = _read_manifest(staging)
                    _check_manifest(manifest, target_tag)
                except downloader.DownloadCancelled:
                    raise
                except CoreTooNewError:
                    raise
                except (downloader.DownloadError, BootstrapError, OSError) as exc:
                    errors.append((candidate, exc))
                    shutil.rmtree(staging, ignore_errors=True)
                    archive.unlink(missing_ok=True)
                    continue
                used_url = candidate
                break
            else:
                raise _install_failure(errors)

            say("正在切换到新核心…")
            previous = self._root / (
                f"core.old-{int(time.time())}-{os.getpid()}-{secrets.token_hex(2)}"
            )
            had_old = self.core_dir.exists()
            try:
                if had_old:
                    self.core_dir.replace(previous)
                staging.replace(self.core_dir)
            except OSError as exc:  # 切换失败时把旧核心放回去，绝不留空
                if had_old and previous.exists() and not self.core_dir.exists():
                    try:
                        previous.replace(self.core_dir)
                    except OSError:
                        logger.warning("回滚旧核心失败: %s", previous)
                raise BootstrapError(f"切换核心目录失败: {exc}") from exc
            if had_old and not _remove_tree(previous):
                say("旧核心目录清理失败，已挪开，不影响后续更新")
        finally:
            archive.unlink(missing_ok=True)
            shutil.rmtree(staging, ignore_errors=True)

        return {
            "tag": target_tag,
            "version": str(manifest.get("version") or ""),
            "url": used_url,
            "bytes": size,
            "verified": bool(expected),
        }

    def uninstall(self) -> None:
        """删除核心目录（配置与启动器本身不动）。"""
        if not self._busy.acquire(blocking=False):
            raise BootstrapError("核心包正在安装中，暂时不能卸载")
        try:
            if self.core_dir.exists():
                _remove_tree(self.core_dir)
        finally:
            self._busy.release()

    # ---------- 本地安装（离线 / 手动下载的核心包） ----------

    def install_local(self, path: Path, *, report: StatusCallback | None = None) -> dict:
        """从本地的核心 zip 或已解压目录安装核心。

        校验与在线安装一致：清单版本必须存在、核心要求的启动器版本不能比当前新；
        同样走「旧核心挪开 → 新核心就位」的原子切换，失败回滚。
        """
        source = Path(path).expanduser()
        if not source.exists():
            raise BootstrapError(f"本地核心包不存在: {source}")
        if not self._busy.acquire(blocking=False):
            raise BootstrapError("核心包正在安装或卸载中，请等待当前操作结束")
        try:
            return self._install_local(source, report=report)
        finally:
            self._busy.release()

    def _install_local(self, source: Path, *, report: StatusCallback | None) -> dict:
        say = report or (lambda _message: None)
        suffix = f"{os.getpid()}-{secrets.token_hex(4)}"
        staging = self._root / f"core.new-{suffix}"
        self._root.mkdir(parents=True, exist_ok=True)
        archive: Path | None = None
        try:
            if source.is_dir():
                say("正在读取本地核心目录…")
                shutil.copytree(source, staging)
            elif source.suffix.lower() == ".zip":
                say("正在解压本地核心包…")
                archive = source
                _extract(archive, staging)
            else:
                raise BootstrapError("本地核心包必须是 .zip 或已解压的核心目录")
            manifest = _read_manifest(staging)
            version = str(manifest.get("version") or "")
            if not version:
                raise BootstrapError("核心包缺少 version 字段")
            _check_manifest(manifest, f"v{version}")
            say("正在切换到新核心…")
            previous = self._root / (
                f"core.old-{int(time.time())}-{os.getpid()}-{secrets.token_hex(2)}"
            )
            had_old = self.core_dir.exists()
            try:
                if had_old:
                    self.core_dir.replace(previous)
                staging.replace(self.core_dir)
            except OSError as exc:
                if had_old and previous.exists() and not self.core_dir.exists():
                    try:
                        previous.replace(self.core_dir)
                    except OSError:
                        logger.warning("回滚旧核心失败: %s", previous)
                raise BootstrapError(f"切换核心目录失败: {exc}") from exc
            if had_old and not _remove_tree(previous):
                say("旧核心目录清理失败，已挪开，不影响后续使用")
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        return {
            "tag": f"v{version}",
            "version": version,
            "url": str(source),
            "bytes": 0,
            "verified": True,
            "local": True,
        }
