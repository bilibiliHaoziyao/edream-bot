"""启动器配置编辑：load/save 往返、缺字段默认、深合并保留未知字段、字段表一致性。"""

import dataclasses
import tomllib
from pathlib import Path

import pytest

from edream.config import AppConfig
from edream.config.loader import MCPServerConfig
from launcher.core.config_editor import (
    FIELD_SPECS,
    ConfigView,
    default_view,
    ensure_webui_enabled,
    load_config,
    save_config,
    view_from_config,
    webui_url,
)


def _view(**overrides) -> ConfigView:
    return dataclasses.replace(default_view(), **overrides)


def test_roundtrip(tmp_path: Path):
    path = tmp_path / "edream.toml"
    view = _view(
        provider="openai_compat",
        model="qwen3",
        temperature=0.3,
        persona_name="测试人格",
        persona_prompt="自定义设定",
        memory_embedder="openai",
        agent_enabled=True,
        mcp_enabled=True,
        webui_port=7000,
        webui_token="webtok",
        qq_onebot_enabled=True,
    )
    save_config(path, view)
    assert load_config(path) == view


def test_mcp_servers_roundtrip(tmp_path: Path):
    path = tmp_path / "edream.toml"
    view = _view(
        mcp_enabled=True,
        mcp_servers=[
            MCPServerConfig(
                name="files",
                command="npx",
                args=["-y", "server-filesystem"],
                env={"TOKEN": "abc"},
                timeout=15.0,
            ),
            MCPServerConfig(
                name="remote",
                transport="sse",
                url="http://127.0.0.1:9000/sse",
            ),
        ],
    )
    save_config(path, view)
    assert load_config(path) == view


def test_default_view_matches_config_defaults(tmp_path: Path):
    """表单默认值必须与模型默认值一致，否则「打开即保存」会悄悄改配置。"""
    assert default_view() == load_config(tmp_path / "missing.toml")
    assert default_view() == view_from_config(AppConfig())


def test_field_specs_match_view_fields():
    """字段表与 ConfigView 必须一一对应，漏一个字段就会在保存时丢失。"""
    view_keys = {f.name for f in dataclasses.fields(ConfigView)} - {"mcp_servers"}
    spec_keys = {spec.view_key for spec in FIELD_SPECS}
    assert spec_keys == view_keys
    assert len(spec_keys) == len(FIELD_SPECS), "字段表不能重复"


def test_field_spec_paths_exist_in_model():
    for spec in FIELD_SPECS:
        node = AppConfig()
        for part in spec.path:
            assert hasattr(node, part), f"{spec.view_key} 的路径 {spec.path} 在配置模型中不存在"
            node = getattr(node, part)


def test_field_specs_have_readable_labels():
    for spec in FIELD_SPECS:
        assert spec.label, f"{spec.view_key} 缺少标签"
        assert spec.label.lower() != spec.view_key.lower(), f"{spec.view_key} 的标签仍是字段名"
        assert "_" not in spec.label


def test_missing_fields_default(tmp_path: Path):
    path = tmp_path / "edream.toml"
    path.write_text('[llm]\nprovider = "mock"\n', encoding="utf-8")
    view = load_config(path)
    assert view.provider == "mock"
    assert view.model == "gpt-4o-mini"
    assert view.webui_port == 6185
    assert view.persona_name == "忆梦"
    assert view.qq_official_enabled is False
    assert view.mcp_servers == []


def test_deep_merge_preserves_unknown_fields(tmp_path: Path):
    path = tmp_path / "edream.toml"
    path.write_text(
        '[llm]\nprovider = "mock"\nmodel = "old"\ntemperature = 0.3\n'
        '[persona]\nname = "旧名字"\nprompt = "自定义人格"\n'
        '[custom]\nfoo = "bar"\n',
        encoding="utf-8",
    )
    view = load_config(path)
    assert view.model == "old"
    assert view.persona_name == "旧名字"

    view.model = "new"
    view.persona_name = "新名字"
    save_config(path, view)

    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["llm"]["model"] == "new"
    assert data["llm"]["temperature"] == 0.3
    assert data["persona"]["name"] == "新名字"
    assert data["persona"]["prompt"] == "自定义人格"
    assert data["custom"]["foo"] == "bar"


def test_save_keeps_sections_outside_the_form(tmp_path: Path):
    """表单没展示的进阶配置（关系 / 主动回复 / 会话隔离）必须原样保留。"""
    path = tmp_path / "edream.toml"
    path.write_text(
        '[proactive]\nenabled = false\nmin_gap_seconds = 120.0\n'
        '[relation]\ninitial_score = 42.0\n'
        '[conversation]\ndefault_group_context_window = 33\n',
        encoding="utf-8",
    )
    view = load_config(path)
    view.model = "qwen3"
    save_config(path, view)

    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["proactive"]["enabled"] is False
    assert data["proactive"]["min_gap_seconds"] == 120.0
    assert data["relation"]["initial_score"] == 42.0
    assert data["conversation"]["default_group_context_window"] == 33


def test_save_rejects_invalid_values(tmp_path: Path):
    """不合法配置不写盘：否则服务启动时会直接拒绝加载。"""
    path = tmp_path / "edream.toml"
    with pytest.raises(ValueError):
        save_config(path, _view(temperature=5.0))
    assert not path.exists()


def test_save_creates_parent_dir(tmp_path: Path):
    path = tmp_path / "nested" / "edream.toml"
    save_config(path, _view())
    assert path.is_file()
    assert load_config(path).provider == "mock"


def test_webui_url():
    assert webui_url(_view(webui_host="0.0.0.0", webui_port=6185)) == "http://127.0.0.1:6185/webui/"
    assert webui_url(_view(webui_host="localhost", webui_port=9999)) == "http://localhost:9999/webui/"


def test_save_config_enables_webui(tmp_path: Path):
    """启动器写出的配置必须启用 WebUI，否则服务不监听端口、管理面板连不上。"""
    path = tmp_path / "edream.toml"
    save_config(path, _view())
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["webui"]["enabled"] is True


def test_ensure_webui_enabled_bootstraps_missing_config(tmp_path: Path):
    """配置缺失时自举生成全默认配置，且 WebUI 为启用。"""
    path = tmp_path / "edream.toml"
    assert ensure_webui_enabled(path) is True
    assert path.is_file()
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["webui"]["enabled"] is True
    assert data["webui"]["port"] == 6185
    assert data["llm"]["provider"] == "mock"


def test_ensure_webui_enabled_flips_false_and_keeps_other_fields(tmp_path: Path):
    """已存在但被关掉时只翻开关，其余字段（含未知字段）原样保留。"""
    path = tmp_path / "edream.toml"
    path.write_text(
        '[webui]\nenabled = false\nport = 7000\n'
        '[llm]\nmodel = "qwen3"\ntemperature = 0.3\n'
        '[custom]\nfoo = "bar"\n',
        encoding="utf-8",
    )
    assert ensure_webui_enabled(path) is True
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["webui"]["enabled"] is True
    assert data["webui"]["port"] == 7000
    assert data["llm"]["model"] == "qwen3"
    assert data["llm"]["temperature"] == 0.3
    assert data["custom"]["foo"] == "bar"


def test_ensure_webui_enabled_noop_when_already_enabled(tmp_path: Path):
    """已启用时不写盘，避免无谓改动用户文件。"""
    path = tmp_path / "edream.toml"
    path.write_text('[webui]\nenabled = true\nport = 6185\n', encoding="utf-8")
    before = path.read_bytes()
    assert ensure_webui_enabled(path) is False
    assert path.read_bytes() == before
