"""LLM 提供商注册与工厂。"""

from __future__ import annotations

from edream.config import LLMConfig, ProviderConfig
from edream.llm.base import LLMProvider
from edream.llm.mock import MockProvider
from edream.llm.openai_compat import OpenAICompatProvider
from edream.llm.router import LLMRouter

_PROVIDERS: dict[str, type[LLMProvider]] = {
    MockProvider.name: MockProvider,
    OpenAICompatProvider.name: OpenAICompatProvider,
}


def register_provider(provider: LLMProvider) -> None:
    """注册自定义提供商（插件机制预留）。"""
    _PROVIDERS[provider.name] = type(provider)


def provider_settings(llm: LLMConfig, provider: ProviderConfig) -> LLMConfig:
    """把一个服务实例 + 全局生成参数拼成 provider 构造用的配置视图。"""
    return LLMConfig(
        provider=provider.type,
        base_url=provider.base_url,
        api_key=provider.api_key,
        model=provider.model,
        temperature=llm.temperature,
        max_tokens=llm.max_tokens,
        timeout=llm.timeout,
        thinking_effort=llm.thinking_effort,
        thinking_effort_custom=llm.thinking_effort_custom,
    )


def build_provider(llm: LLMConfig, provider: ProviderConfig) -> LLMProvider:
    """按服务实例构建一个具体的 provider。"""
    factory = _PROVIDERS.get(provider.type)
    if factory is None:
        raise ValueError(f"未注册的 provider 类型: {provider.type!r}（可选: {', '.join(_PROVIDERS)}）")
    if factory is MockProvider:
        return MockProvider()
    settings = provider_settings(llm, provider)
    if factory is OpenAICompatProvider:
        return factory(  # type: ignore[arg-type]
            settings,
            headers=dict(provider.headers),
            native_search=getattr(provider, "native_search", False),
            thinking_effort=getattr(provider, "thinking_effort", ""),
        )
    return factory(settings)  # type: ignore[arg-type]


def create_provider(config: LLMConfig) -> LLMProvider:
    """按「当前服务」构建 provider（兼容旧入口）。"""
    return build_provider(config, config.active_provider())


def create_router(config: LLMConfig) -> LLMRouter:
    """构建可热切换的路由器（服务进程用这个）。"""
    return LLMRouter(create_provider(config))


__all__ = [
    "LLMProvider",
    "LLMRouter",
    "build_provider",
    "create_provider",
    "create_router",
    "provider_settings",
    "register_provider",
]
