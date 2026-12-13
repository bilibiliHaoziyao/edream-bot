"""插件管理器：加载 / 启停 / 安装 / 卸载 / 错误隔离。"""

from __future__ import annotations

import asyncio
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

from edream.config import AppConfig
from edream.plugins import PluginError, PluginHost, PluginManager, PluginRegistry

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


# ---------- state.json：原子写入 + 异常形态不炸 ----------

@pytest.mark.parametrize(
    "raw",
    [
        "这不是 JSON",  # 解析失败
        "[]",  # 顶层是数组
        '"x"',  # 顶层是字符串
        "null",  # 顶层是 null
        '{"disabled": "abc"}',  # disabled 不是数组（不能把字符当插件名）
        '{"disabled": [1, 2], "sources": []}',  # 元素类型不对 / sources 不是对象
    ],
)
def test_state_file_abnormal_shapes_do_not_crash(tmp_path, raw):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True)
    (plugins_dir / "state.json").write_text(raw, encoding="utf-8")

    manager = make_manager(tmp_path)
    assert manager._disabled == set()
    assert manager._sources == {}


def test_state_file_valid_shape_still_loads(tmp_path):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True)
    (plugins_dir / "state.json").write_text(
        json.dumps({"disabled": ["alpha"], "sources": {"beta": "https://example.com/b.zip"}}),
        encoding="utf-8",
    )
    manager = make_manager(tmp_path)
    assert manager._disabled == {"alpha"}
    assert manager._sources == {"beta": "https://example.com/b.zip"}


def test_save_state_is_atomic_and_leaves_no_temp_file(tmp_path):
    manager = make_manager(tmp_path)
    manager._disabled.add("alpha")
    manager._save_state()
    manager._save_state()
    state = json.loads(manager.state_path.read_text(encoding="utf-8"))
    assert state["disabled"] == ["alpha"]
    leftovers = [item.name for item in manager.plugins_dir.iterdir() if item.name.endswith(".tmp")]
    assert leftovers == []


# ---------- 备份路径穿越 ----------

def test_backup_rejects_escaping_version_and_name(tmp_path):
    manager = make_manager(tmp_path)
    write_plugin(manager.plugins_dir, "alpha")
    manager.scan()

    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("别删我", encoding="utf-8")

    for bad_version in (str(victim), "../../victim", "..", "/tmp"):
        with pytest.raises(PluginError):
            manager._backup("alpha", bad_version)
    with pytest.raises(PluginError):
        manager._backup("../evil", "1.0.0")

    assert (victim / "keep.txt").read_text(encoding="utf-8") == "别删我"


def test_backups_rejects_bad_name(tmp_path):
    manager = make_manager(tmp_path)
    with pytest.raises(PluginError):
        manager.backups("../evil")


# ---------- 模块命名空间 ----------

async def test_hyphen_and_underscore_plugins_do_not_share_module(tmp_path):
    manager = make_manager(tmp_path)
    write_plugin(manager.plugins_dir, "my-plugin", cmd="hi")
    write_plugin(manager.plugins_dir, "my_plugin", cmd="yo")
    await manager.load_all()

    items = {item["name"]: item for item in manager.list_plugins()}
    assert items["my-plugin"]["loaded"] is True
    assert items["my_plugin"]["loaded"] is True
    assert manager.registry.match_command("/hi") is not None
    assert manager.registry.match_command("/yo") is not None
    expected = {
        f"edream_plugin_{name.encode().hex()}" for name in ("my-plugin", "my_plugin")
    }
    assert expected <= set(sys.modules)

    # 卸载其中一个不能把另一个的模块摘掉
    await manager.unload("my-plugin")
    assert manager.registry.match_command("/yo") is not None
    assert f"edream_plugin_{'my_plugin'.encode().hex()}" in sys.modules


# ---------- 定时任务生命周期 ----------

SCHEDULE_PY = (
    # 计数放在模块级：不在每次 tick 里做文件 IO。
    # Windows 上高频 open(append) 会把事件循环卡死在系统调用里（CI 实测挂 13 分钟），
    # 重载后模块会被重新导入，新模块的 TICKS 天然与旧任务区分开。
    "TICKS = []\n"
    "def setup(ctx):\n"
    "    async def tick(_c):\n"
    "        TICKS.append(1)\n"
    "    ctx.schedule(0.05, tick, name='tick')\n"
)


def write_schedule_plugin(plugins_dir: Path, name: str = "ticker") -> Path:
    target = plugins_dir / name
    target.mkdir(parents=True, exist_ok=True)
    (target / "plugin.toml").write_text(
        PLUGIN_TOML.format(name=name, desc="定时", perm="schedule"), encoding="utf-8"
    )
    (target / "__init__.py").write_text(SCHEDULE_PY, encoding="utf-8")
    return target


async def test_schedule_tasks_follow_plugin_lifecycle(tmp_path):
    manager = make_manager(tmp_path)
    write_schedule_plugin(manager.plugins_dir)
    await manager.load_all()
    await manager.start()
    assert "ticker" in manager._tasks
    ticks = sys.modules[manager._records["ticker"].module_name].TICKS

    await asyncio.sleep(0.2)
    assert ticks, "定时任务没有跑起来"

    # 卸载必须取消任务，reload 后旧任务不能变幽灵
    await manager.unload("ticker")
    assert "ticker" not in manager._tasks
    frozen = len(ticks)
    await asyncio.sleep(0.2)
    assert len(ticks) == frozen, "卸载后旧任务还在写"

    # 运行期重新加载：start() 之后注册的 schedule 要补建任务
    await manager.load("ticker")
    assert manager._tasks.get("ticker")
    new_ticks = sys.modules[manager._records["ticker"].module_name].TICKS
    assert new_ticks is not ticks, "重载应当重新导入模块"
    await asyncio.sleep(0.2)
    assert new_ticks, "重载后的定时任务没有跑起来"

    await manager.stop()
    assert manager._tasks == {}


# ---------- 内置 / 用户同名 ----------

SINGLE_PY = (
    'PLUGIN_META = {"name": "__NAME__", "permissions": ["commands"]}\n'
    "def setup(ctx):\n    return None\n"
)


async def test_cannot_install_plugin_named_like_builtin(tmp_path):
    manager = make_manager(tmp_path)
    manager.register_builtin({"name": "core_demo", "permissions": ["commands"]}, lambda ctx: None)
    await manager.load_all()
    assert manager.list_plugins()[0]["builtin"] is True

    source = tmp_path / "core_demo.py"
    source.write_text(SINGLE_PY.replace("__NAME__", "core_demo"), encoding="utf-8")
    with pytest.raises(PluginError, match="内置插件"):
        await manager.install_path(source)
    with pytest.raises(PluginError, match="内置插件"):
        await manager.install_bytes("core_demo.py", source.read_bytes())

    # 内置插件的注册项没被摘掉，也仍然卸载不了
    assert manager.describe("core_demo")["builtin"] is True
    with pytest.raises(PluginError, match="内置插件"):
        await manager.uninstall("core_demo")


async def test_user_plugin_shadowing_builtin_is_ignored(tmp_path):
    manager = make_manager(tmp_path)
    manager.register_builtin({"name": "core_demo", "permissions": ["commands"]}, lambda ctx: None)
    manager.plugins_dir.mkdir(parents=True, exist_ok=True)
    (manager.plugins_dir / "core_demo.py").write_text(
        SINGLE_PY.replace("__NAME__", "core_demo"), encoding="utf-8"
    )
    manager.scan()
    names = [item["name"] for item in manager.list_plugins()]
    assert names.count("core_demo") == 2  # 内置一条 + 被忽略的用户版本（带错误说明）
    builtins = [item for item in manager.list_plugins() if item["builtin"]]
    assert len(builtins) == 1


# ---------- 注册表校验 ----------

def test_tool_name_must_match_openai_constraints():
    registry = PluginRegistry()

    async def handler(args, event):
        return "x"

    for bad in ("我的工具", "a" * 80, "foo.bar", "tool/../x", "", "a b"):
        with pytest.raises(PluginError):
            registry.add_tool("p", bad, handler, description="d")
    with pytest.raises(PluginError, match="内置工具"):
        registry.add_tool("p", "send_message", handler, description="d")
    assert registry.add_tool("p", "ok_name-1", handler, description="d").name == "ok_name-1"


def test_command_alias_conflict_leaves_nothing_registered():
    registry = PluginRegistry()

    async def handler(_ctx, event, args):
        return "x"

    registry.add_command("first", "hi", handler)
    with pytest.raises(PluginError, match="别名"):
        registry.add_command("second", "yo", handler, aliases=["hi"])
    assert registry.match_command("/yo") is None


def test_match_command_splits_on_any_whitespace():
    registry = PluginRegistry()

    async def handler(_ctx, event, args):
        return "x"

    registry.add_command("p", "feed", handler)
    assert registry.match_command("/feed\t参数") == (
        registry.match_command("/feed 参数")[0],
        "参数",
    )


# ---------- 安装形态 / 体积上限 ----------

def zip_package(name: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(f"{name}/plugin.toml", f'name = "{name}"\npermissions = ["commands"]\n')
        zf.writestr(f"{name}/__init__.py", "def setup(ctx):\n    return None\n")
    return buffer.getvalue()


async def test_install_switches_form_without_leaving_residue(tmp_path):
    manager = make_manager(tmp_path)
    single = SINGLE_PY.replace("__NAME__", "dup").encode("utf-8")

    await manager.install_bytes("dup.py", single, load=False)
    assert (manager.plugins_dir / "dup.py").is_file()

    await manager.install_bytes("dup.zip", zip_package("dup"), load=False)
    assert not (manager.plugins_dir / "dup.py").exists()
    assert (manager.plugins_dir / "dup" / "plugin.toml").is_file()

    await manager.install_bytes("dup.py", single, load=False)
    assert not (manager.plugins_dir / "dup").exists()
    assert (manager.plugins_dir / "dup.py").is_file()
    assert [item["name"] for item in manager.list_plugins()] == ["dup"]


async def test_install_bytes_rejects_oversized_payload(tmp_path, monkeypatch):
    from edream.plugins import manager as manager_module

    monkeypatch.setattr(manager_module, "MAX_DOWNLOAD_BYTES", 16)
    manager = make_manager(tmp_path)
    with pytest.raises(PluginError, match="上限"):
        await manager.install_bytes("big.py", SINGLE_PY.replace("__NAME__", "big").encode() * 8)


async def test_install_reports_auto_enabled(tmp_path):
    manager = make_manager(tmp_path)
    source = tmp_path / "greeter.py"
    source.write_text(SINGLE_PY.replace("__NAME__", "greeter"), encoding="utf-8")
    first = await manager.install_path(source, load=False)
    assert first["auto_enabled"] is False

    await manager.disable("greeter", load=False)
    again = await manager.install_path(source, load=False)
    assert again["auto_enabled"] is True
    assert again["enabled"] is True


# ---------- 生命周期 ----------

LIFECYCLE_PY = '''import pathlib


def setup(ctx):
    log = ctx.data_dir / "log.txt"

    def _append(text):
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(text)

    async def on_stop(_ctx):
        _append("stop\\n")

    ctx.on("stop", on_stop)

    class Instance:
        async def aclose(self):
            _append("close\\n")

    return Instance()
'''


async def test_stop_then_load_all_does_not_double_close(tmp_path):
    manager = make_manager(tmp_path)
    target = manager.plugins_dir / "life"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(
        PLUGIN_TOML.format(name="life", desc="生命周期", perm="hooks"), encoding="utf-8"
    )
    (target / "__init__.py").write_text(LIFECYCLE_PY, encoding="utf-8")

    await manager.load_all()
    await manager.start()
    await manager.stop()
    log = manager.plugins_dir / ".data" / "life" / "log.txt"
    assert log.read_text(encoding="utf-8") == "stop\nclose\n"

    await manager.load_all()  # stop() 已把记录标记为未加载，不会再触发一次
    assert log.read_text(encoding="utf-8") == "stop\nclose\n"


async def test_reloading_releases_previous_instance(tmp_path):
    manager = make_manager(tmp_path)
    target = manager.plugins_dir / "life"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(
        PLUGIN_TOML.format(name="life", desc="生命周期", perm="hooks"), encoding="utf-8"
    )
    (target / "__init__.py").write_text(LIFECYCLE_PY, encoding="utf-8")

    await manager.load_all()
    await manager.load("life")  # 不走 unload 直接再加载：旧实例必须被释放
    log = manager.plugins_dir / ".data" / "life" / "log.txt"
    assert log.read_text(encoding="utf-8") == "close\n"
    await manager.unload("life")
    assert log.read_text(encoding="utf-8") == "close\nstop\nclose\n"


async def test_concurrent_installs_do_not_corrupt_each_other(tmp_path):
    manager = make_manager(tmp_path)
    first = SINGLE_PY.replace("__NAME__", "dup").encode("utf-8")
    second = SINGLE_PY.replace("__NAME__", "dup").replace(
        "return None", "return object()"
    ).encode("utf-8")

    results = await asyncio.gather(
        manager.install_bytes("dup.py", first, load=False),
        manager.install_bytes("dup.py", second, load=False),
    )
    assert len(results) == 2
    assert [item["name"] for item in manager.list_plugins()] == ["dup"]
    assert (manager.plugins_dir / "dup.py").read_bytes() in (first, second)


def test_discover_reports_duplicate_names(tmp_path):
    manager = make_manager(tmp_path)
    manager.plugins_dir.mkdir(parents=True, exist_ok=True)
    (manager.plugins_dir / "a.py").write_text(
        SINGLE_PY.replace("__NAME__", "same"), encoding="utf-8"
    )
    (manager.plugins_dir / "b.py").write_text(
        SINGLE_PY.replace("__NAME__", "same"), encoding="utf-8"
    )
    manager.scan()
    names = [item["name"] for item in manager.list_plugins()]
    assert names.count("same") == 1
    assert any("同名" in item["error"] for item in manager.list_plugins() if item["error"])

