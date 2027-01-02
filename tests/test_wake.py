"""唤醒门控：哪些消息会让忆梦开口，哪些只进短期上下文。"""

from __future__ import annotations

from edream.adapters.base import ParsedInbound, QQAdapter, ReplyTarget
from edream.config import (
    AppConfig,
    ConversationConfig,
    MemoryConfig,
    ReplyConfig,
    WakeConfig,
)
from edream.core import AgentCore, MessageEvent
from edream.core.wake import (
    evaluate,
    is_command,
    leading_wake_word,
    strip_wake_word,
    unknown_commands,
)
from edream.llm import LLMProvider, MockProvider
from edream.memory.profile import UserProfileStore


class CountingProvider(LLMProvider):
    """记录主模型被调用的次数与看到的历史。"""

    name = "counting"

    def __init__(self) -> None:
        self.calls = 0
        self.messages: list[list[dict]] = []

    async def chat(self, messages, **kwargs) -> str:
        self.calls += 1
        self.messages.append([dict(item) for item in messages])
        return "我在"


class FakeAdapter(QQAdapter):
    platform = "qq"

    def __init__(self, agent):
        super().__init__(agent)
        self.sent: list[tuple[ReplyTarget, str]] = []

    async def send(self, target: ReplyTarget, text: str) -> None:
        self.sent.append((target, text))

    async def start(self) -> None:
        self.register()

    async def stop(self) -> None:
        return None


def _make_agent(wake: WakeConfig | None = None, *, llm: LLMProvider | None = None):
    config = AppConfig(
        memory=MemoryConfig(enabled=False),
        conversation=ConversationConfig(),
        wake=wake or WakeConfig(),
        # 本文件按「一次决策一条消息」计数，分段规则见 test_reply_segments.py
        reply=ReplyConfig(segmented=False),
    )
    agent = AgentCore(config=config, llm=llm or MockProvider())
    adapter = FakeAdapter(agent)
    adapter.register()
    return agent, adapter


def _group(content: str, *, user: str = "u1", is_at: bool = False) -> MessageEvent:
    return MessageEvent(
        platform="qq", user_id=user, content=content,
        group_id="555", chat_type="group", sender_name=user, is_at=is_at,
    )


# ---------- 判定规则 ----------


def test_default_triggers_are_at_and_slash():
    wake = WakeConfig()
    assert evaluate(_group("在吗", is_at=True), wake).reason == "at"
    assert evaluate(_group("/help"), wake).reason == "command"
    assert evaluate(_group("  /help"), wake).reason == "command"
    assert evaluate(_group("大家好"), wake).woken is False
    assert evaluate(_group("中间有个/help 不算"), wake).woken is False


def test_private_chat_wakes_by_default():
    wake = WakeConfig()
    private = MessageEvent(platform="qq", user_id="u1", content="在吗", chat_type="private")
    assert evaluate(private, wake).reason == "private"
    assert evaluate(private, WakeConfig(private_always=False)).woken is False


def test_console_and_disabled_always_wake():
    console = MessageEvent(platform="console", user_id="me", content="随便聊聊")
    assert evaluate(console, WakeConfig(private_always=False)).reason == "console"
    assert evaluate(_group("大家好"), WakeConfig(enabled=False)).reason == "disabled"


def test_custom_wake_words_match_at_sentence_start():
    wake = WakeConfig(words=["忆梦", "小梦"])
    decision = evaluate(_group("忆梦，在吗"), wake)
    assert decision.woken and decision.addressed and decision.reason == "word"
    # 句首带标点、唤醒词大小写不同都能命中；出现在句中不算
    assert evaluate(_group("，小梦！"), wake).woken is True
    assert evaluate(_group("我今天梦到忆梦了"), wake).woken is False


def test_wake_word_helpers():
    assert is_command("/help") and is_command("\t/status") and not is_command("help")
    words = ["忆梦", "忆"]
    assert leading_wake_word("忆梦你好", words) == "忆梦"  # 同时命中取最长
    assert leading_wake_word("你好忆梦", words) is None
    assert strip_wake_word("忆梦，help me", words) == "help me"
    assert strip_wake_word("没有唤醒词", words) == "没有唤醒词"


def test_unknown_commands_are_flagged_only_for_stray_slash_messages():
    """没登记的 /指令（@ 的不是忆梦）要能认出来，交给模型只会编出错误内容。"""
    wake = WakeConfig()
    stray = _group("/ba 十连", user="u2")
    # 群里 @ 别人 + /指令：发给别的机器人的，标成待丢弃
    assert unknown_commands([stray], wake) == [stray]
    # @ 了忆梦自己、或点名后省略斜杠、控制台、唤醒词句首：都照常交给模型
    assert unknown_commands([_group("/ba 十连", is_at=True)], wake) == []
    assert unknown_commands([_group("忆梦 /ba 十连")], WakeConfig(words=["忆梦"])) == []
    assert unknown_commands(
        [MessageEvent(platform="console", user_id="me", content="/ba 十连")], wake
    ) == []
    assert unknown_commands([_group("今天周五")], wake) == []
    assert unknown_commands([_group("/ba 十连")], WakeConfig(enabled=False)) == []


async def test_unknown_command_does_not_reach_the_model():
    """截图复现：@ 别的机器人 + /ba 指令 → 忆梦不该被唤醒、更不该编出抽卡结果。"""
    llm = CountingProvider()
    agent, adapter = _make_agent(llm=llm)
    adapter.ingest(ParsedInbound("group", "555", "u2", "/ba 十连", msg_id="m1"))

    decision = await agent.run_once()

    assert decision is not None and decision.action == "silence"
    assert llm.calls == 0 and adapter.sent == []


async def test_unknown_command_at_self_still_reaches_the_model():
    """@ 了忆梦自己的 /指令 照常交给模型：这是用户明确在跟忆梦说话。"""
    llm = CountingProvider()
    agent, adapter = _make_agent(llm=llm)
    adapter.ingest(ParsedInbound("group", "555", "u1", "/ba 十连", msg_id="m1", is_at=True))

    decision = await agent.run_once()

    assert decision is not None and decision.action == "reply"
    assert llm.calls == 1


# ---------- 心跳路径 ----------


async def test_unwoken_group_message_only_enters_context():
    llm = CountingProvider()
    agent, adapter = _make_agent(llm=llm)
    event = adapter.ingest(ParsedInbound("group", "555", "u1", "今天周五", msg_id="m1"))

    decision = await agent.run_once()

    assert decision is not None and decision.action == "silence"
    assert llm.calls == 0 and adapter.sent == []
    # 只进短期上下文；出站目标也一并释放，不会在适配器里堆积
    keys = agent.conversation_store.keys()
    assert len(keys) == 1
    history = agent.history_for(keys[0])
    assert len(history) == 1 and history[0]["role"] == "user" and "今天周五" in history[0]["content"]
    assert event.event_id not in adapter._targets


async def test_at_message_wakes_and_sees_prior_context():
    llm = CountingProvider()
    config = AppConfig(
        memory=MemoryConfig(enabled=False),
        conversation=ConversationConfig(default_group_isolated=False),
    )
    agent = AgentCore(config=config, llm=llm)
    adapter = FakeAdapter(agent)
    adapter.register()
    adapter.ingest(ParsedInbound("group", "555", "u1", "今天周五", msg_id="m1"))
    adapter.ingest(ParsedInbound("group", "555", "u2", "忆梦你怎么看", msg_id="m2", is_at=True))

    decision = await agent.run_once()

    assert decision is not None and decision.action == "reply"
    assert llm.calls == 1
    assert len(adapter.sent) == 1
    # 未唤醒那条作为历史进了同一轮上下文
    sent_prompt = "\n".join(item["content"] for item in llm.messages[0])
    assert "今天周五" in sent_prompt and "你怎么看" in sent_prompt


async def test_wake_word_message_wakes():
    agent, adapter = _make_agent(WakeConfig(words=["忆梦"]))
    adapter.ingest(ParsedInbound("group", "555", "u1", "忆梦，讲个笑话", msg_id="m1"))

    decision = await agent.run_once()

    assert decision is not None and decision.action == "reply"
    assert len(adapter.sent) == 1


async def test_disabled_gate_restores_every_message_decides():
    llm = CountingProvider()
    agent, adapter = _make_agent(WakeConfig(enabled=False), llm=llm)
    adapter.ingest(ParsedInbound("group", "555", "u1", "闲聊一句", msg_id="m1"))

    decision = await agent.run_once()

    assert decision is not None and decision.action == "reply"
    assert llm.calls == 1


async def test_unwoken_message_skips_memory_and_relation(tmp_path):
    """没叫到忆梦的消息：不写长期记忆、不动关系分、不排队打分。"""
    llm = CountingProvider()
    config = AppConfig(memory=MemoryConfig(enabled=True, db_path=str(tmp_path / "mem.db")))
    profiles = UserProfileStore(tmp_path / "mem.db")
    agent = AgentCore(config=config, llm=llm, profiles=profiles)
    adapter = FakeAdapter(agent)
    adapter.register()
    try:
        adapter.ingest(ParsedInbound("group", "555", "u1", "群里闲聊", msg_id="m1"))
        await agent.run_once()
        assert agent.memory is not None and agent.memory.count() == 0
        assert profiles.get("u1")["interactions"] == 0
        assert agent.relation_engine is not None
        assert not agent._bg_tasks

        # 对照：被 @ 的消息才会写记忆、算互动
        adapter.ingest(ParsedInbound("group", "555", "u1", "忆梦你好", msg_id="m2", is_at=True))
        await agent.run_once()
        owner = agent._owner_of(MessageEvent("qq", "u1", "x"))
        assert owner.startswith("pr_")
        assert agent.memory.count() > 0
        assert profiles.get(owner)["interactions"] == 1
    finally:
        await agent.stop()
        profiles.close()
        if agent.memory is not None:
            agent.memory.close()


async def test_legacy_mode_also_gates():
    llm = CountingProvider()
    config = AppConfig(
        memory=MemoryConfig(enabled=False),
        conversation=ConversationConfig(enabled=False),
    )
    agent = AgentCore(config=config, llm=llm)
    adapter = FakeAdapter(agent)
    adapter.register()
    adapter.ingest(ParsedInbound("group", "555", "u1", "闲聊", msg_id="m1"))

    assert await agent.run_once() is None
    assert llm.calls == 0
    assert "闲聊" in agent.history[0]["content"]

    adapter.ingest(ParsedInbound("group", "555", "u1", "忆梦在吗", msg_id="m2", is_at=True))
    decision = await agent.run_once()
    assert decision is not None and decision.action == "reply"
    assert llm.calls == 1


async def test_run_for_event_gates_asleep_message():
    llm = CountingProvider()
    agent, _ = _make_agent(llm=llm)

    decision = await agent.run_for_event(_group("群里闲聊"))

    assert decision.action == "silence"
    assert llm.calls == 0
