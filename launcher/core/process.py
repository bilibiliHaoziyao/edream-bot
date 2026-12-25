"""edream 服务子进程管理（Spec §1/§2.3：subprocess.Popen，GUI 侧只消费日志）。

停机走优雅路径：启动时把 ``EDREAM_SHUTDOWN_FILE`` 传给核心，停止时先写这个文件
让核心走正常停机流程（落盘、断开连接），等不到退出才 terminate / kill。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from launcher.core import paths

SHUTDOWN_FILE_ENV = "EDREAM_SHUTDOWN_FILE"
SHUTDOWN_FILE_NAME = "shutdown.signal"
# 核心以这个退出码退出表示「请求重启」（/restart 指令或定时重启），启动器据此自动拉起
RESTART_EXIT_CODE = 75


class ServiceProcess:
    """包装单个 edream 服务进程；stdout/stderr 合并流交给 LogBuffer 消费。"""

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._shutdown_file: Path | None = None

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
        env[SHUTDOWN_FILE_ENV] = str(self._prepare_shutdown_file())
        kwargs["env"] = env
        self._proc = subprocess.Popen(paths.serve_argv(config), **kwargs)

    def _prepare_shutdown_file(self) -> Path:
        """停机信号文件路径；先清掉上一轮残留，否则新服务一启动就会退出。"""
        target = paths.runtime_dir() / SHUTDOWN_FILE_NAME
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.unlink(missing_ok=True)
        except OSError:
            pass
        self._shutdown_file = target
        return target

    def _request_graceful_shutdown(self) -> bool:
        """写停机信号文件；写不了返回 False，由调用方退回 terminate。"""
        if self._shutdown_file is None:
            return False
        try:
            self._shutdown_file.write_text("1", encoding="utf-8")
        except OSError:
            return False
        return True

    def _clear_shutdown_file(self) -> None:
        if self._shutdown_file is None:
            return
        try:
            self._shutdown_file.unlink(missing_ok=True)
        except OSError:
            pass

    def stop(self, timeout: float = 8.0) -> None:
        """写停机信号 → 等待 → 超时 terminate → 仍不退出 kill，确保不留孤儿进程。"""
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                if self._request_graceful_shutdown():
                    try:
                        proc.wait(timeout=timeout)
                        return
                    except subprocess.TimeoutExpired:
                        pass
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
        finally:
            self._clear_shutdown_file()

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
