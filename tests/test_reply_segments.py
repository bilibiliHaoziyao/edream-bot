"""分段回复：send_message 工具、条数上限、按字数停顿与逐条投递。"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from edream.config import AppConfig, MemoryConfig, ReplyConfig
from edream.core.agent import AgentCore
from edream.core.decision import Decision, DecisionEngine, SessionDecisionInput
from edream.core.events import MessageEvent
from edream.core.segments import (
    SEND_MESSAGE_TOOL_NAME,
    clamp_segments,
    parse_send_message,
    segment_pause,
    send_segments,
)
from edream.llm import ChatResult, LLMProvider, MockProvider, ToolCall
from edream.webui_api import create_webui_app

SYSTEM = "你是忆梦。"


def _event(content: str = "在吗") -> MessageEvent:
    return MessageEvent(platform="console", user_id="u1", content=content)


def _input(events: tuple[MessageEvent, ...] = ()) -> SessionDecisionInput:
    return SessionDecisionInput(
        session_key="private:u1",
        events=events or (_event(),),
        history=(),
        memory_hits=None,
        relation_directive="",
    )


class ScriptedProvider(LLMProvider):
    """按脚本逐轮返回 ChatResult，并记录模型看到的工具名与工具消息。"""

    name = "scripted"

    def __init__(self, results: list[ChatResult], plain: str = "（不该走纯文本分支）") -> None:
        self.results = results
        self.plain = plain
        self.calls = 0
        self.tools_seen: list[list[str]] = []
        self.tool_messages: list[dict] = []

    async def chat(self, messages, **kwargs) -> str:
        return self.plain

    async def chat_with_tools(self, messages, tools, **kwargs) -> ChatResult:
        self.tools_seen.append([schema["function"]["name"] for schema in tools])
        self.tool_messages = [m for m in messages if m.get("role") == "tool"]
        result = self.results[min(self.calls, len(self.results) - 1)]
        self.calls += 1
        return result


def _send(messages: object) -> ChatResult:
    return ChatResult(
        content="",
        tool_calls=(ToolCall(id="s1", name=SEND_MESSAGE_TOOL_NAME, arguments={"messages": messages}),),
    )


# ---------------- 纯函数 ----------------


def test_parse_send_message_accepts_list_and_json_string():
    assert parse_send_message({"messages": ["a", "b"]}) == ["a", "b"]
    assert parse_send_message({"messages": '["a", "b"]'}) == ["a", "b"]
    assert parse_send_message({"messages": "一句话"}) == ["一句话"]
    assert parse_send_message({"messages": [1, None, "x"]}) == ["x"]
    assert parse_send_message({}) == []
    assert parse_send_message({"messages": 3}) == []


def test_clamp_segments_drops_blank_and_merges_overflow():
    assert clamp_segments([" a ", "", "  ", 3], 6) == ("a",)
    assert clamp_segments([], 6) == ()
    assert clamp_segments(["a", "b", "c"], 6) == ("a", "b", "c")
    assert clamp_segments(["a", "b", "c", "d"], 3) == ("a", "b", "c\nd")
    assert clamp_segments(["a", "b", "c"], 1) == ("a\nb\nc",)


def test_segment_pause_grows_with_length_and_caps():
    assert segment_pause("字", 0.6, 1.5) == pytest.approx(0.63)
    assert segment_pause("字" * 10, 0.6, 1.5) == pytest.approx(0.9)
    assert segment_pause("字" * 100, 0.6, 1.5) == pytest.approx(1.5)
    assert segment_pause("字" * 100, 0.0, 0.0) == 0.0
    assert segment_pause("字", -1.0, 1.5) == pytest.approx(0.03)  # 负数基础停顿按 0 算


async def test_send_segments_orders_and_pauses_between_only():
    sent: list[str] = []
    pauses: list[float] = []

    async def dispatch(event, text) -> bool:
        sent.append(text)
        return True

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)

    ok = await send_segments(dispatch, _event(), ["先说结论", "再补一句"], base=0.6, cap=1.5, sleep=sleep)
    assert ok is True
    assert sent == ["先说结论", "再补一句"]
    assert pauses == [pytest.approx(0.6 + 4 * 0.03)]  # 只在两段之间停一次


async def test_send_segments_stops_on_first_failure():
    sent: list[str] = []

    async def dispatch(event, text) -> bool:
        sent.append(text)
        return text != "第二条"

    ok = await send_segments(dispatch, _event(), ["第一条", "第二条", "第三条"], base=0, cap=0)
    assert ok is False
    assert sent == ["第一条", "第二条"]


# ---------------- 决策引擎 ----------------


async def test_plain_text_reply_stays_single_message():
    engine = DecisionEngine(llm=MockProvider(), system_prompt=SYSTEM, segmented_reply=True)
    decision = await engine.decide_batch(_input())
    assert decision.action == "reply"
    assert decision.segments == ()
    assert decision.messages() == (decision.reply,)


async def test_send_message_tool_becomes_segments():
    provider = ScriptedProvider([_send(["在", "刚吃完饭"])])
    engine = DecisionEngine(llm=provider, system_prompt=SYSTEM, segmented_reply=True)
    decision = await engine.decide_batch(_input())
    assert decision.action == "reply"
    assert decision.segments == ("在", "刚吃完饭")
    assert decision.messages() == ("在", "刚吃完饭")
    assert decision.reply == "在\n刚吃完饭"  # 历史与记忆按整轮回复记
    assert provider.calls == 1  # 终止工具：不回喂、不再调模型
    assert provider.tools_seen[0] == [SEND_MESSAGE_TOOL_NAME]


async def test_send_message_is_terminal_even_with_other_tool_calls():
    ran: list[str] = []

    async def runner(call: ToolCall, anchor: MessageEvent) -> str:
        ran.append(call.name)
        return "ok"

    provider = ScriptedProvider(
        [
            ChatResult(
                content="",
                tool_calls=(
                    ToolCall(id="e1", name="echo", arguments={}),
                    ToolCall(id="s1", name=SEND_MESSAGE_TOOL_NAME, arguments={"messages": ["好了"]}),
                ),
            )
        ]
    )
    engine = DecisionEngine(
        llm=provider,
        system_prompt=SYSTEM,
        tools_provider=lambda: [{"type": "function", "function": {"name": "echo", "parameters": {}}}],
        tool_runner=runner,
        segmented_reply=True,
    )
    decision = await engine.decide_batch(_input())
    assert decision.segments == ("好了",)
    assert ran == []  # 同轮的其它工具不再执行
    assert provider.tools_seen[0] == ["echo", SEND_MESSAGE_TOOL_NAME]  # 内置工具排在外部工具之后


async def test_invalid_send_message_feeds_error_then_retries():
    provider = ScriptedProvider([_send([]), _send(["行"])])
    engine = DecisionEngine(llm=provider, system_prompt=SYSTEM, segmented_reply=True)
    decision = await engine.decide_batch(_input())
    assert decision.segments == ("行",)
    assert provider.calls == 2
    assert "messages 不能为空" in provider.tool_messages[-1]["content"]


async def test_segments_clamped_to_max():
    provider = ScriptedProvider([_send([f"第{i}条" for i in range(1, 6)])])
    engine = DecisionEngine(
        llm=provider, system_prompt=SYSTEM, segmented_reply=True, max_segments=3
    )
    decision = await engine.decide_batch(_input())
    assert decision.segments == ("第1条", "第2条", "第3条\n第4条\n第5条")


async def test_segmented_disabled_hides_tool_and_ignores_call():
    provider = ScriptedProvider([_send(["在"])], plain="正常回复")
    engine = DecisionEngine(llm=provider, system_prompt=SYSTEM, segmented_reply=False)
    decision = await engine.decide_batch(_input())
    assert decision.segments == ()
    assert decision.reply == "正常回复"
    assert provider.tools_seen == []  # 没有外部工具就不进工具分支，send_message 也不会暴露给模型


async def test_segment_directive_only_when_enabled():
    captured: dict = {}

    class Recorder(MockProvider):
        async def chat(self, messages, **kwargs):
            captured["system"] = messages[0]["content"]
            return await super().chat(messages, **kwargs)

    on = DecisionEngine(llm=Recorder(), system_prompt=SYSTEM, segmented_reply=True)
    await on.decide_batch(_input())
    assert "send_message" in captured["system"]

    off = DecisionEngine(llm=Recorder(), system_prompt=SYSTEM, segmented_reply=False)
    await off.decide_batch(_input())
    assert "send_message" not in captured["system"]


def test_decision_messages_falls_back_to_reply():
    assert Decision(action="reply", reply="整条").messages() == ("整条",)
    assert Decision(action="reply", reply="a\nb", segments=("a", "b")).messages() == ("a", "b")
    assert Decision(action="silence").messages() == ()


# ---------------- 出站 ----------------


def _agent(provider: LLMProvider, **reply_overrides) -> AgentCore:
    config = AppConfig(
        memory=MemoryConfig(enabled=False, db_path=":memory:"),
        reply=ReplyConfig(**reply_overrides),
    )
    return AgentCore(config=config, llm=provider)


def _capture(agent: AgentCore) -> list[str]:
    captured: list[str] = []

    async def handler(event: MessageEvent, reply: str) -> None:
        captured.append(reply)

    agent.register_reply_handler("console", handler)
    return captured


async def test_agent_sends_each_segment():
    agent = _agent(ScriptedProvider([_send(["在", "刚吃完饭"])]), segment_delay=0.0, segment_delay_max=0.0)
    captured = _capture(agent)
    agent.submit(_event())
    decision = await agent.run_once()
    assert decision is not None and decision.action == "reply"
    assert captured == ["在", "刚吃完饭"]
    # 会话历史按整轮回复记一条
    assert agent.history_for("private:u1")[-1]["content"] == "在\n刚吃完饭"


async def test_agent_single_reply_not_segmented():
    agent = _agent(MockProvider())
    captured = _capture(agent)
    agent.submit(_event())
    await agent.run_once()
    assert len(captured) == 1


async def test_reply_config_hot_reload_switches_tool():
    provider = ScriptedProvider([_send(["在"])], plain="正常回复")
    agent = _agent(provider, segmented=True)
    _capture(agent)
    agent._config.reply.segmented = False
    agent.sync_runtime_config(["reply.segmented"])
    agent.submit(_event())
    decision = await agent.run_once()
    assert decision is not None and decision.reply == "正常回复"
    assert provider.tools_seen == []


async def test_webui_chat_returns_messages(tmp_path: Path):
    agent = _agent(ScriptedProvider([_send(["在", "啥事"])]), segment_delay=0.0, segment_delay_max=0.0)
    app = create_webui_app(agent, agent._config, config_path=tmp_path / "edream.toml")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:6185") as client:
        body = (await client.post("/api/chat", json={"user_id": "u1", "message": "在吗"})).json()
    assert body["messages"] == ["在", "啥事"]
    assert body["reply"] == "在\n啥事"


# ---------------- 配置 ----------------


def test_reply_config_defaults_and_validation():
    reply = ReplyConfig()
    assert (reply.segmented, reply.segment_delay, reply.segment_delay_max, reply.max_segments) == (
        True, 0.6, 1.5, 6
    )
    reply.validate()
    with pytest.raises(ValueError):
        ReplyConfig(segment_delay=-0.1).validate()
    with pytest.raises(ValueError):
        ReplyConfig(segment_delay=2.0, segment_delay_max=1.0).validate()
    with pytest.raises(ValueError):
        ReplyConfig(max_segments=0).validate()


def test_reply_section_roundtrips_from_dict():
    cfg = AppConfig.from_dict({"reply": {"segmented": False, "max_segments": 3}})
    assert cfg.reply.segmented is False
    assert cfg.reply.max_segments == 3
    assert cfg.reply.segment_delay == 0.6
