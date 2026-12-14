"""WebUI 配置页说明表（config_schema.json）与配置模型的一致性。

配置页的分组、中文标签、控件类型、是否需重启全部来自 edream/webui/config_schema.json。
模型新增字段而说明表漏登记时，页面会退化成显示英文原始字段名 —— 这里把这类遗漏
直接变成测试失败。
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

from edream.config import AppConfig
from edream.config.hot_reload import _is_restart_field
from edream.config.loader import MCPServerConfig

WEBUI_DIR = Path(__file__).resolve().parents[1] / "edream" / "webui"
SCHEMA_PATH = WEBUI_DIR / "config_schema.json"
APP_JS_PATH = WEBUI_DIR / "app.js"

_ALLOWED_TYPES = {
    "bool", "int", "float", "str", "secret", "text", "select",
    "strlist", "servers", "group_map", "instances", "providers",
}
_CJK_RANGE = ("\u4e00", "\u9fff")


def _schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def _has_cjk(text: str) -> bool:
    return any(_CJK_RANGE[0] <= ch <= _CJK_RANGE[1] for ch in text)


def _leaf_paths() -> set[str]:
    """按页面渲染规则展开默认配置：已登记的容器算叶子，其余 dict 递归。"""
    declared = set(_schema()["fields"])
    leaves: set[str] = set()

    def walk(node: object, path: str) -> None:
        if isinstance(node, dict) and path not in declared:
            if not node:
                raise AssertionError(f"{path} 是空容器，说明表必须登记它")
            for key, value in node.items():
                walk(value, f"{path}.{key}")
            return
        if isinstance(node, dict) or isinstance(node, list) or path in declared:
            leaves.add(path)
            return
        leaves.add(path)

    for section, value in dataclasses.asdict(AppConfig()).items():
        walk(value, section)
    return leaves


def test_schema_declares_exactly_the_config_fields():
    fields = _schema()["fields"]
    assert set(fields) == _leaf_paths()


def test_every_field_has_readable_label():
    """标签不能是原始字段名：页面第一眼看到的必须是能读懂的名称。"""
    for path, spec in _schema()["fields"].items():
        label = spec.get("label", "")
        key = path.split(".")[-1]
        assert label, f"{path} 缺少标签"
        assert label.lower() != key.lower(), f"{path} 的标签仍是原始字段名"
        assert "_" not in label and "." not in label, f"{path} 的标签 {label!r} 仍是字段路径写法"


def test_field_types_are_known():
    for path, spec in _schema()["fields"].items():
        assert spec.get("type") in _ALLOWED_TYPES, f"{path} 的控件类型 {spec.get('type')!r} 未支持"


def test_select_options_cover_current_values():
    """下拉选项必须覆盖默认值，否则页面会多出一个「当前值」兜底项。"""
    config = dataclasses.asdict(AppConfig())
    for path, spec in _schema()["fields"].items():
        if spec.get("type") != "select":
            continue
        node = config
        for part in path.split("."):
            node = node[part]
        values = {option["value"] for option in spec["options"]}
        assert node in values, f"{path} 的默认值 {node!r} 不在选项 {sorted(values)} 中"
        for option in spec["options"]:
            assert option.get("label"), f"{path} 的选项 {option['value']!r} 缺少中文标签"


def test_restart_flags_match_hot_reload():
    """「需重启」标记必须与后端热更判定一致，避免页面误导用户。"""
    for path, spec in _schema()["fields"].items():
        assert bool(spec.get("restart")) is _is_restart_field(path), f"{path} 的需重启标记与后端不一致"


def test_sections_cover_all_top_level_keys():
    config = dataclasses.asdict(AppConfig())
    sections = _schema()["sections"]
    keys = [section["key"] for section in sections]
    assert len(keys) == len(set(keys)), "分组不能重复"
    assert set(keys) == set(config), "分组必须覆盖全部顶层配置节"
    for section in sections:
        assert _has_cjk(section.get("label", "")), f"{section['key']} 分组缺少中文名"


def test_server_fields_cover_mcp_server_config():
    server_fields = _schema()["server_fields"]
    assert set(server_fields) == {f.name for f in dataclasses.fields(MCPServerConfig)}
    for name, spec in server_fields.items():
        assert _has_cjk(spec.get("label", "")), f"server_fields.{name} 缺少中文标签"


def test_managed_fields_are_hidden_from_the_config_page():
    """平台实例与模型服务由专门页面管理：配置页里必须隐藏，避免两处各改各的。"""
    fields = _schema()["fields"]
    for path in (
        "adapters.instances", "llm.providers", "llm.active",
        "llm.provider", "llm.base_url", "llm.api_key", "llm.model",
    ):
        assert fields[path].get("hidden") is True, f"{path} 应在配置页隐藏"
    assert next(s for s in _schema()["sections"] if s["key"] == "adapters").get("hidden") is True
    assert "llm.api_key" in {path for path, spec in fields.items() if spec.get("type") == "secret"}


def test_app_js_reads_the_schema():
    src = APP_JS_PATH.read_text(encoding="utf-8")
    assert "config_schema.json" in src
    assert "FIELD_LABELS" not in src, "旧的英文标签表应已移除"
