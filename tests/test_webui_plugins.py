"""WebUI 插件管理端点：列表 / 预览权限 / 安装 / 启停 / 重载 / 卸载。"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx

from edream.config import AppConfig, MemoryConfig
from edream.core import AgentCore
from edream.llm import MockProvider
from edream.plugins import PluginHost, PluginManager
from edream.webui_api import create_webui_app

PLUGIN_SOURCE = (
    'PLUGIN_META = {"name": "greeter", "version": "1.2.3", "permissions": ["commands"]}\n'
    "def setup(ctx):\n"
    "    async def handler(_c, event, args):\n"
    "        return 'hi'\n"
    "    ctx.register_command('greet', handler)\n"
)
PLUGIN_B64 = base64.b64encode(PLUGIN_SOURCE.encode("utf-8")).decode("ascii")


def make_agent(tmp_path: Path) -> AgentCore:
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")))
    return AgentCore(config=config, llm=MockProvider())


def make_manager(tmp_path: Path, agent: AgentCore) -> PluginManager:
    plugins_dir = tmp_path / "plugins"
    host = PluginHost(
        agent=agent, config=agent._config, profiles=None, plugins_dir=plugins_dir
    )
    return PluginManager(host, plugins_dir)


def make_client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:6185")


async def test_manage_list_empty_then_after_install(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    await manager.load_all()
    app = create_webui_app(agent, agent._config, plugin_manager=manager)

    async with make_client(app) as client:
        empty = await client.get("/api/plugins/manage")
        assert empty.status_code == 200
        assert empty.json() == []

        installed = await client.post(
            "/api/plugins/install",
            json={"filename": "greeter.py", "content_b64": PLUGIN_B64, "confirm": True},
        )
        assert installed.status_code == 200
        body = installed.json()
        assert body["status"] == "installed"
        assert body["plugin"]["name"] == "greeter"
        assert body["plugin"]["loaded"] is True

        listed = await client.get("/api/plugins/manage")
        names = [item["name"] for item in listed.json()]
        assert names == ["greeter"]


async def test_install_requires_permission_confirmation(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    app = create_webui_app(agent, agent._config, plugin_manager=manager)

    async with make_client(app) as client:
        preview = await client.post(
            "/api/plugins/install",
            json={"filename": "greeter.py", "content_b64": PLUGIN_B64},
        )
        assert preview.status_code == 200
        body = preview.json()
        assert body["status"] == "confirm_required"
        assert body["manifest"]["permissions"] == ["commands"]
        # 未确认不落盘
        assert manager.list_plugins() == []


async def test_inspect_returns_manifest_without_installing(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    app = create_webui_app(agent, agent._config, plugin_manager=manager)

    async with make_client(app) as client:
        resp = await client.post(
            "/api/plugins/inspect",
            json={"filename": "greeter.py", "content_b64": PLUGIN_B64},
        )
        assert resp.status_code == 200
        assert resp.json()["manifest"]["name"] == "greeter"
        assert manager.list_plugins() == []


async def test_bad_payloads_rejected(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    app = create_webui_app(agent, agent._config, plugin_manager=manager)

    async with make_client(app) as client:
        missing = await client.post("/api/plugins/install", json={})
        assert missing.status_code == 400

        bad_b64 = await client.post(
            "/api/plugins/install", json={"filename": "x.py", "content_b64": "!!!"}
        )
        assert bad_b64.status_code == 400

        bad_plugin = await client.post(
            "/api/plugins/install",
            json={
                "filename": "Bad Name.py",
                "content_b64": base64.b64encode(b"def setup(ctx):\n    return None\n").decode(),
                "confirm": True,
            },
        )
        assert bad_plugin.status_code == 400
        assert "不合法" in bad_plugin.json()["detail"]


async def test_enable_disable_reload_uninstall(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    app = create_webui_app(agent, agent._config, plugin_manager=manager)

    async with make_client(app) as client:
        await client.post(
            "/api/plugins/install",
            json={"filename": "greeter.py", "content_b64": PLUGIN_B64, "confirm": True},
        )

        disabled = await client.post("/api/plugins/greeter/disable")
        assert disabled.status_code == 200
        assert disabled.json()["plugin"]["enabled"] is False
        assert disabled.json()["plugin"]["loaded"] is False

        enabled = await client.post("/api/plugins/greeter/enable")
        assert enabled.json()["plugin"]["loaded"] is True

        reloaded = await client.post("/api/plugins/greeter/reload")
        assert reloaded.status_code == 200
        assert reloaded.json()["plugin"]["loaded"] is True

        removed = await client.post("/api/plugins/greeter/uninstall")
        assert removed.status_code == 200
        assert manager.list_plugins() == []

        unknown = await client.post("/api/plugins/greeter/explode")
        assert unknown.status_code == 404


async def test_feed_trigger_follows_live_plugin_instances(tmp_path):
    """/api/plugins 与投喂触发必须读当前在跑的实例：禁用 / 重载后不能再调启动时的快照。"""

    class FakeFeed:
        name = "feed_video"
        enabled = True
        description = "视频投喂"

        async def feed(self, user_id: str, force: bool = False):
            return []

    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    manager.register_builtin({"name": "feed_video"}, lambda ctx: FakeFeed())
    await manager.load_all()
    app = create_webui_app(
        agent, agent._config, plugins=manager.legacy_plugins(), plugin_manager=manager
    )

    async with make_client(app) as client:
        listed = await client.get("/api/plugins")
        assert [item["name"] for item in listed.json()] == ["feed_video"]

        ok = await client.post("/api/plugins/feed_video/trigger", json={"user_id": "u1"})
        assert ok.status_code == 200

        await manager.disable("feed_video")
        gone = await client.post("/api/plugins/feed_video/trigger", json={"user_id": "u1"})
        assert gone.status_code == 404
        assert (await client.get("/api/plugins")).json() == []


async def test_chat_returns_command_reply(tmp_path):
    """指令命中时决策为 silence，但 /api/chat 仍要拿到指令回复。"""
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    manager.plugins_dir.mkdir(parents=True, exist_ok=True)
    (manager.plugins_dir / "greeter.py").write_text(PLUGIN_SOURCE, encoding="utf-8")
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    app = create_webui_app(agent, agent._config, plugin_manager=manager)

    async with make_client(app) as client:
        resp = await client.post("/api/chat", json={"user_id": "u1", "message": "/greet 张三"})
    assert resp.status_code == 200
    assert resp.json()["reply"] == "hi"


async def test_check_update_and_update_endpoints(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    app = create_webui_app(agent, agent._config, plugin_manager=manager)

    routes = {
        "https://example.com/greeter-1.2.3.py": (
            "greeter-1.2.3.py",
            PLUGIN_SOURCE.encode("utf-8"),
        ),
        "https://example.com/greeter-1.3.0.py": (
            "greeter-1.3.0.py",
            PLUGIN_SOURCE.replace("1.2.3", "1.3.0").encode("utf-8"),
        ),
    }
    routes["https://example.com/greeter.json"] = (
        "greeter.json",
        json.dumps(
            {"name": "greeter", "version": "1.2.3", "url": "https://example.com/greeter-1.2.3.py"}
        ).encode(),
    )

    async def fake_download(url: str) -> tuple[str, bytes]:
        return routes[url]

    manager._download = fake_download  # type: ignore[method-assign]

    async with make_client(app) as client:
        # 确认安装必须带上预览令牌：没有令牌只会重新预览，不会把远端现在给的东西直接装上
        preview = await client.post(
            "/api/plugins/install",
            json={"url": "https://example.com/greeter.json", "confirm": True},
        )
        assert preview.json()["status"] == "confirm_required"
        installed = await client.post(
            "/api/plugins/install",
            json={
                "url": "https://example.com/greeter.json",
                "confirm": True,
                "install_token": preview.json()["install_token"],
            },
        )
        assert installed.json()["plugin"]["version"] == "1.2.3"

        routes["https://example.com/greeter.json"] = (
            "greeter.json",
            json.dumps(
                {
                    "name": "greeter",
                    "version": "1.3.0",
                    "url": "https://example.com/greeter-1.3.0.py",
                }
            ).encode(),
        )
        checked = await client.post("/api/plugins/greeter/check-update")
        assert checked.status_code == 200
        assert checked.json()["update"]["has_update"] is True

        updated = await client.post("/api/plugins/greeter/update")
        assert updated.status_code == 200
        assert updated.json()["status"] == "updated"
        assert updated.json()["plugin"]["version"] == "1.3.0"

        rolled = await client.post("/api/plugins/greeter/rollback")
        assert rolled.json()["status"] == "rolled_back"
        assert rolled.json()["plugin"]["version"] == "1.2.3"

        # 远端清单与本地一致时，更新要明确报错而不是静默重装
        routes["https://example.com/greeter.json"] = (
            "greeter.json",
            json.dumps(
                {
                    "name": "greeter",
                    "version": "1.2.3",
                    "url": "https://example.com/greeter-1.2.3.py",
                }
            ).encode(),
        )
        stale = await client.post("/api/plugins/greeter/update")
        assert stale.status_code == 400
        assert "已是最新" in stale.json()["detail"]


async def test_endpoints_404_without_manager(tmp_path):
    agent = make_agent(tmp_path)
    app = create_webui_app(agent, agent._config)

    async with make_client(app) as client:
        listed = await client.get("/api/plugins/manage")
        assert listed.status_code == 200
        assert listed.json() == []

        install = await client.post(
            "/api/plugins/install",
            json={"filename": "greeter.py", "content_b64": PLUGIN_B64, "confirm": True},
        )
        assert install.status_code == 404
