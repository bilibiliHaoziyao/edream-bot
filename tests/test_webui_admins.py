"""管理面板的管理员接口：读取、整体替换、去重与非法 id 拒绝。"""

from __future__ import annotations

import tomllib

import httpx

from edream.config import AppConfig, MemoryConfig
from edream.core import AgentCore
from edream.llm import MockProvider
from edream.webui_api import create_webui_app


def make_agent(tmp_path) -> AgentCore:
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")))
    return AgentCore(config=config, llm=MockProvider())


def make_client_for(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:6185"
    )


async def test_admins_get_defaults_to_empty(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config, config_path=tmp_path / "edream.toml")
    async with make_client_for(app) as client:
        body = (await client.get("/api/admins")).json()
    assert body["users"] == []
    assert body["console_is_admin"] is True
    assert "admin" in body["commands"]


async def test_admins_put_normalizes_and_persists(tmp_path):
    agent = make_agent(tmp_path)
    config_file = tmp_path / "edream.toml"
    app = create_webui_app(agent, agent._config, config_path=config_file)
    async with make_client_for(app) as client:
        resp = await client.put(
            "/api/admins", json={"users": [" 10001 ", "", "10002", "10001", "10003"]}
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body == {"users": ["10001", "10002", "10003"], "saved": True}
        # 运行时对象与落盘内容一致
        assert agent._config.admin.users == ["10001", "10002", "10003"]
        assert tomllib.loads(config_file.read_text(encoding="utf-8"))["admin"]["users"] == [
            "10001",
            "10002",
            "10003",
        ]
        assert (await client.get("/api/admins")).json()["users"] == ["10001", "10002", "10003"]

        cleared = await client.put("/api/admins", json={"users": []})
        assert cleared.json()["users"] == []
        assert agent._config.admin.users == []


async def test_admins_put_rejects_invalid_id(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config, config_path=tmp_path / "edream.toml")
    async with make_client_for(app) as client:
        resp = await client.put("/api/admins", json={"users": ["100 01"]})
        assert resp.status_code == 400
        assert "校验失败" in resp.json()["detail"]
        # 失败的请求不污染内存里的名单
        assert agent._config.admin.users == []

        # 超长 id 由配置校验拒绝；类型不对由请求模型拒绝
        long_id = await client.put("/api/admins", json={"users": ["a" * 129]})
        assert long_id.status_code == 400
        assert (await client.put("/api/admins", json={"users": "10001"})).status_code == 422
        assert (await client.put("/api/admins", json={"users": [10001]})).status_code == 422
        assert agent._config.admin.users == []
