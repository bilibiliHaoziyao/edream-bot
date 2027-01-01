"""WebUI 身份查看 / 绑定 / 撤销：鉴权、写保护与跨平台不合并。"""

import httpx

from edream.config import AppConfig, CoreConfig, MemoryConfig, WebUIConfig
from edream.core import AgentCore
from edream.llm import MockProvider
from edream.webui_api import create_webui_app


def _make_agent(tmp_path, *, namespace=True, token=""):
    config = AppConfig(
        memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "memory.db")),
        core=CoreConfig(session_key_namespace=namespace),
        webui=WebUIConfig(enabled=True, token=token),
    )
    agent = AgentCore(config=config, llm=MockProvider())
    return agent


def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:6185")


async def test_identities_requires_namespace_switch(tmp_path):
    agent = _make_agent(tmp_path, namespace=False)
    assert agent.identity is None
    app = create_webui_app(agent, agent._config)
    async with _client(app) as client:
        resp = await client.get("/api/identities")
    assert resp.status_code == 400
    assert "身份系统未启用" in resp.json()["detail"]


async def test_identities_list_bind_and_revoke(tmp_path):
    agent = _make_agent(tmp_path, token="secret")
    identity = agent.identity
    assert identity is not None
    first = identity.get_or_create_binding("qq_onebot", "qq_onebot", "10001")
    second = identity.get_or_create_binding("qq_official", "qq_official", "10001")
    assert first.principal_id != second.principal_id

    app = create_webui_app(agent, agent._config)
    headers = {"Authorization": "Bearer secret"}
    async with _client(app) as client:
        assert (await client.get("/api/identities")).status_code == 401

        listed = await client.get("/api/identities", headers=headers)
        assert listed.status_code == 200
        items = listed.json()["items"]
        assert len(items) == 2
        by_id = {item["principal_id"]: item for item in items}
        assert set(by_id) == {first.principal_id, second.principal_id}
        item = by_id[first.principal_id]
        assert set(item) == {
            "principal_id", "principal_type", "display_name", "status", "created_at", "bindings"
        }
        binding = item["bindings"][0]
        assert set(binding) == {
            "binding_id", "principal_id", "platform", "adapter_instance_id",
            "platform_account_id", "status", "verified", "created_at", "revoked_at",
        }
        assert binding["platform"] == "qq_onebot"
        assert binding["platform_account_id"] == "10001"
        assert binding["verified"] is False

        # 形状与越界校验
        assert (await client.get("/api/identities?limit=0", headers=headers)).status_code == 400
        assert (await client.get("/api/identities?limit=501", headers=headers)).status_code == 400
        assert (await client.get("/api/identities?offset=-1", headers=headers)).status_code == 400

        # 人工确认：把 official 那条绑到 first 的 principal 上（不合并 principal，只改指向）
        bound = await client.post(
            "/api/identities/bind",
            json={"binding_id": second.binding_id, "principal_id": first.principal_id},
            headers=headers,
        )
        assert bound.status_code == 200
        assert bound.json()["item"]["principal_id"] == first.principal_id
        assert bound.json()["item"]["verified"] is True
        assert identity.get_binding(second.binding_id).principal_id == first.principal_id

        # 空参数 / 不存在对象
        assert (
            await client.post(
                "/api/identities/bind", json={"binding_id": "", "principal_id": "x"}, headers=headers
            )
        ).status_code == 400
        assert (
            await client.post(
                "/api/identities/bind", json={"binding_id": "ib_nope", "principal_id": "x"}, headers=headers
            )
        ).status_code == 400

        # 撤销
        revoked = await client.post(
            "/api/identities/revoke", json={"binding_id": second.binding_id}, headers=headers
        )
        assert revoked.status_code == 200
        assert revoked.json()["item"]["status"] == "revoked"
        assert revoked.json()["item"]["revoked_at"] is not None
        assert (
            await client.post(
                "/api/identities/revoke", json={"binding_id": "ib_nope"}, headers=headers
            )
        ).status_code == 404

    identity.close()


async def test_identities_write_requires_token(tmp_path):
    agent = _make_agent(tmp_path, token="")
    identity = agent.identity
    assert identity is not None
    binding = identity.get_or_create_binding("qq_onebot", "qq_onebot", "10001")

    app = create_webui_app(agent, agent._config)
    async with _client(app) as client:
        for path, payload in (
            ("/api/identities/bind", {"binding_id": binding.binding_id, "principal_id": "x"}),
            ("/api/identities/revoke", {"binding_id": binding.binding_id}),
        ):
            resp = await client.post(path, json=payload)
            assert resp.status_code == 403
            assert resp.json()["detail"] == "调试写入需要配置 webui.token"
    identity.close()
