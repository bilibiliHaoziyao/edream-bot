"""Spec §5: config load/save 往返、缺字段默认、深合并保留未知字段、webui_url。"""

import tomllib
from pathlib import Path

from launcher.core.config_editor import ConfigView, load_config, save_config, webui_url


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
