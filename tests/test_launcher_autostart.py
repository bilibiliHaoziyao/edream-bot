"""Spec §5: autostart mock winreg，enable/disable/is_enabled + 跨平台 no-op。"""

import sys

import pytest

from launcher.core import autostart


class _FakeKey:
    def __init__(self, parent: "FakeWinreg") -> None:
        self._parent = parent


class FakeWinreg:
    HKEY_CURRENT_USER = "HKCU"
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self) -> None:
        self.values: dict[str, tuple[int, str]] = {}
        self.closed = 0

    def OpenKey(self, root, subkey, reserved=0, access=0):
        assert root == self.HKEY_CURRENT_USER
        assert subkey == autostart._RUN_KEY
        return _FakeKey(self)

    def SetValueEx(self, key, name, reserved, typ, value):
        assert key._parent is self
        self.values[name] = (typ, value)

    def QueryValueEx(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)  # OSError 子类
        return self.values[name]

    def DeleteValue(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        del self.values[name]

    def CloseKey(self, key):
        self.closed += 1


def test_enable_disable_is_enabled(monkeypatch):
    fake = FakeWinreg()
    monkeypatch.setattr(autostart, "_load_winreg", lambda: fake)
    item = autostart.Autostart(exe_path="C:/Program Files/edream/edream-launcher.exe")

    assert item.is_enabled() is False
    item.enable()
    assert item.is_enabled() is True
    typ, command = fake.values[autostart._APP_NAME]
    assert typ == fake.REG_SZ
    assert "edream-launcher.exe" in command
    item.disable()
    assert item.is_enabled() is False


def test_disable_idempotent(monkeypatch):
    fake = FakeWinreg()
    monkeypatch.setattr(autostart, "_load_winreg", lambda: fake)
    item = autostart.Autostart(exe_path="/x")
    item.disable()  # 未启用过也不抛
    assert item.is_enabled() is False


def test_default_exe_path(monkeypatch):
    fake = FakeWinreg()
    monkeypatch.setattr(autostart, "_load_winreg", lambda: fake)
    autostart.Autostart().enable()
    assert sys.executable in fake.values[autostart._APP_NAME][1]


def test_noop_when_winreg_missing(monkeypatch):
    monkeypatch.setattr(autostart, "_load_winreg", lambda: None)
    item = autostart.Autostart(exe_path="/x")
    assert item.is_enabled() is False
    item.enable()  # 不抛
    item.disable()  # 不抛


def test_enable_raises_readable_error_when_key_unavailable(monkeypatch):
    class BrokenWinreg(FakeWinreg):
        def OpenKey(self, root, subkey, reserved=0, access=0):
            raise PermissionError("拒绝访问")

    monkeypatch.setattr(autostart, "_load_winreg", lambda: BrokenWinreg())
    with pytest.raises(autostart.AutostartError, match="无法打开"):
        autostart.Autostart(exe_path="/x").enable()


def test_enable_raises_readable_error_when_write_denied(monkeypatch):
    class BrokenWinreg(FakeWinreg):
        def SetValueEx(self, key, name, reserved, typ, value):
            raise PermissionError("拒绝访问")

    monkeypatch.setattr(autostart, "_load_winreg", lambda: BrokenWinreg())
    with pytest.raises(autostart.AutostartError, match="无法写入"):
        autostart.Autostart(exe_path="/x").enable()
