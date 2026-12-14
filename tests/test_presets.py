"""预设：三种模式的应用、覆盖语义、状态标注，以及 WebUI / CLI 入口。

- 切换预设会覆盖该模式的全部共管字段（用户拍板的语义），并如实标出哪些字段已自定义
- 均衡模式必须与出厂默认一致（否则新装的用户会看到「已自定义」）
- 改配置页的 preset.mode 等于切换预设
"""

from __future__ import annotations

import httpx
import pytest

from edream.config import AppConfig, MemoryConfig
from edream.config.presets import (
    DEFAULT_PRESET,
    PRESET_KEYS,
    PRESETS,
    apply_preset,
    get_path,
    governed_paths,
    preset_status,
)
from edream.core import AgentCore
from edream.llm import MockProvider
from edream.webui_api import create_webui_app


def make_client(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:6185"
    )


def make_app(tmp_path, **overrides):
    config = AppConfig(
        memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")), **overrides
    )
    agent = AgentCore(config=config, llm=MockProvider())
    return config, agent, create_webui_app(agent, config, config_path=tmp_path / "edream.toml")


# ---------- 预设表本身 ----------


def test_all_presets_cover_the_same_fields():
    keys = {key: tuple(PRESETS[key].fields.keys()) for key in PRESET_KEYS}
    assert len(set(keys.values())) == 1, "三种模式必须共管同一组字段"
    assert len(governed_paths()) >= 20


@pytest.mark.parametrize("mode", PRESET_KEYS)
def test_each_preset_applies_cleanly(mode):
    config = AppConfig()
    result, changed = apply_preset(config, mode)
    config.validate()
    assert config.preset.mode == mode
    assert result.restart_required is not None
    # 应用后每个共管字段都必须等于预设值
    for path, value in PRESETS[mode].fields.items():
        assert get_path(config, path) == value, path


def test_balanced_matches_factory_defaults():
    """均衡模式就是出厂默认：新装用户不该看到「已自定义」。"""
    defaults = AppConfig()
    for path, value in PRESETS["balanced"].fields.items():
        assert get_path(defaults, path) == value, path


def test_token_cost_ordering():
    """词元消耗：激进 > 均衡 > 经济（按主动回复、额外 LLM 调用、上下文与工具排序）。"""
    aggressive, balanced, economy = (PRESETS[key].fields for key in PRESET_KEYS)
    assert aggressive["llm.max_tokens"] > balanced["llm.max_tokens"] > economy["llm.max_tokens"]
    assert aggressive["core.short_term_window"] > balanced["core.short_term_window"] > economy["core.short_term_window"]
    assert aggressive["memory.top_k"] > balanced["memory.top_k"] > economy["memory.top_k"]
    assert aggressive["agent.enabled"] and not balanced["agent.enabled"] and not economy["agent.enabled"]
    assert aggressive["emotion.llm_fallback"] and not balanced["emotion.llm_fallback"]
    assert balanced["relation.llm_scoring"] and not economy["relation.llm_scoring"]
    assert balanced["proactive.enabled"] and not economy["proactive.enabled"]
    assert economy["memory.reflect_interval_hours"] == 0.0  # 经济模式关掉反思


def test_unknown_mode_rejected():
    with pytest.raises(ValueError, match="未知预设"):
        apply_preset(AppConfig(), "turbo")


def test_switching_overwrites_manual_edits():
    """切换会覆盖手改值（用户拍板），并如实报告哪些字段变了。"""
    config = AppConfig()
    apply_preset(config, "balanced")
    config.llm.max_tokens = 4096
    config.proactive.enabled = False
    _, changed = apply_preset(config, "economy")
    assert config.llm.max_tokens == PRESETS["economy"].fields["llm.max_tokens"]
    assert config.proactive.enabled is False  # 经济模式本来就关
    assert "llm.max_tokens" in changed
    assert "proactive.enabled" not in changed


def test_status_reports_customized_fields():
    config = AppConfig()
    apply_preset(config, "balanced")
    assert preset_status(config)["customized"] == 0
    config.memory.top_k = 9
    status = preset_status(config)
    assert status["active"] == "balanced"
    assert status["customized"] == 1
    assert status["current"]["memory.top_k"] == {
        "value": 9,
        "preset_value": 3,
        "matched": False,
    }


def test_default_mode_is_balanced():
    assert DEFAULT_PRESET == "balanced"
    assert AppConfig().preset.mode == "balanced"


# ---------- WebUI ----------


async def test_presets_endpoint_lists_modes(tmp_path):
    _config, _agent, app = make_app(tmp_path)
    async with make_client(app) as client:
        body = (await client.get("/api/presets")).json()
    assert body["active"] == "balanced"
    assert [mode["key"] for mode in body["modes"]] == list(PRESET_KEYS)
    assert body["customized"] == 0
    assert body["current"]["llm.max_tokens"]["matched"] is True


async def test_presets_switch_overwrites_and_saves(tmp_path):
    config, _agent, app = make_app(tmp_path)
    config.llm.max_tokens = 4096
    async with make_client(app) as client:
        resp = await client.post("/api/presets", json={"mode": "economy"})
        body = resp.json()
        assert resp.status_code == 200
        assert body["mode"] == "economy"
        assert "llm.max_tokens" in body["changed"]
        assert config.llm.max_tokens == 512
        assert config.preset.mode == "economy"
        saved = (tmp_path / "edream.toml").read_text(encoding="utf-8")
        assert "max_tokens = 512" in saved
        # 需重启项如实返回
        assert "proactive.enabled" in body["restart_required"]


async def test_presets_rejects_unknown_mode(tmp_path):
    _config, _agent, app = make_app(tmp_path)
    async with make_client(app) as client:
        resp = await client.post("/api/presets", json={"mode": "turbo"})
    assert resp.status_code == 400
    assert "未知预设" in resp.json()["detail"]


async def test_config_put_with_preset_mode_applies_the_bundle(tmp_path):
    """配置页改 preset.mode 等于切换预设：只改标签不生效会让人困惑。"""
    config, _agent, app = make_app(tmp_path)
    async with make_client(app) as client:
        body = (await client.get("/api/config")).json()
        body["preset"]["mode"] = "aggressive"
        resp = await client.put("/api/config", json=body)
        assert resp.status_code == 200
        assert resp.json()["preset"]["mode"] == "aggressive"
        assert config.core.short_term_window == 40
        assert config.agent.enabled is True
        assert config.preset.mode == "aggressive"


async def test_config_put_without_mode_change_keeps_fields(tmp_path):
    config, _agent, app = make_app(tmp_path)
    async with make_client(app) as client:
        body = (await client.get("/api/config")).json()
        body["persona"]["name"] = "新名字"
        resp = await client.put("/api/config", json=body)
        assert resp.status_code == 200
        assert "preset" not in resp.json()
        assert config.core.short_term_window == 20  # 预设没被触发
        assert config.persona.name == "新名字"


# ---------- CLI ----------


def test_cli_preset_list_and_set(tmp_path, capsys):
    from edream.cli.preset import build_preset_parser, run_preset
    import argparse

    parser = argparse.ArgumentParser()
    build_preset_parser(parser.add_subparsers(dest="command"))
    config_path = tmp_path / "edream.toml"

    args = parser.parse_args(["preset", "set", "economy", "-c", str(config_path)])
    assert run_preset(args) == 0
    saved = config_path.read_text(encoding="utf-8")
    assert 'mode = "economy"' in saved
    assert "max_tokens = 512" in saved

    args = parser.parse_args(["preset", "list", "-c", str(config_path)])
    assert run_preset(args) == 0
    out = capsys.readouterr().out
    assert "经济模式" in out
    assert "* economy" in out


def test_apply_preset_reports_tiers_and_respects_custom_familiar():
    """tiers 是原地更新的 dict：变化必须如实上报；自定义 familiar 门槛高于预设时抬到门槛。"""
    config = AppConfig()
    config.relation.tier_boundaries["familiar"] = 50.0

    _result, changed = apply_preset(config, "aggressive")

    assert "proactive.tiers" in changed
    assert config.proactive.min_score_to_activate == 50.0
    config.validate()
