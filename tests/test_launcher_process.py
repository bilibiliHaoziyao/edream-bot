"""Spec §5: process start/stop/running/returncode + 崩溃态 + 优雅停机信号文件。"""

import subprocess
import sys
import time
from pathlib import Path

import pytest

from launcher.core import paths
from launcher.core import process as process_module
from launcher.core.process import ServiceProcess


def _patch_argv(monkeypatch, code: str):
    monkeypatch.setattr(paths, "serve_argv", lambda config: [sys.executable, "-u", "-c", code])


@pytest.fixture(autouse=True)
def _runtime_dir(tmp_path, monkeypatch):
    """停机信号文件写临时目录，不在仓库里留 runtime/。"""
    monkeypatch.setattr(paths, "runtime_dir", lambda: tmp_path)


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


_SHUTDOWN_AWARE = (
    "import os, sys, time\n"
    "path = os.environ.get('EDREAM_SHUTDOWN_FILE', '')\n"
    "deadline = time.time() + 15\n"
    "while time.time() < deadline:\n"
    "    if path and os.path.exists(path):\n"
    "        sys.exit(0)\n"
    "    time.sleep(0.05)\n"
    "sys.exit(3)\n"
)


def test_stop_uses_shutdown_file_for_graceful_exit(monkeypatch, tmp_path):
    """停止服务先写 EDREAM_SHUTDOWN_FILE：核心走正常停机流程（退出码 0）。"""
    monkeypatch.setattr(paths, "runtime_dir", lambda: tmp_path)
    _patch_argv(monkeypatch, _SHUTDOWN_AWARE)
    svc = ServiceProcess()
    svc.start(Path("x"))
    assert svc.running is True

    svc.stop(timeout=10)
    assert svc.running is False
    assert svc.returncode == 0  # 不是被 terminate 杀掉（那会是负数）
    assert not (tmp_path / process_module.SHUTDOWN_FILE_NAME).exists()


def test_start_clears_stale_shutdown_file(monkeypatch, tmp_path):
    """上一轮残留的信号文件不能让新服务一启动就退出。"""
    monkeypatch.setattr(paths, "runtime_dir", lambda: tmp_path)
    _patch_argv(monkeypatch, "import time; time.sleep(30)")
    stale = tmp_path / process_module.SHUTDOWN_FILE_NAME
    stale.write_text("1", encoding="utf-8")

    svc = ServiceProcess()
    svc.start(Path("x"))
    try:
        assert stale.exists() is False
    finally:
        svc.stop(timeout=2)
