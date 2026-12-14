"""平台接入运行时托管（0.4.6）：按实例对账——配置改了就在运行中启停 / 重建，无需重启服务。"""

import asyncio

from edream.adapters.base import AdapterTypeSpec, BaseAdapter, FieldSpec
from edream.adapters.registry import AdapterRegistry
from edream.adapters.supervisor import AdapterSupervisor
from edream.config import AdapterInstanceConfig, AppConfig, MemoryConfig
from edream.core import AgentCore
from edream.llm import MockProvider


class FakeAdapter(BaseAdapter):
    """记录启停次数的假 adapter；出站通道按真实实现挂到 agent 上。"""

    platform_type = "fake"

    def __init__(self, instance_id: str, config: dict, agent: AgentCore, *, fail_start: bool = False) -> None:
        super().__init__(agent, instance_id)
        self.config = config
        self._fail_start = fail_start
        self.started = 0
        self.stopped = 0

    async def start(self) -> None:
        self.register()  # 真实适配器也是先挂通道：启动失败时由托管器负责摘掉
        if self._fail_start:
            raise RuntimeError("boom")
        self.started += 1
        self._running = True

    async def stop(self) -> None:
        self.stopped += 1
        self._running = False

    async def send(self, target, text) -> None:  # pragma: no cover — 测试不发出站
        return None


def make_agent() -> AgentCore:
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=":memory:"))
    return AgentCore(config=config, llm=MockProvider())


def instance(instance_id: str, *, enabled: bool = True, **config) -> AdapterInstanceConfig:
    return AdapterInstanceConfig(id=instance_id, type="fake", enabled=enabled, config=config)


def fake_spec(factory, *, plugin: str = "") -> AdapterTypeSpec:
    return AdapterTypeSpec(
        type="fake",
        label="假平台",
        fields=(FieldSpec("url", "地址"),),
        factory=factory,
        plugin=plugin,
    )


def make_supervisor(
    agent: AgentCore,
    instances: list[AdapterInstanceConfig],
    *,
    fail: set[str] | None = None,
    plugin: str = "",
) -> AdapterSupervisor:
    fail = fail or set()
    built: list[FakeAdapter] = []

    def factory(instance_id: str, config: dict, agent_ref: AgentCore) -> FakeAdapter:
        adapter = FakeAdapter(instance_id, config, agent_ref, fail_start=instance_id in fail)
        built.append(adapter)
        return adapter

    registry = AdapterRegistry()
    registry.register(fake_spec(factory, plugin=plugin))
    agent._config.adapters.instances = list(instances)
    supervisor = AdapterSupervisor(agent._config, agent, registry)
    supervisor.built = built  # type: ignore[attr-defined]  # 测试用：观察创建顺序
    return supervisor


def state_of(supervisor: AdapterSupervisor, instance_id: str):
    return next(state for state in supervisor.states() if state.id == instance_id)


async def settle() -> None:
    """让托管器挂出去的对账任务跑完。"""
    for _ in range(10):
        await asyncio.sleep(0)


def test_start_all_only_starts_enabled():
    agent = make_agent()
    supervisor = make_supervisor(agent, [instance("bot-a"), instance("bot-b", enabled=False)])

    asyncio.run(supervisor.start_all())

    assert [a.platform for a in supervisor.adapters] == ["bot-a"]
    assert supervisor.adapters[0].running is True
    assert "bot-a" in agent._reply_handlers
    assert "bot-b" not in agent._reply_handlers


def test_apply_disables_platform_and_unregisters_handler():
    agent = make_agent()
    supervisor = make_supervisor(agent, [instance("bot-a"), instance("bot-b")])
    asyncio.run(supervisor.start_all())
    assert len(supervisor.adapters) == 2

    agent._config.adapters.instances[1].enabled = False
    asyncio.run(supervisor.apply(["adapters.instances"]))

    assert [a.platform for a in supervisor.adapters] == ["bot-a"]
    assert "bot-b" not in agent._reply_handlers  # 出站通道摘掉，不会回给已停的接入
    assert agent._reply_handlers["bot-a"] is not None


def test_apply_rebuilds_on_connection_param_change():
    agent = make_agent()
    supervisor = make_supervisor(agent, [instance("bot-a", url="ws://127.0.0.1:3001")])
    asyncio.run(supervisor.start_all())
    first = supervisor.adapters[0]

    agent._config.adapters.instances[0].config["url"] = "ws://10.0.0.1:3001"
    asyncio.run(supervisor.apply(["adapters.instances"]))

    assert first.stopped == 1
    assert supervisor.adapters[0] is not first  # 连接参数在构造期捕获，必须重建
    assert supervisor.adapters[0].running is True
    assert supervisor.adapters[0].config == {"url": "ws://10.0.0.1:3001"}


def test_apply_leaves_untouched_platform_running():
    agent = make_agent()
    supervisor = make_supervisor(agent, [instance("bot-a"), instance("bot-b")])
    asyncio.run(supervisor.start_all())
    kept = supervisor.adapters[1]

    agent._config.adapters.instances[0].enabled = False
    asyncio.run(supervisor.apply(["adapters.instances"]))

    assert kept.stopped == 0  # 只动了 bot-a，bot-b 不受影响
    assert [a.platform for a in supervisor.adapters] == ["bot-b"]


def test_same_type_can_run_multiple_instances():
    agent = make_agent()
    supervisor = make_supervisor(agent, [instance("bot-a", url="a"), instance("bot-b", url="b")])
    asyncio.run(supervisor.start_all())

    assert [a.platform for a in supervisor.adapters] == ["bot-a", "bot-b"]
    assert supervisor.adapters[0].config == {"url": "a"}
    assert supervisor.adapters[1].config == {"url": "b"}


def test_start_failure_does_not_break_others():
    agent = make_agent()
    supervisor = make_supervisor(agent, [instance("bot-a"), instance("bot-b")], fail={"bot-a"})

    asyncio.run(supervisor.start_all())

    assert [a.platform for a in supervisor.adapters] == ["bot-b"]
    assert "bot-a" not in agent._reply_handlers  # 启动失败不能留下能发消息的幽灵
    assert state_of(supervisor, "bot-a").error == "boom"
    assert state_of(supervisor, "bot-a").running is False
    assert state_of(supervisor, "bot-b").error == ""


def test_failed_start_is_not_retried_until_config_changes_or_forced():
    agent = make_agent()
    supervisor = make_supervisor(agent, [instance("bot-a", url="a")], fail={"bot-a"})

    asyncio.run(supervisor.start_all())
    asyncio.run(supervisor.apply())  # 同一份配置：不反复重试
    assert len(supervisor.built) == 1

    asyncio.run(supervisor.apply(force={"bot-a"}))  # 面板「重试」
    assert len(supervisor.built) == 2

    agent._config.adapters.instances[0].config["url"] = "b"  # 改了配置：再来一次
    asyncio.run(supervisor.apply())
    assert len(supervisor.built) == 3


def test_disabling_clears_previous_error():
    agent = make_agent()
    supervisor = make_supervisor(agent, [instance("bot-a")], fail={"bot-a"})
    asyncio.run(supervisor.start_all())
    assert state_of(supervisor, "bot-a").error

    agent._config.adapters.instances[0].enabled = False
    asyncio.run(supervisor.apply())

    assert state_of(supervisor, "bot-a").error == ""
    assert state_of(supervisor, "bot-a").running is False


def test_stop_all_stops_everything():
    agent = make_agent()
    supervisor = make_supervisor(agent, [instance("bot-a"), instance("bot-b")])
    asyncio.run(supervisor.start_all())

    asyncio.run(supervisor.stop_all())

    assert supervisor.adapters == []
    assert agent._reply_handlers == {}


def test_states_expose_instance_config():
    agent = make_agent()
    supervisor = make_supervisor(agent, [instance("bot-a", url="ws://x"), instance("bot-b", enabled=False)])

    states = supervisor.states()
    assert [(s.id, s.type, s.enabled, s.running, s.type_available) for s in states] == [
        ("bot-a", "fake", True, False, True),
        ("bot-b", "fake", False, False, True),
    ]
    assert states[0].config == {"url": "ws://x"}
    assert states[0].name == "假平台"  # 没起名字时用平台类型的名字


def test_states_report_real_connectivity():
    """在跑但没连上平台（断线重连中）时：running 为真、connected 为假。"""

    class Reconnecting(FakeAdapter):
        @property
        def connected(self) -> bool:
            return False

    agent = make_agent()
    registry = AdapterRegistry()
    registry.register(
        fake_spec(lambda instance_id, config, agent_ref: Reconnecting(instance_id, config, agent_ref))
    )
    agent._config.adapters.instances = [instance("bot-a"), instance("bot-b", enabled=False)]
    supervisor = AdapterSupervisor(agent._config, agent, registry)

    asyncio.run(supervisor.start_all())

    state = state_of(supervisor, "bot-a")
    assert state.running is True
    assert state.connected is False
    assert state_of(supervisor, "bot-b").connected is False  # 没起的实例两个都是假


async def test_agent_sync_runtime_config_applies_adapter_changes():
    """配置热更后由 AgentCore 触发托管：改完设置不用重启服务。"""
    agent = make_agent()
    supervisor = make_supervisor(agent, [])
    agent.attach_adapter_supervisor(supervisor)

    result = agent._config.apply_runtime_patch(
        {"adapters": {"instances": [{"id": "bot-a", "type": "fake", "config": {"url": "a"}}]}}
    )
    assert result.restart_required == []
    agent.sync_runtime_config(result.reloaded)
    await settle()

    assert [a.platform for a in supervisor.adapters] == ["bot-a"]
    assert supervisor.adapters[0].running is True

    result = agent._config.apply_runtime_patch({"adapters": {"instances": []}})
    agent.sync_runtime_config(result.reloaded)
    await settle()
    assert supervisor.adapters == []
    assert "bot-a" not in agent._reply_handlers


async def test_type_unavailable_stops_instance_and_reappears_after_reload():
    """插件卸载 / 重载：它提供的平台类型消失时实例停掉，重新出现后按新实现重建。"""
    agent = make_agent()
    supervisor = make_supervisor(agent, [instance("bot-a", url="a")], plugin="bridge")
    registry = supervisor.registry
    await supervisor.start_all()
    first = supervisor.adapters[0]

    assert registry.unregister_plugin("bridge") == ["fake"]
    await settle()

    assert supervisor.adapters == []
    assert "bot-a" not in agent._reply_handlers
    state = state_of(supervisor, "bot-a")
    assert state.type_available is False
    assert "不可用" in state.error

    def factory(instance_id: str, config: dict, agent_ref: AgentCore) -> FakeAdapter:
        adapter = FakeAdapter(instance_id, config, agent_ref)
        supervisor.built.append(adapter)  # type: ignore[attr-defined]
        return adapter

    registry.register(fake_spec(factory, plugin="bridge"), replace=True)
    await settle()

    assert [a.platform for a in supervisor.adapters] == ["bot-a"]
    assert supervisor.adapters[0] is not first  # 实现代次变了，按新实现重建
    assert state_of(supervisor, "bot-a").error == ""


async def test_type_change_after_shutdown_does_not_restart_instances():
    """关停时插件先卸载（触发对账），托管器随后停实例：排队的对账不能把实例再拉起来。"""
    agent = make_agent()
    supervisor = make_supervisor(agent, [instance("bot-a", url="a")], plugin="bridge")
    await supervisor.start_all()
    assert [a.platform for a in supervisor.adapters] == ["bot-a"]

    supervisor.registry.unregister_plugin("bridge")  # 挂出对账任务
    await supervisor.stop_all()
    await settle()

    assert supervisor.adapters == []
    assert agent._reply_handlers == {}


def test_unregister_reply_handler():
    agent = make_agent()

    async def handler(event, reply) -> None:  # pragma: no cover
        return None

    agent.register_reply_handler("bot-a", handler)
    agent.unregister_reply_handler("bot-a")
    agent.unregister_reply_handler("bot-a")  # 幂等
    assert "bot-a" not in agent._reply_handlers


def test_supervisor_without_loop_does_not_raise():
    """没有事件循环时同步调用也只记日志，不把异常抛给配置热更。"""
    agent = make_agent()
    supervisor = make_supervisor(agent, [instance("bot-a")])
    agent.attach_adapter_supervisor(supervisor)

    agent.sync_runtime_config(["adapters.instances"])  # 不在协程里调用

    assert supervisor.adapters == []


async def test_report_failure_stops_instance_and_records_error():
    """运行中的实例自己掉了：停掉、摘通道、记错误；同一份配置不自动重试。"""
    agent = make_agent()
    supervisor = make_supervisor(agent, [instance("bot-a")])
    agent.attach_adapter_supervisor(supervisor)
    await supervisor.start_all()
    adapter = supervisor.built[0]

    agent.report_adapter_failure("bot-a", "被踢下线")
    await settle()

    assert adapter.stopped == 1
    state = state_of(supervisor, "bot-a")
    assert state.running is False
    assert state.error == "被踢下线"
    assert "bot-a" not in agent._reply_handlers
    await supervisor.apply()
    assert supervisor.built[0].started == 1  # 配置没变：不偷偷重启
    await supervisor.apply(force={"bot-a"})  # 手动重试才再来
    assert state_of(supervisor, "bot-a").running is True


def test_unregister_only_removes_own_handler():
    """被取消的旧实例不能把重建后新实例的出站通道摘掉。"""
    agent = make_agent()
    old = FakeAdapter("bot-a", {}, agent)
    new = FakeAdapter("bot-a", {}, agent)
    old.register()
    new.register()

    old.unregister()
    assert agent._reply_handlers["bot-a"].__self__ is new

    new.unregister()
    assert "bot-a" not in agent._reply_handlers
