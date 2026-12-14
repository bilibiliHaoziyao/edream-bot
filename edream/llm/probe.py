"""模型服务探测：拉取模型列表、发送一条最小聊天请求（「一键获得可用模型」）。

探测用的是临时连接，不碰运行时正在用的 provider。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from edream.llm.openai_compat import parameter_rejected

# 模型列表 / 测试聊天的响应体上限
MAX_PROBE_BYTES = 4 * 1024 * 1024
_ERROR_CHARS = 300


class ProbeError(RuntimeError):
    """探测失败；message 面向用户，不含密钥。"""


@dataclass(frozen=True)
class ChatProbeResult:
    ok: bool
    reply: str = ""
    latency_ms: int = 0
    error: str = ""


def _headers(api_key: str, extra: dict[str, str] | None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    headers.update(extra or {})
    return headers


def _error_text(body: bytes, api_key: str) -> str:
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
    text = " ".join(text.split())[:_ERROR_CHARS]
    if api_key and api_key in text:
        text = text.replace(api_key, "***")
    return text


async def _read(resp: httpx.Response) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.aiter_bytes():
        total += len(chunk)
        if total > MAX_PROBE_BYTES:
            raise ProbeError("响应体过大，已中止")
        chunks.append(chunk)
    return b"".join(chunks)


async def fetch_models(
    base_url: str,
    api_key: str = "",
    *,
    timeout: float = 20.0,
    headers: dict[str, str] | None = None,
) -> list[str]:
    """``GET {base_url}/models`` → 去重排序后的模型 id；失败抛 ProbeError。"""
    url = f"{base_url.rstrip('/')}/models"
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=True, headers=_headers(api_key, headers)) as client:
            async with client.stream("GET", url) as resp:
                body = await _read(resp)
                status = resp.status_code
    except httpx.HTTPError as exc:
        raise ProbeError(f"连接失败：{exc.__class__.__name__}") from exc
    if status >= 400:
        hint = "（API Key 无效或未填）" if status in (401, 403) else ""
        raise ProbeError(f"HTTP {status}{hint}: {_error_text(body, api_key)}")
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProbeError("模型列表响应不是合法 JSON") from exc
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ProbeError("模型列表响应缺少 data 数组（该服务可能不支持拉取模型列表）")
    models = {
        str(item["id"]).strip()
        for item in items
        if isinstance(item, dict) and str(item.get("id", "")).strip()
    }
    return sorted(models)


async def test_chat(
    base_url: str,
    api_key: str,
    model: str,
    *,
    timeout: float = 30.0,
    headers: dict[str, str] | None = None,
) -> ChatProbeResult:
    """发一条最小聊天请求验证「真的能用」；HTTP 200 即算连通（推理模型可能回复空串）。"""
    url = f"{base_url.rstrip('/')}/chat/completions"
    messages = [{"role": "user", "content": "请只回复 OK"}]
    # 有的服务拒绝 max_tokens（推理模型只认 max_completion_tokens），被点名就换一个
    attempts: list[dict[str, Any]] = [
        {"model": model, "messages": messages, "max_tokens": 8},
        {"model": model, "messages": messages, "max_completion_tokens": 8},
        {"model": model, "messages": messages},
    ]
    started = time.monotonic()
    last_error = ""
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=True, headers=_headers(api_key, headers)) as client:
            for payload in attempts:
                async with client.stream("POST", url, json=payload) as resp:
                    body = await _read(resp)
                    status = resp.status_code
                if status < 400:
                    latency = int((time.monotonic() - started) * 1000)
                    return ChatProbeResult(True, _reply_text(body), latency)
                last_error = f"HTTP {status}: {_error_text(body, api_key)}"
                if status != 400 or not (
                    parameter_rejected(last_error, "max_tokens")
                    or parameter_rejected(last_error, "max_completion_tokens")
                ):
                    break
    except httpx.HTTPError as exc:
        return ChatProbeResult(False, error=f"连接失败：{exc.__class__.__name__}")
    return ChatProbeResult(False, error=last_error or "模型服务没有响应")


def _reply_text(body: bytes) -> str:
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ""
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return ""
    message = choices[0].get("message")
    content = message.get("content") if isinstance(message, dict) else ""
    return str(content or "")[:200]
