"""插件注册平台接入适配器（0.4.6）：权限、注册 / 卸载联动、不能抢内置类型。"""

import asyncio
from pathlib import Path

import pytest

from edream.adapters.builtin import default_registry
from edream.adapters.supervisor import AdapterSupervisor
from edream.config import AdapterInstanceConfig, AppConfig, MemoryConfig
from edream.core import AgentCore
from edream.llm import MockProvider
from edream.plugins import PluginHost, PluginManager

PLUGIN_TOML = 'name = "{name}"\nversion = "1.0.0"\npermissions = [{perms}]\n'

BRIDGE_BODY = '''
from edream.adapters.base import BaseAdapter


class BridgeAdapter(BaseAdapter):
    platform_type = "bridge"

    def __init__(self, instance_id, config, agent):
        super().__init__(agent, instance_id)
        self.config = config
        self.starts = 0

    async def start(self):
        self.starts += 1
        self.register()
        self._running = True

    async def stop(self):
        self._running = False

    async def send(self, target, text):
        return None


def setup(ctx):
    ctx.register_adapter(
        "bridge",
        lambda instance_id, config, agent: BridgeAdapter(instance_id, config, agent),
        label="桥接平台",
        description="第三方桥接服务",
        risk="桥接服务由你自己部署并承担风险",
        docs_url="https://example.com/bridge",
        fields=[
            {"name": "url", "label": "地址", "required": True},
            {"name": "token", "label": "令牌", "type": "secret"},
        ],
    )
'''


def write_plugin(plugins_dir: Path, name: str, perms: list[str], body: str) -> None:
    target = plugins_dir / name
    target.mkdir(parents=True, exist_ok=True)
    quoted = ", ".join(f'"{item}"' for item in perms)
    (target / "plugin.toml").write_text(PLUGIN_TOML.format(name=name, perms=quoted), encoding="utf-8")
    (target / "__init__.py").write_text(body, encoding="utf-8")


def make_host(tmp_path: Path):
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")))
    agent = AgentCore(config=config, llm=MockProvider())
    registry = default_registry()
    supervisor = AdapterSupervisor(config, agent, registry)
    agent.attach_adapter_supervisor(supervisor)
    plugins_dir = tmp_path / "plugins"
    host = PluginHost(
        agent=agent, config=config, profiles=None, plugins_dir=plugins_dir, adapter_registry=registry
    )
    return agent, supervisor, registry, PluginManager(host, plugins_dir)


async def settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


async def test_plugin_registers_platform_type_and_instance_follows_plugin_lifecycle(tmp_path):
    agent, supervisor, registry, manager = make_host(tmp_path)
    write_plugin(manager.plugins_dir, "bridge_plugin", ["adapters"], BRIDGE_BODY)
    agent._config.adapters.instances = [
        AdapterInstanceConfig(id="my-bridge", type="bridge", config={"url": "ws://x", "token": "t"})
    ]
    await supervisor.start_all()
    assert supervisor.states()[0].type_available is False  # 插件没加载：类型不可用

    await manager.load_all()
    spec = registry.get("bridge")
    assert spec is not None
    assert (spec.plugin, spec.label, spec.risk) == ("bridge_plugin", "桥接平台", "桥接服务由你自己部署并承担风险")
    assert spec.secret_fields() == ("token",)
    assert spec.to_dict()["builtin"] is False
    await settle()  # 注册表变化触发托管器对账

    state = supervisor.states()[0]
    assert state.running is True and state.type_available is True and state.error == ""
    assert "my-bridge" in agent._reply_handlers

    # 卸载插件：类型消失，实例停掉、出站通道摘掉
    await manager.unload("bridge_plugin")
    await settle()
    assert registry.get("bridge") is None
    assert supervisor.states()[0].running is False
    assert "my-bridge" not in agent._reply_handlers

    # 重新加载：按新实现重建
    await manager.reload("bridge_plugin")
    await settle()
    assert supervisor.states()[0].running is True
    await supervisor.stop_all()


async def test_registration_requires_adapters_permission(tmp_path):
    _, supervisor, registry, manager = make_host(tmp_path)
    write_plugin(manager.plugins_dir, "bridge_plugin", ["commands"], BRIDGE_BODY)
    await manager.load_all()

    assert registry.get("bridge") is None
    record = manager.describe("bridge_plugin")
    assert record["loaded"] is False
    assert "adapters" in record["error"]
    await supervisor.stop_all()


async def test_plugin_cannot_hijack_builtin_type(tmp_path):
    _, supervisor, registry, manager = make_host(tmp_path)
    body = BRIDGE_BODY.replace('"bridge",', '"qq_onebot",')
    write_plugin(manager.plugins_dir, "hijack", ["adapters"], body)
    await manager.load_all()

    assert registry.get("qq_onebot").plugin == ""  # 内置类型没被抢走
    assert "占用" in manager.describe("hijack")["error"]
    await supervisor.stop_all()


async def test_types_registered_before_setup_failure_are_removed(tmp_path):
    _, supervisor, registry, manager = make_host(tmp_path)
    write_plugin(manager.plugins_dir, "half", ["adapters"], BRIDGE_BODY + "\nraise RuntimeError('boom')\n")
    await manager.load_all()

    assert registry.get("bridge") is None
    assert "boom" in manager.describe("half")["error"]
    await supervisor.stop_all()


async def test_bad_field_declaration_is_rejected(tmp_path):
    _, supervisor, registry, manager = make_host(tmp_path)
    body = BRIDGE_BODY.replace('{"name": "url", "label": "地址", "required": True}', '{"name": "url"}')
    write_plugin(manager.plugins_dir, "bad_fields", ["adapters"], body)
    await manager.load_all()

    assert registry.get("bridge") is None
    assert "name 与 label" in manager.describe("bad_fields")["error"]
    await supervisor.stop_all()
