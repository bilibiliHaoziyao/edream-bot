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
from edream.plugins.registry import PluginRegistry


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


class PluginContext:
    def __init__(
        self, manifest: PluginManifest, registry: PluginRegistry, host: PluginHost
    ) -> None:
        self._manifest = manifest
        self._registry = registry
        self._host = host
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
    def data_dir(self) -> Path:
        """插件私有数据目录（首次访问时创建）。"""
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
    ) -> None:
        """注册 /指令。handler(ctx, event, args: str) -> str | None，None 表示不回复。"""
        self.require("commands")
        require_async(handler, f"指令 /{name} 的 handler")
        self._registry.add_command(
            self.name, name, handler, description=description, usage=usage, aliases=aliases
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

    def schedule(self, interval: float, handler: Any, *, name: str = "") -> None:
        """注册定时任务。handler(ctx) -> None，interval 为秒。"""
        self.require("schedule")
        require_async(handler, "定时任务的 handler")
        self._registry.add_schedule(self.name, interval, handler, name=name)

    # ---------- 主动能力 ----------

    async def send(self, platform: str, user_id: str, text: str) -> bool:
        """主动给用户发消息（走 AgentCore 的投递通道）。"""
        self.require("messages")
        return await self._host.agent.deliver_proactive(platform, user_id, text)
