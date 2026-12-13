"""AppConfig 到 TOML 的序列化：与 loader 的 tomllib 读取互为逆操作。

不引入新依赖；仅覆盖本项目配置的值类型（bool/int/float/str/list/dict）。
"""

from __future__ import annotations

import json
import re
from typing import Any

_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _key(key: str) -> str:
    """TOML 键：裸键原样写，含点、空格、非 ASCII 等一律加引号，避免写出无法解析的配置。"""
    text = str(key)
    return text if _BARE_KEY_RE.match(text) else json.dumps(text, ensure_ascii=False)


def _fmt(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        # TOML basic string 与 JSON 字符串转义规则对本项目的值等价
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_fmt(item) for item in value) + "]"
    if isinstance(value, dict):
        # 数组里的对象（如 mcp.servers）写成内联表，避免为每个元素开一张子表
        items = ", ".join(
            f"{_key(key)} = {_fmt(item)}" for key, item in value.items() if item is not None
        )
        return "{ " + items + " }" if items else "{}"
    raise TypeError(f"不支持的 TOML 值类型: {type(value).__name__}")


def dump_config_toml(data: dict[str, Any]) -> str:
    """把 asdict(AppConfig) 渲染为 TOML 文本。"""
    lines: list[str] = []

    def walk(table: dict[str, Any], prefix: str) -> None:
        # TOML 无 null：None 值省略不写，loader 读取时由 dataclass 默认值补齐
        scalars = [(k, v) for k, v in table.items() if not isinstance(v, dict) and v is not None]
        subtables = [(k, v) for k, v in table.items() if isinstance(v, dict)]
        for key, value in scalars:
            lines.append(f"{_key(key)} = {_fmt(value)}")
        for key, value in subtables:
            header = f"{prefix}.{_key(key)}" if prefix else _key(key)
            lines.append("")
            lines.append(f"[{header}]")
            walk(value, header)

    walk(data, "")
    return "\n".join(lines).strip() + "\n"
