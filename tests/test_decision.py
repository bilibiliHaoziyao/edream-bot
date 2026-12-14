from edream.core.decision import DecisionEngine
from edream.core.events import AttentionQueue, MessageEvent
from edream.llm import MockProvider

SYSTEM = "你是忆梦。"


async def test_decide_silence_on_empty_queue():
    engine = DecisionEngine(llm=MockProvider(), system_prompt=SYSTEM)
    decision, events = await engine.decide(AttentionQueue(), history=[], batch_size=8)
    assert decision.action == "silence"
    assert events == []


async def test_decide_reply_and_drains_queue():
    engine = DecisionEngine(llm=MockProvider(), system_prompt=SYSTEM)
    q = AttentionQueue()
    q.submit(MessageEvent(platform="qq", user_id="u", content="你好"))
    decision, events = await engine.decide(q, history=[], batch_size=8)
    assert decision.action == "reply"
    assert decision.reply
    assert len(events) == 1
    assert len(q) == 0  # 队列已消费


async def test_decide_batch_limit():
    engine = DecisionEngine(llm=MockProvider(), system_prompt=SYSTEM)
    q = AttentionQueue(maxsize=100)
    for i in range(10):
        q.submit(MessageEvent(platform="qq", user_id="u", content=f"m{i}"))
    decision, events = await engine.decide(q, history=[], batch_size=4)
    assert decision.action == "reply"
    assert len(events) == 4
    assert len(q) == 6  # 剩余留给下一轮心跳


async def test_decide_degrades_to_silence_on_llm_failure():
    class BrokenProvider:
        name = "broken"

        async def chat(self, messages, **kwargs):
            raise RuntimeError("boom")

    engine = DecisionEngine(llm=BrokenProvider(), system_prompt=SYSTEM)  # type: ignore[arg-type]
    q = AttentionQueue()
    q.submit(MessageEvent(platform="qq", user_id="u", content="hi"))
    decision, events = await engine.decide(q, history=[], batch_size=8)
    assert decision.action == "silence"
    # 异常原文可能带接口地址、路径：reason 里只留类型
    assert "RuntimeError" in decision.reason
    assert "boom" not in decision.reason
    assert len(events) == 1  # 事件已消费，不重投


async def test_emotion_failure_not_leaked_into_system_prompt():
    """QA advisory (b)：情绪分析失败时异常文本不得拼进 system prompt。"""

    class BrokenEmotionEngine:
        async def analyze(self, text):
            raise RuntimeError("boom-secret-detail")

    captured: dict = {}

    class RecordingProvider(MockProvider):
        async def chat(self, messages, **kwargs):
            captured["messages"] = messages
            return await super().chat(messages, **kwargs)

    engine = DecisionEngine(
        llm=RecordingProvider(), system_prompt=SYSTEM, emotion_engine=BrokenEmotionEngine()  # type: ignore[arg-type]
    )
    q = AttentionQueue()
    q.submit(MessageEvent(platform="qq", user_id="u", content="hi"))
    decision, _ = await engine.decide(q, history=[], batch_size=8)
    assert decision.action == "reply"
    system_text = captured["messages"][0]["content"]
    assert "boom-secret-detail" not in system_text
    assert "情绪分析失败" not in system_text


async def test_shared_group_multi_speaker_batch_gets_no_tools():
    """共享群里同一批有多人开口时，工具按谁的身份执行说不清：本轮不提供工具。"""
    from edream.core.decision import SessionDecisionInput
    from edream.llm.base import ChatResult

    class Spy:
        name = "spy"

        def __init__(self) -> None:
            self.tool_calls = 0
            self.plain = 0

        async def chat(self, messages, **kwargs):
            self.plain += 1
            return "回复"

        async def chat_with_tools(self, messages, tools, **kwargs):
            self.tool_calls += 1
            return ChatResult(content="回复", tool_calls=())

    spy = Spy()
    engine = DecisionEngine(llm=spy, system_prompt=SYSTEM)  # type: ignore[arg-type]
    engine.set_tool_source(
        lambda: [
            {"type": "function", "function": {"name": "lookup", "description": "d", "parameters": {}}}
        ],
        lambda call, event: None,
    )

    events = (
        MessageEvent("qq", "u1", "帮我查", group_id="G1", chat_type="group"),
        MessageEvent("qq", "u2", "也帮我查", group_id="G1", chat_type="group"),
    )
    decision = await engine.decide_batch(
        SessionDecisionInput(
            session_key="group:G1", events=events, history=(), memory_hits=None, relation_directive=""
        )
    )
    assert decision.action == "reply"
    assert spy.tool_calls == 0 and spy.plain == 1

    single = (MessageEvent("qq", "u1", "帮我查", group_id="G1", chat_type="group"),)
    await engine.decide_batch(
        SessionDecisionInput(
            session_key="group:G1", events=single, history=(), memory_hits=None, relation_directive=""
        )
    )
    assert spy.tool_calls == 1
