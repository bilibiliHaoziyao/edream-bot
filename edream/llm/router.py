"""可热插拔的 LLM 出口：所有组件持有它，切换服务时只换内部的当前 provider。

决策引擎、情绪兜底、关系打分、隐私改写、反思任务拿到的都是这个路由器，所以面板里
「切换当前服务」不需要重启，也不会出现「一半组件用旧服务、一半用新服务」。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from edream.config import LLMConfig
from edream.llm.base import ChatResult, LLMProvider, Message

logger = logging.getLogger("edream.llm")


class LLMRouter(LLMProvider):
    name = "router"

    def __init__(self, provider: LLMProvider) -> None:
        self._provider = provider
        self._inflight: dict[int, int] = {}  # id(provider) -> 进行中的调用数
        self._retired: dict[int, LLMProvider] = {}  # 已换下、还有调用没结束的 provider

    @property
    def current(self) -> LLMProvider:
        return self._provider

    async def reload(self, config: LLMConfig) -> None:
        """按配置里的「当前服务」重建并换上；构建失败时保持原服务不动。"""
        from edream.llm.provider import create_provider

        fresh = create_provider(config)
        old = self._provider
        self._provider = fresh
        await self._retire(old)

    async def _retire(self, provider: LLMProvider) -> None:
        """旧 provider：没有进行中的调用就立刻关，否则等最后一个调用结束再关。"""
        key = id(provider)
        if self._inflight.get(key, 0) > 0:
            self._retired[key] = provider
            return
        await _close_quietly(provider)

    async def _call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        provider = self._provider
        key = id(provider)
        self._inflight[key] = self._inflight.get(key, 0) + 1
        try:
            return await getattr(provider, method)(*args, **kwargs)
        finally:
            left = self._inflight.get(key, 1) - 1
            if left > 0:
                self._inflight[key] = left
            else:
                self._inflight.pop(key, None)
                if key in self._retired:
                    self._retired.pop(key, None)
                    asyncio.create_task(_close_quietly(provider))

    async def chat(self, messages: list[Message], **kwargs: Any) -> str:
        return await self._call("chat", messages, **kwargs)

    async def chat_with_tools(
        self, messages: list[Message], tools: list[dict[str, Any]], **kwargs: Any
    ) -> ChatResult:
        return await self._call("chat_with_tools", messages, tools, **kwargs)

    async def close(self) -> None:
        await _close_quietly(self._provider)
        for provider in list(self._retired.values()):
            await _close_quietly(provider)
        self._retired.clear()


async def _close_quietly(provider: LLMProvider) -> None:
    try:
        await provider.close()
    except Exception:  # noqa: BLE001 — 关闭失败只记日志，不影响切换本身
        logger.warning("关闭模型服务连接失败", exc_info=True)
