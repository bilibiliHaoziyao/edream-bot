"""MCP 客户端：配置校验、真实 stdio server 的工具发现与调用、失败隔离。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from edream.config.loader import MCPConfig, MCPServerConfig
from edream.core.tool_router import ToolRouter
from edream.llm.base import ToolCall
from edream.mcp import MCPManager

SERVER_SCRIPT = str(Path(__file__).parent / "fixtures" / "mcp_echo_server.py")
mcp_sdk = pytest.importorskip("mcp", reason="MCP 测试需要可选依赖 mcp")


def stdio_server(name: str = "echo", **overrides) -> MCPServerConfig:
    return MCPServerConfig(
        name=name,
        transport="stdio",
        command=sys.executable,
        args=[SERVER_SCRIPT],
        timeout=30.0,
        **overrides,
    )


# ---------- 配置校验 ----------

def test_mcp_disabled_by_default():
    assert MCPConfig().enabled is False
    assert MCPConfig().servers == []


def test_server_config_validation():
    stdio_server().validate()
    with pytest.raises(ValueError, match="name"):
        stdio_server(name="bad name").validate()
    with pytest.raises(ValueError, match="command"):
        MCPServerConfig(name="x", transport="stdio").validate()
    with pytest.raises(ValueError, match="url"):
        MCPServerConfig(name="x", transport="sse").validate()
    with pytest.raises(ValueError, match="transport"):
        MCPServerConfig(name="x", transport="carrier-pigeon", command="a").validate()


def test_duplicate_server_names_rejected():
    config = MCPConfig(enabled=True, servers=[stdio_server(), stdio_server()])
    with pytest.raises(ValueError, match="重复"):
        config.validate()


def test_config_roundtrips_through_toml():
    import dataclasses
    import tomllib

    from edream.config import AppConfig, dump_config_toml

    raw = {
        "mcp": {
            "enabled": True,
            "servers": [
                {
                    "name": "echo",
                    "transport": "stdio",
                    "command": "python",
                    "args": ["-m", "server"],
                    "env": {"TOKEN": "x"},
                },
                {"name": "remote", "transport": "sse", "url": "https://example.com/sse"},
            ],
        }
    }
    config = AppConfig.from_dict(raw)
    config.validate()
    data = tomllib.loads(dump_config_toml(dataclasses.asdict(config)))
    again = AppConfig.from_dict(data)
    assert [server.name for server in again.mcp.servers] == ["echo", "remote"]
    assert again.mcp.servers[0].args == ["-m", "server"]
    assert again.mcp.servers[0].env == {"TOKEN": "x"}
    assert again.mcp.servers[1].url == "https://example.com/sse"


# ---------- 真实 stdio server ----------

async def test_stdio_server_tools_are_discovered_and_called():
    manager = MCPManager(MCPConfig(enabled=True, servers=[stdio_server()]))
    await manager.start()
    try:
        schemas = manager.tool_schemas()
        names = [schema["function"]["name"] for schema in schemas]
        assert "mcp_echo_echo" in names
        assert "mcp_echo_explode" in names
        echo_schema = next(s for s in schemas if s["function"]["name"] == "mcp_echo_echo")
        assert echo_schema["function"]["parameters"]["properties"]["text"]["type"] == "string"
        assert "回显" in echo_schema["function"]["description"]

        result = await manager.run_tool_call(
            ToolCall(id="1", name="mcp_echo_echo", arguments={"text": "你好"}), None
        )
        assert result == "echo: 你好"

        failed = await manager.run_tool_call(
            ToolCall(id="2", name="mcp_echo_explode", arguments={}), None
        )
        # server 侧异常由 SDK 转成 is_error 结果，细节不一定透传，但必须明确告诉模型失败了
        assert "返回错误" in failed and "explode" in failed

        assert await manager.run_tool_call(ToolCall("3", "ghost", {}), None) == (
            "工具 ghost 不存在或已停用"
        )

        state = manager.status()[0]
        assert state["connected"] is True
        assert state["tools"] == 2
        assert state["error"] == ""
    finally:
        await manager.stop()


async def test_router_merges_mcp_tools_with_other_sources():
    manager = MCPManager(MCPConfig(enabled=True, servers=[stdio_server()]))
    await manager.start()
    try:
        router = ToolRouter([manager])
        assert "mcp_echo_echo" in [s["function"]["name"] for s in router.tool_schemas()]
        output = await router.run_tool_call(
            ToolCall(id="1", name="mcp_echo_echo", arguments={"text": "x"}), None
        )
        assert output == "echo: x"
    finally:
        await manager.stop()


async def test_broken_server_is_isolated():
    bad = MCPServerConfig(name="bad", transport="stdio", command="definitely-not-a-command", timeout=5.0)
    manager = MCPManager(MCPConfig(enabled=True, servers=[bad, stdio_server()]))
    await manager.start()
    try:
        states = {item["name"]: item for item in manager.status()}
        assert states["bad"]["connected"] is False
        assert states["bad"]["error"]
        assert states["echo"]["connected"] is True  # 其余 server 照常可用
    finally:
        await manager.stop()


async def test_disabled_server_not_started():
    manager = MCPManager(MCPConfig(enabled=True, servers=[stdio_server(enabled=False)]))
    await manager.start()
    try:
        assert manager.tool_schemas() == []
        assert manager.status()[0]["connected"] is False
    finally:
        await manager.stop()


async def test_tool_names_are_sanitized_and_unique():
    from edream.mcp.manager import _expose_name

    taken: set[str] = set()
    assert _expose_name("srv", "some tool!", taken) == "mcp_srv_some_tool_"
    assert _expose_name("srv", "some tool!", taken) == "mcp_srv_some_tool__2"
    long_name = _expose_name("s" * 30, "t" * 60, taken)
    assert len(long_name) == 64
