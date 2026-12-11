"""Spec §5: process start/stop/running/returncode + 崩溃态。"""

import subprocess
import sys
import time
from pathlib import Path

import pytest

from launcher.core import paths
from launcher.core.process import ServiceProcess


def _patch_argv(monkeypatch, code: str):
    monkeypatch.setattr(paths, "serve_argv", lambda config: [sys.executable, "-u", "-c", code])


def test_start_stop(monkeypatch):
    _patch_argv(monkeypatch, "import time; print('hello', flush=True); time.sleep(30)")
    svc = ServiceProcess()
    assert svc.running is False
    assert svc.pid() is None
    assert svc.returncode is None

    svc.start(Path("dummy.toml"))
    assert svc.running is True
    assert svc.pid() is not None
    assert svc.returncode is None

    svc.stop(timeout=2)
    assert svc.running is False
    assert svc.returncode is not None


def test_start_twice_raises(monkeypatch):
    _patch_argv(monkeypatch, "import time; time.sleep(30)")
    svc = ServiceProcess()
    svc.start(Path("x"))
    try:
        with pytest.raises(RuntimeError):
            svc.start(Path("x"))
    finally:
        svc.stop(timeout=2)


def test_crash_returncode(monkeypatch):
    _patch_argv(monkeypatch, "import sys; sys.exit(7)")
    svc = ServiceProcess()
    svc.start(Path("x"))
    deadline = time.monotonic() + 5
    while svc.returncode is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert svc.running is False
    assert svc.returncode == 7


@pytest.mark.skipif(sys.platform == "win32", reason="忽略 SIGTERM 是 POSIX 特性")
def test_stop_force_kill_after_timeout(monkeypatch):
    code = "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"
    _patch_argv(monkeypatch, code)
    svc = ServiceProcess()
    svc.start(Path("x"))
    time.sleep(0.3)  # 等 signal handler 装好
    svc.stop(timeout=0.2)
    assert svc.running is False
    assert svc.returncode is not None


def test_stop_before_start_is_noop():
    svc = ServiceProcess()
    svc.stop()
    assert svc.returncode is None
    assert svc.pid() is None
