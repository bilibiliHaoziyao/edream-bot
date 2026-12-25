"""OpenAI 兼容提供商：覆盖云端 API 与端侧推理（Ollama /v1、llama.cpp server 等）。

各家「兼容」的程度不一样：有的不接受 ``temperature``（Kimi 固定参数），有的推理模型
拒绝 ``max_tokens``、只认 ``max_completion_tokens``。这里在收到 400 且服务方点名了
这两个参数时自动降级一次并记住，后续请求不再走弯路。
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

import httpx

from edream.config import LLMConfig
from edream.llm.base import ChatResult, LLMProvider, Message, ToolCall
from edream.llm.thinking import thinking_payload

# 响应体上限：流式读取时累计，超限即中断，避免异常端点把内存打满
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
# 服务方错误说明进异常消息前截断到这个长度
_ERROR_MESSAGE_CHARS = 300
# 「不接受这个参数」类 400 的措辞：只点名参数还不够（「max_tokens 太大」也点名）
_REJECT_MARKERS = (
    "unsupported",
    "not supported",
    "unrecognized",
    "unknown",
    "unexpected",
    "not allowed",
    "does not support",
    "only",
    "must be omitted",
    "must not",
    "is fixed",
    "omit",
    "不支持",
    "不接受",
    "固定",
    "只能",
)


def parameter_rejected(message: str, name: str) -> bool:
    """服务方是否明确表示「不接受 ``name`` 这个参数」。"""
    text = message.lower()
    if not re.search(rf"(?<![a-z_]){re.escape(name)}(?![a-z_])", text):
        return False
    return any(marker in text for marker in _REJECT_MARKERS)


def _content_text(value: Any) -> str:
    """message.content → 纯文本；部分服务返回内容分段数组。"""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(
            part["text"]
            for part in value
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    return ""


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

    def __init__(
        self,
        config: LLMConfig,
        *,
        headers: dict[str, str] | None = None,
        native_search: bool = False,
        thinking_effort: str = "",
    ) -> None:
        self.config = config
        self._native_search = bool(native_search)
        # 思考强度：服务级覆盖优先，留空跟随全局 llm.thinking_effort / thinking_effort_custom
        self._thinking_effort = thinking_effort or config.thinking_effort
        self._thinking_custom = config.thinking_effort_custom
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
        self._send_thinking = True  # 思考参数被 400 拒绝后不再发送

    def _native_search_tool(self) -> dict[str, Any] | None:
        """按接口地址识别服务端的原生联网工具；未开启或识别不出时返回 None。"""
        if not self._native_search:
            return None
        base = (self.config.base_url or "").lower()
        if "xiaomimimo" in base or "mimo" in base:
            return {
                "type": "web_search",
                "max_keyword": 3,
                "force_search": False,
                "limit": 1,
            }
        if "deepseek" in base:
            return {"type": "deepseek_web_search"}
        return None

    def _apply_tools(self, payload: dict[str, Any], tools: list[dict[str, Any]] | None) -> None:
        """把客户端函数工具与服务端原生联网工具一起放进请求。"""
        merged: list[dict[str, Any]] = list(tools or [])
        native = self._native_search_tool()
        if native is not None:
            merged.append(native)
        if not merged:
            return
        payload["tools"] = merged
        payload["tool_choice"] = "auto"

    def _payload(
        self,
        messages: list[Message],
        *,
        _field: str | None = None,
        _send_temp: bool | None = None,
        _send_thinking: bool | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        field = self._max_tokens_field if _field is None else _field
        send_temp = self._send_temperature if _send_temp is None else _send_temp
        send_thinking = self._send_thinking if _send_thinking is None else _send_thinking
        payload: dict[str, Any] = {"model": self.config.model, "messages": messages}
        if send_temp:
            payload["temperature"] = kwargs.get("temperature", self.config.temperature)
        if field:
            payload[field] = kwargs.get("max_tokens", self.config.max_tokens)
        if send_thinking:
            payload.update(thinking_payload(self.config.base_url, self._thinking_effort, self._thinking_custom))
        return payload

    @staticmethod
    def _next_compat(field: str, send_temp: bool, message: str) -> tuple[str, bool]:
        """按服务方的 400 说明算出下一档参数；没被点名就原样返回。"""
        new_field, new_temp = field, send_temp
        if field == "max_tokens" and parameter_rejected(message, "max_tokens"):
            new_field = "max_completion_tokens"
        elif field == "max_completion_tokens" and parameter_rejected(
            message, "max_completion_tokens"
        ):
            new_field = ""
        if send_temp and parameter_rejected(message, "temperature"):
            new_temp = False
        return new_field, new_temp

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
        """发一次请求；被 400 点名参数时降级重试（最多三次）。

        降级先只作用在本次请求上，**成功后才记住**：失败的那几次不能改写长期状态，
        否则一句无关的 400（「max_tokens 太大」）会让之后所有请求永久不带输出上限。
        """
        field, send_temp = self._max_tokens_field, self._send_temperature
        send_thinking = self._send_thinking
        for _ in range(3):
            payload = self._payload(
                messages, _field=field, _send_temp=send_temp, _send_thinking=send_thinking, **kwargs
            )
            self._apply_tools(payload, tools)
            try:
                data = await self._post_json(payload)
            except ProviderHTTPError as exc:
                if exc.status != 400:
                    raise
                new_field, new_temp = self._next_compat(field, send_temp, exc.detail)
                new_thinking = send_thinking
                if send_thinking and (
                    parameter_rejected(exc.detail, "reasoning_effort")
                    or parameter_rejected(exc.detail, "thinking")
                ):
                    new_thinking = False
                if (new_field, new_temp, new_thinking) == (field, send_temp, send_thinking):
                    raise  # 没被点名：原样把服务方的错误抛出去，不做无谓的重试
                field, send_temp, send_thinking = new_field, new_temp, new_thinking
                continue
            self._max_tokens_field, self._send_temperature = field, send_temp
            self._send_thinking = send_thinking
            return data
        raise RuntimeError("模型服务拒绝了请求（参数不兼容）")

    async def chat(self, messages: list[Message], **kwargs: Any) -> str:
        data = await self._request(messages, **kwargs)
        return _content_text(self._first_message(data).get("content"))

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
        return ChatResult(content=_content_text(message.get("content")), tool_calls=tuple(calls))

    async def close(self) -> None:
        await self._client.aclose()
