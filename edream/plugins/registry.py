"""插件注册表：指令 / 工具 / 钩子 / 定时任务的命名空间化登记。

注册项都带 plugin 字段，卸载插件时按插件名一次性摘干净，避免残留。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from edream.plugins.manifest import PluginError

HOOK_EVENTS = ("message", "reply", "start", "stop", "llm_request")

# 工具名会原样进入 OpenAI 兼容接口的 tools 字段，非法名字会让整包 400、所有工具一起失效
_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# 主程序内置工具名：插件抢注会让模型看到两个同名工具，内置逻辑还会吞掉插件的调用
RESERVED_TOOL_NAMES = frozenset({"send_message"})


@dataclass(frozen=True)
class CommandEntry:
    plugin: str
    name: str
    aliases: tuple[str, ...]
    description: str
    usage: str
    handler: Any


@dataclass(frozen=True)
class ToolEntry:
    plugin: str
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Any


@dataclass(frozen=True)
class HookEntry:
    plugin: str
    event: str
    handler: Any


@dataclass(frozen=True)
class ScheduleEntry:
    plugin: str
    name: str
    interval: float
    handler: Any


class PluginRegistry:
    """全局注册表；同一名字冲突时抛 PluginError，由加载流程转成插件错误。"""

    def __init__(self) -> None:
        self._commands: dict[str, CommandEntry] = {}
        self._tools: dict[str, ToolEntry] = {}
        self._hooks: dict[str, list[HookEntry]] = {event: [] for event in HOOK_EVENTS}
        self._schedules: list[ScheduleEntry] = []

    # ---------- 登记 ----------

    def add_command(
        self,
        plugin: str,
        name: str,
        handler: Any,
        *,
        description: str = "",
        usage: str = "",
        aliases: tuple[str, ...] | list[str] = (),
    ) -> CommandEntry:
        key = name.strip().lower()
        if not key or any(ch.isspace() for ch in key):
            raise PluginError(f"指令名 {name!r} 不合法（不能为空或含空白）")
        if key in self._commands:
            raise PluginError(f"指令 /{key} 已被插件 {self._commands[key].plugin} 占用")
        entry = CommandEntry(
            plugin=plugin,
            name=key,
            aliases=tuple(a.strip().lower() for a in aliases if a.strip()),
            description=description,
            usage=usage or f"/{key}",
            handler=handler,
        )
        # 先整体校验再写入：别名冲突时不能留下「主指令已登记、别名没登记」的半截状态
        conflicts = [alias for alias in entry.aliases if alias in self._commands]
        if conflicts:
            alias = conflicts[0]
            raise PluginError(f"指令别名 /{alias} 已被插件 {self._commands[alias].plugin} 占用")
        self._commands[key] = entry
        for alias in entry.aliases:
            self._commands[alias] = entry
        return entry

    def add_tool(
        self,
        plugin: str,
        name: str,
        handler: Any,
        *,
        description: str,
        parameters: dict[str, Any] | None = None,
    ) -> ToolEntry:
        key = name.strip()
        if not _TOOL_NAME_RE.match(key):
            raise PluginError(
                f"工具名 {name!r} 不合法：只允许字母、数字、下划线、连字符，最长 64 位"
            )
        if key in RESERVED_TOOL_NAMES:
            raise PluginError(f"工具名 {key} 是主程序内置工具，插件不能抢注")
        if key in self._tools:
            raise PluginError(f"工具 {key} 已被插件 {self._tools[key].plugin} 占用")
        entry = ToolEntry(
            plugin=plugin,
            name=key,
            description=description,
            parameters=parameters or {"type": "object", "properties": {}},
            handler=handler,
        )
        self._tools[key] = entry
        return entry

    def add_hook(self, plugin: str, event: str, handler: Any) -> HookEntry:
        if event not in self._hooks:
            raise PluginError(f"未知钩子事件 {event!r}；可用：{', '.join(HOOK_EVENTS)}")
        entry = HookEntry(plugin=plugin, event=event, handler=handler)
        self._hooks[event].append(entry)
        return entry

    def remove_tool(self, name: str) -> bool:
        """按名字摘掉一个工具（``context.unregister_llm_tool`` 用）。"""
        return self._tools.pop(name, None) is not None

    def add_schedule(
        self, plugin: str, interval: float, handler: Any, *, name: str = ""
    ) -> ScheduleEntry:
        if interval <= 0:
            raise PluginError("定时任务间隔必须大于 0 秒")
        entry = ScheduleEntry(
            plugin=plugin, name=name or f"{plugin}-schedule", interval=float(interval), handler=handler
        )
        self._schedules.append(entry)
        return entry

    # ---------- 摘除 ----------

    def remove_plugin(self, plugin: str) -> int:
        removed = 0
        for key, entry in list(self._commands.items()):
            if entry.plugin == plugin:
                del self._commands[key]
                removed += 1
        for key, entry in list(self._tools.items()):
            if entry.plugin == plugin:
                del self._tools[key]
                removed += 1
        for event, entries in list(self._hooks.items()):
            keep = [item for item in entries if item.plugin != plugin]
            removed += len(entries) - len(keep)
            self._hooks[event] = keep
        keep_schedules = [item for item in self._schedules if item.plugin != plugin]
        removed += len(self._schedules) - len(keep_schedules)
        self._schedules = keep_schedules
        return removed

    def clear(self) -> None:
        self._commands.clear()
        self._tools.clear()
        for event in self._hooks:
            self._hooks[event] = []
        self._schedules = []

    # ---------- 查询 ----------

    def match_command(self, text: str) -> tuple[CommandEntry, str] | None:
        """匹配 /指令 参数；返回（登记项, 参数字符串）或 None。"""
        stripped = text.strip()
        if not stripped.startswith("/"):
            return None
        body = stripped[1:]
        if not body:
            return None
        # 按任意空白切分：/feed\t参数 也要能匹配上
        parts = body.split(None, 1)
        head = parts[0]
        entry = self._commands.get(head.lower())
        if entry is None:
            return None
        return entry, parts[1].strip() if len(parts) > 1 else ""

    def tool_schemas(self) -> list[dict[str, Any]]:
        """OpenAI function calling 格式的工具列表。"""
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in self._tools.values()
        ]

    def get_tool(self, name: str) -> ToolEntry | None:
        return self._tools.get(name)

    def hooks(self, event: str) -> list[HookEntry]:
        return list(self._hooks.get(event, []))

    def schedules(self) -> list[ScheduleEntry]:
        return list(self._schedules)

    def commands(self) -> list[CommandEntry]:
        return sorted(set(self._commands.values()), key=lambda item: item.name)

    def tools(self) -> list[ToolEntry]:
        return list(self._tools.values())

    def count_for(self, plugin: str) -> dict[str, int]:
        return {
            "commands": len({e for e in self._commands.values() if e.plugin == plugin}),
            "tools": len([t for t in self._tools.values() if t.plugin == plugin]),
            "hooks": sum(
                len([h for h in entries if h.plugin == plugin]) for entries in self._hooks.values()
            ),
            "schedules": len([s for s in self._schedules if s.plugin == plugin]),
        }
