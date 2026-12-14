"""预设：把「功能开多少」打包成三种模式，切换时覆盖对应配置字段。

- 激进（aggressive）：功能全开，词元消耗最高
- 均衡（balanced）：常用功能保留，额外 LLM 调用关掉
- 经济（economy）：每轮只调一次主模型，上下文与召回压到最小

三种模式共管同一组字段（每个模式都给全，切换才可预期）；只动影响词元消耗的项，
不动接口地址、密钥、平台接入、人格、数据库路径等用户自己的设置。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from edream.config.hot_reload import RuntimeApplyResult

PRESET_KEYS: tuple[str, ...] = ("aggressive", "balanced", "economy")
DEFAULT_PRESET = "balanced"

# 主动回复的档位间隔（秒）：0 表示该档不主动
_DEFAULT_TIERS: dict[str, int] = {
    "stranger": 0,
    "familiar": 28800,
    "close": 10800,
    "bestie": 3600,
}
_AGGRESSIVE_TIERS: dict[str, int] = {
    "stranger": 0,
    "familiar": 14400,
    "close": 5400,
    "bestie": 1800,
}


@dataclass(frozen=True)
class Preset:
    key: str
    label: str
    desc: str
    token_level: str  # high / medium / low
    highlights: tuple[str, ...]
    fields: dict[str, Any]


PRESETS: dict[str, Preset] = {
    "aggressive": Preset(
        key="aggressive",
        label="激进模式",
        desc=(
            "功能全开：主动回复更频繁，关系打分与情绪判断都走 LLM，隐私改写、反思、"
            "Agent 文档助手与 MCP 工具全部开启，记忆与上下文窗口加倍。词元消耗最高。"
        ),
        token_level="high",
        highlights=(
            "主动回复更频繁（熟悉 4h / 亲近 1.5h / 挚友 30min）",
            "关系打分走 LLM（冷却 60 秒）+ 情绪 LLM 兜底",
            "短期记忆 40 条、召回 8 条、记忆窗口 180 天",
            "反思每 12 小时一次（最近 100 条记忆）",
            "Agent 文档助手 + MCP 工具开启，工具轮数 12",
            "分段回复最多 8 段，单次回复上限 2048 词元",
        ),
        fields={
            "llm.max_tokens": 2048,
            "core.short_term_window": 40,
            "core.max_tool_output_chars": 4000,
            "reply.segmented": True,
            "reply.max_segments": 8,
            "memory.top_k": 8,
            "memory.recall_window_days": 180,
            "memory.reflect_interval_hours": 12.0,
            "memory.reflect_recent_count": 100,
            "emotion.enabled": True,
            "emotion.llm_fallback": True,
            "emotion.threshold": 0.7,
            "relation.llm_scoring": True,
            "relation.scoring_cooldown_seconds": 60.0,
            "relation.disclose_private_memory": True,
            "proactive.enabled": True,
            "proactive.check_interval_seconds": 180.0,
            "proactive.min_score_to_activate": 30.0,
            "proactive.tiers": dict(_AGGRESSIVE_TIERS),
            "conversation.default_group_context_window": 40,
            "agent.enabled": True,
            "agent.max_tool_rounds": 12,
            "mcp.enabled": True,
        },
    ),
    "balanced": Preset(
        key="balanced",
        label="均衡模式",
        desc=(
            "出厂默认的那一档：主动回复按默认间隔，关系打分走 LLM（冷却 5 分钟），情绪判断走规则，"
            "隐私改写只在引用他人记忆时触发，工具默认关闭。功能与词元消耗平衡。"
        ),
        token_level="medium",
        highlights=(
            "主动回复按默认间隔（熟悉 8h / 亲近 3h / 挚友 1h）",
            "关系打分走 LLM（冷却 5 分钟）；情绪判断走规则，不额外调 LLM",
            "短期记忆 20 条、召回 3 条、记忆窗口 90 天",
            "反思每 24 小时一次（最近 50 条记忆）",
            "分段回复开启（最多 6 段），工具默认关闭",
            "单次回复上限 1024 词元",
        ),
        fields={
            "llm.max_tokens": 1024,
            "core.short_term_window": 20,
            "core.max_tool_output_chars": 2000,
            "reply.segmented": True,
            "reply.max_segments": 6,
            "memory.top_k": 3,
            "memory.recall_window_days": 90,
            "memory.reflect_interval_hours": 24.0,
            "memory.reflect_recent_count": 50,
            "emotion.enabled": True,
            "emotion.llm_fallback": False,
            "emotion.threshold": 0.55,
            "relation.llm_scoring": True,
            "relation.scoring_cooldown_seconds": 300.0,
            "relation.disclose_private_memory": True,
            "proactive.enabled": True,
            "proactive.check_interval_seconds": 300.0,
            "proactive.min_score_to_activate": 40.0,
            "proactive.tiers": dict(_DEFAULT_TIERS),
            "conversation.default_group_context_window": 20,
            "agent.enabled": False,
            "agent.max_tool_rounds": 8,
            "mcp.enabled": False,
        },
    ),
    "economy": Preset(
        key="economy",
        label="经济模式",
        desc=(
            "只保留「回一句话」所需的最小开销：每轮只调一次主模型，上下文与记忆召回压到最小，"
            "关闭主动回复、反思、情绪、分段回复与全部工具。词元消耗最少。"
        ),
        token_level="low",
        highlights=(
            "每轮只调一次主模型，单次回复上限 512 词元",
            "短期记忆 8 条、召回 1 条、记忆窗口 30 天",
            "关闭主动回复、反思任务、情绪引擎与分段回复",
            "关系打分走规则；引用他人记忆时直接丢弃该段（不做改写）",
            "工具全部关闭，工具结果回喂上限 800 字",
        ),
        fields={
            "llm.max_tokens": 512,
            "core.short_term_window": 8,
            "core.max_tool_output_chars": 800,
            "reply.segmented": False,
            "reply.max_segments": 3,
            "memory.top_k": 1,
            "memory.recall_window_days": 30,
            "memory.reflect_interval_hours": 0.0,
            "memory.reflect_recent_count": 20,
            "emotion.enabled": False,
            "emotion.llm_fallback": False,
            "emotion.threshold": 0.55,
            "relation.llm_scoring": False,
            "relation.scoring_cooldown_seconds": 300.0,
            "relation.disclose_private_memory": False,
            "proactive.enabled": False,
            "proactive.check_interval_seconds": 300.0,
            "proactive.min_score_to_activate": 40.0,
            "proactive.tiers": dict(_DEFAULT_TIERS),
            "conversation.default_group_context_window": 8,
            "agent.enabled": False,
            "agent.max_tool_rounds": 3,
            "mcp.enabled": False,
        },
    ),
}


def get_preset(mode: str) -> Preset:
    preset = PRESETS.get(mode)
    if preset is None:
        raise ValueError(f"未知预设 {mode!r}；可选：{', '.join(PRESET_KEYS)}")
    return preset


def governed_paths() -> tuple[str, ...]:
    """三种模式共管的字段路径（以均衡模式为基准，三者必须一致）。"""
    return tuple(PRESETS[DEFAULT_PRESET].fields.keys())


def get_path(config: Any, path: str) -> Any:
    node = config
    for part in path.split("."):
        node = getattr(node, part)
    return node


def _to_patch(flat: dict[str, Any]) -> dict[str, Any]:
    """``{"a.b": v}`` → ``{"a": {"b": v}}``。"""
    patch: dict[str, Any] = {}
    for path, value in flat.items():
        parts = path.split(".")
        node = patch
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return patch


def _set_path(config: Any, path: str, value: Any) -> None:
    node = config
    for part in path.split(".")[:-1]:
        node = getattr(node, part)
    setattr(node, path.rsplit(".", 1)[-1], value)


def apply_preset(config: Any, mode: str) -> tuple[RuntimeApplyResult, list[str]]:
    """把预设写进配置对象（校验 + 热更），返回补丁结果与真正发生变化的字段。

    需重启的字段（上下文窗口、反思间隔、工具开关等）也会同步进内存里的配置对象：
    这些值在启动时已被各组件捕获，改配置对象不影响运行中的行为（重启才生效），
    但面板读到的配置与落盘内容必须一致，否则切完预设会看到一堆「已自定义」。
    """
    preset = get_preset(mode)
    fields = dict(preset.fields)
    # 自定义的 familiar 门槛可能高于预设的主动门槛：抬到门槛之上，否则整份配置校验不过去
    familiar = float(config.relation.tier_boundaries["familiar"])
    fields["proactive.min_score_to_activate"] = max(
        float(fields["proactive.min_score_to_activate"]), familiar
    )
    # 深拷贝：dict 字段（如 proactive.tiers）热更时原地更新，存引用会拿同一对象自比，漏报变化
    before = {path: copy.deepcopy(get_path(config, path)) for path in preset.fields}
    result = config.apply_runtime_patch(_to_patch({**fields, "preset.mode": mode}))
    for path in result.restart_required:
        if path in fields:
            _set_path(config, path, fields[path])
    changed = [path for path, old in before.items() if get_path(config, path) != old]
    return result, changed


def preset_status(config: Any) -> dict[str, Any]:
    """给界面用：当前模式、三种模式说明、每个共管字段的当前值 / 预设值 / 是否一致。"""
    active = str(getattr(getattr(config, "preset", None), "mode", DEFAULT_PRESET))
    active_preset = PRESETS.get(active)
    current: dict[str, Any] = {}
    customized = 0
    for path in governed_paths():
        value = get_path(config, path)
        preset_value = active_preset.fields.get(path) if active_preset else None
        matched = active_preset is not None and value == preset_value
        if not matched:
            customized += 1
        current[path] = {"value": value, "preset_value": preset_value, "matched": matched}
    return {
        "active": active,
        "active_label": active_preset.label if active_preset else "未知预设",
        "customized": customized,
        "current": current,
        "modes": [
            {
                "key": preset.key,
                "label": preset.label,
                "desc": preset.desc,
                "token_level": preset.token_level,
                "highlights": list(preset.highlights),
                "fields": dict(preset.fields),
            }
            for preset in (PRESETS[key] for key in PRESET_KEYS)
        ],
    }
