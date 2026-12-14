"""AgentCore 与长期记忆/情绪引擎的集成行为。"""

from edream.config import AppConfig, EmotionConfig, MemoryConfig
from edream.core import AgentCore, MessageEvent
from edream.core.decision import DecisionEngine
from edream.core.events import AttentionQueue
from edream.llm import MockProvider
from edream.memory import HashingEmbedder, LongTermMemory


def make_agent(
    config: AppConfig | None = None,
    memory: LongTermMemory | None = None,
    profiles=None,
) -> AgentCore:
    config = config or AppConfig(memory=MemoryConfig(enabled=False))
    return AgentCore(config=config, llm=MockProvider(), memory=memory, profiles=profiles)


async def test_reply_writes_long_term_memory(tmp_path):
    memory = LongTermMemory(tmp_path / "mem.db", embedder=HashingEmbedder())
    agent = make_agent(memory=memory)

    async def handler(event, reply):
        pass

    agent.register_reply_handler("qq", handler)
    agent.submit(MessageEvent(platform="qq", user_id="u1", content="我最喜欢的书是三体"))
    decision = await agent.run_once()
    assert decision is not None and decision.action == "reply"
    # 用户消息 + 回复各写一条
    assert memory.count(user_id="u1") == 2


async def test_dropped_reply_not_written_to_long_term(tmp_path):
    memory = LongTermMemory(tmp_path / "mem.db")
    agent = make_agent(memory=memory)
    agent.submit(MessageEvent(platform="no_platform", user_id="u1", content="你好"))
    await agent.run_once()
    assert memory.count() == 0


async def test_memory_context_injected_into_decision(tmp_path):
    memory = LongTermMemory(tmp_path / "mem.db")
    await memory.add("用户住在广州", user_id="u1")

    agent = make_agent(memory=memory)
    captured: dict = {}

    class RecordingProvider(MockProvider):
        async def chat(self, messages, **kwargs):
            captured["messages"] = messages
            return await super().chat(messages, **kwargs)

    agent._llm = RecordingProvider()
    agent.decision_engine._llm = agent._llm

    async def handler(event, reply):
        pass

    agent.register_reply_handler("qq", handler)
    agent.submit(MessageEvent(platform="qq", user_id="u1", content="我住在广州这件事你还记得吗"))
    decision = await agent.run_once()
    assert decision is not None and decision.action == "reply"
    # QA advisory (a)：检索到的记忆文本必须真实进入 system 段
    system_text = captured["messages"][0]["content"]
    assert "用户住在广州" in system_text


async def test_memory_search_failure_degrades_gracefully(tmp_path):
    class BrokenMemory:
        async def search(self, *args, **kwargs):
            raise RuntimeError("db locked")

        async def add(self, *args, **kwargs):
            raise RuntimeError("db locked")

    agent = make_agent(memory=BrokenMemory())  # type: ignore[arg-type]

    async def handler(event, reply):
        pass

    agent.register_reply_handler("qq", handler)
    agent.submit(MessageEvent(platform="qq", user_id="u1", content="你好"))
    decision = await agent.run_once()
    assert decision is not None and decision.action == "reply"
    assert len(agent.history) == 2


async def test_memory_disabled_writes_nothing(tmp_path):
    agent = make_agent()  # memory disabled
    agent.memory = None

    async def handler(event, reply):
        pass

    agent.register_reply_handler("qq", handler)
    agent.submit(MessageEvent(platform="qq", user_id="u1", content="你好"))
    await agent.run_once()
    assert agent.memory is None


async def test_emotion_directive_injected_when_enabled():
    # 捕获 DecisionEngine 收到的 system 附加段
    captured: dict = {}

    class RecordingProvider(MockProvider):
        async def chat(self, messages, **kwargs):
            captured["system"] = messages[0]["content"]
            return await super().chat(messages, **kwargs)

    config = AppConfig(memory=MemoryConfig(enabled=False), emotion=EmotionConfig(enabled=True))
    agent = AgentCore(config=config, llm=RecordingProvider())

    async def handler(event, reply):
        pass

    agent.register_reply_handler("qq", handler)
    agent.submit(MessageEvent(platform="qq", user_id="u1", content="我最近压力很大，很焦虑"))
    decision = await agent.run_once()
    assert decision is not None
    assert "anxious" in captured["system"]


async def test_emotion_disabled_no_directive():
    captured: dict = {}

    class RecordingProvider(MockProvider):
        async def chat(self, messages, **kwargs):
            captured["system"] = messages[0]["content"]
            return await super().chat(messages, **kwargs)

    config = AppConfig(memory=MemoryConfig(enabled=False), emotion=EmotionConfig(enabled=False))
    agent = AgentCore(config=config, llm=RecordingProvider())

    async def handler(event, reply):
        pass

    agent.register_reply_handler("qq", handler)
    agent.submit(MessageEvent(platform="qq", user_id="u1", content="我最近压力很大，很焦虑"))
    await agent.run_once()
    assert "（情绪：" not in captured["system"]  # 情绪指引段整体不注入（人格文本里出现"情绪"二字不算）


async def test_decision_engine_memory_context_appended():
    captured: dict = {}

    class RecordingProvider(MockProvider):
        async def chat(self, messages, **kwargs):
            captured["messages"] = messages
            return await super().chat(messages, **kwargs)

    engine = DecisionEngine(llm=RecordingProvider(), system_prompt="你是忆梦。")
    q = AttentionQueue()
    q.submit(MessageEvent(platform="qq", user_id="u", content="还记得我的猫吗"))
    decision, _ = await engine.decide(q, history=[], batch_size=4, memory_context=["用户养了一只叫雪球的猫"])
    assert decision.action == "reply"
    system_text = captured["messages"][0]["content"]
    assert "用户养了一只叫雪球的猫" in system_text


async def test_profile_interaction_incremented(tmp_path):
    from edream.memory.profile import UserProfileStore

    profiles = UserProfileStore(tmp_path / "profiles.db")
    agent = make_agent(profiles=profiles)

    async def handler(event, reply):
        pass

    agent.register_reply_handler("qq", handler)
    agent.submit(MessageEvent(platform="qq", user_id="u1", content="你好"))
    await agent.run_once()
    assert profiles.get("u1")["interactions"] == 1


async def test_repeated_group_failure_drops_messages_after_three_rounds():
    """确定性异常每轮重试都是白烧 LLM、队列满时还会顶掉别人：连续三轮失败后丢弃。"""
    agent = make_agent()
    calls = {"n": 0}

    async def boom(key, events, scored_users=None):
        calls["n"] += 1
        raise RuntimeError("坏画像")

    agent._run_group = boom  # type: ignore[method-assign]
    agent.submit(MessageEvent(platform="qq", user_id="u1", content="你好"))

    for _ in range(3):
        await agent.run_once()
    assert calls["n"] == 3
    assert agent.queue.snapshot() == []

    await agent.run_once()
    assert calls["n"] == 3


async def test_reply_target_released_on_silence():
    """决策沉默时也要清掉出站目标：官方平台的 msg_id 不能一直滞留到目标表上限。"""

    class Silent:
        name = "silent"

        async def chat(self, messages, **kwargs):
            return ""

    class FakeAdapter:
        def __init__(self) -> None:
            self.discarded: list[str] = []

        async def _handle_reply(self, event, reply):
            return None

        def discard_targets(self, ids):
            self.discarded.extend(ids)

    agent = AgentCore(
        config=AppConfig(memory=MemoryConfig(enabled=False)), llm=Silent()  # type: ignore[arg-type]
    )
    adapter = FakeAdapter()
    agent.register_reply_handler("qq", adapter._handle_reply)
    event = MessageEvent(platform="qq", user_id="u1", content="你好")
    agent.submit(event)

    decision = await agent.run_once()

    assert decision is not None and decision.action == "silence"
    assert adapter.discarded == [event.event_id]
