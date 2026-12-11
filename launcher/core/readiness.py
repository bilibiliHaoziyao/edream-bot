"""服务就绪探测（Spec §2.5）：轮询 GET /api/status，200 即就绪，超时不抛异常。"""

from __future__ import annotations

import time

import httpx

_STATUS_PATH = "/api/status"


def wait_ready(
    port: int,
    token: str,
    timeout: float = 30.0,
    poll: float = 0.5,
) -> bool:
    """轮询本机 /api/status 直到 200；token 非空时带 Bearer。

    任何网络异常视为"尚未就绪"继续轮询；超时返回 False，不向调用方抛异常。
    """
    url = f"http://127.0.0.1:{port}{_STATUS_PATH}"
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        try:
            response = httpx.get(url, headers=headers, timeout=poll)
            if response.status_code == 200:
                return True
        except Exception:  # noqa: BLE001 — 就绪探测吞掉所有网络异常，仅以返回值表示结果
            pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(poll, remaining))
