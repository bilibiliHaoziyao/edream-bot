"""插件上下文：setup(ctx) 拿到的 API 表面。

权限声明是「告知」而非沙箱：插件与主服务同进程执行，require() 只在开发期
拦下「用了没声明的能力」，真正防护靠安装时的人工确认。
"""

from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from edream.plugins.manifest import PluginError, PluginManifest
from edream.plugins.registry import CommandEntry, PluginRegistry


def require_async(handler: Any, what: str) -> None:
    """handler 必须是 async：同步函数会先阻塞事件循环，再在 wait_for 里报类型错。"""
    if inspect.iscoroutinefunction(handler):
        return
    call = getattr(handler, "__call__", None)
    if callable(call) and inspect.iscoroutinefunction(call):
        return
    name = getattr(handler, "__name__", None) or type(handler).__name__
    raise PluginError(
        f"{what} 必须是 async def（当前 {name!r} 不是）："
        f"同步函数会阻塞事件循环并拖住心跳"
    )


@dataclass(frozen=True)
class HookResult:
    """on_message 钩子的返回值。

    - 都不设（None）：照常走 LLM 决策
    - stop=True：丢弃这条消息，不进 LLM
    - reply="..."：直接回复这条消息，不进 LLM
    """

    stop: bool = False
    reply: str | None = None


@dataclass
class PluginHost:
    """插件可访问的宿主服务。"""

    agent: Any
    config: Any
    profiles: Any | None = None
    plugins_dir: Path | None = None
    config_path: str | Path | None = None  # 配置文件落盘位置（None 表示按默认探测）
    adapter_registry: Any | None = None  # 平台类型注册表（仅服务模式有）
    runtime: Any | None = None  # 运行控制（RuntimeControl：请求关闭 / 重启）
    plugin_configs: dict[str, dict[str, Any]] | None = None  # 插件配置表：插件名 -> 配置 dict


class PluginContext:
    def __init__(
        self,
        manifest: PluginManifest,
        registry: PluginRegistry,
        host: PluginHost,
        manager: Any | None = None,
    ) -> None:
        self._manifest = manifest
        self._registry = registry
        self._host = host
        self._manager = manager
        self._logger = logging.getLogger(f"edream.plugins.{manifest.name}")

    # ---------- 只读信息 ----------

    @property
    def manifest(self) -> PluginManifest:
        return self._manifest

    @property
    def name(self) -> str:
        return self._manifest.name

    @property
    def logger(self) -> logging.Logger:
        return self._logger

    @property
    def config(self) -> Any:
        """应用配置（AppConfig），插件可读可写但改了不会热更。"""
        return self._host.config

    @property
    def agent(self) -> Any:
        """AgentCore 本体：同进程模型的逃生舱，用它等于拿到全部能力。"""
        return self._host.agent

    @property
    def profiles(self) -> Any | None:
        return self._host.profiles

    @property
    def manager(self) -> Any | None:
        """插件管理器（重载 / 启停插件用）；宿主没接入时为 None。"""
        return self._manager

    @property
    def config_path(self) -> str | Path | None:
        """配置文件路径（写配置时用）；None 表示按默认位置探测。"""
        return self._host.config_path

    @property
    def runtime(self) -> Any | None:
        """运行控制（RuntimeControl）：插件可请求关闭 / 重启服务；未接入时为 None。"""
        return getattr(self._host, "runtime", None)

    @property
    def plugin_config(self) -> dict[str, Any]:
        """本插件的配置（声明式 schema 的当前值，默认值已补齐）。"""
        configs = getattr(self._host, "plugin_configs", None)
        if not isinstance(configs, dict):
            return {}
        return dict(configs.get(self.name) or {})

    def config_schema(self) -> dict[str, Any]:
        """本插件声明的配置 schema（无声明返回空 dict）。"""
        manager = self._manager
        getter = getattr(manager, "config_schema", None)
        if callable(getter):
            try:
                return dict(getter(self.name) or {})
            except Exception:  # noqa: BLE001 — 配置 schema 读失败不影响插件运行
                return {}
        return {}

    def commands(self) -> list[CommandEntry]:
        """当前已注册的全部指令（按指令名排序，含别名与是否仅管理员）。

        只读快照：给「指令帮助」这类需要汇总全部插件指令的场景用。
        """
        return self._registry.commands()

    @property
    def data_dir(self) -> Path:
        """插件私有数据目录（首次访问时创建）；需 ``storage`` 权限。"""
        self.require("storage")
        base = self._host.plugins_dir or Path.cwd() / "plugins"
        target = Path(base) / ".data" / self._manifest.name
        target.mkdir(parents=True, exist_ok=True)
        return target

    # ---------- 权限 ----------

    def require(self, permission: str) -> None:
        if permission not in self._manifest.permissions:
            raise PluginError(
                f"插件 {self.name} 未声明权限 {permission!r}，"
                f"请在 plugin.toml 的 permissions 中添加"
            )

    # ---------- 注册 ----------

    def register_command(
        self,
        name: str,
        handler: Any,
        *,
        description: str = "",
        usage: str = "",
        aliases: tuple[str, ...] | list[str] = (),
        admin_only: bool = False,
    ) -> None:
        """注册 /指令。handler(ctx, event, args: str) -> str | None，None 表示不回复。

        admin_only=True 时只有管理员（``[admin] users`` 里的用户 id，以及面板对话 / CLI）
        能执行，其余用户会收到一条「仅管理员可用」的提示。
        """
        self.require("commands")
        require_async(handler, f"指令 /{name} 的 handler")
        self._registry.add_command(
            self.name,
            name,
            handler,
            description=description,
            usage=usage,
            aliases=aliases,
            admin_only=admin_only,
        )

    def register_tool(
        self,
        name: str,
        handler: Any,
        *,
        description: str,
        parameters: dict[str, Any] | None = None,
    ) -> None:
        """注册 AI 可调用工具。handler(args: dict, event) -> str；parameters 为 JSON Schema。"""
        self.require("tools")
        require_async(handler, f"工具 {name} 的 handler")
        self._registry.add_tool(
            self.name, name, handler, description=description, parameters=parameters
        )

    def on(self, event: str, handler: Any) -> None:
        """注册钩子：message / reply / start / stop。"""
        self.require("hooks")
        require_async(handler, f"{event} 钩子的 handler")
        self._registry.add_hook(self.name, event, handler)

    def register_adapter(
        self,
        type: str,
        factory: Any,
        *,
        label: str,
        description: str = "",
        fields: tuple[Any, ...] | list[Any] = (),
        risk: str = "",
        docs_url: str = "",
    ) -> None:
        """注册一种可添加的平台接入适配器（0.4.6），需 ``adapters`` 权限。

        factory 签名：``factory(instance_id: str, config: dict, agent) -> BaseAdapter``，
        config 已按 fields 校验并补好默认值。fields 是 :class:`FieldSpec` 或同结构的 dict
        列表（name / label / type / required / default / hint / options），面板据此生成
        「添加平台」表单。注册后用户就能在「设置 → 平台接入」里添加这种平台的实例；
        插件卸载时它注册的平台类型与正在跑的实例一并停掉。
        """
        from edream.adapters.base import AdapterTypeSpec, FieldSpec

        self.require("adapters")
        registry = self._host.adapter_registry
        if registry is None:
            raise PluginError("宿主没有接入平台注册表（只有 edream start 服务模式可用）")
        specs: list[FieldSpec] = []
        for item in fields:
            if isinstance(item, FieldSpec):
                specs.append(item)
                continue
            if not isinstance(item, dict) or not item.get("name") or not item.get("label"):
                raise PluginError("平台配置字段必须带 name 与 label")
            try:
                specs.append(FieldSpec(**item))
            except TypeError as exc:
                raise PluginError(f"平台配置字段 {item.get('name')!r} 不合法: {exc}") from exc
        spec = AdapterTypeSpec(
            type=type,
            label=label,
            description=description,
            fields=tuple(specs),
            factory=factory,
            plugin=self.name,
            risk=risk,
            docs_url=docs_url,
        )
        try:
            registry.register(spec)
        except ValueError as exc:
            raise PluginError(str(exc)) from exc

    def schedule(self, interval: float, handler: Any, *, name: str = "") -> None:
        """注册定时任务。handler(ctx) -> None，interval 为秒。"""
        self.require("schedule")
        require_async(handler, "定时任务的 handler")
        self._registry.add_schedule(self.name, interval, handler, name=name)

    # ---------- 主动能力 ----------

    async def send(self, platform: str, user_id: str, text: str) -> bool:
        """主动给用户发消息（走 AgentCore 的投递通道）。"""
        self.require("messages")
        return await self._host.agent.deliver_proactive(platform, user_id, text, bypass_gap=True)
