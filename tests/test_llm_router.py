"""LLM 接入（0.4.6）：服务列表热切换、参数兼容降级、模型探测、预设。"""

import asyncio
import json

import httpx
import pytest

from edream.config import AppConfig, LLMConfig, MemoryConfig, ProviderConfig
from edream.core import AgentCore
from edream.llm import (
    PROVIDER_PRESETS,
    LLMRouter,
    MockProvider,
    OpenAICompatProvider,
    ProbeError,
    build_provider,
    create_router,
    fetch_models,
    preset_by_key,
)
from edream.llm import test_chat as probe_chat
from edream.llm.base import LLMProvider
from edream.llm.openai_compat import ProviderHTTPError
from edream.llm.probe import ChatProbeResult


class RecordingProvider(LLMProvider):
    name = "recording"

    def __init__(self, label: str = "a") -> None:
        self.label = label
        self.closed = False
        self.release = asyncio.Event()

    async def chat(self, messages, **kwargs) -> str:
        await self.release.wait()
        return self.label

    async def close(self) -> None:
        self.closed = True


def llm_config(*providers: ProviderConfig, active: str = "") -> LLMConfig:
    config = LLMConfig(providers=list(providers))
    if active:
        config.set_active(active)
    return config


# ---------- 路由器热切换 ----------


async def test_router_swaps_provider_and_closes_retired_one():
    first = RecordingProvider("first")
    router = LLMRouter(first)
    second = RecordingProvider("second")
    second.release.set()
    router._provider = second
    await router._retire(first)
    assert first.closed is True  # 没有进行中的调用：立刻关
    assert await router.chat([{"role": "user", "content": "hi"}]) == "second"
    await router.close()
    assert second.closed is True


async def test_router_keeps_retired_provider_until_inflight_call_finishes():
    first = RecordingProvider("first")
    router = LLMRouter(first)
    call = asyncio.create_task(router.chat([{"role": "user", "content": "hi"}]))
    await asyncio.sleep(0)  # 让调用真正开始

    second = RecordingProvider("second")
    router._provider = second
    await router._retire(first)
    assert first.closed is False  # 旧服务还有调用没结束：先留着

    first.release.set()
    assert await call == "first"
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert first.closed is True


async def test_router_reload_keeps_current_provider_when_new_one_is_invalid():
    router = create_router(llm_config(ProviderConfig(id="mock", type="mock")))
    before = router.current
    with pytest.raises(ValueError, match="未注册"):
        await router.reload(llm_config(ProviderConfig(id="bad", type="nope")))
    assert router.current is before
    await router.close()


async def test_agent_hot_reloads_llm_on_config_change():
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=":memory:"))
    agent = AgentCore(config=config, llm=create_router(config.llm))
    assert isinstance(agent._llm_router.current, MockProvider)

    result = config.apply_runtime_patch(
        {
            "llm": {
                "providers": [
                    {"id": "deepseek", "base_url": "https://api.deepseek.com", "api_key": "k", "model": "chat"},
                    {"id": "offline", "type": "mock"},
                ],
                "active": "deepseek",
            }
        }
    )
    agent.sync_runtime_config(result.reloaded)
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    current = agent._llm_router.current
    assert isinstance(current, OpenAICompatProvider)
    assert current.config.base_url == "https://api.deepseek.com"
    assert current.config.model == "chat"
    await agent._llm_router.close()


def test_build_provider_rejects_unknown_type():
    with pytest.raises(ValueError, match="未注册"):
        build_provider(LLMConfig(), ProviderConfig(id="x", type="nope"))


# ---------- 参数兼容降级 ----------


def _provider(handler) -> OpenAICompatProvider:
    provider = OpenAICompatProvider(LLMConfig(base_url="http://127.0.0.1:9/v1", api_key="sk-secret"))
    provider._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://127.0.0.1:9/v1"
    )
    return provider


async def test_downgrades_max_tokens_then_temperature():
    payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        payloads.append(payload)
        if "max_tokens" in payload:
            return httpx.Response(400, json={"error": {"message": "Unsupported parameter: 'max_tokens' is not supported. Use 'max_completion_tokens'."}})
        if "temperature" in payload:
            return httpx.Response(400, json={"error": {"message": "temperature is fixed"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    provider = _provider(handler)
    assert await provider.chat([{"role": "user", "content": "hi"}]) == "ok"
    await provider.close()

    assert "max_tokens" in payloads[0]
    assert payloads[1]["max_completion_tokens"] == provider.config.max_tokens
    assert "temperature" not in payloads[2] and "max_tokens" not in payloads[2]
    assert len(payloads) == 3  # 降级只发生在第一次：后续请求直接带兼容后的参数


async def test_remembers_downgrade_for_next_request():
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(400, json={"error": {"message": "temperature must be omitted"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    provider = _provider(handler)
    assert await provider.chat([{"role": "user", "content": "hi"}]) == "ok"
    assert await provider.chat([{"role": "user", "content": "hi"}]) == "ok"
    await provider.close()
    assert calls["count"] == 3  # 第一次 400 + 重试，之后直接成功


async def test_other_errors_are_not_retried_and_secret_is_redacted():
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(401, json={"error": {"message": "invalid key sk-secret"}})

    provider = _provider(handler)
    with pytest.raises(ProviderHTTPError) as excinfo:
        await provider.chat([{"role": "user", "content": "hi"}])
    await provider.close()
    assert calls["count"] == 1
    assert excinfo.value.status == 401
    assert "sk-secret" not in str(excinfo.value) and "***" in str(excinfo.value)


async def test_unrelated_400_mentioning_max_tokens_does_not_downgrade():
    """「max_tokens 太大」也点名参数，但它不是「不接受这个参数」：不能降级，更不能记住。"""
    payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        payloads.append(payload)
        if len(payloads) == 1:
            return httpx.Response(400, json={"error": {"message": "max_tokens is too large: 99999"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    provider = _provider(handler)
    with pytest.raises(ProviderHTTPError, match="too large"):
        await provider.chat([{"role": "user", "content": "hi"}])
    assert provider._max_tokens_field == "max_tokens"
    assert await provider.chat([{"role": "user", "content": "hi"}]) == "ok"
    await provider.close()

    assert len(payloads) == 2  # 失败的那次不重试
    assert "max_tokens" in payloads[1] and "max_completion_tokens" not in payloads[1]


async def test_failed_downgrade_chain_is_not_remembered():
    """降级到底仍然失败时不能改写长期状态：之后的请求照常带输出上限。"""
    payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        payloads.append(payload)
        if "max_tokens" in payload:
            message = "Unsupported parameter: 'max_tokens' is not supported. Use 'max_completion_tokens'."
        elif "max_completion_tokens" in payload:
            message = "Unsupported parameter: 'max_completion_tokens' is not supported"
        else:
            message = "Unsupported parameter: 'max_completion_tokens' is not supported"
        return httpx.Response(400, json={"error": {"message": message}})

    provider = _provider(handler)
    with pytest.raises(ProviderHTTPError):
        await provider.chat([{"role": "user", "content": "hi"}])
    assert provider._max_tokens_field == "max_tokens"
    await provider.close()

    # 三档都试过（max_tokens → max_completion_tokens → 不带上限），最后一档不再降级
    assert ["max_tokens" in p for p in payloads] == [True, False, False]
    assert ["max_completion_tokens" in p for p in payloads] == [False, True, False]


# ---------- 探测 ----------


def _patch_client(monkeypatch, handler) -> None:
    """探测函数自己建连接：把 probe 模块里的 httpx 换成只带 MockTransport 客户端的替身。"""
    import types

    import edream.llm.probe as probe

    monkeypatch.setattr(
        probe,
        "httpx",
        types.SimpleNamespace(
            AsyncClient=lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs),
            HTTPError=httpx.HTTPError,
        ),
    )


async def test_fetch_models_sorts_and_dedups(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/models"
        assert request.headers["authorization"] == "Bearer k"
        return httpx.Response(200, json={"data": [{"id": "b"}, {"id": "a"}, {"id": "b"}, {"nope": 1}]})

    _patch_client(monkeypatch, handler)
    assert await fetch_models("https://api.example.com/v1/", "k") == ["a", "b"]


async def test_fetch_models_reports_auth_failure(monkeypatch):
    _patch_client(monkeypatch, lambda request: httpx.Response(401, json={"error": {"message": "bad key"}}))
    with pytest.raises(ProbeError, match="API Key"):
        await fetch_models("https://api.example.com/v1", "k")


async def test_test_chat_switches_token_field_and_reports_latency(monkeypatch):
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        seen.append(payload)
        if "max_tokens" in payload:
            return httpx.Response(400, json={"error": {"message": "max_tokens is not supported"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    _patch_client(monkeypatch, handler)
    result = await probe_chat("https://api.example.com/v1", "sk-test-123456", "reasoner")
    assert result == ChatProbeResult(True, "OK", result.latency_ms)
    assert "max_tokens" in seen[0] and "max_completion_tokens" in seen[1]
    # 探测不带 temperature / tools：各家对这两个参数的限制不一样
    assert all("temperature" not in payload and "tools" not in payload for payload in seen)


async def test_test_chat_failure_is_reported_not_raised(monkeypatch):
    _patch_client(monkeypatch, lambda request: httpx.Response(500, json={"error": {"message": "boom"}}))
    result = await probe_chat("https://api.example.com/v1", "k", "m")
    assert result.ok is False and "HTTP 500" in result.error and "boom" in result.error


# ---------- 预设 ----------


def test_presets_are_well_formed():
    keys = [preset.key for preset in PROVIDER_PRESETS]
    assert len(keys) == len(set(keys))
    for preset in PROVIDER_PRESETS:
        if preset.type == "mock" or preset.key == "custom":  # 离线与自定义：地址由用户填
            continue
        assert preset.base_url.startswith(("http://", "https://")), preset.key
        if not preset.local:
            assert preset.key_url.startswith("https://"), preset.key
    assert preset_by_key("deepseek").base_url == "https://api.deepseek.com"
    assert preset_by_key("ollama").local is True
    assert preset_by_key("nope") is None
