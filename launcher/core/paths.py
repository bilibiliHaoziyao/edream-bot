"""路径解析：区分 PyInstaller bundle 模式与源码模式。

启动器本体是空壳：bundle 模式下服务由下载到 ``runtime/core`` 的核心包提供，
源码模式（开发/测试）仍用 ``python -m launcher.main --headless-serve``。
"""

from __future__ import annotations

import sys
from pathlib import Path

RUNTIME_DIRNAME = "runtime"
CORE_DIRNAME = "core"
CORE_MANIFEST_NAME = "core.json"
SETTINGS_NAME = "settings.json"


def is_bundled() -> bool:
    """是否运行在 PyInstaller 打包环境。"""
    return bool(getattr(sys, "frozen", False)) or hasattr(sys, "_MEIPASS")


def app_dir() -> Path:
    """应用目录：bundle 为 exe 所在目录；源码为仓库根（launcher 的父目录）。"""
    if is_bundled():
        return Path(sys.executable).resolve().parent
    # <repo>/launcher/core/paths.py -> core -> launcher -> <repo>
    return Path(__file__).resolve().parent.parent.parent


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


def core_exe() -> Path:
    """核心包里的可执行文件。"""
    name = "edream.exe" if sys.platform == "win32" else "edream"
    return core_dir() / name


def settings_path() -> Path:
    """启动器设置文件（镜像列表等）。"""
    return runtime_dir() / SETTINGS_NAME


def core_ready() -> bool:
    """核心包是否已就绪（bundle 模式才有意义；源码模式恒为 True）。"""
    if not is_bundled():
        return True
    return core_exe().is_file() and core_manifest_path().is_file()


def serve_argv(config: Path) -> list[str]:
    """生成服务子进程命令行。

    bundle：``[<core>/edream.exe, "start", "--config", ...]``（核心包由启动器下载）
    源码：  ``[sys.executable, "-m", "launcher.main", "--headless-serve", ...]``
    """
    if is_bundled():
        return [str(core_exe()), "start", "--config", str(config)]
    return [sys.executable, "-m", "launcher.main", "--headless-serve", "--config", str(config)]
