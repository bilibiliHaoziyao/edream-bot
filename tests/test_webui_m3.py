"""WebUI M3：四个新端点、既有键集合不变、调试写入鉴权。"""

import httpx

from edream.config import AppConfig, MemoryConfig, WebUIConfig
from edream.core import AgentCore, MessageEvent
from edream.llm import MockProvider
from edream.memory.profile import UserProfileStore
from edream.webui_api import create_webui_app


def _make_agent(tmp_path, token=""):
    config = AppConfig(
        memory=MemoryConfig(enabled=False),
        webui=WebUIConfig(enabled=True, token=token),
    )
    profiles = UserProfileStore(tmp_path / "profiles.db")
    agent = AgentCore(config=config, llm=MockProvider(), profiles=profiles)
    return agent, profiles


def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:6185")


async def test_new_endpoints_and_legacy_key_sets(tmp_path):
    agent, profiles = _make_agent(tmp_path)
    profiles.update(
        "u1",
        {"affinity": 70.0, "trust": 80.0, "score": 75.0, "tier": "close", "last_scored_at": 12.0},
    )
    app = create_webui_app(agent, agent._config)
    async with _client(app) as client:
        status = (await client.get("/api/status")).json()
        dashboard = (await client.get("/api/dashboard")).json()
        assert set(status) == {
            "service", "version", "uptime_s", "heartbeat_interval", "queue_len", "persona_name", "adapters"
        }
        assert set(dashboard) == {"attention_queue", "recent_emotions", "memory", "persona_prompt"}

        relations = (await client.get("/api/relations")).json()
        assert set(relations) == {"items"}
        item = relations["items"][0]
        assert set(item) == {
            "user_id", "affinity", "trust", "score", "tier", "tier_label", "last_scored_at"
        }
        assert item["tier"] == "close" and item["tier_label"] == "亲近"

        await client.post("/api/chat", json={"user_id": "u1", "message": "你好"})
        proactive = (await client.get("/api/proactive")).json()
        assert set(proactive) == {"enabled", "check_interval_seconds", "sessions"}
        session = proactive["sessions"][0]
        assert set(session) == {
            "session_key", "platform", "chat_type", "chat_id", "user_id", "tier", "score",
            "last_interaction_at", "last_proactive_at", "unanswered_proactive", "paused",
            "next_due_at",
        }
        assert session["session_key"] == "private:u1"

        conv = (await client.get("/api/conversations/session", params={"key": "private:u1"})).json()
        assert set(conv) == {"key", "window", "short_term"}
        assert conv["window"] == 20 and conv["short_term"]

        assert (await client.get("/api/relations", params={"limit": 0})).status_code == 400
        assert (await client.get("/api/proactive", params={"limit": 101})).status_code == 400
        assert (
            await client.get("/api/conversations/session", params={"key": "不存在"})
        ).status_code == 400


async def test_relations_adjust_requires_token(tmp_path):
    agent, _ = _make_agent(tmp_path)
    body = {"user_id": "u1", "affinity_delta": 2.0, "trust_delta": 1.0, "reason": "手动微调"}
    app = create_webui_app(agent, agent._config)
    async with _client(app) as client:
        resp = await client.post("/api/relations/adjust", json=body)
    assert resp.status_code == 403
    assert resp.json()["detail"] == "调试写入需要配置 webui.token"


async def test_relations_adjust_with_token(tmp_path):
    agent, _ = _make_agent(tmp_path, token="secret")
    app = create_webui_app(agent, agent._config)
    headers = {"Authorization": "Bearer secret"}
    async with _client(app) as client:
        denied = await client.get("/api/relations")
        assert denied.status_code == 401
        ok = await client.post(
            "/api/relations/adjust",
            json={"user_id": "u1", "affinity_delta": 2.0, "trust_delta": 1.0, "reason": "手动微调"},
            headers=headers,
        )
        assert ok.status_code == 200
        assert set(ok.json()) == {"user_id", "affinity", "trust", "score", "tier"}
        assert ok.json()["affinity"] == 52.0
        over = await client.post(
            "/api/relations/adjust",
            json={"user_id": "u1", "affinity_delta": 99.0, "trust_delta": 0.0, "reason": "越界"},
            headers=headers,
        )
        assert over.status_code == 400
        empty = await client.post(
            "/api/relations/adjust",
            json={"user_id": "u1", "affinity_delta": 1.0, "trust_delta": 0.0, "reason": "  "},
            headers=headers,
        )
        assert empty.status_code == 400


async def test_new_endpoints_carry_auth(tmp_path):
    agent, _ = _make_agent(tmp_path, token="secret")
    app = create_webui_app(agent, agent._config)
    async with _client(app) as client:
        for path in ("/api/relations", "/api/proactive", "/api/conversations/session?key=private:u1"):
            assert (await client.get(path)).status_code == 401
