"""MCP 客户端：连接配置里的 server，把它们的工具暴露给模型。

只做客户端，不实现 server。SDK 是可选依赖（``pip install "edream[mcp]"``），
没装时 start() 记一条错误日志后返回，不影响其余功能。

注意：``start()`` 与 ``stop()`` 必须在同一个任务里调用——底层 stdio / SSE
连接由 anyio 任务组托管，跨任务关闭会报 cancel scope 错误。
"""

from __future__ import annotations

import asyncio
import copy
import importlib
import logging
import os
import re
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

from edream.async_utils import run_with_timeout
from edream.config.loader import MCPConfig, MCPServerConfig

logger = logging.getLogger("edream.mcp")

_INSTALL_HINT = 'pip install "edream[mcp]"'
_NAME_SAFE_RE = re.compile(r"[^A-Za-z0-9_-]")
_MAX_TOOL_NAME = 64
_MAX_TOOLS = 200
# SDK 缺失时的兜底白名单：子进程只拿运行必需的环境变量，宿主的 API Key / token 不外泄
_MINIMAL_ENV_KEYS = (
    "PATH",
    "HOME",
    "USERPROFILE",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "LANG",
    "PYTHONIOENCODING",
)


def _stdio_env(extra: dict[str, str] | None) -> dict[str, str]:
    """MCP 子进程环境：SDK 的最小继承白名单 + 配置里显式写的 env。"""
    try:
        from mcp.client.stdio import get_default_environment

        base = dict(get_default_environment())
    except Exception:  # noqa: BLE001 — SDK 不可用时退到本地白名单
        base = {key: os.environ[key] for key in _MINIMAL_ENV_KEYS if key in os.environ}
    return {**base, **(extra or {})}


class MCPError(Exception):
    """MCP 连接或调用失败。"""


@dataclass
class _Connection:
    config: MCPServerConfig
    session: Any
    tools: dict[str, str] = field(default_factory=dict)  # 暴露名 -> server 里的原名


def _sdk() -> dict[str, Any]:
    """按需导入 SDK；兼容 v1 / v2 的命名差异。"""
    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
    except ImportError as exc:  # pragma: no cover — 取决于运行环境
        raise MCPError(f"缺少依赖 mcp（{exc}）；请先执行 {_INSTALL_HINT} 后重启服务") from exc
    return {
        "ClientSession": ClientSession,
        "StdioServerParameters": StdioServerParameters,
        "stdio_client": stdio_client,
    }


def _tool_schema(tool: Any) -> dict[str, Any]:
    schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None)
    return dict(schema) if isinstance(schema, dict) else {"type": "object", "properties": {}}


def _result_text(result: Any) -> str:
    blocks = getattr(result, "content", None) or []
    parts: list[str] = []
    for block in blocks:
        text = getattr(block, "text", None)
        parts.append(text if isinstance(text, str) else str(block))
    if parts:
        return "\n".join(parts)
    # MCP SDK 不同版本字段名不同：structured_content（snake）与 structuredContent（camel）
    structured = getattr(result, "structured_content", None)
    if structured is None:
        structured = getattr(result, "structuredContent", None)
    return "" if structured is None else str(structured)


def _expose_name(server: str, tool: str, taken: set[str]) -> str:
    base = _NAME_SAFE_RE.sub("_", f"mcp_{server}_{tool}")[:_MAX_TOOL_NAME]
    name = base
    index = 2
    while name in taken:
        suffix = f"_{index}"
        name = f"{base[: _MAX_TOOL_NAME - len(suffix)]}{suffix}"
        index += 1
    taken.add(name)
    return name


class MCPManager:
    """管理全部 MCP server 连接；与插件工具同一份契约（tool_schemas / run_tool_call）。"""

    name = "mcp"

    def __init__(self, config: MCPConfig) -> None:
        self._config = config
        self._stack = AsyncExitStack()
        self._connections: dict[str, _Connection] = {}
        self._errors: dict[str, str] = {}
        self._tool_index: dict[str, tuple[str, str]] = {}  # 暴露名 -> (server, 原名)
        self._descriptions: dict[str, tuple[str, dict[str, Any]]] = {}
        self._sdk: dict[str, Any] = {}
        self._started = False

    @property
    def tool_timeout(self) -> float:
        return self._config.tool_timeout

    # ---------- 生命周期 ----------

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        try:
            self._sdk = _sdk()
        except MCPError as exc:
            logger.error("%s", exc)
            self._errors["*"] = str(exc)
            return
        await self._stack.__aenter__()
        for server in self._config.servers:
            if not server.enabled:
                continue
            try:
                await self._connect(server)
            except Exception as exc:  # noqa: BLE001 — 单个 server 失败不影响其余
                self._errors[server.name] = str(exc) or type(exc).__name__
                logger.exception("MCP server %s 连接失败", server.name)

    async def _connect(self, server: MCPServerConfig) -> None:
        # 每个 server 用独立的退出栈：连接失败时整体回滚，transport 不会挂到 stop()
        stack = AsyncExitStack()
        try:
            await stack.__aenter__()
            read, write = await self._open_transport(server, stack)
            session = self._sdk["ClientSession"](read, write)
            session = await stack.enter_async_context(session)
            await run_with_timeout(session.initialize(), timeout=server.timeout)
            listed = await run_with_timeout(session.list_tools(), timeout=server.timeout)
        except BaseException:
            try:
                await stack.aclose()
            except Exception:  # noqa: BLE001 — 回滚失败只记日志
                logger.exception("回滚 MCP server %s 连接失败", server.name)
            raise
        connection = _Connection(config=server, session=session)
        taken = set(self._tool_index)
        new_tools: dict[str, str] = {}
        new_index: dict[str, tuple[str, str]] = {}
        new_descriptions: dict[str, tuple[str, dict[str, Any]]] = {}
        for tool in listed.tools:
            if len(self._tool_index) + len(new_index) >= _MAX_TOOLS:
                logger.warning("MCP 工具总数已达上限 %d，忽略 %s 的其余工具", _MAX_TOOLS, server.name)
                break
            exposed = _expose_name(server.name, tool.name, taken)
            new_tools[exposed] = tool.name
            new_index[exposed] = (server.name, tool.name)
            new_descriptions[exposed] = (
                getattr(tool, "description", "") or "",
                _tool_schema(tool),
            )
        # 全部成功后再提交：连接交给全局栈托管，工具表一次性写入，不留半截状态
        await self._stack.enter_async_context(stack)
        connection.tools.update(new_tools)
        self._tool_index.update(new_index)
        self._descriptions.update(new_descriptions)
        self._connections[server.name] = connection
        logger.info("MCP server %s 已连接，提供 %d 个工具", server.name, len(connection.tools))

    async def _open_transport(self, server: MCPServerConfig, stack: AsyncExitStack) -> tuple[Any, Any]:
        if server.transport == "stdio":
            env = _stdio_env(server.env)
            params = self._sdk["StdioServerParameters"](
                command=server.command, args=list(server.args), env=env
            )
            streams = await stack.enter_async_context(self._sdk["stdio_client"](params))
            return streams[0], streams[1]
        if server.transport == "sse":
            sse_client = importlib.import_module("mcp.client.sse").sse_client
            streams = await stack.enter_async_context(
                sse_client(server.url, timeout=server.timeout)
            )
            return streams[0], streams[1]
        module = importlib.import_module("mcp.client.streamable_http")
        client = getattr(module, "streamable_http_client", None) or getattr(
            module, "streamablehttp_client"
        )
        streams = await stack.enter_async_context(client(server.url))
        return streams[0], streams[1]

    async def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        try:
            await self._stack.aclose()
        except Exception:  # noqa: BLE001 — 退出阶段清理失败只记日志
            logger.exception("关闭 MCP 连接失败")
        finally:
            self._connections.clear()
            self._tool_index.clear()
            self._descriptions.clear()
            self._errors.clear()  # 上一次启动的错误不能带到下一次：已连上的 server 不该还显示旧错误

    # ---------- 工具契约 ----------

    def tool_schemas(self) -> list[dict[str, Any]]:
        schemas: list[dict[str, Any]] = []
        for name, (server, _original) in list(self._tool_index.items())[:_MAX_TOOLS]:
            description, parameters = self._descriptions[name]
            schemas.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": description or f"MCP 工具（{server}）",
                        # 深拷贝：调用方改写 schema 不能污染缓存
                        "parameters": copy.deepcopy(parameters),
                    },
                }
            )
        return schemas

    async def run_tool_call(self, call: Any, event: Any = None) -> str:
        target = self._tool_index.get(call.name)
        if target is None:
            return f"工具 {call.name} 不存在或已停用"
        server_name, original = target
        connection = self._connections.get(server_name)
        if connection is None:
            return f"MCP server {server_name} 未连接"
        arguments = call.arguments if isinstance(call.arguments, dict) else {}
        try:
            result = await run_with_timeout(
                connection.session.call_tool(original, arguments),
                timeout=self._config.tool_timeout,
            )
        except asyncio.TimeoutError:
            return f"MCP 工具 {call.name} 执行超时"
        except Exception as exc:  # noqa: BLE001 — 失败信息回喂模型
            logger.exception("MCP 工具 %s 调用失败", call.name)
            return f"MCP 工具 {call.name} 执行失败（{type(exc).__name__}）"
        text = _result_text(result)
        if getattr(result, "is_error", False) or getattr(result, "isError", False):
            return f"MCP 工具 {call.name} 返回错误: {text or '（无详情）'}"
        return text or "（工具没有返回内容）"

    # ---------- 展示 ----------

    def status(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for server in self._config.servers:
            connection = self._connections.get(server.name)
            items.append(
                {
                    "name": server.name,
                    "transport": server.transport,
                    "enabled": server.enabled,
                    "connected": connection is not None,
                    "tools": len(connection.tools) if connection else 0,
                    "error": self._errors.get(server.name, ""),
                }
            )
        global_error = self._errors.get("*", "")
        if global_error:  # SDK 缺失这类全局错误也要透出，否则页面/日志看不出为什么连不上
            items.append(
                {
                    "name": "*",
                    "transport": "",
                    "enabled": False,
                    "connected": False,
                    "tools": 0,
                    "error": global_error,
                }
            )
        return items
