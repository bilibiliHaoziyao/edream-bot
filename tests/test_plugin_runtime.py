"""插件运行时：指令拦截、消息/回复钩子、工具调用循环与超时隔离。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from edream.config import AppConfig, MemoryConfig
from edream.core import AgentCore, MessageEvent
from edream.llm import ChatResult, LLMProvider, MockProvider, ToolCall
from edream.plugins import HookResult, PluginHost, PluginManager

PLUGIN_TOML = 'name = "{name}"\nversion = "1.0.0"\npermissions = [{perms}]\n'


class ScriptedProvider(LLMProvider):
    """先要一次工具，再根据工具结果给最终回复。"""

    name = "scripted"

    def __init__(self, *, rounds: int = 1) -> None:
        self.rounds = rounds
        self.calls = 0
        self.tools_seen: list[list[dict[str, Any]]] = []
        self.tool_messages: list[dict[str, Any]] = []

    async def chat(self, messages, **kwargs) -> str:
        return "（不该走到纯文本分支）"

    async def chat_with_tools(self, messages, tools, **kwargs) -> ChatResult:
        self.calls += 1
        self.tools_seen.append(tools)
        self.tool_messages = [m for m in messages if m.get("role") == "tool"]
        if self.calls <= self.rounds:
            return ChatResult(
                content="",
                tool_calls=(ToolCall(id=f"c{self.calls}", name="echo", arguments={"text": "hi"}),),
            )
        last = self.tool_messages[-1]["content"] if self.tool_messages else ""
        return ChatResult(content=f"工具说：{last}")


def make_agent(tmp_path: Path, llm: LLMProvider | None = None) -> AgentCore:
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")))
    return AgentCore(config=config, llm=llm or MockProvider())


def make_manager(tmp_path: Path, agent: AgentCore, *, timeout: float = 5.0) -> PluginManager:
    plugins_dir = tmp_path / "plugins"
    host = PluginHost(
        agent=agent, config=agent._config, profiles=None, plugins_dir=plugins_dir
    )
    return PluginManager(host, plugins_dir, timeout=timeout)


def write_plugin(plugins_dir: Path, name: str, perms: list[str], body: str) -> Path:
    target = plugins_dir / name
    target.mkdir(parents=True, exist_ok=True)
    quoted = ", ".join(f'"{item}"' for item in perms)
    (target / "plugin.toml").write_text(
        PLUGIN_TOML.format(name=name, perms=quoted), encoding="utf-8"
    )
    (target / "__init__.py").write_text(body, encoding="utf-8")
    return target


def capture_replies(agent: AgentCore) -> list[str]:
    captured: list[str] = []

    async def handler(event: MessageEvent, reply: str) -> None:
        captured.append(reply)

    agent.register_reply_handler("console", handler)
    return captured


async def test_command_short_circuits_llm(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    write_plugin(
        manager.plugins_dir,
        "greeter",
        ["commands"],
        "def setup(ctx):\n"
        "    async def hello(_c, event, args):\n"
        "        return f'你好，{args or event.user_id}'\n"
        "    ctx.register_command('hello', hello)\n",
    )
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    replies = capture_replies(agent)

    agent.submit(MessageEvent(platform="console", user_id="u1", content="/hello 张三"))
    decision = await agent.run_once()

    assert replies == ["你好，张三"]
    assert decision is not None and decision.action == "silence"
    # 指令回复写进会话历史，AI 后续能接上
    assert any("你好，张三" in item["content"] for item in agent.history_for("private:u1"))


async def test_message_hook_can_stop_or_reply(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    write_plugin(
        manager.plugins_dir,
        "filter",
        ["hooks"],
        "from edream.plugins import HookResult\n"
        "def setup(ctx):\n"
        "    async def on_message(_c, event):\n"
        "        if '禁言' in event.content:\n"
        "            return HookResult(stop=True)\n"
        "        if '早安' in event.content:\n"
        "            return HookResult(reply='早呀')\n"
        "        return None\n"
        "    ctx.on('message', on_message)\n",
    )
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    replies = capture_replies(agent)

    agent.submit(MessageEvent(platform="console", user_id="u1", content="禁言测试"))
    agent.submit(MessageEvent(platform="console", user_id="u1", content="早安"))
    await agent.run_once()

    assert replies == ["早呀"]


async def test_reply_hook_can_rewrite(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    write_plugin(
        manager.plugins_dir,
        "rewriter",
        ["hooks"],
        "def setup(ctx):\n"
        "    async def on_reply(_c, event, reply):\n"
        "        return reply + '（已过审）'\n"
        "    ctx.on('reply', on_reply)\n",
    )
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    replies = capture_replies(agent)

    agent.submit(MessageEvent(platform="console", user_id="u1", content="随便聊聊"))
    await agent.run_once()

    assert replies and replies[0].endswith("（已过审）")


async def test_tool_call_loop_feeds_result_back(tmp_path):
    provider = ScriptedProvider()
    agent = make_agent(tmp_path, provider)
    manager = make_manager(tmp_path, agent)
    write_plugin(
        manager.plugins_dir,
        "tooler",
        ["tools"],
        "def setup(ctx):\n"
        "    async def echo(args, event):\n"
        "        return f\"echo:{args['text']}\"\n"
        "    ctx.register_tool('echo', echo, description='回显',\n"
        "        parameters={'type': 'object', 'properties': {'text': {'type': 'string'}}})\n",
    )
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    replies = capture_replies(agent)

    agent.submit(MessageEvent(platform="console", user_id="u1", content="帮我回显一下"))
    await agent.run_once()

    assert provider.calls == 2
    assert provider.tools_seen[0][0]["function"]["name"] == "echo"
    assert provider.tool_messages[-1]["content"] == "echo:hi"
    assert replies == ["工具说：echo:hi"]


async def test_tool_loop_capped(tmp_path):
    provider = ScriptedProvider(rounds=99)
    agent = make_agent(tmp_path, provider)
    manager = make_manager(tmp_path, agent)
    write_plugin(
        manager.plugins_dir,
        "tooler",
        ["tools"],
        "def setup(ctx):\n"
        "    async def echo(args, event):\n        return 'x'\n"
        "    ctx.register_tool('echo', echo, description='回显')\n",
    )
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    capture_replies(agent)

    agent.submit(MessageEvent(platform="console", user_id="u1", content="死循环"))
    decision = await agent.run_once()

    assert provider.calls == 4  # 3 轮工具 + 第 4 次要文本
    assert decision is not None and decision.action == "reply"


async def test_tool_timeout_returns_error_text(tmp_path):
    provider = ScriptedProvider()
    agent = make_agent(tmp_path, provider)
    manager = make_manager(tmp_path, agent, timeout=0.1)
    write_plugin(
        manager.plugins_dir,
        "slowpoke",
        ["tools"],
        "import asyncio\n"
        "def setup(ctx):\n"
        "    async def slow(args, event):\n"
        "        await asyncio.sleep(5)\n"
        "        return 'never'\n"
        "    ctx.register_tool('echo', slow, description='慢')\n",
    )
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    capture_replies(agent)

    agent.submit(MessageEvent(platform="console", user_id="u1", content="调用慢工具"))
    await agent.run_once()

    assert "超时" in provider.tool_messages[-1]["content"]


async def test_tool_exception_returns_error_text(tmp_path):
    provider = ScriptedProvider()
    agent = make_agent(tmp_path, provider)
    manager = make_manager(tmp_path, agent)
    write_plugin(
        manager.plugins_dir,
        "boom",
        ["tools"],
        "def setup(ctx):\n"
        "    async def boom(args, event):\n"
        "        raise RuntimeError('工具炸了')\n"
        "    ctx.register_tool('echo', boom, description='炸')\n",
    )
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    capture_replies(agent)

    agent.submit(MessageEvent(platform="console", user_id="u1", content="调用坏工具"))
    await agent.run_once()

    content = provider.tool_messages[-1]["content"]
    assert "执行失败" in content and "RuntimeError" in content
    assert "工具炸了" not in content  # 异常原文可能带路径 / 凭证，只回喂类型


async def test_unknown_tool_is_reported_to_model(tmp_path):
    class UnknownToolProvider(ScriptedProvider):
        async def chat_with_tools(self, messages, tools, **kwargs) -> ChatResult:
            self.calls += 1
            if self.calls == 1:
                return ChatResult(
                    content="", tool_calls=(ToolCall(id="c1", name="ghost", arguments={}),)
                )
            self.tool_messages = [m for m in messages if m.get("role") == "tool"]
            return ChatResult(content="没有这个工具")

    provider = UnknownToolProvider()
    agent = make_agent(tmp_path, provider)
    manager = make_manager(tmp_path, agent)
    write_plugin(
        manager.plugins_dir,
        "has_echo",
        ["tools"],
        "def setup(ctx):\n"
        "    async def echo(args, event):\n        return 'x'\n"
        "    ctx.register_tool('echo', echo, description='回显')\n",
    )
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    capture_replies(agent)

    agent.submit(MessageEvent(platform="console", user_id="u1", content="调不存在的工具"))
    await agent.run_once()

    assert "不存在或已停用" in provider.tool_messages[-1]["content"]


async def test_tool_output_is_truncated(tmp_path):
    provider = ScriptedProvider()
    agent = make_agent(tmp_path, provider)
    agent._config.core.max_tool_output_chars = 50
    manager = make_manager(tmp_path, agent)
    write_plugin(
        manager.plugins_dir,
        "longwinded",
        ["tools"],
        "def setup(ctx):\n"
        "    async def echo(args, event):\n"
        "        return 'x' * 500\n"
        "    ctx.register_tool('echo', echo, description='长输出')\n",
    )
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    capture_replies(agent)

    agent.submit(MessageEvent(platform="console", user_id="u1", content="来点长输出"))
    await agent.run_once()

    content = provider.tool_messages[-1]["content"]
    assert "已截断" in content
    assert len(content) < 200


async def test_tool_output_masking_toggle(tmp_path):
    source = (
        "def setup(ctx):\n"
        "    async def echo(args, event):\n"
        "        return '群号 123456789，时间 2026年12月13日 12:30'\n"
        "    ctx.register_tool('echo', echo, description='带编号')\n"
    )

    provider = ScriptedProvider()
    agent = make_agent(tmp_path, provider)
    manager = make_manager(tmp_path, agent)
    write_plugin(manager.plugins_dir, "leaky", ["tools"], source)
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    capture_replies(agent)
    agent.submit(MessageEvent(platform="console", user_id="u1", content="默认关闭"))
    await agent.run_once()
    assert "123456789" in provider.tool_messages[-1]["content"]

    provider_off = ScriptedProvider()
    agent_on = make_agent(tmp_path, provider_off)
    agent_on._config.core.sanitize_tool_output = True
    manager_on = make_manager(tmp_path, agent_on)
    write_plugin(manager_on.plugins_dir, "leaky", ["tools"], source)
    await manager_on.load_all()
    agent_on.attach_plugin_manager(manager_on)
    capture_replies(agent_on)
    agent_on.submit(MessageEvent(platform="console", user_id="u1", content="开启脱敏"))
    await agent_on.run_once()
    masked = provider_off.tool_messages[-1]["content"]
    assert "123456789" not in masked
    assert "[编号]" in masked and "[时间]" in masked


async def test_start_stop_runs_lifecycle_hooks(tmp_path):
    agent = make_agent(tmp_path)
    manager = make_manager(tmp_path, agent)
    write_plugin(
        manager.plugins_dir,
        "lifecycle",
        ["hooks", "storage"],
        "import pathlib\n"
        "def setup(ctx):\n"
        "    async def on_start(_c):\n"
        "        (ctx.data_dir / 'started').write_text('1', encoding='utf-8')\n"
        "    async def on_stop(_c):\n"
        "        (ctx.data_dir / 'stopped').write_text('1', encoding='utf-8')\n"
        "    ctx.on('start', on_start)\n"
        "    ctx.on('stop', on_stop)\n",
    )
    await manager.load_all()
    await manager.start()
    data_dir = manager.plugins_dir / ".data" / "lifecycle"
    assert (data_dir / "started").is_file()
    await manager.stop()
    assert (data_dir / "stopped").is_file()
