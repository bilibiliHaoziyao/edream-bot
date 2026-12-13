"""WebUI API（M2）：锁定契约逐条验证，httpx ASGI transport 打真实 app。"""

import httpx
import pytest

from edream.config import AppConfig, FeedConfig, MemoryConfig
from edream.core import AgentCore
from edream.llm import MockProvider
from edream.memory import UserProfileStore
from edream.plugins.feed_video import FeedDedupStore, FeedVideoPlugin
from edream.plugins.feed_video.bilibili import BilibiliClient
from edream.webui_api import create_webui_app


def make_agent(tmp_path) -> AgentCore:
    config = AppConfig(
        memory=MemoryConfig(enabled=True, db_path=str(tmp_path / "mem.db")),
    )
    profiles = UserProfileStore(tmp_path / "mem.db")
    return AgentCore(config=config, llm=MockProvider(), profiles=profiles)


def make_plugin(tmp_path, agent) -> FeedVideoPlugin:
    return FeedVideoPlugin(
        config=FeedConfig(keywords=["天文"]),
        profiles=UserProfileStore(tmp_path / "mem.db"),
        dedup=FeedDedupStore(tmp_path / "mem.db"),
        client=BilibiliClient(),
        agent=agent,
    )


def make_client_for(app) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:6185")


async def test_status_contract(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    async with make_client_for(app) as client:
        resp = await client.get("/api/status")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {
        "service", "version", "uptime_s", "heartbeat_interval", "queue_len", "persona_name", "adapters"
    }
    # 启动器就绪探测靠 service 字段确认「6185 上跑的是自己」
    assert body["service"] == "edream"
    assert isinstance(body["uptime_s"], int)
    assert body["persona_name"] == "忆梦"
    assert body["heartbeat_interval"] == agent._config.core.heartbeat_interval
    assert body["adapters"] == [
        {"name": "qq_official", "enabled": False, "connected": False},
        {"name": "qq_onebot", "enabled": False, "connected": False},
    ]


async def test_dashboard_contract(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    async with make_client_for(app) as client:
        resp = await client.get("/api/dashboard")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"attention_queue", "recent_emotions", "memory", "persona_prompt"}
    assert body["attention_queue"] == []
    assert set(body["memory"].keys()) == {"total_count", "recent_count"}
    assert "忆梦" in body["persona_prompt"]


async def test_chat_full_pipeline_and_emotion_history(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    async with make_client_for(app) as client:
        resp = await client.post("/api/chat", json={"user_id": "u1", "message": "我最近压力很大，很焦虑"})
        assert resp.status_code == 200
        assert set(resp.json().keys()) == {"reply", "messages"}
        assert resp.json()["reply"]
        assert resp.json()["messages"] == [resp.json()["reply"]]  # 未分段时就是一条
        # 情绪历史被旁路记录
        dash = (await client.get("/api/dashboard")).json()
        assert len(dash["recent_emotions"]) >= 1
        assert dash["recent_emotions"][-1]["label"] == "anxious"


async def test_chat_validation_400(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    async with make_client_for(app) as client:
        resp = await client.post("/api/chat", json={"user_id": "", "message": "hi"})
        assert resp.status_code == 400
        assert "detail" in resp.json()
        resp = await client.post("/api/chat", json={"user_id": "u1", "message": "  "})
        assert resp.status_code == 400


async def test_config_get_and_put_roundtrip(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config, config_path=tmp_path / "edream.toml")
    async with make_client_for(app) as client:
        current = (await client.get("/api/config")).json()
        assert current["webui"]["host"] == "127.0.0.1"
        current["core"]["heartbeat_interval"] = 15.0
        current["persona"]["name"] = "小梦"
        resp = await client.put("/api/config", json=current)
        assert resp.status_code == 200
        # M4 契约：PUT 响应为 {saved, reloaded, restart_required}，GET 响应保持全量配置
        body = resp.json()
        assert set(body.keys()) == {"saved", "reloaded", "restart_required"}
        assert body["saved"] is True
        assert "persona.name" in body["reloaded"]
        assert "core.heartbeat_interval" in body["restart_required"]
        after = (await client.get("/api/config")).json()
        assert after["persona"]["name"] == "小梦"  # 热更字段立即生效
        assert after["core"]["heartbeat_interval"] == 30.0  # 需重启字段运行时不生效
        # 落盘文件包含需重启字段的新值（重启后生效）
        saved_text = (tmp_path / "edream.toml").read_text(encoding="utf-8")
        assert "heartbeat_interval = 15.0" in saved_text
        assert 'name = "小梦"' in saved_text


async def test_config_put_invalid_returns_400(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    async with make_client_for(app) as client:
        resp = await client.put("/api/config", json={"memory": {"top_k": 0}})
        assert resp.status_code == 400
        assert "detail" in resp.json()
        resp = await client.put("/api/config", json={"memory": {"unknown_field": 1}})
        assert resp.status_code == 400
        resp = await client.put("/api/config", json=[1, 2, 3])
        assert resp.status_code == 400


async def test_logs_ring_buffer(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    import logging

    logging.getLogger("edream").warning("这是一条测试日志")
    async with make_client_for(app) as client:
        resp = await client.get("/api/logs", params={"tail": 10})
    assert resp.status_code == 200
    entries = resp.json()
    assert entries and entries[-1]["msg"] == "这是一条测试日志"
    assert set(entries[-1].keys()) == {"ts", "level", "msg"}
    assert entries[-1]["level"] == "WARNING"


async def test_conversations_short_and_long_term(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    async with make_client_for(app) as client:
        await client.post("/api/chat", json={"user_id": "u1", "message": "你好"})
        resp = await client.get("/api/conversations", params={"user_id": "u1", "limit": 20})
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"short_term", "long_term"}
    assert any("你好" in m["content"] for m in body["short_term"])
    assert any("你好" in m["text"] for m in body["long_term"])


async def test_plugins_list_and_feed_trigger_404(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    async with make_client_for(app) as client:
        resp = await client.get("/api/plugins")
        assert resp.status_code == 200
        assert resp.json() == []
        resp = await client.post("/api/plugins/feed_video/trigger", json={"user_id": "u1"})
        assert resp.status_code == 404
        assert "detail" in resp.json()


async def test_plugins_list_with_feed_plugin(tmp_path):
    agent = make_agent(tmp_path)
    plugin = make_plugin(tmp_path, agent)
    app = create_webui_app(agent, agent._config, plugins=[plugin])
    async with make_client_for(app) as client:
        resp = await client.get("/api/plugins")
    assert resp.status_code == 200
    assert resp.json() == [
        {
            "name": "feed_video",
            "enabled": True,
            "description": plugin.description,
        }
    ]


async def test_token_auth_enforced(tmp_path):
    agent = make_agent(tmp_path)
    config = agent._config
    config.webui = config.webui.__class__(enabled=True, token="secret-token")
    app = create_webui_app(agent, config)
    async with make_client_for(app) as client:
        denied = await client.get("/api/status")
        assert denied.status_code == 401
        assert "detail" in denied.json()
        bad = await client.get("/api/status", headers={"Authorization": "Bearer wrong"})
        assert bad.status_code == 401
        ok_bearer = await client.get("/api/status", headers={"Authorization": "Bearer secret-token"})
        assert ok_bearer.status_code == 200
        ok_header = await client.get("/api/status", headers={"X-Api-Token": "secret-token"})
        assert ok_header.status_code == 200


async def test_token_empty_allows_anonymous(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    async with make_client_for(app) as client:
        resp = await client.get("/api/status")
    assert resp.status_code == 200


async def test_static_mount_skipped_when_dir_missing(tmp_path, monkeypatch):
    from edream import webui_api

    monkeypatch.setattr(webui_api, "WEBUI_DIR", tmp_path / "no_such_webui")
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)
    async with make_client_for(app) as client:
        resp = await client.get("/api/status")
    assert resp.status_code == 200
    assert not any(route.path == "/webui" for route in app.routes)
