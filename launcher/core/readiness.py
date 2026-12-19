"""服务就绪探测（Spec §2.5）：轮询 GET /api/status，确认「这个端口上是我的服务」。

只用标准库 urllib：启动器是空壳，不该为了探测一个本机端口把 httpx 打进包里。

就绪判据不是「HTTP 200」而是响应体本身：必须带 ``service == "edream"`` 与
``version`` 字段，否则端口上可能是别的程序（这时提示「端口已被占用」而不是让
用户对着一个陌生页面点开面板）。token 非空时 401 一律判未就绪。
"""

from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

_STATUS_PATH = "/api/status"
USER_AGENT = "edream-launcher"
MAX_BODY_BYTES = 64 * 1024  # 状态响应体上限，防止被异常响应撑爆内存
_WILDCARD_HOSTS = {"": "127.0.0.1", "0.0.0.0": "127.0.0.1", "::": "::1", "[::]": "::1"}


@dataclass(frozen=True)
class ReadyResult:
    """探测结果：``ready`` 为真即就绪；``reason`` 是未就绪时的可读原因。"""

    ready: bool
    reason: str = ""


def connect_host(host: str) -> str:
    """探测用主机：通配监听地址（0.0.0.0 / ::）换成对应回环地址。"""
    text = str(host).strip()
    return _WILDCARD_HOSTS.get(text, text)


def format_host(host: str) -> str:
    """拼 URL 用：IPv6 字面量必须加方括号，否则 ``http://::1:6185`` 是非法地址。"""
    text = str(host).strip()
    if ":" in text and not text.startswith("["):
        return f"[{text}]"
    return text


def status_url(host: str, port: int) -> str:
    return f"http://{format_host(connect_host(host))}:{port}{_STATUS_PATH}"


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """端口是否已被占用（启动服务前的预检，给用户「端口已被占用」的可读提示）。"""
    target = connect_host(host)
    family = socket.AF_INET6 if ":" in target else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((target, port)) == 0


def _get_status(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
    """发一次 GET，返回（状态码, 响应体）；网络层错误向上抛，由 wait_ready 吞掉继续轮询。"""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.status), response.read(MAX_BODY_BYTES)
    except urllib.error.HTTPError as exc:
        return int(exc.code), b""


def _probe_once(url: str, headers: dict[str, str], timeout: float) -> ReadyResult:
    """单次探测；网络层异常视为「服务还没起来」（原因留空，继续轮询）。"""
    try:
        code, body = _get_status(url, headers, timeout)
    except Exception:  # noqa: BLE001 — 就绪探测吞掉所有网络异常，仅以返回值表示结果
        return ReadyResult(False)
    if code == 401:
        return ReadyResult(False, "访问令牌不匹配（401），请检查配置里的「访问令牌」")
    if code != 200:
        return ReadyResult(False)
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return ReadyResult(False, f"{url} 返回的不是 edream 状态，端口可能被其它程序占用")
    if not isinstance(data, dict) or data.get("service") != "edream" or not data.get("version"):
        return ReadyResult(False, f"{url} 不是 edream 服务，端口可能被其它程序占用")
    return ReadyResult(True)


def wait_ready(
    port: int,
    token: str,
    timeout: float = 30.0,
    poll: float = 0.5,
    host: str = "127.0.0.1",
) -> ReadyResult:
    """轮询 /api/status 直到确认是 edream 服务；超时返回未就绪，不抛异常。

    任何网络异常视为「尚未就绪」继续轮询；最后一次有意义的失败原因（如端口被
    占用、令牌不匹配）随结果返回，供界面提示。
    """
    url = status_url(host, port)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    deadline = time.monotonic() + max(0.0, timeout)
    # 单次请求超时要给足：核心冷启动时首个 /api/status 可能 1~3 秒才响应，
    # 用轮询间隔（0.5s）当单次超时会让每次探测都失败，30 秒后仍报「未就绪」。
    probe_timeout = max(2.0, poll)
    reason = ""
    while True:
        result = _probe_once(url, headers, probe_timeout)
        if result.ready:
            return result
        reason = result.reason or reason
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return ReadyResult(False, reason)
        time.sleep(min(poll, remaining))
