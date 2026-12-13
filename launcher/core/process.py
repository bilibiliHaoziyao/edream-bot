"""edream 服务子进程管理（Spec §1/§2.3：subprocess.Popen，GUI 侧只消费日志）。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from launcher.core import paths


class ServiceProcess:
    """包装单个 edream 服务进程；stdout/stderr 合并流交给 LogBuffer 消费。"""

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None

    def start(self, config: Path) -> None:
        """启动服务进程；已在运行则抛 RuntimeError。"""
        if self.running:
            raise RuntimeError("edream 服务已在运行")
        kwargs: dict[str, Any] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",  # 核心包统一输出 UTF-8，不能按父进程 locale 解码
            "errors": "replace",
            "bufsize": 1,
        }
        if sys.platform == "win32":
            # GUI 模式下隐藏服务子进程控制台窗口，避免闪黑框
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        kwargs["env"] = env
        self._proc = subprocess.Popen(paths.serve_argv(config), **kwargs)

    def stop(self, timeout: float = 8.0) -> None:
        """terminate → 等待 → kill，确保不留孤儿进程。"""
        proc = self._proc
        if proc is None:
            return
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:  # 进程在 terminate 前已退出
                pass
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        # 保留 _proc 以便 GUI 读取最终 returncode 与崩溃态

    @property
    def process(self) -> subprocess.Popen | None:
        """公开的底层 Popen 句柄，供 LogBuffer.attach 消费合并输出流。"""
        return self._proc

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def returncode(self) -> int | None:
        if self._proc is None:
            return None
        self._proc.poll()  # 刷新 returncode
        return self._proc.returncode

    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None
