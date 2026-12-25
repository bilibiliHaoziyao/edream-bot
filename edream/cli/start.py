"""edream start：启动所有启用的 adapter、大脑心跳、反思任务与 WebUI，优雅退出。"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import logging
import os
import signal
from datetime import datetime
from pathlib import Path
from typing import Any

import uvicorn

from edream import __version__
from edream.adapters import AdapterSupervisor, default_registry
from edream.adapters.webhook import EmbeddedServer
from edream.agent_tools import AgentToolset
from edream.config import AppConfig
from edream.core.agent import AgentCore
from edream.core.alerts import AdapterOfflineMonitor
from edream.core.ops import restart_due
from edream.core.runtime import RESTART_EXIT_CODE, RuntimeControl
from edream.core.tool_router import ToolRouter
from edream.llm import create_router
from edream.mcp import MCPManager
from edream.memory.persona import PersonaStore
from edream.memory.profile import UserProfileStore
from edream.plugins import PluginHost, PluginManager, default_plugins_dir
from edream.plugins import builtin as builtin_plugins
from edream.plugins import system as system_plugins
from edream.plugins import web_search as web_search_plugins
from edream.plugins.feed_video import BilibiliClient, FeedDedupStore, FeedVideoPlugin
from edream.webui_api import create_webui_app

logger = logging.getLogger("edream.cli")

# 优雅停机信号文件：启动器（Windows 上没有控制台，发不了信号）写入这个文件，
# 核心轮询到它就走正常停机流程。
SHUTDOWN_FILE_ENV = "EDREAM_SHUTDOWN_FILE"
_SHUTDOWN_POLL_SECONDS = 0.5


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return host.strip().lower() in ("localhost", "localhost.localdomain")


def webui_exposure_problem(config: AppConfig) -> str:
    """非回环监听且没有令牌时返回原因；安全时返回空串。"""
    if not config.webui.enabled:
        return ""
    if _is_loopback(config.webui.host) or config.webui.token.strip():
        return ""
    return (
        f"webui.host={config.webui.host} 不是本机回环地址，但 webui.token 为空："
        "任何人都能读写配置（含 API Key）并驱动 Agent。请先配置 webui.token，或把 host 改回 127.0.0.1"
    )


async def _watch_shutdown_file(path: Path, on_shutdown: Any) -> None:
    """轮询停机信号文件；出现即触发优雅退出并删掉它。"""
    while True:
        await asyncio.sleep(_SHUTDOWN_POLL_SECONDS)
        try:
            if path.exists():
                path.unlink(missing_ok=True)
                on_shutdown()
                return
        except OSError:
            logger.warning("停机信号文件不可访问: %s", path)


async def _watch_restart_signal(control: RuntimeControl, stop_event: asyncio.Event) -> None:
    """等 /restart 或定时重启的信号：收到即设停机事件，让主循环走完整清理流程。"""
    await control.restart_event.wait()
    stop_event.set()


async def _watch_restart_schedule(
    config: AppConfig, control: RuntimeControl, started_at: datetime
) -> None:
    """定时重启：每 20 秒检查一次是否到了间隔 / 每日时刻；配置热更后自动按新值判断。"""
    last_triggered: datetime | None = None
    while True:
        await asyncio.sleep(20)
        if not config.ops.restart_enabled:
            continue
        now = datetime.now()
        if restart_due(
            now,
            started_at=started_at,
            last_triggered=last_triggered,
            interval_hours=config.ops.restart_interval_hours,
            at=config.ops.restart_at,
        ):
            last_triggered = now
            logger.info("定时重启已触发（间隔 %s 小时 / 每日 %s）", config.ops.restart_interval_hours, config.ops.restart_at or "未设置")
            control.request_restart()
            return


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
    # 路由器：面板切换模型服务时热替换，不用重启
    provider = create_router(config.llm)
    profiles = UserProfileStore(config.memory.db_path)
    persona_store = PersonaStore(config.memory.db_path)
    agent = AgentCore(config=config, llm=provider, profiles=profiles, persona_store=persona_store)
    adapter_registry = default_registry()
    supervisor = AdapterSupervisor(config, agent, adapter_registry)
    agent.attach_adapter_supervisor(supervisor)
    # 下线提醒：轮询实例的可连接状态，掉线时给管理员发邮件（未启用时只空转）
    offline_monitor = AdapterOfflineMonitor(supervisor, config)
    adapters = supervisor.adapters  # 活列表：配置热更后原地增删，WebUI 状态读它

    host = PluginHost(
        agent=agent,
        config=config,
        profiles=profiles,
        plugins_dir=default_plugins_dir(args.config),
        config_path=args.config,
        adapter_registry=adapter_registry,
    )
    manager = PluginManager(host, host.plugins_dir)
    # 运行控制：/restart、/shutdown 与定时重启共用的信号面，由本函数主循环收口
    control = RuntimeControl()
    host.runtime = control
    agent.runtime_control = control
    manager.register_builtin(builtin_plugins.MANIFEST, builtin_plugins.setup)
    # 系统指令的指令名可让位：用户插件同名时优先，用户插件不会因此加载失败
    manager.register_builtin(system_plugins.MANIFEST, system_plugins.setup, yield_commands=True)
    # 联网搜索与网页抓取：web_search 仅在配置了搜索后端时注册，web_fetch 跟随 fetch_enabled
    manager.register_builtin(web_search_plugins.MANIFEST, web_search_plugins.setup)
    await manager.load_all()

    # 工具来源：插件工具 + Agent 内置工具（默认关闭）+ MCP 工具（默认关闭）
    # 插件管理器要先挂给 AgentCore：指令与 message/reply 钩子由心跳路径驱动，
    # 只挂工具路由的话 /指令 与钩子在真实运行里完全不会执行。
    agent.attach_plugin_manager(manager)
    tool_sources: list[Any] = [manager]
    agent_toolset: AgentToolset | None = None
    if config.agent.enabled:
        agent_toolset = AgentToolset(config.agent)
        agent.attach_agent_toolset(agent_toolset)
        tool_sources.append(agent_toolset)
    mcp_manager: MCPManager | None = None
    if config.mcp.enabled:
        mcp_manager = MCPManager(config.mcp)
        tool_sources.append(mcp_manager)
    agent.attach_tool_router(ToolRouter(tool_sources))
    plugins = manager.legacy_plugins()

    webui_server: uvicorn.Server | None = None
    webui_task: asyncio.Task[None] | None = None
    exposure_problem = webui_exposure_problem(config)
    if exposure_problem:
        print(f"WebUI: 已拒绝启动 —— {exposure_problem}", flush=True)
        logger.error("WebUI 已拒绝启动: %s", exposure_problem)
    elif config.webui.enabled:
        webui_app = create_webui_app(
            agent,
            config,
            plugins=plugins,
            adapters=adapters,
            config_path=args.config,
            plugin_manager=manager,
            adapter_supervisor=supervisor,
        )
        uv_config = uvicorn.Config(
            webui_app, host=config.webui.host, port=config.webui.port, log_level="info"
        )
        # 信号处理统一由 run_start 管理：内嵌服务不抢 SIGINT / SIGTERM
        webui_server = EmbeddedServer(uv_config)

    current = config.llm.active_provider()
    print(f"忆梦 v{__version__} | 模型服务={current.type} model={current.model or '（未选）'}")
    if config.memory.enabled:
        print(f"长期记忆: 已启用（embedder={config.memory.embedder}）")
    else:
        print("长期记忆: 未启用")
    enabled_instances = [item for item in config.adapters.instances if item.enabled]
    if not enabled_instances:
        print("未添加任何平台接入，仅运行大脑心跳。")
        print("提示：在管理面板「设置 → 平台接入」里添加平台，或在 edream.toml 的 adapters.instances 中配置")
    else:
        print("平台接入: " + "、".join(f"{item.id}（{item.type}）" for item in enabled_instances))
    if config.alerts.enabled:
        print(
            f"下线提醒: 已启用（{len(config.alerts.emails)} 个收件邮箱，"
            f"掉线持续 {config.alerts.grace_seconds:g} 秒后邮件通知）"
        )
    else:
        print("下线提醒: 未启用（在管理面板「设置 → 下线提醒」里配置）")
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
    if webui_server is not None:
        print(f"WebUI: http://{config.webui.host}:{config.webui.port}/webui（API 挂在 /api）")

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    started_at = datetime.now()

    def request_shutdown() -> None:
        stop_event.set()

    def request_restart() -> None:
        # 重启：设停机事件让主循环走完整清理，再以重启退出码离开，由外层拉起
        control.request_restart()
        stop_event.set()

    # Ctrl+C / SIGTERM 优雅退出；Windows 无 add_signal_handler 时走 KeyboardInterrupt 兜底
    for sig in (signal.SIGINT, signal.SIGTERM):
        if hasattr(loop, "add_signal_handler"):
            try:
                loop.add_signal_handler(sig, request_shutdown)
            except NotImplementedError:
                pass

    shutdown_file = os.environ.get(SHUTDOWN_FILE_ENV, "").strip()
    watcher_task: asyncio.Task[None] | None = None
    if shutdown_file:
        watcher_task = asyncio.create_task(
            _watch_shutdown_file(Path(shutdown_file), request_shutdown)
        )
    restart_watcher = asyncio.create_task(_watch_restart_signal(control, stop_event))
    schedule_watcher = asyncio.create_task(
        _watch_restart_schedule(config, control, started_at)
    )

    exit_code = 0
    try:
        # 启动阶段也放进 try：中途失败同样要走到 finally 清理已拉起的组件
        await agent.start()
        await supervisor.start_all()
        await offline_monitor.start()
        await manager.start()
        # MCP 连接放在 try 里：连不上时也要走到 finally，把已拉起的组件清理干净
        if mcp_manager is not None:
            await mcp_manager.start()
        stop_waiter = asyncio.ensure_future(stop_event.wait())
        try:
            if webui_server is None:
                await stop_waiter
                print("\n正在关闭忆梦...")
            else:
                webui_task = asyncio.create_task(webui_server.serve())
                done, _pending = await asyncio.wait(
                    {stop_waiter, webui_task}, return_when=asyncio.FIRST_COMPLETED
                )
                if webui_task in done:
                    # WebUI 自己结束了（端口被占用等）：不能傻等停机信号，否则进程挂死
                    stop_waiter.cancel()
                    exit_code = 1
                    reason = "服务已停止"
                    if not webui_task.cancelled():
                        error = webui_task.exception()
                        if error is not None:
                            reason = str(error) or type(error).__name__
                    print(
                        f"\nWebUI 已停止运行（{reason}）：端口 {config.webui.port} 可能被占用",
                        flush=True,
                    )
                else:
                    print("\n正在关闭忆梦...")
        finally:
            stop_waiter.cancel()
    except KeyboardInterrupt:
        print("\n正在关闭忆梦...")
    finally:
        # 先停提醒：服务收尾时实例会被正常停掉，不能被当成掉线
        await offline_monitor.stop()
        for task in (watcher_task, restart_watcher, schedule_watcher):
            if task is not None:
                task.cancel()
        if webui_server is not None:
            webui_server.should_exit = True
        if webui_task is not None:
            try:
                await webui_task
            except asyncio.CancelledError:
                raise
            except BaseException as exc:  # noqa: BLE001 — 含 uvicorn 的 SystemExit：吞掉，否则后面的清理全被跳过
                logger.error("WebUI 服务异常停止: %s", exc)
        await manager.stop()
        if mcp_manager is not None:
            await mcp_manager.stop()
        await supervisor.stop_all()
        await agent.stop()
        await provider.close()
        profiles.close()
        persona_store.close()
        if agent.memory is not None:
            agent.memory.close()
    if control.restart_requested:
        # 重启：外层（启动器）看到重启退出码会把服务重新拉起来
        print("正在重启忆梦（退出码 %d）..." % RESTART_EXIT_CODE, flush=True)
        return RESTART_EXIT_CODE
    return exit_code
