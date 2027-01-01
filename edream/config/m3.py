"""M3 配置模型：会话隔离 / 关系 / 主动回复。

从 loader.py 拆出以保持单文件职责单一；由 loader 重新导出，外部仍从 edream.config 取用。
"""

from __future__ import annotations

import dataclasses
import math
import types
import typing
from dataclasses import dataclass, field
from typing import Any


def _describe(value: object) -> str:
    return f"{type(value).__name__}"


def _check_value(value: object, expected: object, label: str) -> None:
    """按类型标注校验单个值；bool 不算 int/float，float 必须是有限数值。"""
    if expected is None or expected is typing.Any:
        return
    origin = typing.get_origin(expected)
    if origin is typing.Union or origin is types.UnionType:
        for arg in typing.get_args(expected):
            try:
                _check_value(value, arg, label)
                return
            except ValueError:
                continue
        raise ValueError(f"{label} 类型不合法：期望 {expected}，实际 {_describe(value)}")
    if origin is dict:
        if not isinstance(value, dict):
            raise ValueError(f"{label} 必须是表（dict），实际 {_describe(value)}")
        args = typing.get_args(expected)
        value_type = args[1] if len(args) == 2 else typing.Any
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{label} 的键必须是字符串，实际 {_describe(key)}")
            _check_value(item, value_type, f"{label}.{key}")
        return
    if origin in (list, set, frozenset, tuple):
        if not isinstance(value, origin):
            raise ValueError(f"{label} 必须是 {origin.__name__}，实际 {_describe(value)}")
        args = typing.get_args(expected)
        for index, item in enumerate(value):
            item_type = args[index] if index < len(args) and args[index] is not Ellipsis else typing.Any
            _check_value(item, item_type, f"{label}[{index}]")
        return
    if expected is bool:
        if not isinstance(value, bool):
            raise ValueError(f"{label} 必须是 bool，实际 {_describe(value)}")
        return
    if expected is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{label} 必须是 int，实际 {_describe(value)}")
        return
    if expected is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{label} 必须是数值，实际 {_describe(value)}")
        if not math.isfinite(float(value)):
            raise ValueError(f"{label} 必须是有限数值，实际 {value}")
        return
    if expected is str:
        if not isinstance(value, str):
            raise ValueError(f"{label} 必须是 str，实际 {_describe(value)}")
        return
    if dataclasses.is_dataclass(expected):
        if not isinstance(value, expected):
            raise ValueError(f"{label} 必须是 {expected.__name__}，实际 {_describe(value)}")
        _check_types(value, label)
        return


def _check_types(instance: object, label: str) -> None:
    """按数据类字段的类型标注递归校验；标量范围仍由各 validate() 负责。"""
    hints = typing.get_type_hints(type(instance))
    for spec in dataclasses.fields(instance):
        _check_value(
            getattr(instance, spec.name),
            hints.get(spec.name),
            f"{label}.{spec.name}" if label else spec.name,
        )


def _require_bool(value: object, label: str) -> None:
    if not isinstance(value, bool):
        raise ValueError(f"{label} 必须是 bool，实际 {type(value).__name__}")


def _require_int(value: object, label: str, low: int, high: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} 必须是 int，实际 {type(value).__name__}")
    if value < low or (high is not None and value > high):
        range_text = f"[{low}, {high}]" if high is not None else f">= {low}"
        raise ValueError(f"{label} 必须在 {range_text} 内，实际 {value}")
    return value


def _require_number(value: object, label: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是数值，实际 {type(value).__name__}")
    result = float(value)
    if result != result or result in (float("inf"), float("-inf")):
        raise ValueError(f"{label} 必须是有限数值，实际 {value}")
    if result < low or result > high:
        raise ValueError(f"{label} 必须在 [{low}, {high}] 内，实际 {value}")
    return result


@dataclass
class GroupConversationConfig:
    """单群会话配置：isolated=None 表示沿用全局默认。"""

    isolated: bool | None = None
    context_window: int = 20
    # 0.7.3 被动观察：默认全关；关闭时行为与旧版完全一致
    observe_enabled: bool = False
    observe_retention_hours: int = 24
    observe_max_buffer: int = 200
    observe_policy: dict[str, Any] = field(default_factory=dict)

    def validate(self, group_id: str) -> None:
        label = f"conversation.groups.{group_id}"
        if self.isolated is not None:
            _require_bool(self.isolated, f"{label}.isolated")
        _require_int(self.context_window, f"{label}.context_window", 1, 500)
        _require_bool(self.observe_enabled, f"{label}.observe_enabled")
        _require_int(self.observe_retention_hours, f"{label}.observe_retention_hours", 1, 720)
        _require_int(self.observe_max_buffer, f"{label}.observe_max_buffer", 1, 5000)
        _validate_observe_policy(self.observe_policy, f"{label}.observe_policy")


_OBSERVE_POLICY_KEYS = frozenset(
    {"mode", "allow_principals", "deny_principals", "space_policies", "sensitive_words"}
)
_OBSERVE_MODES = frozenset({"all", "allowlist", "denylist", "off"})


def _validate_str_list(value: object, label: str) -> None:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{label} 必须是字符串数组，实际 {_describe(value)}")


def _validate_observe_policy(policy: object, label: str) -> None:
    """校验群观察策略：未知键或非法取值直接报错，避免配置写错却静默失效。"""
    if not isinstance(policy, dict):
        # 配置校验统一抛 ValueError：上层加载器只按 ValueError 兜底
        raise ValueError(f"{label} 必须是表（dict），实际 {_describe(policy)}")  # noqa: TRY004
    for key, value in policy.items():
        if key not in _OBSERVE_POLICY_KEYS:
            raise ValueError(f"{label} 含未知键: {key!r}")
        if key == "mode":
            if not isinstance(value, str) or value not in _OBSERVE_MODES:
                raise ValueError(f"{label}.mode 只能是 {sorted(_OBSERVE_MODES)}")
        elif key in ("allow_principals", "deny_principals", "sensitive_words"):
            _validate_str_list(value, f"{label}.{key}")
        elif key == "space_policies":
            if not isinstance(value, dict):
                raise ValueError(f"{label}.space_policies 必须是表（dict）")
            for policy_id, rule in value.items():
                if not isinstance(policy_id, str):
                    raise ValueError(  # noqa: TRY004 — 校验层统一抛 ValueError
                        f"{label}.space_policies 的键必须是字符串"
                    )
                _validate_observe_policy(rule, f"{label}.space_policies.{policy_id}")


@dataclass
class ConversationConfig:
    """会话分片配置；enabled=False 时所有事件落 legacy:global。"""

    enabled: bool = True
    private_isolated: bool = True
    default_group_isolated: bool = True
    default_group_context_window: int = 20
    groups: dict[str, GroupConversationConfig] = field(default_factory=dict)

    def validate(self) -> None:
        _require_bool(self.enabled, "conversation.enabled")
        _require_bool(self.private_isolated, "conversation.private_isolated")
        _require_bool(self.default_group_isolated, "conversation.default_group_isolated")
        _require_int(
            self.default_group_context_window, "conversation.default_group_context_window", 1, 500
        )
        if not isinstance(self.groups, dict):
            raise ValueError(f"conversation.groups 必须是 dict，实际 {type(self.groups).__name__}")
        for group_id, group in self.groups.items():
            if not isinstance(group_id, str) or not group_id.isascii() or not group_id.isdigit():
                raise ValueError(f"conversation.groups 的键必须是纯数字群号，实际 {group_id!r}")
            if not isinstance(group, GroupConversationConfig):
                raise ValueError(
                    f"conversation.groups.{group_id} 必须是 GroupConversationConfig，"
                    f"实际 {type(group).__name__}"
                )
            group.validate(group_id)


@dataclass
class RelationConfig:
    """好感/信任关系配置；档位边界是唯一真源。"""

    enabled: bool = True
    affinity_weight: float = 0.5
    trust_weight: float = 0.5
    initial_score: float = 50.0
    llm_scoring: bool = True
    disclose_private_memory: bool = True
    delta_limit: float = 5.0
    scoring_cooldown_seconds: float = 300.0
    scoring_timeout_seconds: float = 8.0
    tier_boundaries: dict[str, float] = field(
        default_factory=lambda: {"familiar": 30.0, "close": 60.0, "bestie": 85.0}
    )

    def validate(self) -> None:
        _require_bool(self.enabled, "relation.enabled")
        _require_bool(self.llm_scoring, "relation.llm_scoring")
        _require_bool(self.disclose_private_memory, "relation.disclose_private_memory")
        w_aff = _require_number(self.affinity_weight, "relation.affinity_weight", 0.0, 1.0)
        w_trust = _require_number(self.trust_weight, "relation.trust_weight", 0.0, 1.0)
        if abs(w_aff + w_trust - 1.0) >= 1e-6:
            raise ValueError(
                f"relation.affinity_weight + relation.trust_weight 必须约等于 1，实际 {w_aff + w_trust}"
            )
        _require_number(self.initial_score, "relation.initial_score", 0.0, 100.0)
        if isinstance(self.delta_limit, bool) or not 0.0 < float(self.delta_limit) <= 20.0:
            raise ValueError(f"relation.delta_limit 必须在 (0, 20] 内，实际 {self.delta_limit}")
        if isinstance(self.scoring_cooldown_seconds, bool) or float(self.scoring_cooldown_seconds) < 0:
            raise ValueError("relation.scoring_cooldown_seconds 必须 >= 0")
        if isinstance(self.scoring_timeout_seconds, bool) or not 0.0 < float(self.scoring_timeout_seconds) <= 30.0:
            raise ValueError("relation.scoring_timeout_seconds 必须在 (0, 30] 内")
        boundaries = self.tier_boundaries
        if not isinstance(boundaries, dict) or set(boundaries) != {"familiar", "close", "bestie"}:
            raise ValueError("relation.tier_boundaries 必须包含 familiar / close / bestie 三个键")
        values = [
            _require_number(boundaries[name], f"relation.tier_boundaries.{name}", 0.0, 100.0)
            for name in ("familiar", "close", "bestie")
        ]
        if not values[0] < values[1] < values[2]:
            raise ValueError("relation.tier_boundaries 必须严格递增")


@dataclass
class ProactiveConfig:
    """主动回复配置；间隔字段单位全部为秒。"""

    enabled: bool = True
    check_interval_seconds: float = 300.0
    quiet_hours_start: int = 23
    quiet_hours_end: int = 8
    unanswered_pause_after: int = 3
    group_interval_multiplier: float = 2.0
    group_quiet_hours_start: int = 22
    group_quiet_hours_end: int = 9
    group_unanswered_pause_after: int = 2
    min_score_to_activate: float = 40.0
    min_gap_seconds: float = 60.0
    compose_timeout_seconds: float = 8.0
    # 群聊主动回复独立开关：默认关闭（群里主动开口风险高，由用户显式打开）
    group_reply_enabled: bool = False
    allow_official_group_push: bool = False
    tiers: dict[str, int] = field(
        default_factory=lambda: {
            "stranger": 0, "familiar": 28800, "close": 10800, "bestie": 3600,
        }
    )

    def validate(self) -> None:
        _require_bool(self.enabled, "proactive.enabled")
        _require_bool(self.group_reply_enabled, "proactive.group_reply_enabled")
        _require_bool(self.allow_official_group_push, "proactive.allow_official_group_push")
        if isinstance(self.check_interval_seconds, bool) or float(self.check_interval_seconds) < 60:
            raise ValueError("proactive.check_interval_seconds 必须 >= 60")
        for name in (
            "quiet_hours_start", "quiet_hours_end",
            "group_quiet_hours_start", "group_quiet_hours_end",
        ):
            _require_int(getattr(self, name), f"proactive.{name}", 0, 23)
        _require_int(self.unanswered_pause_after, "proactive.unanswered_pause_after", 1)
        _require_int(self.group_unanswered_pause_after, "proactive.group_unanswered_pause_after", 1)
        if isinstance(self.group_interval_multiplier, bool) or float(self.group_interval_multiplier) < 1.0:
            raise ValueError("proactive.group_interval_multiplier 必须 >= 1.0")
        _require_number(self.min_score_to_activate, "proactive.min_score_to_activate", 0.0, 100.0)
        if isinstance(self.min_gap_seconds, bool) or float(self.min_gap_seconds) < 0:
            raise ValueError("proactive.min_gap_seconds 必须 >= 0")
        if isinstance(self.compose_timeout_seconds, bool) or not 0.0 < float(self.compose_timeout_seconds) <= 30.0:
            raise ValueError("proactive.compose_timeout_seconds 必须在 (0, 30] 内")
        if not isinstance(self.tiers, dict) or set(self.tiers) != {
            "stranger", "familiar", "close", "bestie"
        }:
            raise ValueError("proactive.tiers 必须包含 stranger / familiar / close / bestie 四个键")
        for name, interval in self.tiers.items():
            _require_int(interval, f"proactive.tiers.{name}", 0)
        if self.tiers["stranger"] != 0:
            raise ValueError("proactive.tiers.stranger 必须为 0")
