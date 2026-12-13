"""开机自启（Spec §2.6）：Windows 写 HKCU Run，其他平台 no-op。

winreg 仅存在于 Windows；用 importlib 延迟加载，缺失时降级 no-op，
测试可通过替换 sys.modules['winreg'] 或打桩 _load_winreg 注入假实现。
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

_APP_NAME = "EDreamLauncher"
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


class AutostartError(RuntimeError):
    """写入开机自启项失败（权限不足 / 注册表不可写）。"""


def _load_winreg() -> Any | None:
    """加载 winreg；非 Windows / 缺失时返回 None。"""
    try:
        return importlib.import_module("winreg")
    except ImportError:
        return None


class Autostart:
    """管理当前启动器 exe 的登录自启项。"""

    def __init__(self, exe_path: str | Path | None = None) -> None:
        # 保留 sys.executable 原样：venv 的 python 是符号链接，resolve 会绕出 venv 环境
        self._exe_path = str(exe_path) if exe_path is not None else str(sys.executable)

    def _command(self) -> str:
        return f'"{self._exe_path}"'

    def is_enabled(self) -> bool:
        winreg = _load_winreg()
        if winreg is None:
            return False
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY)
            try:
                value, _ = winreg.QueryValueEx(key, _APP_NAME)
            finally:
                winreg.CloseKey(key)
            return bool(value)
        except OSError:  # 键/值不存在
            return False

    def enable(self) -> None:
        winreg = _load_winreg()
        if winreg is None:
            return
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE)
        except OSError as exc:
            raise AutostartError(f"无法打开注册表自启项：{exc}") from exc
        try:
            winreg.SetValueEx(key, _APP_NAME, 0, winreg.REG_SZ, self._command())
        except OSError as exc:
            raise AutostartError(f"无法写入注册表自启项：{exc}") from exc
        finally:
            winreg.CloseKey(key)

    def disable(self) -> None:
        winreg = _load_winreg()
        if winreg is None:
            return
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE)
        except OSError:  # 整个 Run 键都不存在
            return
        try:
            winreg.DeleteValue(key, _APP_NAME)
        except FileNotFoundError:  # 值本就不存在，幂等
            pass
        finally:
            winreg.CloseKey(key)
