"""内置系统指令插件：指令帮助、状态、管理员名单、重载、预设与会话重置。"""

from __future__ import annotations

import tomllib
from pathlib import Path

from edream.config import AppConfig, MemoryConfig, WakeConfig
from edream.core import AgentCore, MessageEvent
from edream.llm import MockProvider
from edream.plugins import PluginHost, PluginManager
from edream.plugins import system as system_plugin

PLUGIN_TOML = 'name = "{name}"\nversion = "1.0.0"\npermissions = ["commands"]\n'


def make_agent(tmp_path: Path, **config_kwargs) -> AgentCore:
    config = AppConfig(
        memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")), **config_kwargs
    )
    return AgentCore(config=config, llm=MockProvider())


async def make_manager(
    tmp_path: Path, agent: AgentCore, *, timeout: float = 5.0
) -> PluginManager:
    plugins_dir = tmp_path / "plugins"
    host = PluginHost(
        agent=agent,
        config=agent._config,
        profiles=None,
        plugins_dir=plugins_dir,
        config_path=tmp_path / "edream.toml",
    )
    manager = PluginManager(host, plugins_dir, timeout=timeout)
    manager.register_builtin(system_plugin.MANIFEST, system_plugin.setup, yield_commands=True)
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    return manager


def write_plugin(plugins_dir: Path, name: str, body: str) -> None:
    target = plugins_dir / name
    target.mkdir(parents=True, exist_ok=True)
    (target / "plugin.toml").write_text(PLUGIN_TOML.format(name=name), encoding="utf-8")
    (target / "__init__.py").write_text(body, encoding="utf-8")


def capture(agent: AgentCore) -> list[str]:
    replies: list[str] = []

    async def handler(event: MessageEvent, reply: str) -> None:
        replies.append(reply)

    agent.register_reply_handler("console", handler)
    agent.register_reply_handler("qq_onebot", handler)
    return replies


async def ask(agent: AgentCore, content: str, *, platform: str = "console", user_id: str = "me", is_at: bool = False) -> str:
    await agent.run_for_event(
        MessageEvent(platform=platform, user_id=user_id, content=content, is_at=is_at)
    )
    return ""


# ---------- 帮助 ----------


async def test_help_lists_commands_from_every_plugin(tmp_path):
    agent = make_agent(tmp_path)
    manager = await make_manager(tmp_path, agent)
    write_plugin(
        manager.plugins_dir,
        "ping",
        "def setup(ctx):\n"
        "    async def ping(_c, event, args):\n"
        "        return 'pong'\n"
        "    ctx.register_command('ping', ping, description='回应一下')\n",
    )
    await manager.load_all()
    replies = capture(agent)

    await agent.run_for_event(MessageEvent(platform="console", user_id="me", content="/help"))

    text = replies[-1]
    assert "指令帮助" in text
    assert "/help" in text and "列出全部指令与用法" in text
    assert "/ping" in text and "回应一下" in text
    assert "【system】" in text and "【ping】" in text
    # 敏感指令带锁标记
    assert "🔒 /admin" in text and "🔒 /reset" in text


async def test_help_accepts_at_wake_word_and_alias(tmp_path):
    agent = make_agent(tmp_path, wake=WakeConfig(words=["忆梦"]))
    await make_manager(tmp_path, agent)
    replies = capture(agent)

    # 点名之后可以省略斜杠：「@他 help」「唤醒词 help」「/帮助」都算
    await ask(agent, "help", platform="qq_onebot", user_id="10001", is_at=True)
    assert "指令帮助" in replies[-1]
    await ask(agent, "忆梦 help", platform="qq_onebot", user_id="10001")
    assert "指令帮助" in replies[-1]
    await ask(agent, "/帮助")
    assert "指令帮助" in replies[-1]


async def test_bare_command_needs_addressing(tmp_path):
    """没点名时「help」只是普通聊天，不能被当成指令。"""
    agent = make_agent(tmp_path)
    await make_manager(tmp_path, agent)
    replies = capture(agent)

    await ask(agent, "help me please")

    assert replies and "指令帮助" not in replies[-1]


# ---------- 状态 ----------


async def test_status_reports_user_id_and_admin_flag(tmp_path):
    agent = make_agent(tmp_path)
    await make_manager(tmp_path, agent)
    replies = capture(agent)

    await ask(agent, "/status", platform="qq_onebot", user_id="10001")

    text = replies[-1]
    assert "你的用户 id：10001" in text and "QQ 号" in text
    assert "管理员：否" in text


# ---------- 管理员 ----------


async def test_admin_commands_are_denied_for_non_admins(tmp_path):
    agent = make_agent(tmp_path)
    await make_manager(tmp_path, agent)
    replies = capture(agent)

    for name in ("admin list", "reload", "preset", "reset"):
        await ask(agent, f"/{name}", platform="qq_onebot", user_id="10001")

    assert replies == ["（/admin 仅管理员可用）", "（/reload 仅管理员可用）",
                       "（/preset 仅管理员可用）", "（/reset 仅管理员可用）"]


async def test_admin_add_and_remove_persist_to_config(tmp_path):
    agent = make_agent(tmp_path)
    await make_manager(tmp_path, agent)
    replies = capture(agent)
    config_file = tmp_path / "edream.toml"

    await ask(agent, "/admin add 10001")
    assert "已添加管理员 10001" in replies[-1]
    assert tomllib.loads(config_file.read_text(encoding="utf-8"))["admin"]["users"] == ["10001"]

    # 名单立即生效：QQ 用户 10001 现在能执行敏感指令
    await ask(agent, "/admin list", platform="qq_onebot", user_id="10001")
    assert "10001" in replies[-1]
    await ask(agent, "/reset", platform="qq_onebot", user_id="10001")
    assert "已清空" in replies[-1]

    # 重复添加 / 移除不存在的 id 都有明确反馈
    await ask(agent, "/admin add 10001")
    assert "已经是管理员" in replies[-1]
    await ask(agent, "/admin remove 10002")
    assert "不在管理员名单里" in replies[-1]

    await ask(agent, "/admin remove 10001")
    assert "已移除管理员 10001" in replies[-1]
    assert tomllib.loads(config_file.read_text(encoding="utf-8"))["admin"]["users"] == []
    await ask(agent, "/admin list", platform="qq_onebot", user_id="10001")
    assert "仅管理员可用" in replies[-1]


async def test_admin_rejects_invalid_user_id(tmp_path):
    agent = make_agent(tmp_path)
    await make_manager(tmp_path, agent)
    replies = capture(agent)

    await ask(agent, "/admin add")

    assert "用法" in replies[-1]
    assert agent._config.admin.users == []


# ---------- 维护指令 ----------


async def test_reload_all_and_one(tmp_path):
    agent = make_agent(tmp_path)
    manager = await make_manager(tmp_path, agent)
    replies = capture(agent)

    await ask(agent, "/reload")
    assert "已重载全部插件" in replies[-1]
    assert [item["name"] for item in manager.list_plugins() if item["loaded"]] == ["system"]

    await ask(agent, "/reload 不存在的插件")
    assert "重载失败" in replies[-1]


async def test_reload_keeps_going_after_command_timeout(tmp_path):
    """指令超时被取消时，重载在后台跑完，不会停在「卸了一半」的状态。"""
    import asyncio

    agent = make_agent(tmp_path)
    manager = await make_manager(tmp_path, agent, timeout=0.2)
    write_plugin(
        manager.plugins_dir,
        "slow",
        "import asyncio\n"
        "def setup(ctx):\n"
        "    async def noop(_c, event, args):\n"
        "        return '慢插件'\n"
        "    async def go():\n"
        "        await asyncio.sleep(0.6)\n"
        "        ctx.register_command('slow', noop)\n"
        "    return go()\n",
    )
    replies = capture(agent)

    await ask(agent, "/reload")

    assert "响应超时" in replies[-1]
    await asyncio.sleep(1.0)  # 等后台重载跑完
    names = {entry.name for entry in manager.registry.commands()}
    assert {"help", "slow"} <= names
    assert not [item for item in manager.list_plugins() if item["error"]]


async def test_preset_show_and_switch(tmp_path):
    agent = make_agent(tmp_path)
    await make_manager(tmp_path, agent)
    replies = capture(agent)

    await ask(agent, "/preset")
    assert "当前预设：均衡模式" in replies[-1]

    await ask(agent, "/preset economy")
    assert "经济模式" in replies[-1]
    assert agent._config.preset.mode == "economy"
    assert agent._config.reply.segmented is False  # 运行时组件已同步
    saved = tomllib.loads((tmp_path / "edream.toml").read_text(encoding="utf-8"))
    assert saved["preset"]["mode"] == "economy"

    await ask(agent, "/preset 离谱")
    assert "未知预设" in replies[-1]


async def test_reset_clears_only_current_session(tmp_path):
    agent = make_agent(tmp_path)
    await make_manager(tmp_path, agent)
    replies = capture(agent)

    await ask(agent, "你好呀", user_id="u1")
    await ask(agent, "你好呀", user_id="u2")
    assert agent.history_for("private:u1") and agent.history_for("private:u2")

    await ask(agent, "/reset", user_id="u1")

    assert "已清空" in replies[-1]
    # 之前的对话不再保留（只剩 /reset 这一来一回）
    assert all("你好呀" not in item["content"] for item in agent.history_for("private:u1"))
    assert len(agent.history_for("private:u1")) <= 2
    assert agent.history_for("private:u2")


# ---------- 与用户插件共存 ----------


async def test_user_plugin_keeps_its_command_name(tmp_path):
    """用户插件同名时优先：系统让出那一条，不能让用户插件加载失败。"""
    agent = make_agent(tmp_path)
    manager = await make_manager(tmp_path, agent)
    write_plugin(
        manager.plugins_dir,
        "mine",
        "def setup(ctx):\n"
        "    async def status(_c, event, args):\n"
        "        return '我的状态'\n"
        "    ctx.register_command('status', status, description='我的状态指令')\n",
    )
    await manager.load_all()
    replies = capture(agent)

    await ask(agent, "/status")
    assert replies[-1] == "我的状态"

    await ask(agent, "/help")
    assert "/status — 我的状态指令" in replies[-1]  # 帮助里只有用户那一条
    assert "查看运行状态与自己的用户 id" not in replies[-1]
    # 其余系统指令照常可用
    await ask(agent, "/admin list")
    assert "管理员名单" in replies[-1]
    assert not [item for item in manager.list_plugins() if item["error"]]


async def test_command_names_yield_on_every_load_path(tmp_path):
    """重载 / 启用单个用户插件时同样让位；系统自己后加载时跳过撞名指令。"""
    agent = make_agent(tmp_path)
    manager = await make_manager(tmp_path, agent)
    write_plugin(
        manager.plugins_dir,
        "mine",
        "def setup(ctx):\n"
        "    async def status(_c, event, args):\n"
        "        return '我的状态'\n"
        "    ctx.register_command('status', status, description='我的状态指令')\n",
    )
    await manager.load_all()
    replies = capture(agent)

    # /reload 单个插件走的是 load_record：系统必须让出 status，否则用户插件整包加载失败
    await ask(agent, "/reload mine")
    assert "成功" in replies[-1]
    assert not [item for item in manager.list_plugins() if item["error"]]
    await ask(agent, "/status")
    assert replies[-1] == "我的状态"

    # 系统自己重载时发现 status 已被占用：跳过这一条，其余照常
    await ask(agent, "/reload system")
    assert not [item for item in manager.list_plugins() if item["error"]]
    await ask(agent, "/status")
    assert replies[-1] == "我的状态"
    await ask(agent, "/admin list")
    assert "管理员名单" in replies[-1]

    # 停用再启用用户插件：仍然拿到 status
    await manager.disable("mine")
    await manager.enable("mine")
    await ask(agent, "/status")
    assert replies[-1] == "我的状态"


async def test_only_the_conflicting_alias_yields(tmp_path):
    """用户插件只撞了别名时，系统让出别名、指令本身保留。"""
    agent = make_agent(tmp_path)
    manager = await make_manager(tmp_path, agent)
    write_plugin(
        manager.plugins_dir,
        "mine",
        "def setup(ctx):\n"
        "    async def h(_c, event, args):\n"
        "        return '我的 h'\n"
        "    ctx.register_command('h', h, description='打招呼')\n",
    )
    await manager.load_all()
    replies = capture(agent)

    await ask(agent, "/h")
    assert replies[-1] == "我的 h"
    await ask(agent, "/help")
    assert "指令帮助" in replies[-1]  # /help 主名没被占，仍然可用
    assert "别名 帮助" in replies[-1] and "别名 h" not in replies[-1]
