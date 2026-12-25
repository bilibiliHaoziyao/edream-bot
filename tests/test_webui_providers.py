"""WebUI 模型服务 API（0.4.6）：添加式服务列表、拉模型 / 测试、切换即时生效、密钥回掩码。"""

import tomllib

import httpx
import pytest

from edream import webui_api
from edream.config import AppConfig, MemoryConfig
from edream.core import AgentCore
from edream.llm import MockProvider, OpenAICompatProvider, ProbeError, create_router
from edream.llm.probe import ChatProbeResult
from edream.webui_api import SECRET_MASK, create_webui_app


def make_client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:6185")


def make_app(tmp_path):
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")))
    router = create_router(config.llm)
    agent = AgentCore(config=config, llm=router)
    app = create_webui_app(agent, config, config_path=tmp_path / "edream.toml")
    return agent, config, app


async def add_deepseek(client, *, activate: bool = True, model: str = "deepseek-chat") -> httpx.Response:
    return await client.post(
        "/api/providers",
        json={
            "preset": "deepseek",
            "api_key": "sk-secret",
            "model": model,
            "models": ["deepseek-chat", "deepseek-reasoner"],
            "activate": activate,
        },
    )


# ---------- 列表 ----------


async def test_list_shows_presets_and_legacy_state(tmp_path):
    agent, config, app = make_app(tmp_path)
    async with make_client(app) as client:
        body = (await client.get("/api/providers")).json()
    assert body["legacy"] is True
    assert body["active"] == "legacy"
    assert body["providers"] == []
    assert body["types"] == ["openai_compat", "mock"]
    assert body["params"]["temperature"] == config.llm.temperature
    presets = {item["key"]: item for item in body["presets"]}
    assert presets["deepseek"]["base_url"] == "https://api.deepseek.com"
    assert presets["ollama"]["local"] is True
    await agent._llm_router.close()


# ---------- 探测 ----------


async def test_probe_and_test_use_form_values(tmp_path, monkeypatch):
    agent, config, app = make_app(tmp_path)
    seen: list[tuple] = []

    async def fake_fetch_models(base_url, api_key="", *, timeout=20.0, headers=None):
        seen.append(("probe", base_url, api_key, headers))
        return ["b", "a"]

    async def fake_test_chat(base_url, api_key, model, *, timeout=30.0, headers=None):
        seen.append(("test", base_url, api_key, model, headers))
        return ChatProbeResult(True, "OK", 12)

    monkeypatch.setattr(webui_api, "fetch_models", fake_fetch_models)
    monkeypatch.setattr(webui_api, "test_chat", fake_test_chat)
    async with make_client(app) as client:
        probed = await client.post(
            "/api/providers/probe",
            json={"base_url": "https://api.example.com/v1", "api_key": "k", "headers": {"x": "1"}},
        )
        assert probed.status_code == 200 and probed.json() == {"models": ["b", "a"]}
        tested = await client.post(
            "/api/providers/test",
            json={"base_url": "https://api.example.com/v1", "api_key": "k", "model": "m", "headers": {"x": "1"}},
        )
        assert tested.status_code == 200
        assert tested.json() == {"ok": True, "reply": "OK", "latency_ms": 12, "error": ""}

        assert (await client.post("/api/providers/probe", json={"base_url": " "})).status_code == 400
        assert (
            await client.post("/api/providers/test", json={"base_url": "https://x", "model": ""})
        ).status_code == 400
    assert seen[0] == ("probe", "https://api.example.com/v1", "k", {"x": "1"})
    assert seen[1] == ("test", "https://api.example.com/v1", "k", "m", {"x": "1"})
    assert config.llm.providers == []  # 探测不落盘
    await agent._llm_router.close()


async def test_probe_failure_returns_400(tmp_path, monkeypatch):
    agent, config, app = make_app(tmp_path)

    async def failing(*args, **kwargs):
        raise ProbeError("HTTP 401（API Key 无效或未填）")

    monkeypatch.setattr(webui_api, "fetch_models", failing)
    async with make_client(app) as client:
        resp = await client.post("/api/providers/probe", json={"base_url": "https://x"})
    assert resp.status_code == 400
    assert "API Key" in resp.json()["detail"]
    await agent._llm_router.close()


# ---------- 添加 / 切换 ----------


async def test_add_provider_activates_without_restart(tmp_path):
    agent, config, app = make_app(tmp_path)
    assert isinstance(agent._llm_router.current, MockProvider)
    async with make_client(app) as client:
        resp = await add_deepseek(client)
        assert resp.status_code == 200
        body = resp.json()
        assert body["saved"] is True
        assert body["legacy"] is False
        assert body["active"] == "deepseek"
        assert body["providers"] == [
            {
                "id": "deepseek",
                "type": "openai_compat",
                "name": "deepseek",
                "base_url": "https://api.deepseek.com",
                "api_key": SECRET_MASK,
                "model": "deepseek-chat",
                "models": ["deepseek-chat", "deepseek-reasoner"],
                "headers": {},
                "native_search": False,
                "thinking_effort": "",
                "active": True,
            }
        ]

    current = agent._llm_router.current
    assert isinstance(current, OpenAICompatProvider)
    assert current.config.base_url == "https://api.deepseek.com"
    assert current.config.model == "deepseek-chat"
    # 旧字段是当前服务的镜像：旧版启动器 / CLI 覆盖参数照常工作
    assert (config.llm.provider, config.llm.base_url, config.llm.api_key) == (
        "openai_compat", "https://api.deepseek.com", "sk-secret",
    )
    saved = tomllib.loads((tmp_path / "edream.toml").read_text(encoding="utf-8"))
    assert saved["llm"]["providers"][0]["api_key"] == "sk-secret"
    assert saved["llm"]["active"] == "deepseek"
    await agent._llm_router.close()


async def test_add_without_activate_keeps_current_service(tmp_path):
    agent, config, app = make_app(tmp_path)
    async with make_client(app) as client:
        await add_deepseek(client)
        resp = await client.post("/api/providers", json={"preset": "ollama", "model": "qwen3", "activate": False})
        assert resp.status_code == 200
        assert resp.json()["active"] == "deepseek"
        assert [item["id"] for item in resp.json()["providers"]] == ["deepseek", "ollama"]
    assert isinstance(agent._llm_router.current, OpenAICompatProvider)
    await agent._llm_router.close()


async def test_add_rejects_duplicates_and_invalid_config(tmp_path):
    agent, config, app = make_app(tmp_path)
    async with make_client(app) as client:
        assert (await add_deepseek(client)).status_code == 200
        assert (await add_deepseek(client)).status_code == 400  # id 重复
        bad_url = await client.post(
            "/api/providers", json={"id": "x", "base_url": "127.0.0.1:11434", "model": "m"}
        )
        assert bad_url.status_code == 400
        unknown_type = await client.post("/api/providers", json={"id": "y", "type": "nope", "model": "m"})
        assert unknown_type.status_code == 400
    assert [item.id for item in config.llm.providers] == ["deepseek"]
    await agent._llm_router.close()


async def test_switch_active_provider_is_hot(tmp_path):
    agent, config, app = make_app(tmp_path)
    async with make_client(app) as client:
        await add_deepseek(client)
        await client.post("/api/providers", json={"preset": "mock", "activate": False})

        resp = await client.post("/api/providers/active", json={"id": "mock"})
        assert resp.status_code == 200
        assert resp.json()["active"] == "mock"
        assert isinstance(agent._llm_router.current, MockProvider)
        assert config.llm.provider == "mock" and config.llm.api_key == ""

        assert (await client.post("/api/providers/active", json={"id": "nope"})).status_code == 404
    await agent._llm_router.close()


# ---------- 编辑 / 删除 ----------


async def test_update_keeps_masked_key_and_reloads_active_provider(tmp_path):
    agent, config, app = make_app(tmp_path)
    async with make_client(app) as client:
        await add_deepseek(client)
        before = agent._llm_router.current

        resp = await client.put(
            "/api/providers/deepseek",
            json={"base_url": "https://api.deepseek.com", "api_key": SECRET_MASK, "model": "deepseek-reasoner"},
        )
        assert resp.status_code == 200
        after = agent._llm_router.current
        assert after is not before and after.config.model == "deepseek-reasoner"
        assert after.config.api_key == "sk-secret"  # 掩码原样提交 = 保留
        assert resp.json()["providers"][0]["models"] == ["deepseek-chat", "deepseek-reasoner"]  # 没传就保留

        assert (await client.put("/api/providers/nope", json={"model": "m"})).status_code == 404
    await agent._llm_router.close()


async def test_delete_rules(tmp_path):
    agent, config, app = make_app(tmp_path)
    async with make_client(app) as client:
        await add_deepseek(client)
        await client.post("/api/providers", json={"preset": "mock", "activate": False})

        active = await client.delete("/api/providers/deepseek")
        assert active.status_code == 400
        assert "正在使用" in active.json()["detail"]

        assert (await client.delete("/api/providers/mock")).status_code == 200
        assert [item.id for item in config.llm.providers] == ["deepseek"]
        assert (await client.delete("/api/providers/mock")).status_code == 404
    await agent._llm_router.close()


async def test_secret_custom_headers_are_masked_and_kept(tmp_path):
    """自定义请求头里的密钥（api-key / Authorization）同样只回掩码，原样提交即保留。"""
    agent, config, app = make_app(tmp_path)
    async with make_client(app) as client:
        added = await client.post(
            "/api/providers",
            json={
                "id": "gateway",
                "base_url": "https://gw.example.com/v1",
                "api_key": "sk-main",
                "model": "m",
                "headers": {"api-key": "sk-header", "anthropic-version": "2023-06-01"},
            },
        )
        assert added.status_code == 200
        headers = added.json()["providers"][0]["headers"]
        assert headers == {"api-key": SECRET_MASK, "anthropic-version": "2023-06-01"}

        # 编辑：原样提交掩码 = 保留；整份配置写入同理
        resp = await client.put(
            "/api/providers/gateway",
            json={
                "type": "openai_compat",
                "base_url": "https://gw.example.com/v1",
                "api_key": SECRET_MASK,
                "model": "m2",
                "headers": headers,
            },
        )
        assert resp.status_code == 200
        assert config.llm.providers[0].headers == {"api-key": "sk-header", "anthropic-version": "2023-06-01"}

        current = (await client.get("/api/config")).json()
        assert current["llm"]["providers"][0]["headers"]["api-key"] == SECRET_MASK
        assert (await client.put("/api/config", json=current)).status_code == 200
        assert config.llm.providers[0].headers["api-key"] == "sk-header"
        assert config.llm.providers[0].api_key == "sk-main"
    await agent._llm_router.close()


async def test_put_config_full_reload_switches_service(tmp_path):
    """整份配置写入（设置页）同样热切换模型服务。"""
    agent, config, app = make_app(tmp_path)
    async with make_client(app) as client:
        await add_deepseek(client)  # 第一个服务自动成为当前服务
        await client.post("/api/providers", json={"preset": "mock", "activate": False})
        assert isinstance(agent._llm_router.current, OpenAICompatProvider)

        current = (await client.get("/api/config")).json()
        current["llm"]["active"] = "mock"
        resp = await client.put("/api/config", json=current)
        assert resp.status_code == 200
        assert "llm.active" in resp.json()["reloaded"]
        assert resp.json()["restart_required"] == []
    await asyncio_settle()
    assert isinstance(agent._llm_router.current, MockProvider)
    assert config.llm.provider == "mock" and config.llm.api_key == ""
    assert config.llm.providers[0].api_key == "sk-secret"  # 掩码没有把密钥冲掉
    await agent._llm_router.close()


async def asyncio_settle() -> None:
    import asyncio

    for _ in range(5):
        await asyncio.sleep(0)


async def test_first_provider_keeps_legacy_credentials(tmp_path):
    """旧 [llm] 有凭据时，第一次写服务列表要把它迁成条目：不能被新服务覆盖后写盘抹掉。"""
    from edream.config import LLMConfig

    config = AppConfig(
        memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")),
        llm=LLMConfig(
            provider="openai_compat",
            base_url="https://old.example.com/v1",
            api_key="old-key",
            model="old-model",
        ),
    )
    agent = AgentCore(config=config, llm=create_router(config.llm))
    app = create_webui_app(agent, config, config_path=tmp_path / "edream.toml")

    async with make_client(app) as client:
        resp = await client.post("/api/providers", json={"preset": "mock", "activate": True})
        body = resp.json()
        assert body["active"] == "mock"
        legacy = next(item for item in body["providers"] if item["id"] == "legacy")
        assert legacy["api_key"] == SECRET_MASK
        assert legacy["model"] == "old-model"

    saved = tomllib.loads((tmp_path / "edream.toml").read_text(encoding="utf-8"))
    entry = next(item for item in saved["llm"]["providers"] if item["id"] == "legacy")
    assert entry["api_key"] == "old-key"
    await agent._llm_router.close()


async def test_probe_requires_http_url_and_model_name(tmp_path):
    agent, config, app = make_app(tmp_path)
    async with make_client(app) as client:
        bad = await client.post("/api/providers/probe", json={"base_url": "file:///etc/passwd"})
        assert bad.status_code == 400 and "http" in bad.json()["detail"]

        no_model = await client.post(
            "/api/providers", json={"preset": "deepseek", "api_key": "k", "model": ""}
        )
        assert no_model.status_code == 400 and "模型名称" in no_model.json()["detail"]
    await agent._llm_router.close()
