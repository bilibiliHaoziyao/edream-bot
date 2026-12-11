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
    assert "boom" in decision.reason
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
