import tomllib
from pathlib import Path

from edream.config import AppConfig


def test_defaults_valid():
    cfg = AppConfig()
    cfg.validate()
    assert cfg.llm.provider == "mock"
    assert cfg.persona.name == "忆梦"


def test_from_dict_overrides():
    cfg = AppConfig.from_dict(
        {
            "llm": {"provider": "openai_compat", "base_url": "http://127.0.0.1:11434/v1", "model": "qwen3"},
            "core": {"heartbeat_interval": 5},
            "persona": {"name": "忆梦", "prompt": "测试人格"},
        }
    )
    cfg.validate()
    assert cfg.llm.provider == "openai_compat"
    assert cfg.llm.model == "qwen3"
    assert cfg.core.heartbeat_interval == 5
    assert cfg.persona.prompt == "测试人格"
    # 未覆盖字段保持默认
    assert cfg.core.attention_queue_maxsize == 256


def test_load_missing_explicit_file_raises(tmp_path: Path):
    """显式路径不存在必须报错：否则拼错路径会静默用全默认配置（mock、无 adapter）跑起来。"""
    import pytest

    with pytest.raises(FileNotFoundError):
        AppConfig.load(tmp_path / "not_exist.toml")


def test_load_without_path_falls_back_to_defaults(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    cfg = AppConfig.load()
    assert cfg.llm.provider == "mock"


def test_load_toml_file(tmp_path: Path):
    raw = """\
[llm]
provider = "openai_compat"
base_url = "http://127.0.0.1:11434/v1"
model = "llama3"

[persona]
name = "忆梦"
prompt = "端侧人格"
"""
    p = tmp_path / "edream.toml"
    p.write_text(raw, encoding="utf-8")
    data = tomllib.loads(p.read_text(encoding="utf-8"))
    assert data["llm"]["model"] == "llama3"

    cfg = AppConfig.load(p)
    assert cfg.llm.model == "llama3"
    assert cfg.persona.prompt == "端侧人格"


def test_invalid_provider_rejected():
    cfg = AppConfig.from_dict({"llm": {"provider": "nope"}})
    try:
        cfg.validate()
    except ValueError:
        return
    raise AssertionError("非法 provider 应当抛出 ValueError")
