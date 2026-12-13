"""测试用 MCP server（stdio）：一个回显工具 + 一个会报错的工具。"""

from __future__ import annotations

try:  # mcp v2
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # mcp v1
    from mcp.server.fastmcp import FastMCP as _Server

server = _Server("echo")


@server.tool()
def echo(text: str) -> str:
    """把传入的文字原样回显。"""
    return f"echo: {text}"


@server.tool()
def explode() -> str:
    """总是抛异常，用于验证错误回喂。"""
    raise RuntimeError("故意炸掉")


if __name__ == "__main__":
    server.run()
