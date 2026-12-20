"""分段回复：框架按标点切条、碎片合并、条数上限、按字数停顿与逐条投递。"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from edream.config import AppConfig, MemoryConfig, ReplyConfig
from edream.core.agent import AgentCore
from edream.core.decision import Decision, DecisionEngine, SessionDecisionInput
from edream.core.events import MessageEvent
from edream.core.segments import (
    clamp_segments,
    segment_pause,
    send_segments,
    split_reply,
)
from edream.llm import ChatResult, LLMProvider, ToolCall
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


class StaticProvider(LLMProvider):
    """固定返回一段文本，并记录模型看到的工具名。"""

    name = "static"

    def __init__(self, content: str) -> None:
        self.content = content
        self.tools_seen: list[list[str]] = []

    async def chat(self, messages, **kwargs) -> str:
        return self.content

    async def chat_with_tools(self, messages, tools, **kwargs) -> ChatResult:
        self.tools_seen.append([schema["function"]["name"] for schema in tools])
        return ChatResult(content=self.content)


class ScriptedProvider(LLMProvider):
    """按脚本逐轮返回 ChatResult，并记录模型看到的工具名。"""

    name = "scripted"

    def __init__(self, results: list[ChatResult]) -> None:
        self.results = results
        self.calls = 0
        self.tools_seen: list[list[str]] = []

    async def chat(self, messages, **kwargs) -> str:
        return ""

    async def chat_with_tools(self, messages, tools, **kwargs) -> ChatResult:
        self.tools_seen.append([schema["function"]["name"] for schema in tools])
        result = self.results[min(self.calls, len(self.results) - 1)]
        self.calls += 1
        return result


# ---------------- 纯函数 ----------------


def test_split_reply_splits_on_sentence_ends_and_newlines():
    assert split_reply("今天去哪了？我在家做饭。") == ("今天去哪了？", "我在家做饭。")
    assert split_reply("先说这个\n再说那个") == ("先说这个", "再说那个")


def test_split_reply_merges_fragments_below_min_chars():
    # 截图里的问题：单独的「？」不该成为一条
    assert split_reply("行吧。\n？") == ("行吧。？",)
    assert split_reply("行吧。\n？", min_chars=1) == ("行吧。", "？")
    # 首段过短则并入下一段，没有前一段可并
    assert split_reply("嗯。\n今天玩得挺开心。") == ("嗯。今天玩得挺开心。",)


def test_split_reply_keeps_consecutive_punctuation_together():
    assert split_reply("真的假的？！我才不信呢。") == ("真的假的？！", "我才不信呢。")


def test_split_reply_does_not_split_decimals_or_domains():
    # 半角 "." 不参与切分，否则会切碎小数、域名、文件名
    assert split_reply("我升到 1.5 了") == ("我升到 1.5 了",)
    assert split_reply("github.com/bilibiliHaoziyao 这个") == ("github.com/bilibiliHaoziyao 这个",)


def test_split_reply_keeps_code_block_intact():
    text = "跑这个就行。\n```\nprint('hi')\n```"
    assert split_reply(text) == (text,)


def test_split_reply_clamps_to_max_segments():
    text = "第一句话在这。第二句话在这。第三句话在这。第四句话在这。"
    assert split_reply(text, max_segments=2) == (
        "第一句话在这。",
        "第二句话在这。\n第三句话在这。\n第四句话在这。",
    )


def test_split_reply_returns_empty_for_blank():
    assert split_reply("") == ()
    assert split_reply("   ") == ()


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


async def test_framework_splits_multi_sentence_reply():
    provider = StaticProvider("在的，刚吃完饭。现在在打游戏。")
    engine = DecisionEngine(llm=provider, system_prompt=SYSTEM, segmented_reply=True)
    decision = await engine.decide_batch(_input())
    assert decision.action == "reply"
    assert decision.segments == ("在的，刚吃完饭。", "现在在打游戏。")
    assert decision.messages() == ("在的，刚吃完饭。", "现在在打游戏。")
    # 历史与记忆仍按整轮回复记一条
    assert decision.reply == "在的，刚吃完饭。现在在打游戏。"


async def test_single_sentence_keeps_segments_empty():
    engine = DecisionEngine(
        llm=StaticProvider("在的。"), system_prompt=SYSTEM, segmented_reply=True
    )
    decision = await engine.decide_batch(_input())
    assert decision.segments == ()
    assert decision.messages() == ("在的。",)


async def test_segmented_disabled_keeps_whole_reply():
    provider = StaticProvider("在的，刚吃完饭。现在在打游戏。")
    engine = DecisionEngine(llm=provider, system_prompt=SYSTEM, segmented_reply=False)
    decision = await engine.decide_batch(_input())
    assert decision.segments == ()
    assert decision.messages() == (decision.reply,)


async def test_max_segments_and_min_chars_come_from_options():
    provider = StaticProvider("嗯。第一句完整的话。第二句完整的话。第三句完整的话。")
    engine = DecisionEngine(
        llm=provider,
        system_prompt=SYSTEM,
        segmented_reply=True,
        max_segments=2,
        segment_min_chars=1,
    )
    decision = await engine.decide_batch(_input())
    assert decision.segments == (
        "嗯。",
        "第一句完整的话。\n第二句完整的话。\n第三句完整的话。",
    )  # 溢出条数并入最后一条


async def test_tools_still_run_without_builtin_send_message():
    """内置分段工具已删除：模型只能用插件工具，回复切分由框架负责。"""
    ran: list[str] = []

    async def runner(call: ToolCall, anchor: MessageEvent) -> str:
        ran.append(call.name)
        return "ok"

    provider = ScriptedProvider(
        [
            ChatResult(content="", tool_calls=(ToolCall(id="c1", name="echo", arguments={}),)),
            ChatResult(content="好了，用完了。"),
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
    assert ran == ["echo"]
    assert provider.tools_seen == [["echo"], ["echo"]]  # 模型看不到内置分段工具
    assert decision.reply == "好了，用完了。"
    assert decision.segments == ()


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
    agent = _agent(
        StaticProvider("在的，刚吃完饭。现在在打游戏。"),
        segment_delay=0.0,
        segment_delay_max=0.0,
    )
    captured = _capture(agent)
    agent.submit(_event())
    decision = await agent.run_once()
    assert decision is not None and decision.action == "reply"
    assert captured == ["在的，刚吃完饭。", "现在在打游戏。"]
    # 会话历史按整轮回复记一条
    assert agent.history_for("private:u1")[-1]["content"] == "在的，刚吃完饭。现在在打游戏。"


async def test_agent_single_sentence_not_segmented():
    agent = _agent(StaticProvider("在的。"), segment_delay=0.0, segment_delay_max=0.0)
    captured = _capture(agent)
    agent.submit(_event())
    await agent.run_once()
    assert captured == ["在的。"]


async def test_reply_config_hot_reload_disables_segmentation():
    agent = _agent(
        StaticProvider("在的，刚吃完饭。现在在打游戏。"),
        segment_delay=0.0,
        segment_delay_max=0.0,
    )
    captured = _capture(agent)
    agent._config.reply.segmented = False
    agent.sync_runtime_config(["reply.segmented"])
    agent.submit(_event())
    await agent.run_once()
    assert captured == ["在的，刚吃完饭。现在在打游戏。"]


async def test_webui_chat_returns_messages(tmp_path: Path):
    agent = _agent(
        StaticProvider("在的，刚吃完饭。现在在打游戏。"),
        segment_delay=0.0,
        segment_delay_max=0.0,
    )
    app = create_webui_app(agent, agent._config, config_path=tmp_path / "edream.toml")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:6185") as client:
        body = (await client.post("/api/chat", json={"user_id": "u1", "message": "在吗"})).json()
    assert body["messages"] == ["在的，刚吃完饭。", "现在在打游戏。"]
    # reply 字段是面板回显，按已投递的消息拼起来
    assert body["reply"] == "在的，刚吃完饭。\n现在在打游戏。"


# ---------------- 配置 ----------------


def test_reply_config_defaults_and_validation():
    reply = ReplyConfig()
    assert (
        reply.segmented,
        reply.segment_delay,
        reply.segment_delay_max,
        reply.max_segments,
        reply.segment_min_chars,
    ) == (True, 0.6, 1.5, 6, 4)
    reply.validate()
    with pytest.raises(ValueError):
        ReplyConfig(segment_delay=-0.1).validate()
    with pytest.raises(ValueError):
        ReplyConfig(segment_delay=2.0, segment_delay_max=1.0).validate()
    with pytest.raises(ValueError):
        ReplyConfig(max_segments=0).validate()
    with pytest.raises(ValueError):
        ReplyConfig(segment_min_chars=0).validate()


def test_reply_section_roundtrips_from_dict():
    cfg = AppConfig.from_dict({"reply": {"segmented": False, "max_segments": 3}})
    assert cfg.reply.segmented is False
    assert cfg.reply.max_segments == 3
    assert cfg.reply.segment_delay == 0.6
    assert cfg.reply.segment_min_chars == 4