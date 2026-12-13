"""OpenAI 兼容提供商：覆盖云端 API 与端侧推理（Ollama /v1、llama.cpp server 等）。"""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx

from edream.config import LLMConfig
from edream.llm.base import ChatResult, LLMProvider, Message, ToolCall

# 响应体上限：流式读取时累计，超限即中断，避免异常端点把内存打满
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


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
        choices = data.get("choices") if isinstance(data, dict) else None
        if not isinstance(choices, list) or not choices:
            # 不把响应体带进异常消息：它会进日志与决策原因
            raise RuntimeError("LLM 响应缺少 choices")
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        return message if isinstance(message, dict) else {}

    async def _post_json(self, payload: dict[str, Any]) -> dict[str, Any]:
        """流式读取响应体并限长，再解析 JSON。"""
        chunks: list[bytes] = []
        total = 0
        async with self._client.stream("POST", "/chat/completions", json=payload) as resp:
            resp.raise_for_status()
            async for chunk in resp.aiter_bytes():
                total += len(chunk)
                if total > MAX_RESPONSE_BYTES:
                    raise RuntimeError(
                        f"LLM 响应超过 {MAX_RESPONSE_BYTES // 1024 // 1024}MB 上限，已中止"
                    )
                chunks.append(chunk)
        try:
            data = json.loads(b"".join(chunks).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("LLM 响应不是合法 JSON") from exc
        return data if isinstance(data, dict) else {}

    async def chat(self, messages: list[Message], **kwargs: Any) -> str:
        data = await self._post_json(self._payload(messages, **kwargs))
        return self._first_message(data).get("content") or ""

    async def chat_with_tools(
        self, messages: list[Message], tools: list[dict[str, Any]], **kwargs: Any
    ) -> ChatResult:
        payload = self._payload(messages, **kwargs)
        if tools:
            payload["tools"] = list(tools)
            payload["tool_choice"] = "auto"
        message = self._first_message(await self._post_json(payload))
        calls: list[ToolCall] = []
        raw_calls = message.get("tool_calls")
        for index, raw in enumerate(raw_calls if isinstance(raw_calls, list) else []):
            if not isinstance(raw, dict):
                continue
            function = raw.get("function")
            if not isinstance(function, dict):
                function = {}
            calls.append(
                ToolCall(
                    # 缺 id 时用不会和真实 id 撞车的唯一值
                    id=str(raw.get("id") or f"edream-call-{index}-{uuid.uuid4().hex[:8]}"),
                    name=str(function.get("name") or ""),
                    arguments=_parse_arguments(function.get("arguments")),
                )
            )
        return ChatResult(content=message.get("content") or "", tool_calls=tuple(calls))

    async def close(self) -> None:
        await self._client.aclose()
