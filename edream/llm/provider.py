"""LLM 提供商注册与工厂。"""

from __future__ import annotations

from edream.config import LLMConfig
from edream.llm.base import LLMProvider
from edream.llm.mock import MockProvider
from edream.llm.openai_compat import OpenAICompatProvider

_PROVIDERS: dict[str, type[LLMProvider]] = {
    MockProvider.name: MockProvider,
    OpenAICompatProvider.name: OpenAICompatProvider,
}


def register_provider(provider: LLMProvider) -> None:
    """注册自定义提供商（插件机制预留）。"""
    _PROVIDERS[provider.name] = type(provider)


def create_provider(config: LLMConfig) -> LLMProvider:
    config.validate()
    factory = _PROVIDERS.get(config.provider)
    if factory is None:
        raise ValueError(f"未注册的 provider: {config.provider!r}")
    if factory is MockProvider:
        return MockProvider()
    return factory(config)  # type: ignore[arg-type]


__all__ = ["LLMProvider", "create_provider", "register_provider"]
