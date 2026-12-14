"""启动器配置编辑：load/save 往返、缺字段默认、深合并保留未知字段、字段表一致性。"""

import dataclasses
import inspect
import tomllib
from pathlib import Path

import pytest

from edream.config import AppConfig
from edream.config.loader import MCPServerConfig
from launcher.core import config_editor
from launcher.core.config_editor import (
    FIELD_SPECS,
    ConfigView,
    default_view,
    ensure_webui_enabled,
    load_config,
    merge_dirty,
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


def test_save_keeps_platform_instances(tmp_path: Path):
    """平台接入是添加式实例（表单不展示），保存不能动它。"""
    path = tmp_path / "edream.toml"
    path.write_text(
        '[[adapters.instances]]\nid = "bot-a"\ntype = "qq_onebot"\nname = "我的 QQ"\n'
        '[adapters.instances.config]\nws_url = "ws://127.0.0.1:3001"\n',
        encoding="utf-8",
    )
    view = load_config(path)
    view.model = "qwen3"
    save_config(path, view)

    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["adapters"]["instances"] == [
        {
            "id": "bot-a",
            "type": "qq_onebot",
            "name": "我的 QQ",
            "config": {"ws_url": "ws://127.0.0.1:3001"},
        }
    ]


def test_save_does_not_inject_empty_instances_into_legacy_config(tmp_path: Path):
    """旧 [adapters.qq_*] 配置：不能注入空的 instances，否则核心会跳过旧段迁移。"""
    path = tmp_path / "edream.toml"
    path.write_text(
        '[adapters.qq_onebot]\nenabled = true\nws_url = "ws://127.0.0.1:3001"\n',
        encoding="utf-8",
    )
    save_config(path, load_config(path))
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert "instances" not in data["adapters"]
    assert data["adapters"]["qq_onebot"]["enabled"] is True

    assert ensure_webui_enabled(path) is False  # 已是 true：不写盘
    path.write_text(
        '[webui]\nenabled = false\n[adapters.qq_onebot]\nenabled = true\nws_url = "ws://x"\n',
        encoding="utf-8",
    )
    assert ensure_webui_enabled(path) is True
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert "instances" not in data["adapters"]
    assert data["adapters"]["qq_onebot"]["ws_url"] == "ws://x"
    # 核心读到的仍然是迁移后的实例
    assert AppConfig.from_dict(data).adapters.instances[0].id == "qq_onebot"


def test_model_fields_write_into_active_provider(tmp_path: Path):
    """已有服务列表时，表单里的模型字段改的是「当前服务」，不是被覆盖的旧镜像字段。"""
    path = tmp_path / "edream.toml"
    path.write_text(
        '[llm]\nactive = "deepseek"\n'
        '[[llm.providers]]\nid = "deepseek"\ntype = "openai_compat"\n'
        'base_url = "https://api.deepseek.com"\napi_key = "old-key"\nmodel = "deepseek-chat"\n'
        '[[llm.providers]]\nid = "offline"\ntype = "mock"\n',
        encoding="utf-8",
    )
    view = load_config(path)
    assert (view.provider, view.base_url, view.api_key, view.model) == (
        "openai_compat", "https://api.deepseek.com", "old-key", "deepseek-chat",
    )

    view.api_key = "new-key"
    view.model = "deepseek-reasoner"
    save_config(path, view)

    data = tomllib.loads(path.read_text(encoding="utf-8"))
    current, other = data["llm"]["providers"]
    assert (current["api_key"], current["model"]) == ("new-key", "deepseek-reasoner")
    assert other == {"id": "offline", "type": "mock"}  # 没选中的服务原样不动
    assert load_config(path).model == "deepseek-reasoner"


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


# ---------- 原子写盘与回读校验 ----------

def test_save_is_atomic_and_keeps_backup(tmp_path: Path):
    path = tmp_path / "edream.toml"
    save_config(path, _view(model="first"))
    assert not (tmp_path / "edream.toml.bak").exists()  # 首次写盘没有旧版本可备份

    save_config(path, _view(model="second"))
    backup = tomllib.loads((tmp_path / "edream.toml.bak").read_text(encoding="utf-8"))
    current = tomllib.loads(path.read_text(encoding="utf-8"))
    assert backup["llm"]["model"] == "first"
    assert current["llm"]["model"] == "second"
    assert list(tmp_path.glob("*.tmp")) == []


def test_save_refuses_unparsable_output(tmp_path: Path, monkeypatch):
    """序列化器写出无法解析的 TOML 时必须报错且不落盘，不能提示「配置已保存」。"""
    path = tmp_path / "edream.toml"
    path.write_text('[llm]\nmodel = "old"\n', encoding="utf-8")
    before = path.read_bytes()
    monkeypatch.setattr(config_editor, "dump_config_toml", lambda data: "[llm\nmodel = x\n")

    with pytest.raises(tomllib.TOMLDecodeError):
        save_config(path, _view(model="new"))
    assert path.read_bytes() == before
    assert list(tmp_path.glob("*.tmp")) == []
    assert not (tmp_path / "edream.toml.bak").exists()


def test_ensure_webui_enabled_also_validates_on_write(tmp_path: Path, monkeypatch):
    path = tmp_path / "edream.toml"
    path.write_text('[webui]\nenabled = false\nport = 6185\n', encoding="utf-8")
    monkeypatch.setattr(config_editor, "dump_config_toml", lambda data: "[webui\n")
    with pytest.raises(tomllib.TOMLDecodeError):
        ensure_webui_enabled(path)
    assert path.read_text(encoding="utf-8") == '[webui]\nenabled = false\nport = 6185\n'


# ---------- 面板地址：令牌走 fragment、IPv6 方括号 ----------

def test_webui_url_puts_token_in_fragment():
    url = webui_url(_view(webui_host="127.0.0.1", webui_port=6185, webui_token="s3cret"))
    assert url == "http://127.0.0.1:6185/webui/#token=s3cret"
    assert "?" not in url  # 不能用 query 传令牌（会进访问日志）


def test_webui_url_escapes_token():
    url = webui_url(_view(webui_token="a b&c#d"))
    assert url.endswith("#token=a%20b%26c%23d")


def test_webui_url_brackets_ipv6_and_maps_wildcard():
    assert webui_url(_view(webui_host="::1", webui_port=6185)) == "http://[::1]:6185/webui/"
    assert webui_url(_view(webui_host="::", webui_port=6185)) == "http://[::1]:6185/webui/"
    assert webui_url(_view(webui_host="0.0.0.0", webui_port=6185)) == "http://127.0.0.1:6185/webui/"


# ---------- 监听地址校验与危险组合 ----------

@pytest.mark.parametrize("host", ["", "   ", "not a host", "127.0.0.1:6185", "http://x", "a/b"])
def test_save_rejects_invalid_host(tmp_path: Path, host: str):
    path = tmp_path / "edream.toml"
    with pytest.raises(ValueError):
        save_config(path, _view(webui_host=host))
    assert not path.exists()


def test_save_accepts_ip_and_hostname(tmp_path: Path):
    for host in ("127.0.0.1", "0.0.0.0", "::1", "localhost", "my-host.local"):
        path = tmp_path / f"{host.replace(':', '_')}.toml"
        save_config(path, _view(webui_host=host, webui_token="tok"))
        assert path.is_file()


def test_save_rejects_non_loopback_without_token(tmp_path: Path):
    """非回环监听 + 空令牌：后端会拒绝启动面板，启动器不能静默写盘。"""
    path = tmp_path / "edream.toml"
    with pytest.raises(ValueError, match="访问令牌"):
        save_config(path, _view(webui_host="0.0.0.0", webui_token=""))
    assert not path.exists()

    save_config(path, _view(webui_host="0.0.0.0", webui_token="tok"))
    assert path.is_file()


def test_loopback_without_token_is_allowed(tmp_path: Path):
    path = tmp_path / "edream.toml"
    save_config(path, _view(webui_host="127.0.0.1", webui_token=""))
    assert path.is_file()


# ---------- 保存时的脏检查 ----------

def test_merge_dirty_only_writes_changed_fields():
    """表单没动过的字段以磁盘最新值为准，避免静默回滚 WebUI / 手工修改。"""
    disk = _view(model="disk-model", persona_name="disk-name")
    initial = _view(model="old-model", persona_name="old-name")
    edited = _view(model="old-model", persona_name="new-name")

    merged = merge_dirty(disk, initial, edited)
    assert merged.persona_name == "new-name"  # 表单改过的写回
    assert merged.model == "disk-model"  # 表单没动的以磁盘为准


def test_merge_dirty_keeps_disk_mcp_servers():
    disk = _view(mcp_servers=[MCPServerConfig(name="disk", command="npx")])
    initial = _view()
    edited = _view()
    assert merge_dirty(disk, initial, edited).mcp_servers[0].name == "disk"

    edited = _view(mcp_servers=[MCPServerConfig(name="form", command="npx")])
    assert merge_dirty(disk, initial, edited).mcp_servers[0].name == "form"


# ---------- 未知字段 ----------

def test_load_config_tolerates_unknown_nested_fields(tmp_path: Path):
    """核心比启动器新、配置里有新字段时配置页仍可用（依赖后端 from_dict(strict=False)）。"""
    if "strict" not in inspect.signature(AppConfig.from_dict).parameters:
        pytest.skip("后端尚未支持 from_dict(strict=)")
    path = tmp_path / "edream.toml"
    path.write_text('[llm]\nprovider = "mock"\nfuture_field = 1\n', encoding="utf-8")
    view = load_config(path)
    assert view.provider == "mock"
    save_config(path, view)  # 保存也不能因为未知字段失败
    assert tomllib.loads(path.read_text(encoding="utf-8"))["llm"]["future_field"] == 1
