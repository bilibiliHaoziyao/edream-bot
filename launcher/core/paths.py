"""路径解析：区分 PyInstaller bundle 模式与源码模式。

Spec §2.1 逐字签名。bundle 判定同时看 ``sys.frozen`` 与 ``sys._MEIPASS``，
覆盖 onefile / onedir 两种打包形态。
"""

from __future__ import annotations

import sys
from pathlib import Path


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


def serve_argv(config: Path) -> list[str]:
    """生成隐藏服务子进程命令行。

    bundle：``[sys.executable, "--headless-serve", ...]``（sys.executable 即 exe 自身）
    源码：  ``[sys.executable, "-m", "launcher.main", "--headless-serve", ...]``
    """
    base = [sys.executable]
    if not is_bundled():
        base += ["-m", "launcher.main"]
    return base + ["--headless-serve", "--config", str(config)]
