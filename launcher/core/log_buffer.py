"""线程安全环形日志缓冲：daemon 线程逐行读子进程合并流并去除 ANSI。"""

from __future__ import annotations

import re
import subprocess
import threading
from collections import deque
from typing import Callable

# CSI（颜色/光标）、OSC（标题/链接）与其它 ESC 序列
_ANSI_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\)|[@-Z\\-_])"
)


def strip_ansi(text: str) -> str:
    """去掉 ANSI 转义序列，供纯文本视图与测试复用。"""
    return _ANSI_RE.sub("", text)


class LogBuffer:
    """有界日志缓冲；写锁保护环形队列与订阅表，回调在锁外执行避免重入死锁。"""

    def __init__(self, maxlen: int = 2000) -> None:
        self._maxlen = maxlen
        self._buf: deque[str] = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._subscribers: list[Callable[[str], None]] = []
        self._threads: list[threading.Thread] = []

    def attach(self, proc: subprocess.Popen) -> None:
        """起 daemon 线程逐行读取 proc.stdout，清洗后写入缓冲。

        每次启动服务都会 attach 一次：先清掉已结束的读取线程，避免句柄只增不减。
        """
        thread = threading.Thread(target=self._consume, args=(proc,), daemon=True)

        with self._lock:
            self._threads = [item for item in self._threads if item.is_alive()]
            self._threads.append(thread)
        thread.start()

    def _consume(self, proc: subprocess.Popen) -> None:
        stdout = proc.stdout
        if stdout is None:
            return
        try:
            for raw in stdout:
                self._append(strip_ansi(raw.rstrip("\r\n")))
        except (OSError, ValueError):  # 流被关闭时静默退出读取线程
            pass

    def lines(self, tail: int = 200) -> list[str]:
        """返回最近 tail 行；tail <= 0 表示全部。"""
        with self._lock:
            snapshot = list(self._buf)
        return snapshot if tail <= 0 else snapshot[-tail:]

    def subscribe(self, cb: Callable[[str], None]) -> None:
        """注册新行回调（GUI 自动滚动用）；回调异常被隔离，不影响写入。"""
        with self._lock:
            self._subscribers.append(cb)

    def _append(self, line: str) -> None:
        with self._lock:
            self._buf.append(line)
            subscribers = list(self._subscribers)
        for cb in subscribers:
            try:
                cb(line)
            except Exception:  # noqa: BLE001 — 订阅者异常不得中断日志线程
                pass
