"""LLM 抽象层：统一 chat 接口，provider 可插拔（mock / OpenAI 兼容 / 端侧）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

Message = dict[str, str]  # {"role": "system"|"user"|"assistant", "content": str}


class LLMProvider(ABC):
    """所有 LLM 提供商的统一接口。"""

    name: str = "base"

    @abstractmethod
    async def chat(self, messages: list[Message], **kwargs: Any) -> str:
        """发送一组对话消息，返回助手回复文本。"""
        raise NotImplementedError

    async def close(self) -> None:
        """释放底层资源（如 HTTP 连接池），子类按需覆写。"""
