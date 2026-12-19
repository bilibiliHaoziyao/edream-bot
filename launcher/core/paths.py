"""路径解析：区分 PyInstaller bundle 模式与源码模式。

启动器本体是空壳：bundle 模式下服务由下载到 ``runtime/core`` 的核心包提供，
源码模式（开发/测试）仍用 ``python -m launcher.main --headless-serve``。

写入口优先 exe 同目录（便携）；exe 目录不可写（装进 Program Files）时回退到
``%LOCALAPPDATA%\\EDream``，否则配置与核心都写不进去，启动器完全不可用。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

RUNTIME_DIRNAME = "runtime"
CORE_DIRNAME = "core"
CORE_MANIFEST_NAME = "core.json"
SETTINGS_NAME = "settings.json"
FALLBACK_DIRNAME = "EDream"

_APP_DIR_CACHE: tuple[Path, Path] | None = None  # (exe 目录, 实际使用的目录)
_APP_DIR_FORCED: Path | None = None  # 探测超时/失败时强制使用的回退目录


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


def _windows_dir_writable(directory: str) -> bool:
    """向系统要目录的写权限（Windows）：只打开目录句柄，不创建任何文件。

    ``CreateFileW`` + ``FILE_FLAG_BACKUP_SEMANTICS`` 可以打开目录本身；
    带 ``GENERIC_WRITE`` 时，无写权限会立刻返回 ERROR_ACCESS_DENIED。整个过程
    不分配磁盘空间，也不会触发「新建文件」那条被安全软件挂住的处理链。
    """
    import ctypes
    from ctypes import wintypes

    generic_write = 0x40000000
    share_read_write = 0x00000001 | 0x00000002
    open_existing = 3
    backup_semantics = 0x02000000

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel32.CreateFileW
        create.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        create.restype = wintypes.HANDLE
        handle = create(
            directory,
            generic_write,
            share_read_write,
            None,
            open_existing,
            backup_semantics,
            None,
        )
        invalid = ctypes.c_void_p(-1).value
        if not handle or handle == invalid:
            return False
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle(handle)
        return True
    except Exception:  # noqa: BLE001 — 拿不到明确答案就按「不可写」保守处理
        return False


def is_writable(directory: Path) -> bool:
    """目录是否可写；**不创建任何文件**。

    以前用 ``NamedTemporaryFile`` 建一个探测文件。实测（1.0.0.7 看门狗栈）：
    装在 ``C:\\Program Files`` 时，这台机器上的「在受保护目录新建文件」会挂住
    80 秒以上都不返回，启动器主线程就此永久卡死。改成只问目录写权限。
    """
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    if sys.platform == "win32":
        return _windows_dir_writable(str(directory))
    return os.access(directory, os.W_OK)


def app_dir() -> Path:
    """应用目录（读写入口）：bundle 为 exe 所在目录；不可写时回退到用户数据目录。

    只要 exe 目录可写，配置与核心就留在 exe 旁边以保便携性；不可写时只能整体
    搬去回退目录——半读半写会让「读到的配置」和「写回的位置」变成两个文件。
    """
    global _APP_DIR_CACHE
    if _APP_DIR_FORCED is not None:
        return _APP_DIR_FORCED
    candidate = exe_dir()
    if _APP_DIR_CACHE is None or _APP_DIR_CACHE[0] != candidate:
        _APP_DIR_CACHE = (candidate, candidate if is_writable(candidate) else fallback_dir())
    return _APP_DIR_CACHE[1]


def force_fallback_dir() -> Path:
    """强制回退到用户数据目录（探测不可信时用）。

    界面在后台线程里做可写性探测：万一这个探测也卡住（某些文件系统过滤驱动
    连打开目录都会挂），主线程超时后就调这里——宁可放弃便携，也不能让整个
    启动器停在文件系统调用上。
    """
    global _APP_DIR_FORCED
    _APP_DIR_FORCED = fallback_dir()
    return _APP_DIR_FORCED


def forced_fallback() -> Path | None:
    """已被强制回退时返回目录，否则 None（测试与界面提示用）。"""
    return _APP_DIR_FORCED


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
