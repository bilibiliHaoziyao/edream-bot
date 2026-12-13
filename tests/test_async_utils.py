"""带超时的协程运行器：取消必须如实传播。

``asyncio.wait_for`` 在「外层被取消 + 内层恰好已完成」的竞态窗口里会吞掉
``CancelledError`` 并返回结果，外层任务于是永远停不下来——谁再 await 它就永久挂起。
v0.4.1 的 Launcher Build 门禁在 Windows 上实测卡死在这条路径上（定时任务卸载）。
"""

import asyncio

import pytest

from edream.async_utils import run_with_timeout


async def _cancel_when_inner_done(runner):
    """把取消精确投在竞态窗口里：内层已完成、外层还没恢复。"""
    started = asyncio.Event()

    async def inner():
        return 1

    async def outer():
        started.set()
        return await runner(inner(), timeout=5.0)

    task = asyncio.create_task(outer())
    await started.wait()
    await asyncio.sleep(0)  # 让 inner 跑完
    task.cancel()
    return task


async def test_cancel_is_not_swallowed_when_inner_already_done():
    task = await _cancel_when_inner_done(run_with_timeout)
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_stdlib_wait_for_would_swallow_it():
    """对照：标准库 wait_for 在同一时序下把取消吞掉。行为若变了，这条会红。"""

    async def wait_for_version(awaitable, timeout):
        return await asyncio.wait_for(awaitable, timeout=timeout)

    task = await _cancel_when_inner_done(wait_for_version)
    assert await task == 1


async def test_timeout_cancels_inner_and_raises_timeout_error():
    cancelled = asyncio.Event()

    async def inner():
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    with pytest.raises(asyncio.TimeoutError):
        await run_with_timeout(inner(), timeout=0.05)
    await asyncio.sleep(0)
    assert cancelled.is_set(), "超时后内层任务必须被取消"


async def test_result_is_returned():
    assert await run_with_timeout(asyncio.sleep(0, result=42), timeout=1.0) == 42


async def test_inner_exception_propagates():
    async def inner():
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        await run_with_timeout(inner(), timeout=1.0)
