"""配置热更新（M4）：apply_runtime_patch 分类正确、失败不污染、PUT 契约扩展。"""

import dataclasses
import tomllib

import httpx
import pytest

from edream.config import (
    AdapterInstanceConfig,
    AppConfig,
    MemoryConfig,
    ProviderConfig,
    dump_config_toml,
)
from edream.core import AgentCore
from edream.llm import MockProvider
from edream.memory import UserProfileStore
from edream.webui_api import create_webui_app


def make_agent(tmp_path) -> AgentCore:
    """与 test_webui.make_agent 同构（tests 目录非包，无法跨文件导入）。"""
    config = AppConfig(memory=MemoryConfig(enabled=True, db_path=str(tmp_path / "mem.db")))
    profiles = UserProfileStore(tmp_path / "mem.db")
    return AgentCore(config=config, llm=MockProvider(), profiles=profiles)


def make_client_for(app) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:6185")


# ---------- AppConfig.apply_runtime_patch ----------


def test_hot_fields_applied_in_place():
    config = AppConfig()
    result = config.apply_runtime_patch(
        {
            "persona": {"prompt": "新人格设定", "name": "小梦"},
            "memory": {"top_k": 7},
            "proactive": {"check_interval_seconds": 600, "quiet_hours_start": 1},
            "feed": {"keywords": ["游戏"], "interval_minutes": 30, "cookie": "SESSDATA=abc"},
            "relation": {"affinity_weight": 0.7, "trust_weight": 0.3},
            "emotion": {"threshold": 0.9},
        }
    )
    assert result.restart_required == []
    assert set(result.reloaded) == {
        "persona.name", "persona.prompt", "memory.top_k",
        "proactive.check_interval_seconds", "proactive.quiet_hours_start",
        "feed.keywords", "feed.interval_minutes", "feed.cookie",
        "relation.affinity_weight", "relation.trust_weight", "emotion.threshold",
    }
    assert config.persona.name == "小梦"
    assert config.memory.top_k == 7
    assert config.proactive.check_interval_seconds == 600.0
    assert config.feed.keywords == ["游戏"]
    assert config.feed.cookie == "SESSDATA=abc"
    # 原地更新：同一子对象引用仍有效（运行时组件按引用持有）
    assert config.relation.affinity_weight == 0.7


def test_restart_required_fields_not_applied_but_saved():
    config = AppConfig()
    result = config.apply_runtime_patch(
        {
            "memory": {"db_path": "/tmp/other.db"},
            "webui": {"port": 7000},
        }
    )
    assert result.reloaded == []
    assert set(result.restart_required) == {"memory.db_path", "webui.port"}
    # 运行时对象不被污染
    assert config.memory.db_path == "~/.edream/memory.db"
    assert config.webui.port == 6185
    # 落盘配置含需重启字段的新值（重启后生效）
    assert result.saved_config["webui"]["port"] == 7000


def test_llm_fields_are_hot_and_synced_to_legacy_mirror():
    """模型服务热切换：llm.* 不再需要重启，四个旧字段跟着当前服务走。"""
    config = AppConfig()
    result = config.apply_runtime_patch(
        {
            "llm": {
                "providers": [
                    {
                        "id": "deepseek",
                        "type": "openai_compat",
                        "base_url": "https://api.deepseek.com",
                        "api_key": "k",
                        "model": "deepseek-chat",
                    },
                    {"id": "offline", "type": "mock"},
                ],
                "active": "deepseek",
            }
        }
    )
    assert result.restart_required == []
    # 旧镜像字段跟着当前服务一起变，所以也在热更列表里
    assert set(result.reloaded) == {
        "llm.providers", "llm.active",
        "llm.provider", "llm.base_url", "llm.api_key", "llm.model",
    }
    assert config.llm.active == "deepseek"
    assert config.llm.provider == "openai_compat"
    assert config.llm.base_url == "https://api.deepseek.com"
    assert config.llm.api_key == "k"
    assert config.llm.model == "deepseek-chat"
    # 运行时按属性读取：列表元素必须是数据类实例
    assert all(isinstance(item, ProviderConfig) for item in config.llm.providers)

    config.apply_runtime_patch({"llm": {"active": "offline"}})
    assert config.llm.provider == "mock"
    assert config.llm.api_key == ""


def test_llm_provider_list_is_validated():
    config = AppConfig()
    for patch in (
        {"llm": {"providers": [{"id": "a", "type": "openai_compat"}], "active": "a"}},  # 缺 base_url
        {"llm": {"providers": [{"id": "a", "type": "openai_compat", "base_url": "127.0.0.1:1"}], "active": "a"}},
        {"llm": {"providers": [{"id": "a", "type": "mock"}], "active": "b"}},  # active 指向不存在的服务
        {"llm": {"providers": [{"id": "a", "type": "mock"}, {"id": "a", "type": "mock"}], "active": "a"}},
    ):
        with pytest.raises(ValueError):
            config.apply_runtime_patch(patch)
    assert config.llm.providers == []
    assert config.llm.provider == "mock"


def test_adapter_instances_are_hot_and_applied_in_place():
    """平台接入改完即生效：热更就地写入，由 AdapterSupervisor 在运行中启停 / 重建。"""
    config = AppConfig()
    result = config.apply_runtime_patch(
        {
            "adapters": {
                "instances": [
                    {"id": "bot-a", "type": "qq_onebot", "config": {"ws_url": "ws://10.0.0.1:3001"}}
                ]
            }
        }
    )
    assert result.restart_required == []
    assert result.reloaded == ["adapters.instances"]
    instance = config.adapters.instances[0]
    assert isinstance(instance, AdapterInstanceConfig)
    assert instance.config["ws_url"] == "ws://10.0.0.1:3001"
    assert result.saved_config["adapters"]["instances"][0]["config"]["ws_url"] == "ws://10.0.0.1:3001"


def test_adapter_instance_structure_is_validated():
    """热更不等于跳过校验：保留名 / 重复 id / 旧段与实例并存都拒绝，且不污染内存对象。"""
    config = AppConfig()
    for patch in (
        {"adapters": {"instances": [{"id": "console", "type": "qq_onebot"}]}},
        {"adapters": {"instances": [{"id": "Bad Id", "type": "qq_onebot"}]}},
        {"adapters": {"instances": [{"id": "a", "type": "qq_onebot"}, {"id": "a", "type": "qq_onebot"}]}},
        {"adapters": {"instances": [{"id": "a", "type": "qq_onebot", "config": 5}]}},
        {"adapters": {"instances": [{"id": "a", "type": "qq_onebot", "unknown": 1}]}},
        {"adapters": {"qq_onebot": {"enabled": True}}},  # 0.4.5 的旧段：运行时配置里只有 instances
    ):
        with pytest.raises((ValueError, TypeError)):
            config.apply_runtime_patch(patch)
    assert config.adapters.instances == []


def test_legacy_adapter_sections_migrate_to_instances():
    """0.4.5 的 [adapters.qq_*] 段升级成同 id 的实例（出站键不变）；全默认的旧段不迁移。"""
    config = AppConfig.from_dict(
        {"adapters": {"qq_onebot": {"enabled": True, "ws_url": "ws://10.0.0.1:3001"}}}
    )
    instance = config.adapters.instances[0]
    assert (instance.id, instance.type, instance.enabled) == ("qq_onebot", "qq_onebot", True)
    assert instance.config["ws_url"] == "ws://10.0.0.1:3001"
    assert AppConfig.from_dict({"adapters": {"qq_official": {"enabled": False}}}).adapters.instances == []
    with pytest.raises(TypeError):
        AppConfig.from_dict({"adapters": {"qq_onebot": {"enabled": True, "typo": 1}}})


def test_invalid_patch_does_not_pollute_memory_object():
    config = AppConfig()
    before = config.memory.top_k

    with pytest.raises(ValueError):
        config.apply_runtime_patch({"memory": {"top_k": 0}})
    with pytest.raises(TypeError):
        config.apply_runtime_patch({"memory": {"unknown_field": 1}})
    with pytest.raises(TypeError):
        config.apply_runtime_patch("not a dict")
    with pytest.raises(ValueError):
        # 跨字段校验：min_score_to_activate 低于 familiar 档位边界
        config.apply_runtime_patch({"relation": {"tier_boundaries": {"familiar": 90.0, "close": 95.0, "bestie": 99.0}}})
    assert config.memory.top_k == before


def test_partial_patch_merges_instead_of_replacing_section():
    config = AppConfig()
    config.apply_runtime_patch({"feed": {"keywords": ["天文"]}})
    assert config.feed.keywords == ["天文"]
    assert config.feed.interval_minutes == 120  # 未提及字段保持原值


def test_tier_boundaries_hot_update_keeps_dict_identity():
    config = AppConfig()
    ref = config.relation.tier_boundaries
    config.apply_runtime_patch(
        {"relation": {"tier_boundaries": {"familiar": 20.0, "close": 50.0, "bestie": 80.0}}}
    )
    assert ref == {"familiar": 20.0, "close": 50.0, "bestie": 80.0}  # 原地更新


# ---------- AgentCore 同步 ----------


def test_agent_persona_hot_update_changes_system_prompt():
    config = AppConfig()
    agent = AgentCore(config=config, llm=MockProvider())
    result = config.apply_runtime_patch({"persona": {"name": "小梦", "prompt": "新人格"}})
    agent.sync_runtime_config(result.reloaded)
    assert agent.persona_prompt == "新人格"
    assert agent.persona_name == "小梦"
    assert "新人格" in agent.decision_engine._system_prompt
    assert "小梦" in agent.decision_engine._system_prompt


def test_agent_emotion_toggle_syncs_decision_engine():
    config = AppConfig()
    agent = AgentCore(config=config, llm=MockProvider())
    assert agent.decision_engine.emotion_engine is not None
    result = config.apply_runtime_patch({"emotion": {"enabled": False}})
    agent.sync_runtime_config(result.reloaded)
    assert agent.decision_engine.emotion_engine is None
    result = config.apply_runtime_patch({"emotion": {"enabled": True}})
    agent.sync_runtime_config(result.reloaded)
    assert agent.decision_engine.emotion_engine is not None


# ---------- PUT /api/config 契约 ----------


async def test_put_response_contract_and_file_persist(tmp_path):
    agent = make_agent(tmp_path)
    config_file = tmp_path / "edream.toml"
    app = create_webui_app(agent, agent._config, config_path=config_file)
    async with make_client_for(app) as client:
        current = (await client.get("/api/config")).json()
        current["persona"]["prompt"] = "热更后的人格"
        current["core"]["heartbeat_interval"] = 15.0
        resp = await client.put("/api/config", json=current)
        assert resp.status_code == 200
        body = resp.json()
        assert body["saved"] is True
        assert body["reloaded"] == ["persona.prompt"]
        assert body["restart_required"] == ["core.heartbeat_interval"]
        assert agent.persona_prompt == "热更后的人格"  # AgentCore 行为可见变化
        assert agent._config.core.heartbeat_interval == 30.0  # 需重启不热更
    data = tomllib.loads(config_file.read_text(encoding="utf-8"))
    assert data["core"]["heartbeat_interval"] == 15.0  # 落盘含需重启新值
    assert data["persona"]["prompt"] == "热更后的人格"


async def test_put_config_rejects_broken_adapter_instance(tmp_path):
    """整份配置写入时，平台实例的专有参数按平台类型的字段表校验（拼错的键、缺必填都拒绝）。"""
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config, config_path=tmp_path / "edream.toml")
    async with make_client_for(app) as client:
        for type_name, config in (
            ("qq_onebot", {"ws_url": "ws://x", "typo": 1}),  # 拼错的键
            ("qq_official", {}),  # 缺必填
        ):
            resp = await client.put(
                "/api/config",
                json={"adapters": {"instances": [{"id": "a", "type": type_name, "config": config}]}},
            )
            assert resp.status_code == 400
        assert agent._config.adapters.instances == []
        # 类型不可用（插件没加载）时跳过字段表校验：保存成功，平台接入页显示「类型不可用」
        resp = await client.put(
            "/api/config",
            json={"adapters": {"instances": [{"id": "a", "type": "not_loaded", "config": {"x": 1}}]}},
        )
        assert resp.status_code == 200


async def test_get_response_keys_unchanged(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config, config_path=tmp_path / "edream.toml")
    async with make_client_for(app) as client:
        body = (await client.get("/api/config")).json()
        assert set(body.keys()) == {
            "llm", "core", "reply", "persona", "memory", "emotion",
            "adapters", "feed", "agent", "mcp", "webui",
            "conversation", "relation", "proactive", "plugins", "preset",
            "wake", "admin", "alerts", "search", "ops", "tts", "stickers", "events",
        }
        assert "saved" not in body


async def test_agent_and_mcp_sections_require_restart(tmp_path):
    """工具集在启动时装配：改 agent / mcp 只落盘，不热更。"""
    agent = make_agent(tmp_path)
    config_file = tmp_path / "edream.toml"
    app = create_webui_app(agent, agent._config, config_path=config_file)
    async with make_client_for(app) as client:
        resp = await client.put(
            "/api/config", json={"agent": {"enabled": True}, "mcp": {"enabled": True}}
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["reloaded"] == []
        assert body["restart_required"] == ["agent.enabled", "mcp.enabled"]
        assert agent._config.agent.enabled is False  # 内存对象未被热更
    data = tomllib.loads(config_file.read_text(encoding="utf-8"))
    assert data["agent"]["enabled"] is True


async def test_put_invalid_patch_returns_400_and_keeps_memory(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config, config_path=tmp_path / "edream.toml")
    async with make_client_for(app) as client:
        resp = await client.put("/api/config", json={"memory": {"top_k": 0}})
        assert resp.status_code == 400
        assert agent._config.memory.top_k == 3  # 内存对象未被污染


# ---------- TOML 序列化往返 ----------


def test_dump_config_toml_roundtrip(tmp_path):
    config = AppConfig()
    config.apply_runtime_patch(
        {"conversation": {"groups": {"123": {"isolated": True, "context_window": 40}}}}
    )
    dumped = dump_config_toml(dataclasses.asdict(config))
    data = tomllib.loads(dumped)
    restored = AppConfig.from_dict(data)
    restored.validate()

    assert dataclasses.asdict(restored) == dataclasses.asdict(config)
    assert "[conversation.groups.123]" in dumped
    restored_file = tmp_path / "edream.toml"
    restored_file.write_text(dumped, encoding="utf-8")
    assert AppConfig.load(restored_file).persona.name == config.persona.name


def test_groups_hot_reload_keeps_values():
    """群会话配置热更后运行时必须是新值：之前会被重置成默认值，与落盘内容不一致。"""
    config = AppConfig()
    result = config.apply_runtime_patch(
        {"conversation": {"groups": {"123": {"isolated": False, "context_window": 7}}}}
    )

    group = config.conversation.groups["123"]
    assert group.isolated is False
    assert group.context_window == 7
    assert result.saved_config["conversation"]["groups"]["123"] == {
        "isolated": False,
        "context_window": 7,
        "observe_enabled": False,
        "observe_retention_hours": 24,
        "observe_max_buffer": 200,
        "observe_policy": {},
    }
