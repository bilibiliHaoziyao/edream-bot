"""0.4.1 WebUI 安全加固回归：请求守卫、密钥掩码、对话会话隔离、插件名校验、预览令牌。

每条都对应一个真实漏洞或逻辑冲突，修复前会失败：
- 无 Host 校验 → DNS rebinding 可跨站读全部密钥；
- 写操作无同源校验 → 跨站表单 POST 即可卸载 / 停用插件；
- GET /api/config 明文回显 API Key / Cookie / 令牌；
- /api/chat 复用全局 run_once() → 把别的会话的回复返回给调用者；
- /api/conversations 的 user_id 过滤对短期会话无效 → 跨用户泄漏；
- 预览与安装两次下载 → 确认的清单 ≠ 实际装上的包。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx

from edream.config import AppConfig, MemoryConfig, WebUIConfig
from edream.core import AgentCore, MessageEvent
from edream.llm import MockProvider
from edream.memory import UserProfileStore
from edream.plugins import PluginHost, PluginManager
from edream.webui_api import SECRET_MASK, create_webui_app, save_config_file

PLUGIN_SOURCE = (
    'PLUGIN_META = {"name": "greeter", "version": "1.2.3", "permissions": ["commands"]}\n'
    "def setup(ctx):\n"
    "    async def handler(_c, event, args):\n"
    "        return 'hi'\n"
    "    ctx.register_command('greet', handler)\n"
)


def make_agent(tmp_path: Path, **overrides) -> AgentCore:
    config = AppConfig(
        memory=MemoryConfig(enabled=True, db_path=str(tmp_path / "mem.db")), **overrides
    )
    profiles = UserProfileStore(tmp_path / "mem.db")
    return AgentCore(config=config, llm=MockProvider(), profiles=profiles)


def make_client(app, base_url: str = "http://127.0.0.1:6185") -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base_url)


def make_manager(tmp_path: Path, agent: AgentCore) -> PluginManager:
    plugins_dir = tmp_path / "plugins"
    host = PluginHost(agent=agent, config=agent._config, profiles=None, plugins_dir=plugins_dir)
    return PluginManager(host, plugins_dir)


# ---------- 请求守卫 ----------


async def test_host_guard_rejects_domain_host(tmp_path):
    """DNS rebinding 的特征就是 Host 是个域名（解析到 127.0.0.1）：必须拒绝。"""
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    async with make_client(app, base_url="http://evil.example") as client:
        resp = await client.get("/api/status")
    assert resp.status_code == 400
    assert "Host" in resp.json()["detail"]


async def test_host_guard_allows_loopback_forms(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    for base_url in ("http://127.0.0.1:6185", "http://localhost:6185", "http://[::1]:6185"):
        async with make_client(app, base_url=base_url) as client:
            assert (await client.get("/api/status")).status_code == 200, base_url


async def test_host_guard_allows_configured_host(tmp_path):
    config = AppConfig(
        memory=MemoryConfig(enabled=False),
        webui=WebUIConfig(enabled=True, host="edream.internal", token="tok"),
    )
    agent = AgentCore(config=config, llm=MockProvider())
    app = create_webui_app(agent, config)
    async with make_client(app, base_url="http://edream.internal") as client:
        resp = await client.get("/api/status", headers={"Authorization": "Bearer tok"})
    assert resp.status_code == 200


async def test_host_guard_relaxed_when_token_configured(tmp_path):
    """反向代理 / 域名访问必须配 token；配了 token 就靠鉴权把关，不再卡 Host。"""
    config = AppConfig(
        memory=MemoryConfig(enabled=False),
        webui=WebUIConfig(enabled=True, host="127.0.0.1", token="tok"),
    )
    agent = AgentCore(config=config, llm=MockProvider())
    app = create_webui_app(agent, config)
    async with make_client(app, base_url="http://panel.example.com") as client:
        assert (await client.get("/api/status")).status_code == 401  # 没带 token
        ok = await client.get("/api/status", headers={"Authorization": "Bearer tok"})
        assert ok.status_code == 200


async def test_csrf_guard_rejects_cross_origin_write(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    async with make_client(app) as client:
        evil = await client.post(
            "/api/chat",
            json={"user_id": "u", "message": "hi"},
            headers={"Origin": "http://evil.example"},
        )
        assert evil.status_code == 403
        same = await client.post(
            "/api/chat",
            json={"user_id": "u", "message": "hi"},
            headers={"Origin": "http://127.0.0.1:6185"},
        )
        assert same.status_code == 200
        # 没有 Origin / Referer（curl、CLI）照常放行
        plain = await client.post("/api/chat", json={"user_id": "u", "message": "hi"})
        assert plain.status_code == 200
        # 读操作不受同源校验影响
        assert (await client.get("/api/status", headers={"Origin": "http://evil.example"})).status_code == 200


async def test_body_limit_rejects_oversized_request(tmp_path, monkeypatch):
    from edream import webui_api

    monkeypatch.setattr(webui_api, "MAX_BODY_BYTES", 32)
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    async with make_client(app) as client:
        resp = await client.post("/api/chat", json={"user_id": "u", "message": "x" * 200})
    assert resp.status_code == 413


# ---------- 密钥掩码 ----------


async def test_get_config_masks_every_secret(tmp_path):
    from edream.config.loader import AdapterInstanceConfig, MCPServerConfig

    agent = make_agent(tmp_path)
    config = agent._config
    config.llm.api_key = "sk-secret"
    config.feed.cookie = "SESSDATA=abc"
    config.adapters.instances = [
        AdapterInstanceConfig(
            id="qq_official",
            type="qq_official",
            config={"app_id": "app", "secret": "qq-secret", "token": "qq-token"},
        ),
        AdapterInstanceConfig(
            id="qq_onebot", type="qq_onebot", config={"ws_url": "ws://x", "access_token": "ob-token"}
        ),
        AdapterInstanceConfig(id="bot-c", type="not_loaded", config={"secret": "未知类型的密钥"}),
    ]
    config.webui.token = "panel-token"
    config.mcp.servers = [
        MCPServerConfig(name="files", transport="stdio", command="npx", env={"TOKEN": "mcp-secret"})
    ]
    app = create_webui_app(agent, config)
    auth = {"Authorization": "Bearer panel-token"}
    async with make_client(app) as client:
        body = (await client.get("/api/config", headers=auth)).json()
    assert body["llm"]["api_key"] == SECRET_MASK
    assert body["feed"]["cookie"] == SECRET_MASK
    official, onebot, unknown = body["adapters"]["instances"]
    assert official["config"]["secret"] == SECRET_MASK
    assert official["config"]["token"] == SECRET_MASK
    assert official["config"]["app_id"] == "app"  # 非密钥原样返回
    assert onebot["config"]["access_token"] == SECRET_MASK
    assert unknown["config"]["secret"] == SECRET_MASK  # 类型不可用时按字段名兜底掩码
    assert body["webui"]["token"] == SECRET_MASK
    assert body["mcp"]["servers"][0]["env"]["TOKEN"] == SECRET_MASK
    # 没设过的密钥保持空串，前端才能区分「没设」与「已设」
    assert body["llm"]["base_url"]


async def test_put_config_keeps_masked_secret_and_clears_with_empty(tmp_path):
    agent = make_agent(tmp_path)
    config = agent._config
    config.llm.api_key = "sk-secret"
    config_file = tmp_path / "edream.toml"
    app = create_webui_app(agent, config, config_path=config_file)
    async with make_client(app) as client:
        masked = (await client.get("/api/config")).json()
        masked["persona"]["name"] = "新名字"
        resp = await client.put("/api/config", json=masked)
        assert resp.status_code == 200
        assert config.llm.api_key == "sk-secret"  # 掩码原样提交 = 保留
        assert config.persona.name == "新名字"
        assert "sk-secret" in config_file.read_text(encoding="utf-8")

        cleared = await client.put("/api/config", json={"llm": {"api_key": ""}})
        assert cleared.status_code == 200
        assert "llm.api_key" in cleared.json()["reloaded"]  # 模型配置热更，不再需要重启
        assert config.llm.api_key == ""
        assert 'api_key = ""' in config_file.read_text(encoding="utf-8")


async def test_put_config_keeps_masked_instance_and_provider_secrets(tmp_path):
    """平台实例 / 模型服务列表里的掩码原样提交 = 保留原值。"""
    from edream.config.loader import AdapterInstanceConfig, ProviderConfig

    agent = make_agent(tmp_path)
    config = agent._config
    config.adapters.instances = [
        AdapterInstanceConfig(id="bot-a", type="qq_onebot", config={"ws_url": "ws://x", "access_token": "ob-token"})
    ]
    config.llm.providers = [
        ProviderConfig(id="deepseek", base_url="https://api.deepseek.com", api_key="sk-provider", model="m")
    ]
    config.llm.active = "deepseek"
    config.llm.sync_legacy()
    config_file = tmp_path / "edream.toml"
    app = create_webui_app(agent, config, config_path=config_file)
    async with make_client(app) as client:
        masked = (await client.get("/api/config")).json()
        assert masked["adapters"]["instances"][0]["config"]["access_token"] == SECRET_MASK
        assert masked["llm"]["providers"][0]["api_key"] == SECRET_MASK
        assert masked["llm"]["api_key"] == SECRET_MASK  # 当前服务的镜像同样回掩码

        resp = await client.put("/api/config", json=masked)
        assert resp.status_code == 200
        assert config.adapters.instances[0].config["access_token"] == "ob-token"
        assert config.llm.providers[0].api_key == "sk-provider"
        assert config.llm.api_key == "sk-provider"  # 镜像跟着当前服务走
        text = config_file.read_text(encoding="utf-8")
        assert "ob-token" in text and "sk-provider" in text
        assert SECRET_MASK not in text  # 掩码不能落盘

        # 换密钥：服务列表里填新值，镜像里的掩码不能把它盖回去
        masked["llm"]["providers"][0]["api_key"] = "sk-new"
        resp = await client.put("/api/config", json=masked)
        assert resp.status_code == 200
        assert config.llm.providers[0].api_key == "sk-new"
        assert config.llm.api_key == "sk-new"


async def test_put_config_restores_masked_mcp_env(tmp_path):
    from edream.config.loader import MCPServerConfig

    agent = make_agent(tmp_path)
    config = agent._config
    config.mcp.servers = [
        MCPServerConfig(name="files", transport="stdio", command="npx", env={"TOKEN": "mcp-secret"})
    ]
    app = create_webui_app(agent, config, config_path=tmp_path / "edream.toml")
    async with make_client(app) as client:
        masked = (await client.get("/api/config")).json()
        resp = await client.put("/api/config", json=masked)
    assert resp.status_code == 200
    assert config.mcp.servers[0].env["TOKEN"] == "mcp-secret"


async def test_token_change_takes_effect_immediately(tmp_path):
    """旧实现把 token 闭包捕获在启动时：改完密码，旧 token 一直有效、新 token 不可用。"""
    agent = make_agent(tmp_path)
    config = agent._config
    config.webui.token = "old"
    app = create_webui_app(agent, config, config_path=tmp_path / "edream.toml")
    async with make_client(app) as client:
        old = {"Authorization": "Bearer old"}
        assert (await client.get("/api/status", headers=old)).status_code == 200
        put = await client.put("/api/config", json={"webui": {"token": "new"}}, headers=old)
        assert put.status_code == 200
        assert "webui.token" in put.json()["reloaded"]
        assert (await client.get("/api/status", headers=old)).status_code == 401
        assert (
            await client.get("/api/status", headers={"Authorization": "Bearer new"})
        ).status_code == 200


def test_save_config_file_tightens_permissions(tmp_path):
    path = tmp_path / "edream.toml"
    assert save_config_file({"llm": {"api_key": "sk"}}, path) is True
    if os.name == "nt":
        return  # Windows 没有 POSIX 权限位，chmod 只切只读位
    mode = os.stat(path).st_mode
    assert mode & 0o077 == 0, "配置文件含密钥，不能让本机其它用户读到"


# ---------- 对话与会话隔离 ----------


async def test_chat_never_returns_another_session_reply(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    async with make_client(app) as client:
        # 别的平台先来一条消息，排在 console 之前
        agent.submit(
            MessageEvent(platform="qq", user_id="qq_user", content="我是QQ用户，我的秘密是1234")
        )
        resp = await client.post(
            "/api/chat", json={"user_id": "console_user", "message": "你好"}
        )
        body = resp.json()
        assert resp.status_code == 200
        assert "1234" not in body["reply"]
        assert "qq_user" not in body["reply"]
        # 别人的消息还在队列里等心跳，没有被这次请求吞掉
        assert len(agent.queue) == 1


async def test_chat_rejects_overlong_message(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    async with make_client(app) as client:
        resp = await client.post("/api/chat", json={"user_id": "u", "message": "字" * 5000})
    assert resp.status_code == 400


async def test_conversations_filter_applies_to_short_term(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    async with make_client(app) as client:
        await client.post("/api/chat", json={"user_id": "u1", "message": "u1的私密内容AAA"})
        await client.post("/api/chat", json={"user_id": "u2", "message": "u2的私密内容BBB"})
        body = (await client.get("/api/conversations", params={"user_id": "u1"})).json()
    texts = "".join(item["content"] for item in body["short_term"])
    assert "u1的私密内容AAA" in texts
    assert "BBB" not in texts


# ---------- 插件端点 ----------


async def test_plugin_action_rejects_illegal_name(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    app = create_webui_app(agent, agent._config, plugin_manager=manager)
    async with make_client(app) as client:
        for name in ("..", "Bad_Name", "foo.bar"):
            resp = await client.post(f"/api/plugins/{name}/disable")
            assert resp.status_code == 404, name


async def test_preview_token_avoids_second_download(tmp_path):
    """预览与安装各下载一次 → 远端可以在两次请求之间换包。"""
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    calls = {"count": 0}

    async def fake_download(url: str):
        calls["count"] += 1
        return "greeter.py", PLUGIN_SOURCE.encode("utf-8")

    manager._download = fake_download  # type: ignore[method-assign]
    app = create_webui_app(agent, agent._config, plugin_manager=manager)
    async with make_client(app) as client:
        preview = await client.post(
            "/api/plugins/inspect", json={"url": "https://example.com/greeter.py"}
        )
        assert preview.status_code == 200
        token = preview.json()["install_token"]
        assert token
        installed = await client.post(
            "/api/plugins/install",
            json={"url": "https://example.com/greeter.py", "confirm": True, "install_token": token},
        )
    assert installed.status_code == 200
    assert installed.json()["status"] == "installed"
    assert calls["count"] == 1, "带着预览令牌安装时不应重新下载"


# ---------- 配置写入校验 ----------


async def test_put_config_rejects_nan_and_infinity(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config, config_path=tmp_path / "edream.toml")
    async with make_client(app) as client:
        for raw in (
            '{"reply": {"segment_delay": NaN}}',
            '{"reply": {"segment_delay": Infinity}}',
            '{"core": {"heartbeat_interval": -Infinity}}',
        ):
            resp = await client.put(
                "/api/config", content=raw, headers={"Content-Type": "application/json"}
            )
            assert resp.status_code == 400, raw


async def test_put_config_rejects_non_dict_section(tmp_path):
    """旧实现只捕 ValueError / TypeError：非 dict 的配置节会 500。"""
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config, config_path=tmp_path / "edream.toml")
    async with make_client(app) as client:
        for payload in ({"conversation": 5}, {"adapters": 5}, {"mcp": 5}, {"conversation": {"groups": ["a"]}}):
            resp = await client.put("/api/config", json=payload)
            assert resp.status_code == 400, payload


async def test_put_config_rejects_bool_for_int(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config, config_path=tmp_path / "edream.toml")
    async with make_client(app) as client:
        resp = await client.put("/api/config", json={"core": {"decision_batch_size": True}})
    assert resp.status_code == 400


async def test_put_config_rejects_zero_batch_size(tmp_path):
    """decision_batch_size=0 会让所有平台永久静默且无日志。"""
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config, config_path=tmp_path / "edream.toml")
    async with make_client(app) as client:
        resp = await client.put("/api/config", json={"core": {"decision_batch_size": 0}})
    assert resp.status_code == 400


async def test_non_ascii_bearer_is_401_not_500(tmp_path):
    """非 ASCII 的 Authorization 头只能判为未授权，不能抛异常。"""
    agent = make_agent(tmp_path, webui=WebUIConfig(enabled=True, token="tok"))
    app = create_webui_app(agent, agent._config)
    async with make_client(app) as client:
        # 按原始字节发（真实客户端可以发 latin-1 头）；httpx 不接受非 ASCII 的 str 头
        resp = await client.get("/api/status", headers={"Authorization": b"Bearer \xe9"})
    assert resp.status_code == 401


def test_save_config_file_is_atomic(tmp_path, monkeypatch):
    """写盘失败时原配置必须原样保留，不能留下半截文件或临时文件。"""
    path = tmp_path / "edream.toml"
    path.write_text('[llm]\nprovider = "mock"\n', encoding="utf-8")
    original = path.read_text(encoding="utf-8")
    real_write = Path.write_text

    def boom(self, *args, **kwargs):
        if self.name.endswith(".tmp"):
            raise OSError("disk full")
        return real_write(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", boom)
    assert save_config_file({"llm": {"provider": "mock"}}, path) is False
    assert path.read_text(encoding="utf-8") == original
    assert list(tmp_path.glob("*.tmp")) == []
