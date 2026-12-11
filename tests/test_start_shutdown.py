"""edream start 优雅退出（SIGINT/SIGTERM）覆盖。"""

import argparse
import asyncio
import os
import signal
import sys

import pytest

from edream.cli.start import run_start

# Windows 无 Unix 信号语义：os.kill(os.getpid(), SIGTERM) 会 TerminateProcess 直接
# 杀掉 pytest 自身，导致无测试汇总、进程 exit 1。优雅退出仅 POSIX 有意义。
pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="SIGINT/SIGTERM 优雅退出仅 POSIX 支持"
)


def make_args(config_path: str) -> argparse.Namespace:
    return argparse.Namespace(config=config_path)


def write_config(tmp_path) -> str:
    cfg = tmp_path / "edream.toml"
    cfg.write_text(
        '[llm]\nprovider = "mock"\n\n'
        f'[memory]\nenabled = false\ndb_path = "{(tmp_path / "state.db").as_posix()}"\n\n'
        "[webui]\nenabled = false\n\n"
        "[feed]\ninterval_minutes = 60\n",
        encoding="utf-8",
    )
    return str(cfg)


async def _run_and_signal(tmp_path, sig: int) -> int:
    args = make_args(write_config(tmp_path))
    task = asyncio.create_task(run_start(args))
    await asyncio.sleep(0.3)  # 等 start 完成装配（adapter/插件/心跳均就绪）
    os.kill(os.getpid(), sig)
    return await asyncio.wait_for(task, timeout=10)


async def test_sigint_graceful_shutdown(tmp_path):
    exit_code = await _run_and_signal(tmp_path, signal.SIGINT)
    assert exit_code == 0


async def test_sigterm_graceful_shutdown(tmp_path):
    exit_code = await _run_and_signal(tmp_path, signal.SIGTERM)
    assert exit_code == 0
