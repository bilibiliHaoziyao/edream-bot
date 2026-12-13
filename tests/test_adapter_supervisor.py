"""平台接入运行时托管：配置改了就在运行中启停 / 重建，无需重启服务。"""

import asyncio

from edream.adapters.supervisor import AdapterSupervisor
from edream.config import AppConfig, MemoryConfig
from edream.core import AgentCore
from edream.llm import MockProvider


class FakeAdapter:
    """记录启停次数的假 adapter；出站通道按真实实现挂到 agent 上。"""

    def __init__(self, platform: str, agent: AgentCore, *, fail_start: bool = False) -> None:
        self.platform = platform
        self._agent = agent
        self._fail_start = fail_start
        self.running = False
        self.started = 0
        self.stopped = 0

    async def start(self) -> None:
        if self._fail_start:
            raise RuntimeError("boom")
        self.started += 1
        self.running = True
        self._agent.register_reply_handler(self.platform, self._handle_reply)

    async def stop(self) -> None:
        self.stopped += 1
        self.running = False

    async def _handle_reply(self, event, reply) -> None:  # pragma: no cover — 测试不发出站
        return None


def make_agent() -> AgentCore:
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=":memory:"))
    return AgentCore(config=config, llm=MockProvider())


def make_supervisor(agent: AgentCore, *, fail: set[str] | None = None) -> AdapterSupervisor:
    fail = fail or set()
    built: list[FakeAdapter] = []

    def builder(platform: str):
        def build(config, agent_ref):
            adapter = FakeAdapter(platform, agent_ref, fail_start=platform in fail)
            built.append(adapter)
            return adapter

        return build

    supervisor = AdapterSupervisor(
        agent._config,
        agent,
        builders={name: builder(name) for name in ("qq_official", "qq_onebot")},
    )
    supervisor.built = built  # type: ignore[attr-defined]  # 测试用：观察创建顺序
    return supervisor


def test_start_all_only_starts_enabled():
    agent = make_agent()
    agent._config.adapters.qq_onebot.enabled = True
    supervisor = make_supervisor(agent)

    asyncio.run(supervisor.start_all())

    assert [a.platform for a in supervisor.adapters] == ["qq_onebot"]
    assert supervisor.adapters[0].running is True
    assert "qq_onebot" in agent._reply_handlers


def test_apply_disables_platform_and_unregisters_handler():
    agent = make_agent()
    agent._config.adapters.qq_official.enabled = True
    agent._config.adapters.qq_onebot.enabled = True
    supervisor = make_supervisor(agent)
    asyncio.run(supervisor.start_all())
    assert len(supervisor.adapters) == 2

    agent._config.adapters.qq_onebot.enabled = False
    asyncio.run(supervisor.apply(["adapters.qq_onebot.enabled"]))

    assert [a.platform for a in supervisor.adapters] == ["qq_official"]
    assert "qq_onebot" not in agent._reply_handlers  # 出站通道摘掉，不会回给已停的接入
    assert agent._reply_handlers["qq_official"] is not None


def test_apply_rebuilds_on_connection_param_change():
    agent = make_agent()
    agent._config.adapters.qq_onebot.enabled = True
    supervisor = make_supervisor(agent)
    asyncio.run(supervisor.start_all())
    first = supervisor.adapters[0]

    agent._config.adapters.qq_onebot.ws_url = "ws://10.0.0.1:3001"
    asyncio.run(supervisor.apply(["adapters.qq_onebot.ws_url"]))

    assert first.stopped == 1
    assert supervisor.adapters[0] is not first  # 连接参数在构造期捕获，必须重建
    assert supervisor.adapters[0].running is True


def test_apply_leaves_untouched_platform_running():
    agent = make_agent()
    agent._config.adapters.qq_official.enabled = True
    agent._config.adapters.qq_onebot.enabled = True
    supervisor = make_supervisor(agent)
    asyncio.run(supervisor.start_all())
    onebot = supervisor.adapters[1]

    agent._config.adapters.qq_official.enabled = False
    asyncio.run(supervisor.apply(["adapters.qq_official.enabled"]))

    assert onebot.stopped == 0  # 只动了官方 Bot，OneBot 连接不受影响
    assert [a.platform for a in supervisor.adapters] == ["qq_onebot"]


def test_start_failure_does_not_break_others():
    agent = make_agent()
    agent._config.adapters.qq_official.enabled = True
    agent._config.adapters.qq_onebot.enabled = True
    supervisor = make_supervisor(agent, fail={"qq_official"})

    asyncio.run(supervisor.start_all())

    assert [a.platform for a in supervisor.adapters] == ["qq_onebot"]
    assert "qq_official" not in agent._reply_handlers


def test_stop_all_stops_everything():
    agent = make_agent()
    agent._config.adapters.qq_official.enabled = True
    agent._config.adapters.qq_onebot.enabled = True
    supervisor = make_supervisor(agent)
    asyncio.run(supervisor.start_all())

    asyncio.run(supervisor.stop_all())

    assert supervisor.adapters == []
    assert agent._reply_handlers == {}


async def test_agent_sync_runtime_config_applies_adapter_changes():
    """配置热更后由 AgentCore 触发托管：改完设置不用重启服务。"""
    agent = make_agent()
    supervisor = make_supervisor(agent)
    agent.attach_adapter_supervisor(supervisor)

    result = agent._config.apply_runtime_patch(
        {"adapters": {"qq_onebot": {"enabled": True, "ws_url": "ws://127.0.0.1:3001"}}}
    )
    assert result.restart_required == []
    agent.sync_runtime_config(result.reloaded)
    await asyncio.sleep(0)  # 让挂出去的任务跑一轮

    assert [a.platform for a in supervisor.adapters] == ["qq_onebot"]
    assert supervisor.adapters[0].running is True

    result = agent._config.apply_runtime_patch({"adapters": {"qq_onebot": {"enabled": False}}})
    agent.sync_runtime_config(result.reloaded)
    await asyncio.sleep(0)
    assert supervisor.adapters == []


def test_unregister_reply_handler():
    agent = make_agent()

    async def handler(event, reply) -> None:  # pragma: no cover
        return None

    agent.register_reply_handler("qq_onebot", handler)
    agent.unregister_reply_handler("qq_onebot")
    agent.unregister_reply_handler("qq_onebot")  # 幂等
    assert "qq_onebot" not in agent._reply_handlers


def test_supervisor_without_loop_does_not_raise():
    """没有事件循环时同步调用也只记日志，不把异常抛给配置热更。"""
    agent = make_agent()
    supervisor = make_supervisor(agent)
    agent.attach_adapter_supervisor(supervisor)
    agent._config.adapters.qq_onebot.enabled = True

    agent.sync_runtime_config(["adapters.qq_onebot.enabled"])  # 不在协程里调用

    assert supervisor.adapters == []
