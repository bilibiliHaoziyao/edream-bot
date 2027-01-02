"""阶段三：核心运维——/restart、/shutdown、/new、全服好感度、定时重启、本地安装核心。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path

from edream.config import AppConfig, MemoryConfig
from edream.core import AgentCore, MessageEvent
from edream.core.ops import next_restart_at, parse_hhmm, restart_due, valid_hhmm
from edream.core.runtime import RESTART_EXIT_CODE, RuntimeControl
from edream.llm import MockProvider
from edream.memory.profile import UserProfileStore
from edream.plugins import PluginHost, PluginManager
from edream.plugins import system as system_plugin


async def make_agent_with_control(tmp_path: Path, **kwargs):
    config = AppConfig(memory=MemoryConfig(enabled=True, db_path=str(tmp_path / "mem.db")), **kwargs)
    profiles = UserProfileStore(tmp_path / "mem.db")
    agent = AgentCore(config=config, llm=MockProvider(), profiles=profiles)
    control = RuntimeControl()
    host = PluginHost(
        agent=agent,
        config=config,
        profiles=profiles,
        plugins_dir=tmp_path / "plugins",
        config_path=tmp_path / "edream.toml",
        runtime=control,
    )
    manager = PluginManager(host, host.plugins_dir)
    manager.register_builtin(system_plugin.MANIFEST, system_plugin.setup, yield_commands=True)
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    return agent, manager, control, profiles


def capture(agent: AgentCore) -> list[str]:
    replies: list[str] = []

    async def handler(event: MessageEvent, reply: str) -> None:
        replies.append(reply)

    agent.register_reply_handler("console", handler)
    agent.register_reply_handler("qq_onebot", handler)
    return replies


async def ask(agent: AgentCore, content: str, *, user_id: str = "me", platform: str = "console") -> None:
    await agent.run_for_event(MessageEvent(platform=platform, user_id=user_id, content=content))


# ---------- /new ----------


async def test_new_command_clears_session_and_is_available_to_everyone(tmp_path):
    agent, _manager, _control, _profiles = await make_agent_with_control(tmp_path)
    replies = capture(agent)

    await ask(agent, "你好呀", user_id="u1")
    assert agent.history_for("private:u1")

    await ask(agent, "/new", user_id="u1", platform="qq_onebot")
    assert "新话题" in replies[-1]
    assert any("你好呀" in item["content"] for item in agent.history_for("private:u1"))
    await ask(agent, "/new", user_id="u1")
    assert all("你好呀" not in item["content"] for item in agent.history_for("private:u1"))


# ---------- /restart /shutdown ----------


async def test_restart_and_shutdown_are_admin_only_and_trigger_control(tmp_path):
    agent, _manager, control, _profiles = await make_agent_with_control(tmp_path)
    replies = capture(agent)

    await ask(agent, "/restart", user_id="u1", platform="qq_onebot")
    assert "仅管理员可用" in replies[-1]
    await ask(agent, "/shutdown", user_id="u1", platform="qq_onebot")
    assert "仅管理员可用" in replies[-1]
    assert not control.restart_requested and not control.shutdown_requested

    await ask(agent, "/restart")
    assert "正在重启" in replies[-1]
    await asyncio.sleep(1.0)
    assert control.restart_requested

    await ask(agent, "/shutdown")
    assert "正在关闭" in replies[-1]
    await asyncio.sleep(1.0)
    assert control.shutdown_requested


async def test_restart_reports_when_not_in_service_mode(tmp_path):
    """没有 RuntimeControl（例如 cli chat / 测试装配）时如实说明，不静默。"""
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")))
    agent = AgentCore(config=config, llm=MockProvider())
    host = PluginHost(agent=agent, config=config, profiles=None, plugins_dir=tmp_path / "plugins")
    manager = PluginManager(host, host.plugins_dir)
    manager.register_builtin(system_plugin.MANIFEST, system_plugin.setup, yield_commands=True)
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    replies = capture(agent)

    await ask(agent, "/restart")
    assert "无法重启" in replies[-1]
    await ask(agent, "/shutdown")
    assert "无法关闭" in replies[-1]


def test_restart_exit_code_is_stable():
    assert RESTART_EXIT_CODE == 75


# ---------- 全服好感度 ----------


async def test_relations_command_lists_all_users_sorted(tmp_path):
    from edream.core.relation import ScoreDelta

    agent, _manager, _control, profiles = await make_agent_with_control(tmp_path)
    assert agent.relation_engine is not None
    engine = agent.relation_engine
    engine.apply("u1", ScoreDelta(8.0, 6.0, "聊得来", "llm"), 100.0)
    engine.apply("u2", ScoreDelta(20.0, 20.0, "超级熟", "llm"), 101.0)
    profiles.update("u1", {"nickname": "小明"})
    replies = capture(agent)

    await ask(agent, "/relations")
    text = replies[-1]
    assert "全服好感度" in text
    assert "u2" in text and "u1" in text
    assert "小明（u1）" in text
    assert text.index("u2") < text.index("小明（u1）")  # 综合分高的排前面
    assert "综合分" in text and "好感" in text and "信任" in text

    await ask(agent, "/relations 1")
    assert "全服好感度（共 1 位用户" in replies[-1]

    await ask(agent, "/好感", platform="qq_onebot", user_id="u1")
    assert "仅管理员可用" in replies[-1]


# ---------- 定时重启 ----------


def test_hhmm_parsing_and_validation():
    assert parse_hhmm("04:30") == (4, 30)
    assert parse_hhmm("4:05") == (4, 5)
    assert parse_hhmm("23:59") == (23, 59)
    assert parse_hhmm("24:00") is None
    assert parse_hhmm("noon") is None
    assert valid_hhmm("") and valid_hhmm("00:00") and not valid_hhmm("4点半")


def test_interval_restart_due_logic():
    started = datetime(2026, 12, 25, 10, 0, 0)
    # 间隔 6 小时：10:00 起算，16:00 才到期
    assert not restart_due(
        started + timedelta(hours=5, minutes=59), started_at=started, last_triggered=None,
        interval_hours=6, at="",
    )
    assert restart_due(
        started + timedelta(hours=6), started_at=started, last_triggered=None,
        interval_hours=6, at="",
    )
    # 触发过一次后重新从触发时间起算
    triggered = started + timedelta(hours=6)
    assert not restart_due(
        triggered + timedelta(hours=1), started_at=started, last_triggered=triggered,
        interval_hours=6, at="",
    )
    assert restart_due(
        triggered + timedelta(hours=6), started_at=started, last_triggered=triggered,
        interval_hours=6, at="",
    )


def test_daily_restart_at_is_skipped_if_already_past_on_startup():
    started = datetime(2026, 12, 25, 10, 0, 0)
    # 每天 04:00：启动时 10:00 已经过了今天 04:00 → 下次是明天 04:00
    target = next_restart_at(started, started_at=started, last_triggered=None, interval_hours=0, at="04:00")
    assert target == datetime(2026, 12, 26, 4, 0, 0)
    # 每天 12:00：启动时还没到 → 今天 12:00
    target = next_restart_at(started, started_at=started, last_triggered=None, interval_hours=0, at="12:00")
    assert target == datetime(2026, 12, 25, 12, 0, 0)
    assert restart_due(datetime(2026, 12, 25, 12, 0, 5), started_at=started, last_triggered=None,
                       interval_hours=0, at="12:00")
    # 每天 12:00 触发过：当天不再触发，下次是明天
    triggered = datetime(2026, 12, 25, 12, 0, 5)
    assert not restart_due(datetime(2026, 12, 25, 15, 0, 0), started_at=started,
                           last_triggered=triggered, interval_hours=0, at="12:00")
    # 两条规则同时配置：取较早的那个
    target = next_restart_at(started, started_at=started, last_triggered=None, interval_hours=1, at="12:00")
    assert target == datetime(2026, 12, 25, 11, 0, 0)


def test_ops_config_validation_and_defaults():
    cfg = AppConfig()
    assert cfg.ops.restart_interval_hours == 0.0
    assert cfg.ops.restart_at == ""
    assert cfg.ops.restart_enabled is False
    cfg.validate()

    cfg.apply_runtime_patch({"ops": {"restart_interval_hours": 12.0, "restart_at": "04:30"}})
    assert cfg.ops.restart_enabled is True

    for bad in ("4点半", "25:00", "12:60", "abc"):
        try:
            cfg.apply_runtime_patch({"ops": {"restart_at": bad}})
        except ValueError:
            continue
        raise AssertionError(f"非法时刻 {bad!r} 应当被拒绝")


# ---------- 本地安装核心 ----------


def test_local_core_install_switches_and_validates(tmp_path):
    import json
    import zipfile

    from launcher.core import paths as launcher_paths
    from launcher.core.bootstrap import BootstrapError, CoreManager

    exe = "edream.exe" if launcher_paths.sys.platform == "win32" else "edream"

    def make_zip(path: Path, version: str, launcher_version: str = "1.0.0") -> Path:
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr(exe, "binary")
            zf.writestr(
                "core.json",
                json.dumps({"version": version, "launcher_version": launcher_version}),
            )
        return path

    manager = CoreManager(root=tmp_path / "runtime")
    package = make_zip(tmp_path / "core-local.zip", "0.6.0")
    result = manager.install_local(package)
    assert result["version"] == "0.6.0" and result["local"] is True
    assert manager.installed_version() == "0.6.0"
    assert manager.is_ready() is True

    # 再装一个：走切换 + 清理旧目录
    result2 = manager.install_local(make_zip(tmp_path / "core-local-2.zip", "0.6.1"))
    assert result2["version"] == "0.6.1"
    assert manager.installed_version() == "0.6.1"

    # 版本号不对的包装不上
    broken = tmp_path / "broken.zip"
    with zipfile.ZipFile(broken, "w") as zf:
        zf.writestr(exe, "binary")
        zf.writestr("core.json", json.dumps({"version": ""}))
    try:
        manager.install_local(broken)
    except BootstrapError as exc:
        assert "version" in str(exc)
    else:
        raise AssertionError("缺少 version 的包应当被拒绝")

    # 不存在的路径
    try:
        manager.install_local(tmp_path / "missing.zip")
    except BootstrapError as exc:
        assert "不存在" in str(exc)
    else:
        raise AssertionError("不存在的本地包应当报错")


def test_local_core_install_rejects_core_requiring_newer_launcher(tmp_path):
    import json
    import zipfile

    from launcher.core import paths as launcher_paths
    from launcher.core.bootstrap import CoreManager, CoreTooNewError

    exe = "edream.exe" if launcher_paths.sys.platform == "win32" else "edream"
    package = tmp_path / "too-new.zip"
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr(exe, "binary")
        zf.writestr(
            "core.json",
            json.dumps({"version": "9.9.9", "launcher_version": "99.0.0"}),
        )
    manager = CoreManager(root=tmp_path / "runtime")
    try:
        manager.install_local(package)
    except CoreTooNewError as exc:
        assert "请升级启动器" in str(exc)
    else:
        raise AssertionError("要求更高启动器版本的核心包应当被拒绝")
    assert not manager.is_ready()


# ---------- 启动器 GUI 契约 ----------


def test_launcher_gui_has_local_install_and_restart_handling():
    root = Path(__file__).resolve().parents[1] / "launcher" / "gui" / "main_window.py"
    src = root.read_text(encoding="utf-8")
    assert "_core_local_button" in src and "_install_core_local" in src
    assert "本地安装核心" in src
    assert "RESTART_EXIT_CODE" in src
    assert "_restart_after_exit" in src
    assert "install_local(" in src
