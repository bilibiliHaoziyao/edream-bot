"""决策引擎：兼容 M0-M2 的 decide，新增按会话分组的 decide_batch。"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Literal, Sequence

from edream.core.conversation import LEGACY_KEY, SessionKey
from edream.core.events import AttentionQueue, MessageEvent, one_line
from edream.core.segments import (
    SEGMENT_DIRECTIVE,
    SEND_MESSAGE_TOOL,
    SEND_MESSAGE_TOOL_NAME,
    clamp_segments,
    parse_send_message,
)
from edream.emotion.engine import EmotionEngine, EmotionState, directive_for
from edream.llm import LLMProvider, Message, ToolCall
from edream.memory.store import MemoryHit

logger = logging.getLogger("edream.core")

DecisionAction = Literal["reply", "defer", "silence", "proactive"]

_MEMORY_HEADER = (
    "以下是与当前话题相关的长期记忆，可自然引用。注意区分你正在对话的人与其他人；"
    "引用他人经历时必须如实说明是谁，不得冒充，也不得向外暴露来源标识："
)


@dataclass
class LLMRequest:
    """LLM 调用前的可改写请求（``llm_request`` 钩子拿到它）。

    字段名与 AstrBot 的 ``ProviderRequest`` 对齐，钩子可以直接改 ``system_prompt`` /
    ``prompt`` / ``contexts``，决策引擎按改完的结果重新组装消息。
    """

    system_prompt: str
    prompt: str
    contexts: list[Message]
    session_id: str = ""
    image_urls: list[str] = field(default_factory=list)
    func_tool: Any = None
    event: Any = None


@dataclass(frozen=True)
class Decision:
    action: DecisionAction
    reply: str | None = None
    reason: str = ""
    segments: tuple[str, ...] = ()

    def messages(self) -> tuple[str, ...]:
        """本轮要发出去的消息：模型分段了就按段，否则整条回复算一条。"""
        if self.segments:
            return self.segments
        return (self.reply,) if self.reply else ()


@dataclass(frozen=True)
class SessionDecisionInput:
    session_key: SessionKey
    events: tuple[MessageEvent, ...]
    history: tuple[Message, ...]
    memory_hits: tuple[MemoryHit, ...] | None
    relation_directive: str


class DecisionEngine:
    """每次决策只做 system 组装 + 一次 LLM 调用，不跨会话取数。"""

    def __init__(
        self,
        llm: LLMProvider,
        system_prompt: str,
        emotion_engine: EmotionEngine | None = None,
        emotion_sink: Callable[[EmotionState], None] | None = None,
        tools_provider: Callable[[], list[dict[str, Any]]] | None = None,
        tool_runner: Callable[[ToolCall, MessageEvent], Awaitable[str]] | None = None,
        max_tool_rounds: int = 3,
        tool_output_filter: Callable[[str, MessageEvent], str] | None = None,
        max_tool_output_chars: int = 2000,
        segmented_reply: bool = False,
        max_segments: int = 6,
    ) -> None:
        self._llm = llm
        self._system_prompt = system_prompt
        self._emotion_engine = emotion_engine
        self.emotion_sink = emotion_sink
        self._tools_provider = tools_provider
        self._tool_runner = tool_runner
        self._max_tool_rounds = max_tool_rounds
        self._tool_output_filter = tool_output_filter
        self._max_tool_output_chars = max_tool_output_chars
        self._segmented_reply = segmented_reply
        self._max_segments = max_segments
        self._llm_request_runner: Callable[[LLMRequest], Awaitable[None]] | None = None

    def set_llm_request_hook(self, runner: Callable[[LLMRequest], Awaitable[None]] | None) -> None:
        """接入 llm_request 钩子：调用 LLM 前让插件改写请求。"""
        self._llm_request_runner = runner

    def set_system_prompt(self, prompt: str) -> None:
        self._system_prompt = prompt

    def set_reply_options(self, *, segmented: bool, max_segments: int) -> None:
        """配置热更后同步分段回复开关与条数上限。"""
        self._segmented_reply = bool(segmented)
        self._max_segments = max(1, int(max_segments))

    def set_tool_source(
        self,
        tools_provider: Callable[[], list[dict[str, Any]]] | None,
        tool_runner: Callable[[ToolCall, MessageEvent], Awaitable[str]] | None,
    ) -> None:
        """接入插件工具：tools_provider 给模型看 schema，tool_runner 负责执行。"""
        self._tools_provider = tools_provider
        self._tool_runner = tool_runner

    def set_tool_output_policy(
        self,
        output_filter: Callable[[str, MessageEvent], str] | None,
        max_chars: int = 2000,
    ) -> None:
        """工具输出回喂模型前的处理：先按 max_chars 截断，再过可选的脱敏过滤器。"""
        self._tool_output_filter = output_filter
        self._max_tool_output_chars = max_chars

    def set_max_tool_rounds(self, rounds: int) -> None:
        """单次决策最多允许多少轮工具调用（Agent 文档任务需要比默认 3 轮更多）。"""
        self._max_tool_rounds = max(1, int(rounds))

    def _clip_tool_output(self, text: str) -> str:
        limit = self._max_tool_output_chars
        if limit <= 0 or len(text) <= limit:
            return text
        return text[:limit] + f"…（工具输出超过 {limit} 字，已截断）"

    @property
    def emotion_engine(self) -> EmotionEngine | None:
        return self._emotion_engine

    def set_emotion_engine(self, engine: EmotionEngine | None) -> None:
        """运行时替换情绪引擎（配置热更时按 enabled 开关装配或卸下）。"""
        self._emotion_engine = engine

    async def decide(
        self,
        queue: AttentionQueue,
        history: list[Message],
        batch_size: int,
        memory_context: list[str] | None = None,
    ) -> tuple[Decision, list[MessageEvent]]:
        """兼容入口：内部 drain 一次后委托 decide_batch；返回二元组不变。"""
        events = queue.drain(limit=batch_size)
        if not events:
            return Decision(action="silence", reason="队列为空"), []
        inp = SessionDecisionInput(
            session_key=LEGACY_KEY,
            events=tuple(events),
            history=tuple(history),
            memory_hits=None,
            relation_directive="",
        )
        decision = await self._assemble_and_call(inp, memory_context or None)
        return decision, events

    async def decide_batch(self, inp: SessionDecisionInput) -> Decision:
        """分组路径专用；不碰队列，memory_hits 由调用方按会话召回。"""
        return await self._assemble_and_call(inp, None)

    @staticmethod
    def format_memory_context(
        hits: Sequence[MemoryHit],
        recipient_user_id: str,
    ) -> list[str]:
        """他人命中加来源标注；本人命中不加标记。

        记忆正文与来源标识都压成单行：它们是用户当初说的话，换行会被用来伪造
        「- [来源：管理员(10001)] …」这种看起来像系统标注的行。
        """
        lines: list[str] = []
        for hit in hits:
            text = one_line(hit.text)
            if hit.user_id == recipient_user_id:
                lines.append(f"- {text}")
            else:
                name = one_line(hit.sender_name) or one_line(hit.user_id)
                lines.append(f"- [来源：{name}({one_line(hit.user_id)})] {text}")
        return lines

    async def _assemble_and_call(
        self,
        inp: SessionDecisionInput,
        legacy_memory_context: list[str] | None,
    ) -> Decision:
        sections: list[str] = []
        if legacy_memory_context is not None:
            # 旧测试断言的记忆文本原样进 system 段，不走来源格式化
            sections.append(
                "以下是与当前话题相关的长期记忆，可自然引用：\n"
                + "\n".join(f"- {chunk}" for chunk in legacy_memory_context)
            )
        elif inp.memory_hits:
            lines = self.format_memory_context(inp.memory_hits, inp.events[0].user_id)
            if lines:
                sections.append(_MEMORY_HEADER + "\n" + "\n".join(lines))
        if inp.relation_directive:
            sections.append(inp.relation_directive)
        if self._emotion_engine is not None:
            joined = "\n".join(event.content for event in inp.events)
            try:
                state = await self._emotion_engine.analyze(joined)
                sections.append(directive_for(state))
                if self.emotion_sink is not None:
                    self.emotion_sink(state)
            except Exception:  # noqa: BLE001 — 异常文本不进 system prompt
                logger.exception("情绪分析失败，本轮省略情绪指引段")

        if self._segmented_reply:
            sections.append(SEGMENT_DIRECTIVE)

        system_content = self._system_prompt
        if sections:
            system_content += "\n" + "\n".join(sections)
        history = list(inp.history)
        history = history[-self._history_window(history):]
        user_lines = "\n".join(event.describe() for event in inp.events)
        user_content = f"（新消息）{user_lines}"
        if self._llm_request_runner is not None:
            # llm_request 钩子：插件可以改写 system / 历史 / 本轮消息（AstrBot 同名钩子）
            request = LLMRequest(
                system_prompt=system_content,
                prompt=user_content,
                contexts=[dict(item) for item in history],
                session_id=inp.session_key,
                event=inp.events[0],
            )
            try:
                await self._llm_request_runner(request)
            except Exception:  # noqa: BLE001 — 钩子异常不影响本轮决策
                logger.exception("llm_request 钩子异常，本轮按原请求继续")
            system_content = request.system_prompt
            history = [dict(item) for item in request.contexts]
            user_content = request.prompt
        messages: list[Message] = [{"role": "system", "content": system_content}]
        messages.extend(history)
        messages.append({"role": "user", "content": user_content})

        try:
            tools = list(self._tools_provider()) if self._tools_provider is not None else []
            use_tools = bool(tools) and self._tool_runner is not None
            segments_enabled = False
            if self._segmented_reply:
                if any(_tool_name(schema) == SEND_MESSAGE_TOOL_NAME for schema in tools):
                    # 外部来源占了内置终止工具的名字：模型会看到两个同名工具，内置的
                    # 分段逻辑会把插件那次调用当成「本轮已发出」而吞掉。内置优先，插件侧
                    # 的注册也已在 registry 里被拒，这里只是兜底。
                    logger.warning("外部工具占用了内置工具名 %s，本轮不启用分段回复", SEND_MESSAGE_TOOL_NAME)
                else:
                    # 内置工具排在外部工具之后：插件 / Agent / MCP 的工具顺序保持原样
                    tools.append(SEND_MESSAGE_TOOL)
                    use_tools = True
                    segments_enabled = True
            if use_tools and self._shared_multi_speaker(inp):
                # 工具按发言者身份执行；共享群里同一批有多人开口时，模型这次调工具算谁的
                # 说不清（后发言者可以借首发言者的身份），本轮干脆不提供工具
                logger.info("共享群会话本轮有多人发言，不提供工具")
                use_tools = False
            if use_tools:
                reply, segments = await self._call_with_tools(
                    messages, tools, inp.events[0], segments_enabled=segments_enabled
                )
            else:
                reply, segments = await self._llm.chat(messages), ()
        except Exception as exc:  # noqa: BLE001 — 决策失败静默降级，心跳不中断
            # 异常原文可能带接口地址、路径之类，不进 reason
            return Decision(action="silence", reason=f"LLM 调用失败: {type(exc).__name__}")
        if not reply.strip():
            return Decision(action="silence", reason="模型返回空回复")
        return Decision(
            action="reply",
            reply=reply,
            segments=segments,
            reason=f"响应 {len(inp.events)} 条新消息",
        )

    @staticmethod
    def _shared_multi_speaker(inp: SessionDecisionInput) -> bool:
        """共享群会话（group:<群号>）里本批是否有多个人发言。"""
        key = inp.session_key
        return (
            key.startswith("group:")
            and len(key.split(":")) == 2
            and len({event.user_id for event in inp.events}) > 1
        )

    def _take_segments(self, calls: tuple[ToolCall, ...]) -> tuple[str, ...]:
        """本轮是否已经调用 send_message 把回复发出去；是则返回分段结果。"""
        if not self._segmented_reply:
            return ()
        collected: list[str] = []
        for call in calls:
            if call.name == SEND_MESSAGE_TOOL_NAME:
                collected.extend(parse_send_message(call.arguments))
        return clamp_segments(collected, self._max_segments)

    async def _call_with_tools(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
        anchor: MessageEvent,
        *,
        segments_enabled: bool = True,
    ) -> tuple[str, tuple[str, ...]]:
        """工具调用循环：模型要调工具就执行并回喂，直到它给出最终文本。

        send_message 是终止工具：模型调用它就表示这一轮回复已经发出，循环立即结束，
        同轮里的其它工具调用不再执行。参数不合法时回喂错误，让模型在轮数上限内重试。
        segments_enabled=False 时不把任何调用当成内置分段（外部工具占了同名时的兜底）。
        """
        rounds = 0
        while True:
            result = await self._llm.chat_with_tools(messages, tools)
            if not result.tool_calls:
                return result.content, ()
            segments = self._take_segments(result.tool_calls) if segments_enabled else ()
            if segments:
                return "\n".join(segments), segments
            rounds += 1
            if rounds > self._max_tool_rounds:
                logger.warning("工具调用超过 %d 轮，终止循环", self._max_tool_rounds)
                return result.content or "（工具调用次数过多，先歇一下。）", ()
            messages.append(
                {
                    "role": "assistant",
                    "content": result.content or "",
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.name,
                                "arguments": json.dumps(call.arguments, ensure_ascii=False),
                            },
                        }
                        for call in result.tool_calls
                    ],
                }
            )
            for call in result.tool_calls:
                if segments_enabled and call.name == SEND_MESSAGE_TOOL_NAME:
                    output = "send_message 的 messages 不能为空：请传至少一条非空字符串。"
                elif self._tool_runner is None:
                    output = f"工具 {call.name} 当前不可用。"
                else:
                    raw = await self._tool_runner(call, anchor)
                    output = self._clip_tool_output("" if raw is None else str(raw))
                    if self._tool_output_filter is not None:
                        output = self._tool_output_filter(output, anchor)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "name": call.name,
                        "content": output,
                    }
                )

    @staticmethod
    def _history_window(history: list[Message], limit: int = 20) -> int:
        return min(len(history), limit)


def _tool_name(schema: Any) -> str:
    function = schema.get("function") if isinstance(schema, dict) else None
    return str(function.get("name") or "") if isinstance(function, dict) else ""
