from edream.core.decision import (
    DecisionEngine,
    SessionDecisionInput,
    is_inner_monologue,
)
from edream.core.events import AttentionQueue, MessageEvent
from edream.llm import MockProvider

SYSTEM = "你是忆梦。"


def test_inner_monologue_detection():
    """整条括号内心戏（模型表示这轮不发言）要认得出来，不能当回复发出去。"""
    assert is_inner_monologue("（安静结束，无发送）") is True
    assert is_inner_monologue(" (不关我事，潜水) ") is True
    # 正常回复、正文里带括号、框架自己的兜底提示都不算
    assert is_inner_monologue("我在呢") is False
    assert is_inner_monologue("（笑）今天周五") is False
    assert is_inner_monologue("（工具调用次数过多，先歇一下。）") is False
    assert is_inner_monologue("") is False


async def test_inner_monologue_reply_is_not_sent():
    """模型只回了「（安静结束，无发送）」：本轮沉默，一个字都不发。"""

    class MonologueProvider:
        name = "monologue"

        async def chat(self, messages, **kwargs):
            return "（安静结束，无发送）"

    engine = DecisionEngine(llm=MonologueProvider(), system_prompt=SYSTEM)  # type: ignore[arg-type]
    decision = await engine.decide_batch(
        SessionDecisionInput(
            session_key="group:555",
            events=(MessageEvent(platform="qq", user_id="u1", content="在吗"),),
            history=(),
            memory_hits=None,
            relation_directive="",
        )
    )
    assert decision.action == "silence"
    assert decision.messages() == ()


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


# ---------- 工具循环：并行 / 超时 / 重复截断 / 标记剥离 ----------


def _input_event(text: str = "查一下") -> SessionDecisionInput:
    return SessionDecisionInput(
        session_key="private:u1",
        events=(MessageEvent(platform="qq", user_id="u1", content=text),),
        history=(),
        memory_hits=None,
        relation_directive="",
    )


_TOOL_SCHEMA = [
    {"type": "function", "function": {"name": "lookup", "description": "查", "parameters": {}}},
    {"type": "function", "function": {"name": "fetch", "description": "取", "parameters": {}}},
]


async def test_multiple_tool_calls_run_in_parallel_and_keep_order():
    import asyncio

    from edream.llm.base import ChatResult, ToolCall

    active = {"count": 0, "peak": 0}

    class Provider:
        name = "parallel"

        def __init__(self):
            self.calls = 0
            self.seen_tool_order: list[str] = []

        async def chat(self, messages, **kwargs):
            return ""

        async def chat_with_tools(self, messages, tools, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return ChatResult(
                    content="",
                    tool_calls=(
                        ToolCall(id="c1", name="lookup", arguments={"q": "a"}),
                        ToolCall(id="c2", name="fetch", arguments={"q": "b"}),
                        ToolCall(id="c3", name="lookup", arguments={"q": "c"}),
                    ),
                )
            self.seen_tool_order = [
                m["tool_call_id"] for m in messages if m.get("role") == "tool"
            ]
            return ChatResult(content="都查完了")

    async def runner(call, event):
        active["count"] += 1
        active["peak"] = max(active["peak"], active["count"])
        await asyncio.sleep(0.05)
        active["count"] -= 1
        return f"{call.name}:{call.arguments.get('q')}"

    engine = DecisionEngine(llm=Provider(), system_prompt=SYSTEM)
    engine.set_tool_source(lambda: list(_TOOL_SCHEMA), runner)
    decision = await engine.decide_batch(_input_event())

    assert active["peak"] >= 2  # 真的并行执行，不是串行逐个等
    assert decision.reply == "都查完了"
    assert engine._llm.seen_tool_order == ["c1", "c2", "c3"]  # tool 消息顺序与调用一致


async def test_tool_call_timeout_returns_error_text_without_hanging():
    import asyncio

    from edream.llm.base import ChatResult, ToolCall

    class Provider:
        name = "slow"

        def __init__(self):
            self.calls = 0
            self.tool_text = ""

        async def chat(self, messages, **kwargs):
            return ""

        async def chat_with_tools(self, messages, tools, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return ChatResult(
                    content="",
                    tool_calls=(ToolCall(id="c1", name="lookup", arguments={"q": "x"}),),
                )
            self.tool_text = [m for m in messages if m.get("role") == "tool"][-1]["content"]
            return ChatResult(content="超时就超时")

    async def runner(call, event):
        await asyncio.sleep(5)
        return "never"

    engine = DecisionEngine(llm=Provider(), system_prompt=SYSTEM, tool_call_timeout=0.05)
    engine.set_tool_source(lambda: list(_TOOL_SCHEMA), runner)
    decision = await engine.decide_batch(_input_event())

    assert decision.reply == "超时就超时"
    assert "超时" in engine._llm.tool_text


async def test_repeated_identical_tool_call_is_truncated():
    from edream.llm.base import ChatResult, ToolCall

    class Provider:
        name = "loop"

        def __init__(self):
            self.calls = 0
            self.tools_per_round: list[list[str]] = []

        async def chat(self, messages, **kwargs):
            return ""

        async def chat_with_tools(self, messages, tools, **kwargs):
            self.calls += 1
            self.tools_per_round.append([t["function"]["name"] for t in tools])
            # 每一轮都请求同一工具同一参数
            return ChatResult(
                content="",
                tool_calls=(ToolCall(id=f"c{self.calls}", name="lookup", arguments={"q": "same"}),),
            )

    async def runner(call, event):
        return "结果"

    engine = DecisionEngine(llm=Provider(), system_prompt=SYSTEM, max_tool_rounds=10)
    engine.set_tool_source(lambda: list(_TOOL_SCHEMA), runner)
    decision = await engine.decide_batch(_input_event())

    assert decision.action == "reply"
    assert decision.reply == "（这个工具已经反复查过了，先不重复了。）"
    # 截断后最后一轮不再给工具，让模型收尾
    assert engine._llm.tools_per_round[-1] == []
    assert engine._llm.calls == 5  # 3 次执行 + 第 4 次同参数被截断 + 1 次无工具收尾


async def test_over_tool_rounds_does_not_leak_model_content():
    from edream.llm.base import ChatResult, ToolCall

    class Provider:
        name = "endless"

        def __init__(self):
            self.calls = 0

        async def chat(self, messages, **kwargs):
            return ""

        async def chat_with_tools(self, messages, tools, **kwargs):
            self.calls += 1
            return ChatResult(
                content="<tool_call>{\"name\": \"lookup\"}</tool_call>",
                tool_calls=(
                    ToolCall(id=f"c{self.calls}", name="lookup", arguments={"q": str(self.calls)}),
                ),
            )

    async def runner(call, event):
        return "ok"

    engine = DecisionEngine(llm=Provider(), system_prompt=SYSTEM, max_tool_rounds=2)
    engine.set_tool_source(lambda: list(_TOOL_SCHEMA), runner)
    decision = await engine.decide_batch(_input_event())

    assert decision.action == "reply"
    assert decision.reply == "（工具调用次数过多，先歇一下。）"
    assert "tool_call" not in decision.reply


async def test_tool_markup_is_stripped_from_final_reply():
    from edream.llm.base import ChatResult

    class Provider:
        name = "leaky"

        async def chat(self, messages, **kwargs):
            return ""
        async def chat_with_tools(self, messages, tools, **kwargs):
            return ChatResult(
                content=(
                    "先查一下。\n"
                    "<tool_call>{\"name\": \"lookup\", \"arguments\": {\"q\": \"x\"}}</tool_call>\n"
                    "```json\n{\"name\": \"lookup\", \"arguments\": {}}\n```\n"
                    "查完了，结果是 42。"
                ),
                tool_calls=(),
            )

    engine = DecisionEngine(llm=Provider(), system_prompt=SYSTEM)
    engine.set_tool_source(lambda: [_TOOL_SCHEMA[0]], lambda call, event: None)
    decision = await engine.decide_batch(_input_event())

    assert decision.action == "reply"
    assert "lookup" not in decision.reply
    assert "tool_call" not in decision.reply
    assert "查完了，结果是 42。" in decision.reply


def test_strip_tool_markup_handles_plain_text_and_dsml():
    from edream.core.decision import strip_tool_markup

    assert strip_tool_markup("正常回复，不提工具。") == "正常回复，不提工具。"
    assert strip_tool_markup('{"name": "web_search", "arguments": {"query": "x"}}') == ""
    dsml = "<｜DSML｜function_calls><｜DSML｜invoke name=\"web_search\">x</｜DSML｜invoke></｜DSML｜function_calls>实际回答"
    cleaned = strip_tool_markup(dsml)
    assert "DSML" not in cleaned and "实际回答" in cleaned
    # 未闭合的标记直接截掉，不把半截标记发给用户
    assert strip_tool_markup("前面的话<｜DSML｜invoke name=\"web_search\">参数") == "前面的话"
