"""路径解析：区分 PyInstaller bundle 模式与源码模式。

启动器本体是空壳：bundle 模式下服务由下载到 ``runtime/core`` 的核心包提供，
源码模式（开发/测试）仍用 ``python -m launcher.main --headless-serve``。

写入口优先 exe 同目录（便携）；exe 目录不可写（装进 Program Files）时回退到
``%LOCALAPPDATA%\\EDream``，否则配置与核心都写不进去，启动器完全不可用。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

RUNTIME_DIRNAME = "runtime"
CORE_DIRNAME = "core"
CORE_MANIFEST_NAME = "core.json"
SETTINGS_NAME = "settings.json"
FALLBACK_DIRNAME = "EDream"

_APP_DIR_CACHE: tuple[Path, Path] | None = None  # (exe 目录, 实际使用的目录)


def is_bundled() -> bool:
    """是否运行在 PyInstaller 打包环境。"""
    return bool(getattr(sys, "frozen", False)) or hasattr(sys, "_MEIPASS")


def exe_dir() -> Path:
    """启动器 exe 所在目录；源码模式为仓库根（launcher 的父目录）。"""
    if is_bundled():
        return Path(sys.executable).resolve().parent
    # <repo>/launcher/core/paths.py -> core -> launcher -> <repo>
    return Path(__file__).resolve().parent.parent.parent


def fallback_dir() -> Path:
    """exe 目录不可写时的回退数据目录：Windows 为 ``%LOCALAPPDATA%\\EDream``。"""
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / FALLBACK_DIRNAME
    return Path.home() / ".local" / "share" / FALLBACK_DIRNAME


def is_writable(directory: Path) -> bool:
    """目录是否可写：实际建一个临时文件探测（目录不存在时先建）。"""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".write-probe-", delete=True):
            pass
    except OSError:
        return False
    return True


def app_dir() -> Path:
    """应用目录（读写入口）：bundle 为 exe 所在目录；不可写时回退到用户数据目录。

    只要 exe 目录可写，配置与核心就留在 exe 旁边以保便携性；不可写时只能整体
    搬去回退目录——半读半写会让「读到的配置」和「写回的位置」变成两个文件。
    """
    global _APP_DIR_CACHE
    candidate = exe_dir()
    if _APP_DIR_CACHE is None or _APP_DIR_CACHE[0] != candidate:
        _APP_DIR_CACHE = (candidate, candidate if is_writable(candidate) else fallback_dir())
    return _APP_DIR_CACHE[1]


def using_fallback() -> bool:
    """当前是否已回退到用户数据目录（界面据此提示）。"""
    return app_dir() != exe_dir()


def config_path() -> Path:
    """默认配置文件路径：应用目录下的 edream.toml（两模式同）。"""
    return app_dir() / "edream.toml"


def runtime_dir() -> Path:
    """运行时数据目录：核心包、设置与下载缓存都放这里。"""
    return app_dir() / RUNTIME_DIRNAME


def core_dir() -> Path:
    """核心包安装目录（解压后的内容直接铺在这里）。"""
    return runtime_dir() / CORE_DIRNAME


def core_manifest_path() -> Path:
    """核心包自带的版本清单（CI 打包时写入）。"""
    return core_dir() / CORE_MANIFEST_NAME


def core_exe_name() -> str:
    return "edream.exe" if sys.platform == "win32" else "edream"


def core_exe() -> Path:
    """核心包里的可执行文件。"""
    return core_dir() / core_exe_name()


def settings_path() -> Path:
    """启动器设置文件（镜像列表等）。"""
    return runtime_dir() / SETTINGS_NAME


def core_files_ready(directory: Path) -> bool:
    """核心目录是否完整：可执行文件与版本清单都在（唯一口径，CoreManager.is_ready 复用）。"""
    return (Path(directory) / core_exe_name()).is_file() and (
        Path(directory) / CORE_MANIFEST_NAME
    ).is_file()


def core_ready() -> bool:
    """能否启动服务：源码模式直接用本机 Python，恒为 True；bundle 模式要有核心包。"""
    return not is_bundled() or core_files_ready(core_dir())


def serve_argv(config: Path) -> list[str]:
    """生成服务子进程命令行。

    bundle：``[<core>/edream.exe, "start", "--config", ...]``（核心包由启动器下载）
    源码：  ``[sys.executable, "-m", "launcher.main", "--headless-serve", ...]``
    """
    if is_bundled():
        return [str(core_exe()), "start", "--config", str(config)]
    return [sys.executable, "-m", "launcher.main", "--headless-serve", "--config", str(config)]
