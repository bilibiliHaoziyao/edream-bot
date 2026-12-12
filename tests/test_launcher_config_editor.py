"""Spec §5: config load/save 往返、缺字段默认、深合并保留未知字段、webui_url。"""

import tomllib
from pathlib import Path

from launcher.core.config_editor import (
    ConfigView,
    ensure_webui_enabled,
    load_config,
    save_config,
    webui_url,
)


def _view(**overrides) -> ConfigView:
    base = dict(
        provider="mock",
        base_url="https://api.openai.com/v1",
        api_key="sk-test",
        model="gpt-4o-mini",
        persona_name="忆梦",
        webui_host="127.0.0.1",
        webui_port=6185,
        webui_token="tok",
        qq_official_enabled=False,
        qq_onebot_enabled=False,
    )
    base.update(overrides)
    return ConfigView(**base)


def test_roundtrip(tmp_path: Path):
    path = tmp_path / "edream.toml"
    view = _view(
        provider="openai_compat",
        model="qwen3",
        persona_name="测试人格",
        webui_port=7000,
        webui_token="webtok",
        qq_onebot_enabled=True,
    )
    save_config(path, view)
    assert load_config(path) == view


def test_missing_fields_default(tmp_path: Path):
    path = tmp_path / "edream.toml"
    path.write_text('[llm]\nprovider = "mock"\n', encoding="utf-8")
    view = load_config(path)
    assert view.provider == "mock"
    assert view.model == "gpt-4o-mini"
    assert view.webui_port == 6185
    assert view.persona_name == "忆梦"
    assert view.qq_official_enabled is False


def test_deep_merge_preserves_unknown_fields(tmp_path: Path):
    path = tmp_path / "edream.toml"
    path.write_text(
        "[llm]\nprovider = \"mock\"\nmodel = \"old\"\ntemperature = 0.3\n"
        "[persona]\nname = \"旧名字\"\nprompt = \"自定义人格\"\n"
        "[custom]\nfoo = \"bar\"\n",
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
    assert data["llm"]["temperature"] == 0.3  # 未展示字段保留
    assert data["persona"]["name"] == "新名字"
    assert data["persona"]["prompt"] == "自定义人格"  # 未展示字段保留
    assert data["custom"]["foo"] == "bar"  # 未知字段保留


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
