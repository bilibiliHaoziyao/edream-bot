"""配置热更新：运行时补丁的校验、差异分类与就地应用。

分层约定：
- 热更字段：运行时对象被各组件按引用持有（AgentCore/RelationEngine/ProactiveEngine/
  FeedVideoPlugin 等），逐字段就地赋值即可在下次读取时生效。
- 需重启字段：构造期捕获、且没有运行时托管的连接参数（provider 实例、db_path、端口等），
  只落盘不热更，响应里告知调用方需重启。平台接入（adapters.*）由 AdapterSupervisor
  在运行中启停 / 重建，不属于需重启字段。
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from edream.config.m3 import ConversationConfig, GroupConversationConfig

if TYPE_CHECKING:  # 仅类型标注，避免 config.loader <-> hot_reload 循环导入
    from edream.config.loader import AppConfig

# 构造期捕获、改了也不会在本次运行生效的字段（点路径）
_RESTART_REQUIRED_FIELDS = frozenset(
    {
        "core.heartbeat_interval",
        "core.attention_queue_maxsize",
        "core.short_term_window",
        "memory.enabled",
        "memory.db_path",
        "memory.embedder",
        "memory.embedding_model",
        "memory.reflect_interval_hours",  # ReflectionTask 构造期捕获
        "memory.reflect_recent_count",
        "relation.enabled",   # RelationEngine 启动时装配
        "proactive.enabled",  # ProactiveEngine 启动时装配
        "webui.enabled",
        "webui.host",
        "webui.port",
    }
)
# 列表元素是数据类的字段：热更时要把补丁里的 dict 还原成实例（运行时按属性读取）
_LIST_DC_FIELDS = ("adapters.instances", "llm.providers")


@dataclass(frozen=True)
class RuntimeApplyResult:
    """apply_runtime_patch 的结果。

    saved_config 为合并补丁后的完整配置（含未热更的需重启字段新值），供落盘使用。
    """

    reloaded: list[str]
    restart_required: list[str]
    saved_config: dict[str, Any]


def _is_dc(value: Any) -> bool:
    return dataclasses.is_dataclass(value) and not isinstance(value, type)


def _norm(value: Any) -> Any:
    """数据类实例归一化为 dict，使两侧（含 asdict 产物）可比。"""
    return dataclasses.asdict(value) if _is_dc(value) else value


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _diff_config(old: "AppConfig", new: "AppConfig") -> list[tuple[str, Any]]:
    """递归对比两份配置，返回 (点路径, 新值) 列表；新值已归一化为 JSON 型值。"""
    changed: list[tuple[str, Any]] = []

    def walk(old_v: Any, new_v: Any, path: str) -> None:
        if _is_dc(old_v) and _is_dc(new_v):
            for f in dataclasses.fields(old_v):
                walk(getattr(old_v, f.name), getattr(new_v, f.name), f"{path}.{f.name}")
            return
        if _norm(old_v) != _norm(new_v):
            changed.append((path, _norm(new_v)))

    for section in dataclasses.fields(old):
        walk(getattr(old, section.name), getattr(new, section.name), section.name)
    return changed


def _is_restart_field(path: str) -> bool:
    # agent.* / mcp.* 的工具集在启动时装配，热更改了也不会在本次运行生效；
    # adapters.* 交给 AdapterSupervisor 按实例启停 / 重建，llm.* 交给 LLMRouter 热切换
    return (
        path.startswith("agent.")
        or path.startswith("mcp.")
        or path in _RESTART_REQUIRED_FIELDS
    )


def _apply_hot_field(config: "AppConfig", path: str, value: Any) -> None:
    *parents, field_name = path.split(".")
    obj: Any = config
    for part in parents:
        obj = getattr(obj, part)
    if field_name == "groups" and isinstance(obj, ConversationConfig):
        # 群会话配置须保持 dataclass 实例（运行时按属性读取）。
        # _diff_config 归一化时 dict 里的 dataclass 实例不会被展开，这里两种形态都要认。
        obj.groups.clear()
        obj.groups.update(
            {
                gid: GroupConversationConfig(
                    **(dataclasses.asdict(v) if _is_dc(v) else (v if isinstance(v, dict) else {}))
                )
                for gid, v in value.items()
            }
        )
        return
    if path in _LIST_DC_FIELDS and isinstance(value, list):
        # 平台实例 / 模型服务列表同理：补丁里是 dict，运行时读属性
        from edream.config.loader import AdapterInstanceConfig, ProviderConfig

        klass = AdapterInstanceConfig if path == "adapters.instances" else ProviderConfig
        setattr(obj, field_name, [klass(**item) if isinstance(item, dict) else item for item in value])
        return
    old = getattr(obj, field_name)
    if isinstance(value, dict) and isinstance(old, dict):
        # 原地更新：持有该 dict 引用的组件（RelationEngine._proactive_tiers 等）同步可见
        old.clear()
        old.update(value)
    else:
        setattr(obj, field_name, value)


def apply_runtime_patch(config: "AppConfig", patch: dict[str, Any]) -> RuntimeApplyResult:
    """校验并把补丁应用到运行时配置对象（先校验后应用，失败不污染内存对象）。

    - patch 允许部分字段（与现有配置深合并），也可整份配置。
    - 可热更字段就地更新运行时对象；需重启字段不应用，仅出现在结果中供落盘。
    """
    if not isinstance(patch, dict):
        raise TypeError("patch 必须是 dict")
    candidate = config.from_dict(_deep_merge(dataclasses.asdict(config), patch))
    candidate.validate()  # 校验失败直接抛出，内存对象未被触碰
    changed = _diff_config(config, candidate)
    reloaded: list[str] = []
    restart_required: list[str] = []
    for path, value in changed:
        if _is_restart_field(path):
            restart_required.append(path)
            continue
        _apply_hot_field(config, path, value)
        reloaded.append(path)
    config.llm.sync_legacy()  # 服务列表 / 当前服务变了，旧字段跟着走
    return RuntimeApplyResult(
        reloaded=sorted(reloaded),
        restart_required=sorted(restart_required),
        saved_config=dataclasses.asdict(candidate),
    )
