"""CLI 与配置集成：start 命令组装、新配置段解析、M0 回归保障。"""

import tomllib
from pathlib import Path

from edream.cli.start import build_adapters
from edream.config import AppConfig


def test_new_config_sections_from_dict():
    cfg = AppConfig.from_dict(
        {
            "memory": {"enabled": True, "top_k": 5, "embedder": "openai"},
            "emotion": {"enabled": False, "llm_fallback": True, "threshold": 0.6},
            "adapters": {
                "qq_official": {"enabled": True, "app_id": "A1", "secret": "S1", "webhook_port": 9000},
                "qq_onebot": {"enabled": True, "ws_url": "ws://127.0.0.1:3001", "access_token": "tok"},
            },
        }
    )
    cfg.validate()
    assert cfg.memory.top_k == 5
    assert cfg.memory.embedder == "openai"
    assert cfg.emotion.enabled is False
    assert cfg.emotion.llm_fallback is True
    assert cfg.emotion.threshold == 0.6
    assert cfg.adapters.qq_official.webhook_port == 9000
    assert cfg.adapters.qq_onebot.access_token == "tok"


def test_adapters_default_disabled():
    cfg = AppConfig()
    cfg.validate()
    assert cfg.adapters.qq_official.enabled is False
    assert cfg.adapters.qq_onebot.enabled is False


def test_invalid_memory_config_rejected():
    import pytest

    cfg = AppConfig.from_dict({"memory": {"embedder": "nope"}})
    with pytest.raises(ValueError):
        cfg.validate()


def test_invalid_adapter_config_rejected():
    import pytest

    cfg = AppConfig.from_dict({"adapters": {"qq_official": {"enabled": True}}})
    with pytest.raises(ValueError):
        cfg.validate()


def test_load_toml_with_adapters(tmp_path: Path):
    raw = """\
[llm]
provider = "mock"

[memory]
top_k = 4

[adapters.qq_onebot]
enabled = true
ws_url = "ws://127.0.0.1:3001"
"""
    p = tmp_path / "edream.toml"
    p.write_text(raw, encoding="utf-8")
    data = tomllib.loads(p.read_text(encoding="utf-8"))
    assert data["adapters"]["qq_onebot"]["enabled"] is True
    cfg = AppConfig.load(p)
    assert cfg.memory.top_k == 4
    assert cfg.adapters.qq_onebot.enabled is True


def test_build_adapters_respects_enabled_flags():
    from edream.config import QQOneBotConfig
    from edream.core import AgentCore
    from edream.llm import MockProvider

    agent = AgentCore(config=AppConfig(), llm=MockProvider())
    # 默认全关
    assert build_adapters(AppConfig(), agent) == []
    config = AppConfig()
    config.adapters.qq_onebot = QQOneBotConfig(enabled=True, ws_url="ws://fake")
    adapters = build_adapters(config, agent)
    assert len(adapters) == 1
    assert type(adapters[0]).__name__ == "OneBotAdapter"
