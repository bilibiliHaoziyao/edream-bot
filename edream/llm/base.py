"""LLM 抽象层：统一 chat 接口，provider 可插拔（mock / OpenAI 兼容 / 端侧）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

Message = dict[str, Any]  # role: system|user|assistant|tool；assistant 可带 tool_calls


@dataclass(frozen=True)
class ToolCall:
    """模型请求调用的一次工具。"""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ChatResult:
    """带工具调用的一轮回复：要么给文本，要么要求调工具。"""

    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()


class LLMProvider(ABC):
    """所有 LLM 提供商的统一接口。"""

    name: str = "base"

    @abstractmethod
    async def chat(self, messages: list[Message], **kwargs: Any) -> str:
        """发送一组对话消息，返回助手回复文本。"""
        raise NotImplementedError

    async def chat_with_tools(
        self, messages: list[Message], tools: list[dict[str, Any]], **kwargs: Any
    ) -> ChatResult:
        """支持 function calling 的 provider 覆写本方法。

        默认降级为纯文本对话：mock 等不支持工具的 provider 无需实现，插件工具
        也就自动退化成「模型看不见工具」。
        """
        return ChatResult(content=await self.chat(messages, **kwargs))

    async def close(self) -> None:
        """释放底层资源（如 HTTP 连接池），子类按需覆写。"""
