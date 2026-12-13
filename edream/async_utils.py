"""asyncio 小工具：带超时且不会被「吞掉取消」的协程运行器。

``asyncio.wait_for`` 在「外层任务被取消，而内层协程恰好已经完成」的竞态里会把
``CancelledError`` 吞掉并返回结果（CPython 3.11 的实现如此）——外层任务于是当作
什么都没发生继续跑，永远停不下来。谁再 ``await`` 它（``gather`` 等）就会永久挂起。

本模块的 ``run_with_timeout`` 换成 ``asyncio.wait`` + 显式管理内层任务：取消总是
如实抛出，内层任务一定被取消，超时与「Task exception was never retrieved」也都处理掉。
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, TypeVar

T = TypeVar("T")


def _discard(task: "asyncio.Future[Any]") -> None:
    """取消后不再 await 的任务：把异常取走，避免「Task exception was never retrieved」。"""
    if task.cancelled():
        return
    try:
        task.exception()
    except (asyncio.CancelledError, asyncio.InvalidStateError):
        pass


async def run_with_timeout(awaitable: Awaitable[T], timeout: float) -> T:
    """运行 awaitable，超过 timeout 秒抛 ``asyncio.TimeoutError``。

    语义与 ``asyncio.wait_for`` 一致（超时取消内层、外层取消如实传播），但不会
    在取消竞态里把 ``CancelledError`` 吞掉。
    """
    task = asyncio.ensure_future(awaitable)
    try:
        await asyncio.wait({task}, timeout=timeout)
    except asyncio.CancelledError:
        task.cancel()
        _discard(task)
        raise
    if not task.done():
        task.cancel()
        _discard(task)
        raise asyncio.TimeoutError()
    return task.result()
