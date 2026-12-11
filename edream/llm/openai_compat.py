"""OpenAI 兼容提供商：覆盖云端 API 与端侧推理（Ollama /v1、llama.cpp server 等）。"""

from __future__ import annotations

from typing import Any

import httpx

from edream.config import LLMConfig
from edream.llm.base import LLMProvider, Message


class OpenAICompatProvider(LLMProvider):
    name = "openai_compat"

    def __init__(self, config: LLMConfig) -> None:
        self.config = config
        self._client = httpx.AsyncClient(
            base_url=config.base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {config.api_key}"} if config.api_key else {},
            timeout=config.timeout,
        )

    async def chat(self, messages: list[Message], **kwargs: Any) -> str:
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": kwargs.get("temperature", self.config.temperature),
            "max_tokens": kwargs.get("max_tokens", self.config.max_tokens),
        }
        resp = await self._client.post("/chat/completions", json=payload)
        resp.raise_for_status()
        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError(f"LLM 响应缺少 choices: {data}")
        return choices[0]["message"]["content"] or ""

    async def close(self) -> None:
        await self._client.aclose()
