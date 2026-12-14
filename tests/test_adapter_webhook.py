"""Webhook 公共服务：端口占用时干净失败（不能把整个进程带走），内嵌服务不抢信号。"""

import signal
import socket

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from edream.adapters.webhook import EmbeddedServer, WebhookServer


def _app() -> FastAPI:
    app = FastAPI()

    @app.post("/hook")
    async def hook() -> dict:
        return {"ok": True}

    return app


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def test_start_fails_cleanly_when_port_is_occupied():
    with socket.socket() as taken:
        taken.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        port = int(taken.getsockname()[1])
        calls: list[str] = []
        server = WebhookServer(
            _app(),
            "127.0.0.1",
            port,
            name="测试 Webhook",
            on_unexpected_exit=lambda: calls.append("down"),
        )
        # uvicorn 端口占用时会在后台任务里 sys.exit(1)：这里必须变成普通异常，
        # SystemExit 放出去会掀掉整个 edream 进程
        with pytest.raises(RuntimeError, match="未能监听"):
            await server.start()
        assert calls == []
        await server.stop()


async def test_start_waits_until_listening_then_serves():
    port = _free_port()
    server = WebhookServer(_app(), "127.0.0.1", port, name="测试 Webhook")
    await server.start()
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(f"http://127.0.0.1:{port}/hook")
        assert resp.json() == {"ok": True}
    finally:
        await server.stop()


def test_embedded_server_does_not_capture_signals():
    """信号由 run_start 统一处理：内嵌的 uvicorn 不能用 signal.signal 接管。"""
    before = signal.getsignal(signal.SIGINT)
    server = EmbeddedServer(uvicorn.Config(_app(), host="127.0.0.1", port=1))
    with server.capture_signals():
        assert signal.getsignal(signal.SIGINT) is before
    server.install_signal_handlers()  # 旧版入口：置空后什么也不做
