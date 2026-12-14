"""Webhook 类平台的公共部件：请求体读取 + 当前事件循环里的 uvicorn 服务。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import Any, Callable, Iterator

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("edream.adapters")

MAX_WEBHOOK_BYTES = 1024 * 1024
# 等 uvicorn 真正监听上端口的最长时间：端口占用时立刻失败，不必等满
_START_WAIT_SECONDS = 5.0
_START_POLL_SECONDS = 0.01


class EmbeddedServer(uvicorn.Server):
    """嵌入式 uvicorn 服务：信号由外层统一处理，这里不抢。

    uvicorn 的 ``serve()`` 会用 ``signal.signal`` 接管 SIGINT / SIGTERM（旧版是
    ``install_signal_handlers``），退出时恢复成进入前的处理函数并把信号重新抛出。
    多个内嵌服务同时存在时，外层注册的优雅停机处理会被覆盖掉：Ctrl+C 只停掉其中
    一个服务，SIGTERM 最后按默认动作直接杀进程。这里两个入口都置空。
    """

    def install_signal_handlers(self) -> None:  # uvicorn < 0.30
        return

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:  # uvicorn >= 0.30
        yield


async def read_body(request: Request) -> tuple[str | None, JSONResponse | None]:
    """读原始请求体（限长、必须是 UTF-8）；失败时返回要直接回给平台的错误响应。

    公开回调不能先把整个请求体读进内存再判大小：先看 Content-Length，流式读取时累计限长。
    """
    length = request.headers.get("content-length")
    if length is not None:
        try:
            if int(length) > MAX_WEBHOOK_BYTES:
                return None, JSONResponse({"message": "payload too large"}, status_code=413)
        except ValueError:
            return None, JSONResponse({"message": "invalid body"}, status_code=400)
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_WEBHOOK_BYTES:
            return None, JSONResponse({"message": "payload too large"}, status_code=413)
        chunks.append(chunk)
    try:
        return b"".join(chunks).decode("utf-8"), None
    except UnicodeDecodeError:
        return None, JSONResponse({"message": "invalid body"}, status_code=400)


def parse_json_object(body: str) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    """把原始请求体解析成 JSON 对象；失败时返回 400 响应。"""
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return None, JSONResponse({"message": "invalid body"}, status_code=400)
    if not isinstance(payload, dict):
        return None, JSONResponse({"message": "invalid body"}, status_code=400)
    return payload, None


class WebhookServer:
    """在当前事件循环里起一个 uvicorn 服务（幂等启停），供 Webhook 类平台复用。

    ``start()`` 等端口真正监听上才返回：端口被占用时 uvicorn 会在后台任务里
    ``sys.exit(1)``，SystemExit 放出去会掀掉整个进程，所以这里把它拦在任务内，
    换成 ``start()`` 抛出的普通异常。运行中途意外退出则回调 ``on_unexpected_exit``。
    """

    def __init__(
        self,
        app: FastAPI,
        host: str,
        port: int,
        *,
        name: str,
        on_unexpected_exit: Callable[[], None] | None = None,
    ) -> None:
        self._app = app
        self._host = host
        self._port = port
        self._name = name
        self._on_unexpected_exit = on_unexpected_exit
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopping = False
        self._starting = False

    @property
    def address(self) -> str:
        return f"{self._host}:{self._port}"

    async def _serve(self, server: uvicorn.Server) -> None:
        try:
            await server.serve()
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001 — 含 uvicorn 端口占用时的 SystemExit
            logger.error("%s 服务异常退出: %s", self._name, exc)

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stopping = False
        # 等待监听期间任务先结束（端口被占用）由 start() 自己处理，不走意外退出回调
        self._starting = True
        try:
            server = EmbeddedServer(
                uvicorn.Config(
                    self._app, host=self._host, port=self._port, log_level="warning", lifespan="off"
                )
            )
            self._server = server
            self._task = asyncio.create_task(self._serve(server))
            self._task.add_done_callback(self._on_done)
            deadline = asyncio.get_running_loop().time() + _START_WAIT_SECONDS
            while not server.started and not self._task.done():
                if asyncio.get_running_loop().time() >= deadline:
                    break
                await asyncio.sleep(_START_POLL_SECONDS)
            if server.started:
                return
            self._stopping = True
            task, self._task = self._task, None
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                if not task.cancelled():  # 是外层被取消，不是这个任务：照常往外抛
                    raise
            except Exception:  # noqa: BLE001 — 任务里的异常已经记过日志
                pass
            self._server = None
            raise RuntimeError(f"{self._name} 未能监听 {self.address}（端口可能被占用）")
        finally:
            self._starting = False

    def _on_done(self, task: asyncio.Task[None]) -> None:
        if self._stopping or self._starting or task.cancelled():
            return
        error = task.exception()
        started = bool(getattr(self._server, "started", False))
        if error is not None or not started:
            logger.error(
                "%s 未能监听 %s: %s", self._name, self.address, error or "端口未监听（可能被占用）"
            )
            if self._on_unexpected_exit is not None:
                self._on_unexpected_exit()

    async def stop(self) -> None:
        self._stopping = True
        if self._server is not None:
            self._server.should_exit = True
        task, self._task = self._task, None
        if task is not None:
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._server = None
