"""插件配置：声明式 schema 归一、校验与持久化。

插件可以在清单里声明配置项：
- 原生插件：``plugin.toml`` 的 ``[[config]]`` 或单文件 ``PLUGIN_META`` 的 ``config``
- AstrBot 插件：插件目录下的 ``_conf_schema.json``

统一归一成 :data:`ConfigField` 列表；值存 ``<插件目录>/.data/<插件名>/config.json``。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger("edream.plugins")

# 支持的字段类型（与 WebUI 渲染的控件对应）
FIELD_TYPES = ("str", "text", "int", "float", "bool", "select", "strlist")
_ASTRBOT_TYPE_MAP = {
    "string": "str",
    "str": "str",
    "text": "text",
    "int": "int",
    "integer": "int",
    "number": "float",
    "float": "float",
    "bool": "bool",
    "boolean": "bool",
    "list": "strlist",
    "array": "strlist",
}


@dataclass(frozen=True)
class ConfigField:
    """一个配置项：key 是存取用的键，label 是面板上显示的中文名。"""

    key: str
    label: str
    type: str = "str"
    default: Any = ""
    options: tuple[tuple[str, str], ...] = ()
    hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "type": self.type,
            "default": self.default,
            "options": [{"value": value, "label": label} for value, label in self.options],
            "hint": self.hint,
        }


def _normalize_options(raw: Any) -> tuple[tuple[str, str], ...]:
    options: list[tuple[str, str]] = []
    if isinstance(raw, dict):
        for value, label in raw.items():
            options.append((str(value), str(label)))
    elif isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, dict):
                value = str(item.get("value", ""))
                label = str(item.get("label") or value)
                options.append((value, label))
            else:
                text = str(item)
                options.append((text, text))
    return tuple(options)


def normalize_native_schema(raw: Any) -> list[ConfigField]:
    """原生插件的 config 声明（dict 列表）→ ConfigField 列表；不合法的项跳过。"""
    if not isinstance(raw, (list, tuple)):
        return []
    fields: list[ConfigField] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        kind = str(item.get("type") or "str").strip().lower()
        if kind not in FIELD_TYPES:
            kind = "str"
        label = str(item.get("label") or key)
        options = _normalize_options(item.get("options"))
        if options and kind == "str":
            kind = "select"
        default = item.get("default", _default_for(kind, options))
        fields.append(
            ConfigField(
                key=key,
                label=label,
                type=kind,
                default=default,
                options=options,
                hint=str(item.get("hint") or ""),
            )
        )
    return fields


def normalize_astrbot_schema(raw: Any) -> list[ConfigField]:
    """AstrBot 的 _conf_schema.json（键 → 描述）→ ConfigField 列表。"""
    if not isinstance(raw, dict):
        return []
    fields: list[ConfigField] = []
    for key, spec in raw.items():
        if not isinstance(spec, dict):
            continue
        kind_raw = str(spec.get("type") or "string").strip().lower()
        kind = _ASTRBOT_TYPE_MAP.get(kind_raw, "str")
        options = _normalize_options(spec.get("options"))
        if options:
            kind = "select"
        label = str(spec.get("description") or spec.get("label") or key)
        default = spec.get("default")
        if default is None:
            default = _default_for(kind, options)
        fields.append(
            ConfigField(
                key=str(key),
                label=label,
                type=kind,
                default=default,
                options=options,
                hint=str(spec.get("hint") or ""),
            )
        )
    return fields


def _default_for(kind: str, options: tuple[tuple[str, str], ...]) -> Any:
    if kind == "bool":
        return False
    if kind == "int":
        return 0
    if kind == "float":
        return 0.0
    if kind == "strlist":
        return []
    if kind == "select":
        return options[0][0] if options else ""
    return ""


def coerce_value(field: ConfigField, value: Any) -> Any:
    """按字段类型转换并校验一个值；不合法抛 ValueError。"""
    kind = field.type
    if kind == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in ("true", "1", "on", "yes"):
                return True
            if lowered in ("false", "0", "off", "no", ""):
                return False
        raise ValueError(f"配置项 {field.key} 必须是开关（true / false）")
    if kind == "int":
        if isinstance(value, bool):
            raise ValueError(f"配置项 {field.key} 必须是整数")
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"配置项 {field.key} 必须是整数") from exc
    if kind == "float":
        if isinstance(value, bool):
            raise ValueError(f"配置项 {field.key} 必须是数值")
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"配置项 {field.key} 必须是数值") from exc
    if kind == "strlist":
        if isinstance(value, str):
            items = [line.strip() for line in value.splitlines() if line.strip()]
            return items
        if isinstance(value, (list, tuple)):
            return [str(item).strip() for item in value if str(item).strip()]
        raise ValueError(f"配置项 {field.key} 必须是字符串列表")
    if kind == "select":
        text = str(value if value is not None else "")
        allowed = [option for option, _label in field.options]
        if allowed and text not in allowed:
            raise ValueError(f"配置项 {field.key} 只能是 {' / '.join(allowed)} 之一")
        return text
    if kind == "text":
        return "" if value is None else str(value)
    return "" if value is None else str(value)


def default_values(fields: list[ConfigField]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for field in fields:
        try:
            values[field.key] = coerce_value(field, field.default)
        except ValueError:
            values[field.key] = _default_for(field.type, field.options)
    return values


def merge_values(fields: list[ConfigField], stored: dict[str, Any]) -> dict[str, Any]:
    """以默认值为底，把已保存的合法值覆盖上去；未知键与非法值忽略。"""
    values = default_values(fields)
    if not isinstance(stored, dict):
        return values
    by_key = {field.key: field for field in fields}
    for key, raw in stored.items():
        field = by_key.get(key)
        if field is None:
            continue
        try:
            values[key] = coerce_value(field, raw)
        except ValueError:
            logger.warning("插件配置项 %s 的值不合法，已回退默认值", key)
    return values


def config_file_path(plugins_dir: Path, plugin_name: str) -> Path:
    return Path(plugins_dir) / ".data" / plugin_name / "config.json"


def load_config(plugins_dir: Path, plugin_name: str) -> dict[str, Any]:
    path = config_file_path(plugins_dir, plugin_name)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError):
        logger.warning("插件 %s 的配置文件损坏，按空配置处理", plugin_name)
        return {}
    return data if isinstance(data, dict) else {}


def save_config(plugins_dir: Path, plugin_name: str, values: dict[str, Any]) -> None:
    path = config_file_path(plugins_dir, plugin_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(values, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
