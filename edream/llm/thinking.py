"""思考强度解析：把配置里的档位映射成各厂商常见请求参数。

- DeepSeek：``thinking: {"type": "enabled/disabled"}`` + ``reasoning_effort``（low/high/max）
- 其它 OpenAI 兼容服务：只发 ``reasoning_effort``（low/medium/high/max/none），
  被 400 拒绝时由调用方降级并记住
"""

from __future__ import annotations

from typing import Any

# 用户可见档位 -> 发送值（DeepSeek 与通用）
_GENERIC_EFFORT = {
    "off": "none",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "max",
}
_DEEPSEEK_EFFORT = {
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "max",
}


def is_deepseek_base(base_url: str) -> bool:
    return "deepseek" in (base_url or "").lower()


def resolve_effort(level: str, custom: str = "") -> str:
    """把档位解析成真正发送的值；``default`` / 空返回空串（不发送）。"""
    value = (level or "default").strip().lower()
    if value in ("", "default"):
        return ""
    if value == "custom":
        return (custom or "").strip()
    return value


def thinking_payload(base_url: str, level: str, custom: str = "") -> dict[str, Any]:
    """按当前服务地址与档位生成额外请求字段；default 返回空字典。"""
    value = (level or "default").strip().lower()
    if value in ("", "default"):
        return {}
    if value == "custom":
        custom_value = (custom or "").strip()
        return {"reasoning_effort": custom_value} if custom_value else {}
    if is_deepseek_base(base_url):
        if value == "off":
            return {"thinking": {"type": "disabled"}}
        effort = _DEEPSEEK_EFFORT.get(value)
        if effort:
            return {"thinking": {"type": "enabled"}, "reasoning_effort": effort}
        return {}
    generic = _GENERIC_EFFORT.get(value)
    return {"reasoning_effort": generic} if generic else {}


def effective_level(global_level: str, provider_override: str) -> tuple[str, str]:
    """服务级覆盖优先；覆盖为 custom 时用全局 custom 文本。"""
    override = (provider_override or "").strip()
    if override:
        return override, ""
    return global_level, ""
