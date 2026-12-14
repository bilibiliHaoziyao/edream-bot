"""OpenAI 兼容提供商：覆盖云端 API 与端侧推理（Ollama /v1、llama.cpp server 等）。

各家「兼容」的程度不一样：有的不接受 ``temperature``（Kimi 固定参数），有的推理模型
拒绝 ``max_tokens``、只认 ``max_completion_tokens``。这里在收到 400 且服务方点名了
这两个参数时自动降级一次并记住，后续请求不再走弯路。
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx

from edream.config import LLMConfig
from edream.llm.base import ChatResult, LLMProvider, Message, ToolCall

# 响应体上限：流式读取时累计，超限即中断，避免异常端点把内存打满
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
# 服务方错误说明进异常消息前截断到这个长度
_ERROR_MESSAGE_CHARS = 300


class ProviderHTTPError(RuntimeError):
    """模型服务返回 4xx / 5xx；message 是脱敏截断后的服务方说明（不含密钥）。"""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"模型服务返回 HTTP {status}: {message}")
        self.status = status
        self.detail = message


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


def _error_text(body: bytes) -> str:
    """从错误响应体里取一句人话说明；取不到就截断原文。"""
    text = body.decode("utf-8", errors="replace")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict) and error.get("message"):
            text = str(error["message"])
        elif isinstance(error, str) and error:
            text = error
        elif data.get("message"):
            text = str(data["message"])
    return " ".join(text.split())[:_ERROR_MESSAGE_CHARS]


class OpenAICompatProvider(LLMProvider):
    name = "openai_compat"

    def __init__(self, config: LLMConfig, *, headers: dict[str, str] | None = None) -> None:
        self.config = config
        request_headers = {"Authorization": f"Bearer {config.api_key}"} if config.api_key else {}
        request_headers.update(headers or {})
        self._client = httpx.AsyncClient(
            base_url=config.base_url.rstrip("/"),
            headers=request_headers,
            timeout=config.timeout,
            trust_env=True,  # 走系统代理（httpx 默认不读环境变量）
        )
        # 参数兼容模式：按服务方 400 的提示逐级降级
        self._max_tokens_field = "max_tokens"  # "max_tokens" / "max_completion_tokens" / ""
        self._send_temperature = True

    def _payload(self, messages: list[Message], **kwargs: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {"model": self.config.model, "messages": messages}
        if self._send_temperature:
            payload["temperature"] = kwargs.get("temperature", self.config.temperature)
        if self._max_tokens_field:
            payload[self._max_tokens_field] = kwargs.get("max_tokens", self.config.max_tokens)
        return payload

    def _downgrade(self, message: str) -> bool:
        """按服务方的 400 说明调整参数；返回是否真的改了。"""
        text = message.lower()
        changed = False
        if "max_tokens" in text or "max_completion_tokens" in text:
            if self._max_tokens_field == "max_tokens":
                self._max_tokens_field = "max_completion_tokens"
                changed = True
            elif self._max_tokens_field == "max_completion_tokens":
                self._max_tokens_field = ""
                changed = True
        if "temperature" in text and self._send_temperature:
            self._send_temperature = False
            changed = True
        return changed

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
        """流式读取响应体并限长，再解析 JSON；4xx / 5xx 抛 ProviderHTTPError。"""
        chunks: list[bytes] = []
        total = 0
        async with self._client.stream("POST", "/chat/completions", json=payload) as resp:
            async for chunk in resp.aiter_bytes():
                total += len(chunk)
                if total > MAX_RESPONSE_BYTES:
                    raise RuntimeError(
                        f"LLM 响应超过 {MAX_RESPONSE_BYTES // 1024 // 1024}MB 上限，已中止"
                    )
                chunks.append(chunk)
            body = b"".join(chunks)
            if resp.status_code >= 400:
                detail = _error_text(body)
                if self.config.api_key and self.config.api_key in detail:
                    detail = detail.replace(self.config.api_key, "***")
                raise ProviderHTTPError(resp.status_code, detail)
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("LLM 响应不是合法 JSON") from exc
        return data if isinstance(data, dict) else {}

    async def _request(
        self, messages: list[Message], tools: list[dict[str, Any]] | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        """发一次请求；被 400 点名参数时降级重试（最多三次）。"""
        for _ in range(3):
            payload = self._payload(messages, **kwargs)
            if tools:
                payload["tools"] = list(tools)
                payload["tool_choice"] = "auto"
            try:
                return await self._post_json(payload)
            except ProviderHTTPError as exc:
                if exc.status != 400 or not self._downgrade(exc.detail):
                    raise
        raise RuntimeError("模型服务拒绝了请求（参数不兼容）")

    async def chat(self, messages: list[Message], **kwargs: Any) -> str:
        data = await self._request(messages, **kwargs)
        return self._first_message(data).get("content") or ""

    async def chat_with_tools(
        self, messages: list[Message], tools: list[dict[str, Any]], **kwargs: Any
    ) -> ChatResult:
        message = self._first_message(await self._request(messages, tools, **kwargs))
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
