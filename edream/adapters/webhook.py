"""Webhook 类平台的公共部件：请求体读取 + 当前事件循环里的 uvicorn 服务。"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("edream.adapters")

MAX_WEBHOOK_BYTES = 1024 * 1024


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

    端口占用等启动失败发生在后台任务里：没人取异常就会一直显示「已连接」，
    所以任务结束时统一检查并回调 ``on_unexpected_exit``。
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

    @property
    def address(self) -> str:
        return f"{self._host}:{self._port}"

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stopping = False
        self._server = uvicorn.Server(
            uvicorn.Config(
                self._app, host=self._host, port=self._port, log_level="warning", lifespan="off"
            )
        )
        self._task = asyncio.create_task(self._server.serve())
        self._task.add_done_callback(self._on_done)

    def _on_done(self, task: asyncio.Task[None]) -> None:
        if self._stopping or task.cancelled():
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
