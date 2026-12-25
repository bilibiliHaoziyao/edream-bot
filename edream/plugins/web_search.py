"""内置搜索插件：把 web_search / web_fetch 接到工具接口上。

- ``web_search`` 只在用户配置了搜索后端（``search.backend`` 不是 off）时注册；
- ``web_fetch`` 在 ``search.fetch_enabled`` 打开时注册，抓取公开网页正文（带 SSRF 防护）。
搜索后端与密钥都在配置里，改完即时生效（插件会随配置热更重载）。
"""

from __future__ import annotations

from typing import Any

from edream.config.loader import SearchConfig
from edream.search import SearchError, fetch_page, format_hits, search_web

MANIFEST: dict[str, Any] = {
    "name": "web_search",
    "version": "0.1.0",
    "description": "联网搜索与网页抓取（web_search / web_fetch）",
    "author": "MuHan Studio",
    "api_version": 1,
    "permissions": ["tools", "network"],
}

_SEARCH_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "搜索关键词，尽量具体"},
        "count": {
            "type": "integer",
            "description": "返回条数（可选，默认按配置，最多 50）",
        },
    },
    "required": ["query"],
}

_FETCH_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "url": {"type": "string", "description": "要读取的网页地址（http/https）"},
    },
    "required": ["url"],
}


def _deepseek_key(config: Any) -> str:
    """DeepSeek 搜索后端未单独填密钥时，复用当前 DeepSeek 模型服务的密钥。"""
    try:
        current = config.llm.active_provider()
    except Exception:  # noqa: BLE001 — 读不到当前服务按无密钥处理
        return ""
    if current.api_key and "deepseek" in (current.base_url or "").lower():
        return current.api_key
    return ""


def setup(ctx: Any) -> Any:
    config: SearchConfig = ctx.config.search

    async def _web_search(args: dict[str, Any], event: Any) -> str:
        query = str(args.get("query") or "").strip()
        if not query:
            return "搜索关键词不能为空。"
        raw_count = args.get("count")
        count = raw_count if isinstance(raw_count, int) and not isinstance(raw_count, bool) else None
        try:
            hits = await search_web(
                ctx.config.search, query, count=count, deepseek_key=_deepseek_key(ctx.config)
            )
        except SearchError as exc:
            return str(exc)
        except Exception as exc:  # noqa: BLE001 — 搜索失败回喂模型，不挂住决策
            ctx.logger.exception("web_search 执行异常")
            return f"搜索失败（{type(exc).__name__}）"
        max_chars = max(500, ctx.config.core.max_tool_output_chars or 4000)
        return format_hits(query, hits, max_chars=min(max_chars, 8000))

    async def _web_fetch(args: dict[str, Any], event: Any) -> str:
        url = str(args.get("url") or "").strip()
        if not url:
            return "网页链接不能为空。"
        try:
            return await fetch_page(
                url,
                timeout=ctx.config.search.fetch_timeout,
                max_chars=ctx.config.search.max_fetch_chars,
            )
        except SearchError as exc:
            return str(exc)
        except Exception as exc:  # noqa: BLE001 — 抓取失败回喂模型，不挂住决策
            ctx.logger.exception("web_fetch 执行异常")
            return f"网页抓取失败（{type(exc).__name__}）"

    if config.backend != "off":
        ctx.register_tool(
            "web_search",
            _web_search,
            description=(
                "联网搜索最新信息。返回标题、链接与摘要；需要细节时再用 web_fetch 打开网页看正文。"
            ),
            parameters=_SEARCH_PARAMETERS,
        )
    if config.fetch_enabled:
        ctx.register_tool(
            "web_fetch",
            _web_fetch,
            description="抓取一个公开网页并提取标题与正文（限制长度，不能访问内网地址）。",
            parameters=_FETCH_PARAMETERS,
        )
    return None
