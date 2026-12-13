"""edream start：启动所有启用的 adapter、大脑心跳、反思任务与 WebUI，优雅退出。"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
from typing import Any

import uvicorn

from edream import __version__
from edream.adapters.base import QQAdapter
from edream.adapters.official import QQOfficialAdapter
from edream.adapters.onebot import OneBotAdapter
from edream.adapters.supervisor import AdapterSupervisor
from edream.agent_tools import AgentToolset
from edream.config import AppConfig
from edream.core.agent import AgentCore
from edream.core.tool_router import ToolRouter
from edream.llm import create_provider
from edream.mcp import MCPManager
from edream.memory.persona import PersonaStore
from edream.memory.profile import UserProfileStore
from edream.plugins import PluginHost, PluginManager, default_plugins_dir
from edream.plugins import builtin as builtin_plugins
from edream.plugins.feed_video import BilibiliClient, FeedDedupStore, FeedVideoPlugin
from edream.webui_api import create_webui_app

logger = logging.getLogger("edream.cli")


def build_adapters(config: AppConfig, agent: AgentCore) -> list[QQAdapter]:
    """按配置实例化所有启用的 adapter。"""
    adapters: list[QQAdapter] = []
    if config.adapters.qq_official.enabled:
        adapters.append(QQOfficialAdapter(config.adapters.qq_official, agent))
    if config.adapters.qq_onebot.enabled:
        adapters.append(OneBotAdapter(config.adapters.qq_onebot, agent))
    return adapters


def build_feed_plugin(config: AppConfig, agent: AgentCore, profiles: UserProfileStore) -> FeedVideoPlugin:
    """组装视频投喂插件（默认启用，自动投喂由 feed.interval_minutes 控制）。"""
    client = BilibiliClient()
    dedup = FeedDedupStore(config.memory.db_path)
    return FeedVideoPlugin(
        config=config.feed,
        profiles=profiles,
        dedup=dedup,
        client=client,
        agent=agent,
        platform="console",
    )


async def run_start(args: argparse.Namespace) -> int:
    config = AppConfig.load(args.config)
    config.validate()
    provider = create_provider(config.llm)
    profiles = UserProfileStore(config.memory.db_path)
    persona_store = PersonaStore(config.memory.db_path)
    agent = AgentCore(config=config, llm=provider, profiles=profiles, persona_store=persona_store)
    supervisor = AdapterSupervisor(config, agent)
    agent.attach_adapter_supervisor(supervisor)
    adapters = supervisor.adapters  # 活列表：配置热更后原地增删，WebUI 状态读它

    host = PluginHost(
        agent=agent,
        config=config,
        profiles=profiles,
        plugins_dir=default_plugins_dir(args.config),
    )
    manager = PluginManager(host, host.plugins_dir)
    manager.register_builtin(builtin_plugins.MANIFEST, builtin_plugins.setup)
    await manager.load_all()

    # 工具来源：插件工具 + Agent 内置工具（默认关闭）+ MCP 工具（默认关闭）
    tool_sources: list[Any] = [manager]
    agent_toolset: AgentToolset | None = None
    if config.agent.enabled:
        agent_toolset = AgentToolset(config.agent)
        agent.attach_agent_toolset(agent_toolset)
        tool_sources.append(agent_toolset)
    mcp_manager: MCPManager | None = None
    if config.mcp.enabled:
        mcp_manager = MCPManager(config.mcp)
        await mcp_manager.start()
        tool_sources.append(mcp_manager)
    agent.attach_tool_router(ToolRouter(tool_sources))
    plugins = manager.legacy_plugins()

    webui_server: uvicorn.Server | None = None
    webui_task: asyncio.Task[None] | None = None
    if config.webui.enabled:
        webui_app = create_webui_app(
            agent,
            config,
            plugins=plugins,
            adapters=adapters,
            config_path=args.config,
            plugin_manager=manager,
        )
        uv_config = uvicorn.Config(
            webui_app, host=config.webui.host, port=config.webui.port, log_level="info"
        )
        webui_server = uvicorn.Server(uv_config)
        # 信号处理统一由 run_start 管理，避免 uvicorn 覆盖本处的 SIGINT/SIGTERM
        webui_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

    print(f"忆梦 v{__version__} | provider={config.llm.provider} model={config.llm.model}")
    if config.memory.enabled:
        print(f"长期记忆: 已启用（embedder={config.memory.embedder}）")
    else:
        print("长期记忆: 未启用")
    if not (config.adapters.qq_official.enabled or config.adapters.qq_onebot.enabled):
        print("未启用任何平台 adapter（qq_official / qq_onebot），仅运行大脑心跳。")
        print("提示：在 edream.toml 的 [adapters.qq_official] 或 [adapters.qq_onebot] 中配置 enabled = true")
    loaded = [item for item in manager.list_plugins() if item["loaded"]]
    failed = [item for item in manager.list_plugins() if item["error"]]
    print(
        f"插件: 已加载 {len(loaded)} 个"
        f"（指令 {sum(i['counts']['commands'] for i in loaded)}"
        f" / 工具 {sum(i['counts']['tools'] for i in loaded)}"
        f" / 定时 {sum(i['counts']['schedules'] for i in loaded)}）"
        f"，目录 {manager.plugins_dir}",
        flush=True,
    )
    for item in failed:
        print(f"  插件 {item['name']} 加载失败: {item['error']}", flush=True)
    if agent_toolset is not None:
        print(
            f"Agent 文档助手: 已启用（工作区 {agent_toolset.workspace.root}，"
            f"写入{'允许' if config.agent.allow_write else '禁止'}）"
        )
    else:
        print("Agent 文档助手: 未启用（在 edream.toml 的 [agent] 中设置 enabled = true）")
    if mcp_manager is not None:
        for state in mcp_manager.status():
            detail = f"，工具 {state['tools']} 个" if state["connected"] else ""
            failure = f"  ⚠ {state['error']}" if state["error"] else ""
            print(
                f"MCP: {state['name']} [{state['transport']}] "
                f"{'已连接' if state['connected'] else '未连接'}{detail}{failure}",
                flush=True,
            )
    else:
        print("MCP: 未启用（在 edream.toml 的 [mcp] 中设置 enabled = true）")
    if config.webui.enabled:
        print(f"WebUI: http://{config.webui.host}:{config.webui.port}/webui（API 挂在 /api）")

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def request_shutdown() -> None:
        stop_event.set()

    # Ctrl+C / SIGTERM 优雅退出；Windows 无 add_signal_handler 时走 KeyboardInterrupt 兜底
    for sig in (signal.SIGINT, signal.SIGTERM):
        if hasattr(loop, "add_signal_handler"):
            try:
                loop.add_signal_handler(sig, request_shutdown)
            except NotImplementedError:
                pass

    await agent.start()
    await supervisor.start_all()
    await manager.start()
    if webui_server is not None:
        webui_task = asyncio.create_task(webui_server.serve())

    exit_code = 0
    try:
        await stop_event.wait()
        print("\n正在关闭忆梦...")
    except KeyboardInterrupt:
        print("\n正在关闭忆梦...")
    finally:
        if webui_server is not None:
            webui_server.should_exit = True
        if webui_task is not None:
            try:
                await webui_task
            except Exception:  # noqa: BLE001 — 退出阶段逐个清理
                logger.exception("WebUI 服务停止异常")
        await manager.stop()
        if mcp_manager is not None:
            await mcp_manager.stop()
        await supervisor.stop_all()
        await agent.stop()
        await provider.close()
        profiles.close()
        persona_store.close()
    return exit_code
