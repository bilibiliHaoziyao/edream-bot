"""插件注册表：指令 / 工具 / 钩子 / 定时任务的命名空间化登记。

注册项都带 plugin 字段，卸载插件时按插件名一次性摘干净，避免残留。
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, replace
from typing import Any

from edream.plugins.manifest import PluginError

logger = logging.getLogger("edream.plugins")

HOOK_EVENTS = ("message", "reply", "start", "stop", "llm_request")

# 工具名会原样进入 OpenAI 兼容接口的 tools 字段，非法名字会让整包 400、所有工具一起失效
_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# 主程序内置工具名：插件抢注会让模型看到两个同名工具，内置逻辑还会吞掉插件的调用
RESERVED_TOOL_NAMES = frozenset({"send_message"})


class FallThrough:
    """指令处理器声明「这条消息不归我管」（AstrBot 指令的过滤器不匹配）。

    管理器看到它就把消息按普通消息继续交给钩子与 LLM，而不是当成「已处理、无回复」
    悄悄吞掉——返回 None 的语义是「处理过了，不需要回复」，两者必须分得开。
    """

    __slots__ = ()

    def __repr__(self) -> str:
        return "<fall-through>"

    def __bool__(self) -> bool:
        return False


FALL_THROUGH = FallThrough()


@dataclass(frozen=True)
class CommandEntry:
    plugin: str
    name: str
    aliases: tuple[str, ...]
    description: str
    usage: str
    handler: Any
    admin_only: bool = False  # 仅管理员可执行（由管理器在执行前拦截）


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
        self._yielding: set[str] = set()

    # ---------- 登记 ----------

    def set_yielding(self, plugin: str, value: bool = True) -> None:
        """标记「指令名可让位」的插件（内置系统指令用）。

        它的指令被其它插件同名抢占时自动摘除，不论谁先加载：用户插件后加载、
        重载或启用时都能拿到 help / status 这类常见指令名，升级不会弄坏现有插件。
        """
        if value:
            self._yielding.add(plugin)
        else:
            self._yielding.discard(plugin)

    def _drop_command(self, entry: CommandEntry) -> None:
        for key in [key for key, item in self._commands.items() if item is entry]:
            del self._commands[key]

    def add_command(
        self,
        plugin: str,
        name: str,
        handler: Any,
        *,
        description: str = "",
        usage: str = "",
        aliases: tuple[str, ...] | list[str] = (),
        admin_only: bool = False,
    ) -> CommandEntry:
        key = name.strip().lower()
        if not key or any(ch.isspace() for ch in key):
            raise PluginError(f"指令名 {name!r} 不合法（不能为空或含空白）")
        wanted: list[str] = []
        for raw in aliases:
            if not isinstance(raw, str):
                raise PluginError(f"指令 /{key} 的别名必须是字符串（收到 {raw!r}）")
            alias = raw.strip().lower()
            # 去重，且别名不能等于主名（那只是同一条指令的另一种写法）
            if alias and alias != key and alias not in wanted:
                wanted.append(alias)
        holder = self._commands.get(key)
        if holder is not None:
            if holder.plugin not in self._yielding or plugin in self._yielding:
                raise PluginError(f"指令 /{key} 已被插件 {holder.plugin} 占用")
            if holder.name == key:
                self._drop_command(holder)  # 主名撞主名：持有方整条让位
            else:
                del self._commands[key]  # 我们占的只是它的别名：它让出别名，指令本身保留
        # 别名只是锦上添花：撞到别人的主指令、或撞到不让位的别名时只放弃这个别名。
        # 不能因为一个别名让整条指令注册失败——系统指令的 /help、/帮助 会跟着一起消失。
        kept: list[str] = []
        for alias in wanted:
            claim = self._commands.get(alias)
            if claim is None:
                kept.append(alias)
            elif (
                claim.name != alias
                and claim.plugin in self._yielding
                and plugin not in self._yielding
            ):
                del self._commands[alias]  # 只撞了让位方的别名：让它把这个别名让出来
                kept.append(alias)
            else:
                # 别名压不过主指令（claim.name == alias）：哪怕对方可让位也不顶掉整条指令
                logger.warning(
                    "插件 %s 的指令 /%s 放弃别名 /%s：已被插件 %s 占用",
                    plugin,
                    key,
                    alias,
                    claim.plugin,
                )
        entry = CommandEntry(
            plugin=plugin,
            name=key,
            aliases=tuple(kept),
            description=description,
            usage=usage or f"/{key}",
            handler=handler,
            admin_only=admin_only,
        )
        self._commands[key] = entry
        for alias in kept:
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
        try:
            seconds = float(interval)
        except (TypeError, ValueError) as exc:
            raise PluginError(f"定时任务间隔不合法：{interval!r}") from exc
        # NaN / Inf 不能当间隔：比较运算对 NaN 恒为 False，漏过去就是永不执行或死循环
        if not math.isfinite(seconds) or seconds <= 0:
            raise PluginError("定时任务间隔必须是大于 0 的有限秒数")
        entry = ScheduleEntry(
            plugin=plugin, name=name or f"{plugin}-schedule", interval=seconds, handler=handler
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

    def match_command(self, text: str, *, allow_bare: bool = False) -> tuple[CommandEntry, str] | None:
        """匹配 ``/指令 参数``；返回（登记项, 参数字符串）或 None。

        allow_bare=True 时允许不带 ``/`` 的裸指令名（只用于被点名之后的消息：
        「@忆梦 help」与「/help」等价）。
        """
        stripped = text.strip()
        if stripped.startswith("/"):
            body = stripped[1:]
        elif allow_bare:
            body = stripped
        else:
            return None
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
        """已注册指令（去重、按名字排序）；被让位摘掉的别名不再计入。"""
        # 按对象身份去重：handler 可能不可哈希（dataclass 的 __hash__ 要哈希全部字段），
        # 用 set() 会直接 TypeError，把指令帮助整条打挂
        live: dict[int, CommandEntry] = {}
        for entry in self._commands.values():
            if id(entry) in live:
                continue
            aliases = tuple(
                alias for alias in entry.aliases if self._commands.get(alias) is entry
            )
            live[id(entry)] = replace(entry, aliases=aliases)
        return sorted(live.values(), key=lambda item: item.name)

    def tools(self) -> list[ToolEntry]:
        return list(self._tools.values())

    def count_for(self, plugin: str) -> dict[str, int]:
        return {
            "commands": len({id(e) for e in self._commands.values() if e.plugin == plugin}),
            "tools": len([t for t in self._tools.values() if t.plugin == plugin]),
            "hooks": sum(
                len([h for h in entries if h.plugin == plugin]) for entries in self._hooks.values()
            ),
            "schedules": len([s for s in self._schedules if s.plugin == plugin]),
        }
