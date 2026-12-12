"""OpenAI 兼容提供商：覆盖云端 API 与端侧推理（Ollama /v1、llama.cpp server 等）。"""

from __future__ import annotations

import json
from typing import Any

import httpx

from edream.config import LLMConfig
from edream.llm.base import ChatResult, LLMProvider, Message, ToolCall


def _parse_arguments(raw: Any) -> dict[str, Any]:
    """工具参数通常是 JSON 字符串；解析失败按空参数处理，让模型自己重试。"""
    if isinstance(raw, dict):
        return dict(raw)
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


class OpenAICompatProvider(LLMProvider):
    name = "openai_compat"

    def __init__(self, config: LLMConfig) -> None:
        self.config = config
        self._client = httpx.AsyncClient(
            base_url=config.base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {config.api_key}"} if config.api_key else {},
            timeout=config.timeout,
        )

    def _payload(self, messages: list[Message], **kwargs: Any) -> dict[str, Any]:
        return {
            "model": self.config.model,
            "messages": messages,
            "temperature": kwargs.get("temperature", self.config.temperature),
            "max_tokens": kwargs.get("max_tokens", self.config.max_tokens),
        }

    @staticmethod
    def _first_message(data: dict[str, Any]) -> dict[str, Any]:
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError(f"LLM 响应缺少 choices: {data}")
        return choices[0].get("message") or {}

    async def chat(self, messages: list[Message], **kwargs: Any) -> str:
        resp = await self._client.post("/chat/completions", json=self._payload(messages, **kwargs))
        resp.raise_for_status()
        return self._first_message(resp.json()).get("content") or ""

    async def chat_with_tools(
        self, messages: list[Message], tools: list[dict[str, Any]], **kwargs: Any
    ) -> ChatResult:
        payload = self._payload(messages, **kwargs)
        if tools:
            payload["tools"] = list(tools)
            payload["tool_choice"] = "auto"
        resp = await self._client.post("/chat/completions", json=payload)
        resp.raise_for_status()
        message = self._first_message(resp.json())
        calls: list[ToolCall] = []
        for index, raw in enumerate(message.get("tool_calls") or []):
            function = raw.get("function") or {}
            calls.append(
                ToolCall(
                    id=str(raw.get("id") or f"call_{index}"),
                    name=str(function.get("name") or ""),
                    arguments=_parse_arguments(function.get("arguments")),
                )
            )
        return ChatResult(content=message.get("content") or "", tool_calls=tuple(calls))

    async def close(self) -> None:
        await self._client.aclose()
