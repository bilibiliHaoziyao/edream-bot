"""服务就绪探测（Spec §2.5）：轮询 GET /api/status，200 即就绪，超时不抛异常。

只用标准库 urllib：启动器是空壳，不该为了探测一个本机端口把 httpx 打进包里。
"""

from __future__ import annotations

import time
import urllib.error
import urllib.request

_STATUS_PATH = "/api/status"
USER_AGENT = "edream-launcher"


def _get_status(url: str, headers: dict[str, str], timeout: float) -> int:
    """发一次 GET，返回状态码；网络层错误向上抛，由 wait_ready 吞掉继续轮询。"""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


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
            if _get_status(url, headers, poll) == 200:
                return True
        except Exception:  # noqa: BLE001 — 就绪探测吞掉所有网络异常，仅以返回值表示结果
            pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(poll, remaining))
