"""插件管理器：加载 / 启停 / 安装 / 卸载 / 错误隔离。"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from edream.config import AppConfig
from edream.plugins import PluginError, PluginHost, PluginManager

PLUGIN_TOML = """name = "{name}"
version = "1.0.0"
description = "{desc}"
permissions = ["{perm}"]
"""

PLUGIN_PY = """def setup(ctx):
    async def handler(_ctx, event, args):
        return "ok"

    ctx.register_command("{cmd}", handler)
    return object()
"""


class FakeAgent:
    def __init__(self) -> None:
        self.replies: list[tuple[object, str]] = []

    async def deliver_reply(self, event, reply: str, *, remember: bool = True) -> bool:
        self.replies.append((event, reply))
        return True

    async def deliver_proactive(self, platform: str, user_id: str, text: str) -> bool:
        return True


def make_manager(tmp_path: Path, *, timeout: float = 5.0) -> PluginManager:
    plugins_dir = tmp_path / "plugins"
    host = PluginHost(agent=FakeAgent(), config=AppConfig(), profiles=None, plugins_dir=plugins_dir)
    return PluginManager(host, plugins_dir, timeout=timeout)


def write_plugin(plugins_dir: Path, name: str, *, cmd: str = "hi", perm: str = "commands") -> Path:
    target = plugins_dir / name
    target.mkdir(parents=True, exist_ok=True)
    (target / "plugin.toml").write_text(
        PLUGIN_TOML.format(name=name, desc=f"{name} 插件", perm=perm), encoding="utf-8"
    )
    (target / "__init__.py").write_text(PLUGIN_PY.format(cmd=cmd), encoding="utf-8")
    return target


async def test_load_all_and_list(tmp_path):
    manager = make_manager(tmp_path)
    write_plugin(manager.plugins_dir, "alpha")
    await manager.load_all()

    items = manager.list_plugins()
    assert [item["name"] for item in items] == ["alpha"]
    assert items[0]["loaded"] is True
    assert items[0]["enabled"] is True
    assert items[0]["counts"]["commands"] == 1
    assert manager.registry.match_command("/hi 张三") is not None


async def test_disabled_plugin_not_loaded_and_state_persisted(tmp_path):
    manager = make_manager(tmp_path)
    write_plugin(manager.plugins_dir, "alpha")
    await manager.load_all()
    await manager.disable("alpha")

    state = json.loads(manager.state_path.read_text(encoding="utf-8"))
    assert state["disabled"] == ["alpha"]
    assert manager.registry.match_command("/hi") is None

    reloaded = make_manager(tmp_path)
    await reloaded.load_all()
    assert reloaded.list_plugins()[0]["loaded"] is False
    await reloaded.enable("alpha")
    assert reloaded.list_plugins()[0]["loaded"] is True


async def test_setup_failure_isolated(tmp_path):
    manager = make_manager(tmp_path)
    write_plugin(manager.plugins_dir, "good")
    bad = manager.plugins_dir / "bad"
    bad.mkdir(parents=True)
    (bad / "plugin.toml").write_text(
        PLUGIN_TOML.format(name="bad", desc="坏的", perm="commands"), encoding="utf-8"
    )
    (bad / "__init__.py").write_text("def setup(ctx):\n    raise RuntimeError('boom')\n", encoding="utf-8")

    await manager.load_all()
    items = {item["name"]: item for item in manager.list_plugins()}
    assert items["good"]["loaded"] is True
    assert items["bad"]["loaded"] is False
    assert "boom" in items["bad"]["error"]


async def test_missing_setup_entry_reports_error(tmp_path):
    manager = make_manager(tmp_path)
    target = manager.plugins_dir / "noentry"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(
        PLUGIN_TOML.format(name="noentry", desc="无入口", perm="commands"), encoding="utf-8"
    )
    (target / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
    await manager.load_all()
    assert "setup" in manager.list_plugins()[0]["error"]


async def test_undeclared_permission_blocks_registration(tmp_path):
    manager = make_manager(tmp_path)
    target = manager.plugins_dir / "sneaky"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(
        PLUGIN_TOML.format(name="sneaky", desc="越权", perm="commands"), encoding="utf-8"
    )
    (target / "__init__.py").write_text(
        "def setup(ctx):\n"
        "    ctx.register_tool('t', lambda a, e: 'x', description='d')\n",
        encoding="utf-8",
    )
    await manager.load_all()
    assert "未声明权限" in manager.list_plugins()[0]["error"]


async def test_install_single_file_and_uninstall(tmp_path):
    manager = make_manager(tmp_path)
    source = tmp_path / "greeter.py"
    source.write_text(
        'PLUGIN_META = {"name": "greeter", "permissions": ["commands"]}\n'
        "def setup(ctx):\n"
        "    async def h(_c, e, a):\n        return 'hi'\n"
        "    ctx.register_command('greet', h)\n",
        encoding="utf-8",
    )
    described = await manager.install_path(source)
    assert described["name"] == "greeter"
    assert described["loaded"] is True
    assert (manager.plugins_dir / "greeter.py").is_file()

    await manager.uninstall("greeter")
    assert not (manager.plugins_dir / "greeter.py").exists()
    assert manager.list_plugins() == []


async def test_install_zip_package(tmp_path):
    manager = make_manager(tmp_path)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("weather/plugin.toml", 'name = "weather"\npermissions = ["commands"]\n')
        zf.writestr(
            "weather/__init__.py",
            "def setup(ctx):\n"
            "    async def h(_c, e, a):\n        return 'sunny'\n"
            "    ctx.register_command('weather', h)\n",
        )
    described = await manager.install_bytes("weather.zip", buffer.getvalue())
    assert described["loaded"] is True
    assert (manager.plugins_dir / "weather" / "plugin.toml").is_file()


async def test_uninstall_unknown_plugin_raises(tmp_path):
    manager = make_manager(tmp_path)
    with pytest.raises(PluginError, match="未安装"):
        await manager.uninstall("ghost")


async def test_builtin_cannot_be_uninstalled(tmp_path):
    manager = make_manager(tmp_path)
    manager.register_builtin(
        {"name": "core_demo", "permissions": ["commands"]}, lambda ctx: None
    )
    await manager.load_all()
    assert manager.list_plugins()[0]["builtin"] is True
    with pytest.raises(PluginError, match="内置插件"):
        await manager.uninstall("core_demo")


async def test_reload_picks_up_new_command(tmp_path):
    manager = make_manager(tmp_path)
    target = write_plugin(manager.plugins_dir, "alpha", cmd="hi")
    await manager.load_all()
    assert manager.registry.match_command("/hi") is not None

    (target / "__init__.py").write_text(PLUGIN_PY.format(cmd="hello"), encoding="utf-8")
    await manager.reload("alpha")
    assert manager.registry.match_command("/hi") is None
    assert manager.registry.match_command("/hello") is not None


async def test_sync_handlers_rejected_for_all_kinds(tmp_path):
    """同步 handler 会阻塞事件循环，必须在注册时就拒绝并给出明确原因。"""
    manager = make_manager(tmp_path)
    cases = {
        "sync_cmd": (
            "commands",
            "def setup(ctx):\n"
            "    def h(_c, e, a):\n        return 'x'\n"
            "    ctx.register_command('c', h)\n",
        ),
        "sync_tool": (
            "tools",
            "def setup(ctx):\n"
            "    def h(a, e):\n        return 'x'\n"
            "    ctx.register_tool('t', h, description='d')\n",
        ),
        "sync_hook": (
            "hooks",
            "def setup(ctx):\n"
            "    def h(_c, e):\n        return None\n"
            "    ctx.on('message', h)\n",
        ),
        "sync_sched": (
            "schedule",
            "def setup(ctx):\n"
            "    def h(_c):\n        return None\n"
            "    ctx.schedule(60, h)\n",
        ),
    }
    for name, (perm, body) in cases.items():
        target = manager.plugins_dir / name
        target.mkdir(parents=True)
        (target / "plugin.toml").write_text(
            PLUGIN_TOML.format(name=name, desc=name, perm=perm), encoding="utf-8"
        )
        (target / "__init__.py").write_text(body, encoding="utf-8")

    await manager.load_all()
    errors = {item["name"]: item["error"] for item in manager.list_plugins()}
    for name in cases:
        assert "必须是 async def" in errors[name], f"{name}: {errors.get(name)}"


async def test_legacy_plugins_exposes_instances(tmp_path):
    manager = make_manager(tmp_path)
    write_plugin(manager.plugins_dir, "alpha")
    await manager.load_all()
    legacy = manager.legacy_plugins()
    assert len(legacy) == 1
    assert hasattr(legacy[0], "name") or legacy[0] is not None
