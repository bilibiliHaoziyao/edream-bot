"""阶段一：联网搜索 / 网页抓取 / 默认人设迁移 / 工具循环回归。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from edream import search as search_module
from edream.config import AppConfig, MemoryConfig, SearchConfig
from edream.config.persona_default import (
    DEFAULT_PERSONA_PROMPT,
    is_legacy_default_persona,
    migrate_persona_prompt,
)
from edream.core import AgentCore
from edream.core.tool_router import ToolRouter
from edream.llm import MockProvider, ToolCall
from edream.plugins import PluginHost, PluginManager
from edream.plugins import web_search as web_search_plugin
from edream.search import SearchError, SearchHit, fetch_page, format_hits, search_web
from edream.webui_api import create_webui_app

LEGACY = (Path(__file__).parent / "fixtures" / "legacy_persona.txt").read_text(encoding="utf-8")


def _patch_client(monkeypatch, handler) -> None:
    """把 search 模块里的 httpx.AsyncClient 换成带 MockTransport 的客户端。"""
    real = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(search_module.httpx, "AsyncClient", factory)


# ---------- 搜索后端 ----------


async def test_bocha_backend_parses_web_pages(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "data": {
                    "webPages": {
                        "value": [
                            {"name": "标题一", "url": "https://example.com/1", "summary": "摘要一"},
                            {"name": "缺链接", "summary": "应被跳过"},
                        ]
                    }
                }
            },
        )

    _patch_client(monkeypatch, handler)
    config = SearchConfig(backend="bocha", api_key="sk-bocha", max_results=3)
    hits = await search_web(config, "测试 关键词")
    assert [hit.title for hit in hits] == ["标题一"]
    assert seen["url"] == "https://api.bocha.cn/v1/web-search"
    assert seen["auth"] == "Bearer sk-bocha"
    assert seen["body"]["query"] == "测试 关键词"
    assert seen["body"]["count"] == 3


async def test_tavily_backend_parses_results(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.tavily.com/search"
        assert request.headers.get("authorization") == "Bearer sk-tavily"
        return httpx.Response(
            200,
            json={"results": [{"title": "T", "url": "https://example.com/t", "content": "摘要"}]},
        )

    _patch_client(monkeypatch, handler)
    hits = await search_web(SearchConfig(backend="tavily", api_key="sk-tavily"), "tavily 测试")
    assert hits[0].title == "T" and hits[0].snippet == "摘要"


async def test_deepseek_backend_reuses_provider_key(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json={"results": [{"title": "D", "url": "https://example.com/d", "summary": "总结"}]},
        )

    _patch_client(monkeypatch, handler)
    config = SearchConfig(backend="deepseek")
    with pytest.raises(SearchError, match="密钥"):
        await search_web(config, "x")
    hits = await search_web(config, "deepseek 测试", deepseek_key="sk-from-model")
    assert seen["url"] == "https://api.deepseek.com/v1/tools/search"
    assert seen["auth"] == "Bearer sk-from-model"
    assert hits[0].title == "D"


async def test_custom_backend_uses_field_mapping(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"data": {"items": [{"name": "C", "link": "https://example.com/c", "desc": "说明"}]}},
        )

    _patch_client(monkeypatch, handler)
    config = SearchConfig(
        backend="custom",
        base_url="https://search.example.com",
        path="/v1/search",
        api_key="sk-custom",
        auth_header="X-API-Key",
        auth_prefix="",
        extra_headers="X-Trace: {api_key}",
        query_field="q",
        count_field="n",
        results_path="data.items",
        title_field="name",
        url_field="link",
        snippet_field="desc",
    )
    config.validate()
    hits = await search_web(config, "自定义查询")
    assert seen["url"] == "https://search.example.com/v1/search"
    assert seen["headers"]["x-api-key"] == "sk-custom"
    assert seen["headers"]["x-trace"] == "sk-custom"
    assert seen["body"] == {"q": "自定义查询", "n": 5}
    assert hits[0].title == "C" and hits[0].url == "https://example.com/c"


async def test_off_backend_and_http_errors_are_human_readable(monkeypatch):
    with pytest.raises(SearchError, match="还没开启"):
        await search_web(SearchConfig(backend="off"), "查")
    with pytest.raises(SearchError, match="密钥"):
        await search_web(SearchConfig(backend="bocha"), "查")

    def deny(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "invalid key sk-secret"}})

    _patch_client(monkeypatch, deny)
    with pytest.raises(SearchError) as excinfo:
        await search_web(SearchConfig(backend="bocha", api_key="sk-secret"), "查")
    assert "401" in str(excinfo.value)
    assert "sk-secret" not in str(excinfo.value)


def test_format_hits_truncates_and_handles_empty():
    assert "没有搜到" in format_hits("x", [])
    long_hits = [SearchHit(f"t{i}", f"https://e/{i}", "s" * 500) for i in range(20)]
    text = format_hits("q", long_hits, max_chars=600)
    assert "已截断" in text and len(text) < 2000


# ---------- 网页抓取 ----------


async def test_fetch_page_extracts_title_and_text(monkeypatch):
    html = (
        "<html><head><title>测试页面</title><style>body{color:red}</style></head>"
        "<body><script>alert('x')</script><h1>标题</h1><p>第一段正文。</p><p>第二段正文。</p></body></html>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=html, headers={"content-type": "text/html; charset=utf-8"})

    _patch_client(monkeypatch, handler)
    text = await fetch_page("https://93.184.216.34/page", max_chars=1000)
    assert "标题：测试页面" in text
    assert "第一段正文。" in text
    assert "alert" not in text and "color:red" not in text


async def test_fetch_page_rejects_private_addresses_and_redirects(monkeypatch):
    with pytest.raises(SearchError, match="内网|回环"):
        await fetch_page("http://127.0.0.1/admin")

    def redirect_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})

    _patch_client(monkeypatch, redirect_handler)
    with pytest.raises(SearchError, match="内网|回环"):
        await fetch_page("https://93.184.216.34/redirect")


async def test_fetch_page_rejects_bad_scheme_and_truncates(monkeypatch):
    with pytest.raises(SearchError, match="http"):
        await fetch_page("file:///etc/passwd")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="x" * 5000, headers={"content-type": "text/plain"})

    _patch_client(monkeypatch, handler)
    text = await fetch_page("https://93.184.216.34/big", max_chars=100)
    assert "已截断" in text and len(text) < 200


# ---------- 内置搜索插件 ----------


def _make_manager(tmp_path, config: AppConfig):
    plugins_dir = tmp_path / "plugins"
    host = PluginHost(agent=None, config=config, profiles=None, plugins_dir=plugins_dir)
    manager = PluginManager(host, plugins_dir)
    manager.register_builtin(web_search_plugin.MANIFEST, web_search_plugin.setup)
    return manager


async def test_search_plugin_registers_tools_by_config(tmp_path):
    off = AppConfig(memory=MemoryConfig(enabled=False))
    off.search = SearchConfig(backend="off", fetch_enabled=True)
    manager = _make_manager(tmp_path / "off", off)
    await manager.load_all()
    names = {schema["function"]["name"] for schema in manager.tool_schemas()}
    assert names == {"web_fetch"}

    on = AppConfig(memory=MemoryConfig(enabled=False))
    on.search = SearchConfig(backend="bocha", api_key="k", fetch_enabled=False)
    manager_on = _make_manager(tmp_path / "on", on)
    await manager_on.load_all()
    names_on = {schema["function"]["name"] for schema in manager_on.tool_schemas()}
    assert names_on == {"web_search"}


async def test_search_plugin_tool_returns_model_friendly_text(tmp_path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"webPages": {"value": [
            {"name": "A", "url": "https://example.com/a", "summary": "摘要"}
        ]}}})

    _patch_client(monkeypatch, handler)
    config = AppConfig(memory=MemoryConfig(enabled=False))
    config.search = SearchConfig(backend="bocha", api_key="k")
    manager = _make_manager(tmp_path, config)
    await manager.load_all()
    router = ToolRouter([manager])
    output = await router.run_tool_call(
        ToolCall(id="1", name="web_search", arguments={"query": "测试"}), None
    )
    assert "A" in output and "https://example.com/a" in output


async def test_search_rejects_bad_config_values():
    with pytest.raises(ValueError, match="backend"):
        SearchConfig(backend="nope").validate()
    with pytest.raises(ValueError, match="base_url"):
        SearchConfig(backend="custom").validate()
    with pytest.raises(ValueError, match="results_path"):
        SearchConfig(backend="custom", base_url="https://x.com", results_path="").validate()
    with pytest.raises(ValueError, match="max_results"):
        SearchConfig(max_results=0).validate()
    with pytest.raises(ValueError, match="method"):
        SearchConfig(method="PUT").validate()


# ---------- 默认人设与迁移 ----------


def test_new_default_persona_is_natural_and_has_no_play_rolecard():
    assert "耗子药" not in DEFAULT_PERSONA_PROMPT
    assert "不承认自己是 AI" not in DEFAULT_PERSONA_PROMPT
    assert "已读乱回" not in DEFAULT_PERSONA_PROMPT
    assert "忆梦" in DEFAULT_PERSONA_PROMPT
    assert "web_search" in DEFAULT_PERSONA_PROMPT


def test_legacy_default_persona_is_migrated():
    assert is_legacy_default_persona(LEGACY)
    assert migrate_persona_prompt(LEGACY) == DEFAULT_PERSONA_PROMPT
    # 带进化记录的旧默认：只换基础部分，记录保留
    evolved = f"{LEGACY}\n【反思进化记录】\n- 喜欢简短回复"
    migrated = migrate_persona_prompt(evolved)
    assert migrated.startswith(DEFAULT_PERSONA_PROMPT)
    assert "喜欢简短回复" in migrated and "耗子药" not in migrated


def test_custom_persona_is_not_touched():
    custom = "你是一个专门帮我写代码的助手。"
    assert migrate_persona_prompt(custom) == custom
    assert migrate_persona_prompt("") == ""
    # 在旧默认基础上改过字的（非原文）：保持原样，不覆盖用户修改
    edited = LEGACY.replace("你是忆梦", "你是小忆")
    assert migrate_persona_prompt(edited) == edited


def test_config_and_persona_store_migrate_legacy_default(tmp_path):
    cfg = AppConfig.from_dict({"persona": {"prompt": LEGACY}})
    assert cfg.persona.prompt == DEFAULT_PERSONA_PROMPT

    from edream.memory.persona import PersonaStore

    store = PersonaStore(tmp_path / "mem.db")
    store.save(f"{LEGACY}\n【反思进化记录】\n- 喜欢猫")
    agent = AgentCore(
        config=AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db"))),
        llm=MockProvider(),
        persona_store=store,
    )
    assert agent.persona_prompt.startswith(DEFAULT_PERSONA_PROMPT)
    assert "喜欢猫" in agent.persona_prompt
    assert "耗子药" not in agent.persona_prompt
    assert store.get() == agent.persona_prompt  # 迁移结果落库，重启不会回退
    store.close()


async def test_persona_reset_endpoint_restores_default(tmp_path):
    config = AppConfig(memory=MemoryConfig(enabled=False))
    config.persona.prompt = "用户自定义的人设"
    agent = AgentCore(config=config, llm=MockProvider())
    app = create_webui_app(agent, config, config_path=tmp_path / "edream.toml")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:6185"
    ) as client:
        resp = await client.post("/api/persona/reset")
    assert resp.status_code == 200
    assert resp.json()["persona"]["prompt"] == DEFAULT_PERSONA_PROMPT
    assert agent.persona_prompt == DEFAULT_PERSONA_PROMPT
    assert "用户自定义的人设" not in (tmp_path / "edream.toml").read_text(encoding="utf-8")


# ---------- 热更：改搜索配置会重载内置搜索插件 ----------


async def test_search_config_hot_reload_reloads_plugin(tmp_path):
    config = AppConfig(memory=MemoryConfig(enabled=False))
    config.search = SearchConfig(backend="off")
    agent = AgentCore(config=config, llm=MockProvider())
    manager = _make_manager(tmp_path, config)
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    assert "web_search" not in {s["function"]["name"] for s in manager.tool_schemas()}

    result = config.apply_runtime_patch({"search": {"backend": "bocha", "api_key": "k"}})
    assert "search.backend" in result.reloaded
    agent.sync_runtime_config(result.reloaded)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    names = {s["function"]["name"] for s in manager.tool_schemas()}
    assert "web_search" in names and "web_fetch" in names


# ---------- 模型原生联网（MiMo / DeepSeek 服务端工具） ----------


def _native_provider(base_url: str, *, native_search: bool):
    from edream.config import LLMConfig, ProviderConfig
    from edream.llm import build_provider

    config = LLMConfig(base_url=base_url, api_key="sk-test", model="m")
    return build_provider(
        config, ProviderConfig(id="p", base_url=base_url, api_key="sk-test", model="m", native_search=native_search)
    )


async def test_native_search_tool_is_added_only_when_enabled():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    for enabled, base in ((False, "https://api.xiaomimimo.com/v1"), (True, "https://api.xiaomimimo.com/v1")):
        provider = _native_provider(base, native_search=enabled)
        provider._client = httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url=base
        )
        await provider.chat([{"role": "user", "content": "hi"}])
        await provider.close()
    assert "tools" not in seen[0]
    assert seen[1]["tools"] == [
        {"type": "web_search", "max_keyword": 3, "force_search": False, "limit": 1}
    ]


async def test_native_search_for_deepseek_and_unknown_host():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    for base in ("https://api.deepseek.com", "https://api.example.com/v1"):
        provider = _native_provider(base, native_search=True)
        provider._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url=base)
        await provider.chat([{"role": "user", "content": "hi"}])
        await provider.close()
    assert seen[0]["tools"] == [{"type": "deepseek_web_search"}]
    assert "tools" not in seen[1]  # 其它服务不注入，避免 400


async def test_provider_api_roundtrips_native_search_flag(tmp_path):
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")))
    agent = AgentCore(config=config, llm=MockProvider())
    app = create_webui_app(agent, config, config_path=tmp_path / "edream.toml")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:6185"
    ) as client:
        resp = await client.post(
            "/api/providers",
            json={
                "preset": "custom",
                "base_url": "https://api.xiaomimimo.com/v1",
                "api_key": "sk-test",
                "model": "mimo-v2-flash",
                "native_search": True,
                "activate": False,
            },
        )
        assert resp.status_code == 200
        item = resp.json()["providers"][0]
        assert item["native_search"] is True
        assert config.llm.providers[0].native_search is True

