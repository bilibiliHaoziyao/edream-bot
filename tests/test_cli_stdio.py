"""CLI：标准输出编码兜底（Windows cp1252 控制台下打印中文不崩）。"""

from __future__ import annotations

import io
import sys

from edream.cli.main import ensure_unicode_stdio


def test_ensure_unicode_stdio_allows_chinese_on_legacy_console(monkeypatch):
    raw = io.BytesIO()
    legacy = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", legacy)
    monkeypatch.setattr(sys, "stderr", legacy)

    ensure_unicode_stdio()
    print("插件目录: /tmp/plugins", file=legacy)
    legacy.flush()

    assert "插件目录" in raw.getvalue().decode("utf-8")


def test_ensure_unicode_stdio_tolerates_streams_without_reconfigure(monkeypatch):
    class Plain:
        pass

    monkeypatch.setattr(sys, "stdout", Plain())
    monkeypatch.setattr(sys, "stderr", Plain())

    ensure_unicode_stdio()  # 不抛异常即通过


def test_apply_overrides_writes_into_active_provider():
    """已有服务列表时，覆盖参数要改「当前服务」，只改旧镜像字段不会生效。"""
    import argparse

    from edream.cli.main import apply_overrides
    from edream.config import AppConfig, LLMConfig, ProviderConfig

    config = AppConfig(
        llm=LLMConfig(
            providers=[
                ProviderConfig(
                    id="a", type="openai_compat", base_url="https://x/v1", api_key="k", model="m"
                )
            ],
            active="a",
        )
    )
    apply_overrides(
        config,
        argparse.Namespace(
            provider=None, model="new-model", base_url="https://y/v1", api_key="k2"
        ),
    )

    current = config.llm.active_provider()
    assert (current.model, current.base_url, current.api_key) == (
        "new-model",
        "https://y/v1",
        "k2",
    )
    assert (config.llm.model, config.llm.base_url, config.llm.api_key) == (
        "new-model",
        "https://y/v1",
        "k2",
    )
