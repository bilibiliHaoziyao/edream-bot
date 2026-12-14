"""CLI 与配置集成：旧配置段迁移到平台实例、新配置段解析、M0 回归保障。"""

import tomllib
from pathlib import Path

import pytest

from edream.config import AppConfig


def test_legacy_adapter_sections_migrate_to_instances():
    """0.4.5 及更早的 [adapters.qq_*] 配置段：启用的转成同 id 的实例。"""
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
    instances = {item.id: item for item in cfg.adapters.instances}
    assert set(instances) == {"qq_official", "qq_onebot"}
    # 出站键（实例 id）与旧平台名一致，升级后路由不变
    assert instances["qq_official"].type == "qq_official"
    assert instances["qq_official"].config["webhook_port"] == 9000
    assert instances["qq_onebot"].config["access_token"] == "tok"
    assert all(item.enabled for item in cfg.adapters.instances)


def test_disabled_legacy_sections_only_migrate_when_configured():
    cfg = AppConfig()
    cfg.validate()
    assert cfg.adapters.instances == []
    # 全默认的旧段（启动器生成的配置就是这样）：没有可丢的东西，不迁移
    cfg = AppConfig.from_dict({"adapters": {"qq_onebot": {"enabled": False, "ws_url": "ws://127.0.0.1:3001"}}})
    cfg.validate()
    assert cfg.adapters.instances == []
    # 没启用但填过参数的旧段：迁成停用的实例，凭据不会在面板第一次保存时被抹掉
    cfg = AppConfig.from_dict(
        {"adapters": {"qq_official": {"enabled": False, "app_id": "A1", "secret": "S1"}}}
    )
    cfg.validate()
    (instance,) = cfg.adapters.instances
    assert (instance.id, instance.enabled) == ("qq_official", False)
    assert instance.config["secret"] == "S1"


def test_legacy_sections_next_to_instances_are_rejected():
    """旧段与 instances 并存 = 到底哪个生效说不清：严格模式直接拒绝，不静默丢掉旧段。"""
    data = {
        "adapters": {
            "instances": [{"id": "my-qq", "type": "qq_onebot", "config": {"ws_url": "ws://new"}}],
            "qq_onebot": {"enabled": True, "ws_url": "ws://old"},
        }
    }
    with pytest.raises(TypeError):
        AppConfig.from_dict(data)
    # 宽松模式（旧版启动器读新版配置）以 instances 为准
    cfg = AppConfig.from_dict(data, strict=False)
    assert [(item.id, item.type) for item in cfg.adapters.instances] == [("my-qq", "qq_onebot")]


def test_invalid_memory_config_rejected():
    import pytest

    cfg = AppConfig.from_dict({"memory": {"embedder": "nope"}})
    with pytest.raises(ValueError):
        cfg.validate()


def test_invalid_adapter_config_rejected():
    import pytest

    # 旧配置段里拼错的键：严格模式直接拒绝
    with pytest.raises(TypeError):
        AppConfig.from_dict({"adapters": {"qq_official": {"enabled": True, "appid": "x"}}})
    # 实例 id 非法 / 用了保留名
    for instance in (
        {"id": "Bad Id", "type": "qq_onebot"},
        {"id": "console", "type": "qq_onebot"},
    ):
        cfg = AppConfig.from_dict({"adapters": {"instances": [instance]}})
        with pytest.raises(ValueError):
            cfg.validate()
    cfg = AppConfig.from_dict(
        {"adapters": {"instances": [{"id": "dup", "type": "qq_onebot"}, {"id": "dup", "type": "qq_onebot"}]}}
    )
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
    assert [item.id for item in cfg.adapters.instances] == ["qq_onebot"]


def test_builtin_specs_build_instances():
    """内置平台类型按字段表校验配置并构建适配器；实例 id 就是出站键。"""
    from edream.adapters import default_registry
    from edream.core import AgentCore
    from edream.llm import MockProvider

    agent = AgentCore(config=AppConfig(), llm=MockProvider())
    registry = default_registry()
    assert {spec.type for spec in registry.types()} >= {"qq_official", "qq_onebot"}

    onebot = registry.get("qq_onebot")
    adapter = onebot.factory("my-qq", onebot.validate_config({"ws_url": "ws://fake"}), agent)
    assert type(adapter).__name__ == "OneBotAdapter"
    assert adapter.platform == "my-qq" and adapter.platform_type == "qq_onebot"

    official = registry.get("qq_official")
    with pytest.raises(ValueError):  # 必填项缺失
        official.validate_config({"app_id": "A1"})
