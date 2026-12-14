"""AstrBot 插件转译层：识别、加载、指令 / 工具 / 钩子适配、未转译项报告。

夹具是一份「真实形态」的 AstrBot 插件：metadata.yaml + main.py + Star 子类 +
register 装饰器 + filter 指令 / 工具 / 事件类型 / on_llm_request / on_decorating_result。
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from edream.config import (
    AdminConfig,
    AppConfig,
    AstrBotCompatConfig,
    MemoryConfig,
    PluginsConfig,
)
from edream.core import AgentCore, MessageEvent
from edream.llm import MockProvider
from edream.plugins import PluginHost, PluginManager
from edream.plugins.astrbot import parse_metadata_yaml
from edream.plugins.astrbot import shim
from edream.plugins.manifest import PluginError
from edream.llm.base import ToolCall

METADATA_YAML = """# 注释行
name: hello
desc: "示例插件"
version: v1.2.3
repo: https://example.com/repo
author: tester
"""

MAIN_PY = '''
from astrbot.api.event import filter
from astrbot.api.star import Context, Star, register


@register("hello", "tester", "示例插件", "v1.2.3", "https://example.com/repo")
class HelloPlugin(Star):
    """示例插件的帮助信息。"""

    def __init__(self, context: Context):
        super().__init__(context)
        self.initialized = False
        self.terminated = False

    async def initialize(self):
        self.initialized = True

    async def terminate(self):
        self.terminated = True

    @filter.command("hello", alias={"hi"})
    async def hello(self, event):
        yield event.plain_result(f"你好，{event.get_sender_name()}")

    @filter.command("add")
    async def add(self, event, a: int, b: int):
        yield event.plain_result(str(a + b))

    @filter.llm_tool("get_weather")
    async def get_weather(self, event, city: str):
        """获取天气信息。

        Args:
            city(string): 城市
        """
        return f"{city}：晴"

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE)
    async def on_group(self, event):
        if "暗号" in event.get_message_str():
            yield event.plain_result("对上暗号了")
            event.stop_event()

    @filter.on_llm_request()
    async def on_llm_request(self, event, req):
        req.system_prompt += "\\n【来自 AstrBot 插件】"

    @filter.on_decorating_result()
    async def on_decorating(self, event):
        event.set_result(event.plain_result(event.get_result().get_plain_text() + "！"))

    @filter.after_message_sent()
    async def after_sent(self, event):
        pass
'''

ADMIN_MAIN_PY = '''
from astrbot.api.event import filter
from astrbot.api.star import Context, Star


class AdminPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)

    @filter.command("ban")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def ban(self, event):
        yield event.plain_result("已封禁")

    @filter.command("kick")
    @filter.permission_type(filter.PermissionType.ADMIN | filter.PermissionType.MEMBER)
    async def kick(self, event):
        yield event.plain_result("已踢出")

    @filter.command("mute")
    @filter.permission_type("admin")
    async def mute(self, event):
        yield event.plain_result("已禁言")
'''


def write_astrbot_plugin(plugins_dir: Path, name: str = "hello", main: str = MAIN_PY) -> Path:
    target = plugins_dir / name
    target.mkdir(parents=True, exist_ok=True)
    (target / "metadata.yaml").write_text(
        METADATA_YAML.replace("name: hello", f"name: {name}"), encoding="utf-8"
    )
    (target / "main.py").write_text(main, encoding="utf-8")
    return target


def make_agent(tmp_path: Path, **overrides) -> AgentCore:
    config = AppConfig(
        memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")), **overrides
    )
    agent = AgentCore(config=config, llm=MockProvider())
    agent.replies: list[str] = []  # type: ignore[attr-defined]

    async def capture(event, reply: str) -> None:
        agent.replies.append(reply)  # type: ignore[attr-defined]

    agent.register_reply_handler("console", capture)
    agent.register_reply_handler("qq", capture)
    return agent


def make_manager(tmp_path: Path, agent: AgentCore) -> PluginManager:
    plugins_dir = tmp_path / "plugins"
    host = PluginHost(agent=agent, config=agent._config, profiles=None, plugins_dir=plugins_dir)
    return PluginManager(host, plugins_dir)


# ---------- metadata.yaml ----------


def test_parse_metadata_yaml_variants():
    data = parse_metadata_yaml(
        "# 注释\n"
        'name: "hello"  # 行尾注释\n'
        "version: v1.0.0\n"
        "enabled: true\n"
        "tags: [a, b]\n"
        "deps:\n"
        "  - requests\n"
        "  - aiohttp\n"
        "nested:\n"
        "  key: value\n"
        "empty:\n"
    )
    assert data["name"] == "hello"
    assert data["version"] == "v1.0.0"
    assert data["enabled"] is True
    assert data["tags"] == ["a", "b"]
    assert data["deps"] == ["requests", "aiohttp"]
    assert data["nested"] == {"key": "value"}
    assert data["empty"] is None


def test_parse_metadata_yaml_rejects_garbage():
    with pytest.raises(PluginError):
        parse_metadata_yaml("这不是 YAML")


# ---------- 识别与加载 ----------


async def test_astrbot_plugin_is_detected_and_loaded(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    write_astrbot_plugin(manager.plugins_dir)
    await manager.load_all()

    item = manager.describe("hello")
    assert item["kind"] == "astrbot"
    assert item["version"] == "v1.2.3"
    assert item["description"] == "示例插件"
    assert item["author"] == "tester"
    assert item["update_url"] == "https://example.com/repo"
    assert item["loaded"] is True
    assert item["counts"]["commands"] == 2  # hello（别名 hi 指向同一条）+ add
    assert item["counts"]["tools"] == 1
    assert item["counts"]["hooks"] == 3  # message + llm_request + reply
    # 未转译的处理器要如实报告，不能悄悄丢掉
    assert any("after_message_sent" in name for name in item["unsupported"])
    assert manager._records["hello"].instance.initialized is True


async def test_astrbot_zip_install(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("hello/metadata.yaml", METADATA_YAML)
        zf.writestr("hello/main.py", MAIN_PY)
    installed = await manager.install_bytes("hello.zip", buffer.getvalue())
    assert installed["kind"] == "astrbot"
    assert installed["loaded"] is True
    assert (manager.plugins_dir / "hello" / "main.py").is_file()


async def test_terminate_called_on_unload(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    write_astrbot_plugin(manager.plugins_dir)
    await manager.load_all()
    instance = manager._records["hello"].instance
    await manager.unload("hello")
    assert instance.terminated is True
    assert manager.registry.commands() == []


# ---------- 指令 ----------


async def test_command_yields_result_and_is_delivered(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    write_astrbot_plugin(manager.plugins_dir)
    await manager.load_all()
    agent.attach_plugin_manager(manager)

    decision = await agent.run_for_event(
        MessageEvent(platform="console", user_id="u1", content="/hello", sender_name="小明")
    )
    assert decision.action == "silence"  # 指令命中，不进 LLM
    assert agent.replies == ["你好，小明！"]  # on_decorating_result 给所有出站结果加了「！」


async def test_command_alias_and_params(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    write_astrbot_plugin(manager.plugins_dir)
    await manager.load_all()
    agent.attach_plugin_manager(manager)

    await agent.run_for_event(MessageEvent(platform="console", user_id="u1", content="/hi"))
    await agent.run_for_event(MessageEvent(platform="console", user_id="u1", content="/add 3 4"))
    assert agent.replies == ["你好，u1！", "7！"]


async def test_command_missing_params_reports_clearly(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    write_astrbot_plugin(manager.plugins_dir)
    await manager.load_all()
    agent.attach_plugin_manager(manager)

    await agent.run_for_event(MessageEvent(platform="console", user_id="u1", content="/add 3"))
    assert agent.replies and "缺少参数" in agent.replies[-1]


# ---------- 工具 ----------


async def test_tool_schema_from_docstring_and_call(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    write_astrbot_plugin(manager.plugins_dir)
    await manager.load_all()

    schemas = {item["function"]["name"]: item["function"] for item in manager.tool_schemas()}
    weather = schemas["get_weather"]
    assert weather["description"].startswith("获取天气信息")
    assert weather["parameters"]["properties"]["city"]["type"] == "string"
    assert weather["parameters"]["required"] == ["city"]

    result = await manager.run_tool_call(
        ToolCall(id="c1", name="get_weather", arguments={"city": "北京"}),
        MessageEvent(platform="console", user_id="u1", content="北京天气"),
    )
    assert result == "北京：晴"


# ---------- 钩子 ----------


async def test_message_hook_filters_by_type_and_stops_event(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    write_astrbot_plugin(manager.plugins_dir)
    await manager.load_all()
    agent.attach_plugin_manager(manager)

    # 群消息命中暗号：直接回复并终止事件
    await agent.run_for_event(
        MessageEvent(
            platform="console", user_id="u1", content="暗号是啥", group_id="G1", chat_type="group"
        )
    )
    assert agent.replies == ["对上暗号了！"]
    # 私聊不触发（事件类型过滤）：消息照常进 LLM
    agent.replies.clear()
    await agent.run_for_event(MessageEvent(platform="console", user_id="u1", content="暗号是啥"))
    assert all("对上暗号了" not in reply for reply in agent.replies)


async def test_llm_request_and_decorating_result_hooks(tmp_path):
    captured: list[str] = []

    class CapturingProvider(MockProvider):
        async def chat(self, messages, **kwargs):
            captured.append(messages[0]["content"])
            return "原始回复"

    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")))
    agent = AgentCore(config=config, llm=CapturingProvider())
    agent.replies = []  # type: ignore[attr-defined]

    async def capture(event, reply: str) -> None:
        agent.replies.append(reply)  # type: ignore[attr-defined]

    agent.register_reply_handler("console", capture)
    manager = make_manager(tmp_path, agent)
    write_astrbot_plugin(manager.plugins_dir)
    await manager.load_all()
    agent.attach_plugin_manager(manager)

    await agent.run_for_event(MessageEvent(platform="console", user_id="u1", content="你好"))
    assert captured and "【来自 AstrBot 插件】" in captured[0]
    assert agent.replies == ["原始回复！"]  # on_decorating_result 改写了结果


# ---------- 权限 ----------


async def test_admin_only_command(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    write_astrbot_plugin(manager.plugins_dir, name="admin", main=ADMIN_MAIN_PY)
    await manager.load_all()
    agent.attach_plugin_manager(manager)

    # 普通 QQ 用户：不是管理员，指令不执行，只收到一条「仅管理员可用」的提示
    await agent.run_for_event(MessageEvent(platform="qq", user_id="u2", content="/ban"))
    assert agent.replies == ["（/ban 仅管理员可用）"]
    # 控制台始终算管理员
    await agent.run_for_event(MessageEvent(platform="console", user_id="me", content="/ban"))
    assert agent.replies[-1] == "已封禁"

    # AstrBot 名单里的管理员放行
    agent._config.plugins = PluginsConfig(astrbot=AstrBotCompatConfig(admins=["u2"]))
    await agent.run_for_event(MessageEvent(platform="qq", user_id="u2", content="/ban"))
    assert agent.replies[-1] == "已封禁"

    # 全局 [admin] 名单里的管理员同样放行
    agent._config.plugins = PluginsConfig(astrbot=AstrBotCompatConfig(admins=[]))
    agent._config.admin = AdminConfig(users=["u2"])
    await agent.run_for_event(MessageEvent(platform="qq", user_id="u2", content="/ban"))
    assert agent.replies[-1] == "已封禁"


async def test_permission_flags_that_are_not_admin_only(tmp_path):
    """ADMIN|MEMBER 按「人人可执行」处理；非 Flag 的权限值不能让插件加载失败。"""
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    write_astrbot_plugin(manager.plugins_dir, name="admin", main=ADMIN_MAIN_PY)
    await manager.load_all()
    agent.attach_plugin_manager(manager)

    admin_only = {entry.name: entry.admin_only for entry in manager.registry.commands()}
    assert admin_only == {"ban": True, "kick": False, "mute": False}

    await agent.run_for_event(MessageEvent(platform="qq", user_id="u2", content="/kick"))
    assert agent.replies[-1] == "已踢出"
    # 权限值是字符串：谓词处理不了，执行时给出错误文本，而不是整包加载失败
    await agent.run_for_event(MessageEvent(platform="qq", user_id="u2", content="/mute"))
    assert "执行失败" in agent.replies[-1]


# ---------- 共存与桩模块 ----------


async def test_native_and_astrbot_plugins_coexist(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    write_astrbot_plugin(manager.plugins_dir)
    native = manager.plugins_dir / "native_demo"
    native.mkdir(parents=True)
    (native / "plugin.toml").write_text(
        'name = "native_demo"\nversion = "1.0.0"\npermissions = ["commands"]\n', encoding="utf-8"
    )
    (native / "__init__.py").write_text(
        "def setup(ctx):\n"
        "    async def handler(_c, event, args):\n"
        "        return '原生回复'\n"
        "    ctx.register_command('native', handler)\n",
        encoding="utf-8",
    )
    await manager.load_all()
    agent.attach_plugin_manager(manager)

    kinds = {item["name"]: item["kind"] for item in manager.list_plugins()}
    assert kinds == {"hello": "astrbot", "native_demo": "native"}

    await agent.run_for_event(MessageEvent(platform="console", user_id="u1", content="/native"))
    await agent.run_for_event(MessageEvent(platform="console", user_id="u1", content="/hello"))
    assert agent.replies == ["原生回复！", "你好，u1！"]


def test_plugins_page_splits_native_and_astrbot():
    """插件页源码契约：两栏 + AstrBot 标记 + 未转译提示（浏览器验收之外的静态护栏）。"""
    source = (Path(__file__).resolve().parents[1] / "edream" / "webui" / "app.js").read_text(
        encoding="utf-8"
    )
    assert "原生插件" in source and "AstrBot 插件" in source
    assert "item.kind !== 'astrbot'" in source
    assert "未转译的处理器" in source


def test_shim_modules_are_importable():
    shim.install()
    from astrbot.api.event import filter as astrbot_filter  # noqa: PLC0415
    from astrbot.api.message_components import Image, Plain  # noqa: PLC0415
    from astrbot.api.star import Context, Star, register  # noqa: PLC0415

    assert callable(astrbot_filter.command)
    assert Plain("文本").to_text() == "文本"
    assert Image(url="x").to_text() == "[图片]"
    assert issubclass(Star, object) and callable(register)

    context = Context(host=type("H", (), {"config": AppConfig(), "agent": None})(), registry=None, plugin_name="x")
    with pytest.raises(NotImplementedError, match="未转译"):
        context.get_db()
    with pytest.raises(NotImplementedError, match="未转译"):
        context.something_unknown()
