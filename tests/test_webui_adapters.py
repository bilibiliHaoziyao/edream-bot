"""WebUI 平台接入 API（0.4.6）：添加式实例的增删改查即时生效，密钥回掩码。"""

import tomllib

import httpx
import pytest

from edream.adapters.base import AdapterTypeSpec, BaseAdapter, FieldSpec
from edream.adapters.builtin import default_registry
from edream.adapters.supervisor import AdapterSupervisor
from edream.config import AppConfig, MemoryConfig
from edream.core import AgentCore
from edream.llm import MockProvider
from edream.webui_api import SECRET_MASK, create_webui_app


class FakeAdapter(BaseAdapter):
    """记录启停次数的假平台；出站通道按真实实现挂到 agent 上。"""

    platform_type = "fake"

    def __init__(self, instance_id: str, config: dict, agent: AgentCore) -> None:
        super().__init__(agent, instance_id)
        self.config = config
        self.starts = 0
        self.stops = 0

    async def start(self) -> None:
        self.starts += 1
        self._running = True
        self.register()

    async def stop(self) -> None:
        self.stops += 1
        self._running = False

    async def send(self, target, text) -> None:  # pragma: no cover — 测试不发出站
        return None


FAKE_SPEC = AdapterTypeSpec(
    type="fake",
    label="假平台",
    description="测试用",
    risk="仅测试",
    fields=(
        FieldSpec("url", "地址", required=True),
        FieldSpec("token", "令牌", type="secret"),
        FieldSpec("readonly", "只读", type="bool", default=False),
    ),
    factory=lambda instance_id, config, agent: FakeAdapter(instance_id, config, agent),
    callback_info=lambda config: {"url": config.get("url", ""), "note": "测试"},
)


def make_client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:6185")


def make_app(tmp_path):
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")))
    agent = AgentCore(config=config, llm=MockProvider())
    registry = default_registry()
    registry.register(FAKE_SPEC)
    supervisor = AdapterSupervisor(config, agent, registry)
    agent.attach_adapter_supervisor(supervisor)
    app = create_webui_app(
        agent,
        config,
        config_path=tmp_path / "edream.toml",
        adapter_supervisor=supervisor,
    )
    return agent, supervisor, app


def running_adapter(supervisor: AdapterSupervisor, instance_id: str) -> FakeAdapter:
    return supervisor._running[instance_id].adapter


# ---------- 平台类型 ----------


async def test_types_list_includes_builtin_and_registered(tmp_path):
    agent, supervisor, app = make_app(tmp_path)
    async with make_client(app) as client:
        body = (await client.get("/api/adapters")).json()
    types = {item["type"]: item for item in body["types"]}
    assert {"qq_official", "qq_onebot", "wechat_ilink", "wecom", "douyin", "bilibili", "fake"} <= set(types)
    assert types["fake"]["plugin"] == "" and types["fake"]["builtin"] is True
    assert types["bilibili"]["risk"] and types["douyin"]["risk"]
    assert [field["name"] for field in types["fake"]["fields"]] == ["url", "token", "readonly"]
    assert body["instances"] == []
    await supervisor.stop_all()


async def test_without_supervisor_only_lists_types(tmp_path):
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")))
    agent = AgentCore(config=config, llm=MockProvider())
    app = create_webui_app(agent, config, config_path=tmp_path / "edream.toml")
    async with make_client(app) as client:
        listed = (await client.get("/api/adapters")).json()
        assert listed["instances"] == []
        assert any(item["type"] == "qq_onebot" for item in listed["types"])
        resp = await client.post("/api/adapters", json={"type": "qq_onebot", "config": {"ws_url": "ws://x"}})
    assert resp.status_code == 404


# ---------- 添加 ----------


async def test_add_instance_starts_immediately_and_masks_secret(tmp_path):
    agent, supervisor, app = make_app(tmp_path)
    async with make_client(app) as client:
        resp = await client.post(
            "/api/adapters",
            json={"type": "fake", "name": "我的平台", "config": {"url": "ws://x", "token": "s3cret"}},
        )
        assert resp.status_code == 200
        instance = resp.json()["instance"]
        assert instance["id"] == "fake"  # 没填 id 时用平台类型名
        assert instance["name"] == "我的平台"
        assert instance["type_label"] == "假平台"
        assert instance["running"] is True
        assert instance["config"] == {"url": "ws://x", "token": SECRET_MASK, "readonly": False}
        assert instance["callback"] == {"url": "ws://x", "note": "测试"}
        assert "fake" in agent._reply_handlers  # 出站通道已挂上

        status = (await client.get("/api/status")).json()
        assert status["adapters"] == [
            {"id": "fake", "type": "fake", "name": "我的平台", "enabled": True, "connected": True, "error": ""}
        ]
        listed = (await client.get("/api/adapters")).json()["instances"]
        assert listed[0]["config"]["token"] == SECRET_MASK

    saved = tomllib.loads((tmp_path / "edream.toml").read_text(encoding="utf-8"))
    assert saved["adapters"]["instances"][0]["config"]["token"] == "s3cret"
    await supervisor.stop_all()


async def test_add_validates_type_and_config(tmp_path):
    agent, supervisor, app = make_app(tmp_path)
    async with make_client(app) as client:
        for payload in (
            {"type": "nope", "config": {}},
            {"type": "fake", "config": {}},  # 缺必填
            {"type": "fake", "config": {"url": "x", "typo": 1}},  # 拼错的键
            {"type": "fake", "config": {"url": "x", "readonly": "yes"}},  # 类型不对
            {"type": "fake", "id": "console", "config": {"url": "x"}},  # 保留名
            {"type": "fake", "id": "Bad Id", "config": {"url": "x"}},
        ):
            resp = await client.post("/api/adapters", json=payload)
            assert resp.status_code == 400, payload
            assert "detail" in resp.json()

        ok = await client.post("/api/adapters", json={"type": "fake", "id": "a", "config": {"url": "x"}})
        assert ok.status_code == 200
        dup = await client.post("/api/adapters", json={"type": "fake", "id": "a", "config": {"url": "x"}})
        assert dup.status_code == 400
    assert agent._config.adapters.instances[0].config == {"url": "x", "token": "", "readonly": False}
    await supervisor.stop_all()


# ---------- 编辑 / 停用 / 删除 / 重启 ----------


async def test_update_rebuilds_on_change_and_keeps_masked_secret(tmp_path):
    agent, supervisor, app = make_app(tmp_path)
    async with make_client(app) as client:
        await client.post("/api/adapters", json={"type": "fake", "config": {"url": "ws://old", "token": "keep"}})
        first = running_adapter(supervisor, "fake")

        resp = await client.put(
            "/api/adapters/fake",
            json={"name": "改名", "enabled": True, "config": {"url": "ws://new", "token": SECRET_MASK}},
        )
        assert resp.status_code == 200
        second = running_adapter(supervisor, "fake")
        assert second is not first and first.stops == 1 and second.starts == 1
        assert second.config == {"url": "ws://new", "token": "keep", "readonly": False}
        assert resp.json()["instance"]["name"] == "改名"

        # 停用：停掉并摘掉出站通道
        resp = await client.put(
            "/api/adapters/fake",
            json={"enabled": False, "config": {"url": "ws://new", "token": SECRET_MASK}},
        )
        assert resp.json()["instance"]["running"] is False
        assert second.stops == 1
        assert "fake" not in agent._reply_handlers

        # 改参数同时重新启用
        resp = await client.put(
            "/api/adapters/fake",
            json={"enabled": True, "config": {"url": "ws://third", "token": ""}},
        )
        assert resp.json()["instance"]["running"] is True
        assert running_adapter(supervisor, "fake").config["token"] == ""  # 清空即清除

        missing = await client.put("/api/adapters/nope", json={"config": {}})
        assert missing.status_code == 404
    await supervisor.stop_all()


async def test_delete_stops_instance_and_clears_config(tmp_path):
    agent, supervisor, app = make_app(tmp_path)
    async with make_client(app) as client:
        await client.post("/api/adapters", json={"type": "fake", "config": {"url": "x"}})
        adapter = running_adapter(supervisor, "fake")

        resp = await client.delete("/api/adapters/fake")
        assert resp.status_code == 200
        assert adapter.stops == 1
        assert "fake" not in agent._reply_handlers
        assert (await client.get("/api/adapters")).json()["instances"] == []
        assert (await client.delete("/api/adapters/fake")).status_code == 404

    saved = tomllib.loads((tmp_path / "edream.toml").read_text(encoding="utf-8"))
    assert saved["adapters"]["instances"] == []
    await supervisor.stop_all()


async def test_restart_rebuilds_even_without_config_change(tmp_path):
    agent, supervisor, app = make_app(tmp_path)
    async with make_client(app) as client:
        await client.post("/api/adapters", json={"type": "fake", "config": {"url": "x"}})
        first = running_adapter(supervisor, "fake")

        resp = await client.post("/api/adapters/fake/restart")
        assert resp.status_code == 200
        assert resp.json()["instance"]["running"] is True
        assert first.stops == 1
        assert running_adapter(supervisor, "fake") is not first
        assert (await client.post("/api/adapters/nope/restart")).status_code == 404
    await supervisor.stop_all()


async def test_start_failure_is_reported_on_the_instance(tmp_path):
    agent, supervisor, app = make_app(tmp_path)

    def failing(instance_id, config, agent_ref):
        raise RuntimeError("端口被占用")

    supervisor.registry.register(
        AdapterTypeSpec(type="broken", label="起不来", fields=(FieldSpec("url", "地址"),), factory=failing)
    )
    async with make_client(app) as client:
        resp = await client.post("/api/adapters", json={"type": "broken", "config": {"url": "x"}})
        assert resp.status_code == 200  # 配置已保存，错误显示在实例上
        instance = resp.json()["instance"]
        assert instance["running"] is False
        assert instance["error"] == "端口被占用"
        assert "broken" not in agent._reply_handlers
    await supervisor.stop_all()
