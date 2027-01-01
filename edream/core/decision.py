"""决策引擎：兼容 M0-M2 的 decide，新增按会话分组的 decide_batch。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Literal, Sequence

from edream.async_utils import run_with_timeout
from edream.core.conversation import LEGACY_KEY, SessionKey, is_shared_group_key
from edream.core.events import AttentionQueue, MessageEvent, one_line
from edream.core.segments import split_reply
from edream.emotion.engine import EmotionEngine, EmotionState, directive_for
from edream.llm import LLMProvider, Message, ToolCall
from edream.memory.store import MemoryHit

logger = logging.getLogger("edream.core")

DecisionAction = Literal["reply", "defer", "silence", "proactive"]

_MEMORY_HEADER = (
    "以下是与当前话题相关的长期记忆，可自然引用。注意区分你正在对话的人与其他人；"
    "引用他人经历时必须如实说明是谁，不得冒充，也不得向外暴露来源标识："
)

# 工具循环的兜底：单次工具调用超时、整轮循环预算、同参数重复调用上限
DEFAULT_TOOL_CALL_TIMEOUT = 90.0
DEFAULT_TOOL_LOOP_BUDGET = 180.0
MAX_IDENTICAL_TOOL_CALLS = 3
_TOOL_LIMIT_REPLY = "（工具调用次数过多，先歇一下。）"
_TOOL_BUDGET_REPLY = "（工具调用用时过长，先不查了。）"
_TOOL_REPEAT_REPLY = "（这个工具已经反复查过了，先不重复了。）"

# 模型偶尔会把工具调用以文本标签 / JSON 块的形式吐进正文：这些是中间产物，不能发给用户
_DSML_TAG_RE = re.compile(r"<[｜|]\s*DSML[^>\n]*>", re.IGNORECASE)
_DSML_NAME_RE = re.compile(r"DSML[｜|]?\s*([A-Za-z_][\w-]*)", re.IGNORECASE)
_TOOL_TAG_RE = re.compile(
    r"<(tool_calls?|function_calls?)\b[^>]*>[\s\S]*?(?:</\1\s*>|$)", re.IGNORECASE
)
_FENCED_BLOCK_RE = re.compile(r"```[^\n`]*\n?([\s\S]*?)```")
# 整条都是括号内心戏（如「（安静结束，无发送）」「(不关我事，潜水)」）：模型本意是不发消息。
# 框架自己的兜底回复（工具超限等）不算内心戏，照常发送。
_INNER_MONOLOGUE_RE = re.compile(r"^[（(][^（）()]*[)）]$")
_FRAMEWORK_REPLIES = frozenset({_TOOL_LIMIT_REPLY, _TOOL_BUDGET_REPLY, _TOOL_REPEAT_REPLY})


def is_inner_monologue(text: str) -> bool:
    """整条回复是否只是括号里的内心戏（模型在表示「这轮不发言」）。"""
    body = (text or "").strip()
    if not body or body in _FRAMEWORK_REPLIES:
        return False
    return bool(_INNER_MONOLOGUE_RE.match(body))


def _is_tool_call_dict(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    if "tool_calls" in item and isinstance(item["tool_calls"], list):
        return bool(item["tool_calls"]) and all(_is_tool_call_dict(sub) for sub in item["tool_calls"])
    target = item.get("function") if isinstance(item.get("function"), dict) else item
    name = target.get("name")
    return (
        isinstance(name, str)
        and bool(name.strip())
        and ("arguments" in target or "parameters" in target)
    )


def _is_tool_call_payload(value: Any) -> bool:
    if isinstance(value, list):
        return bool(value) and all(_is_tool_call_dict(item) for item in value)
    return _is_tool_call_dict(value)


def _strip_dsml(text: str) -> str:
    """移除 DeepSeek DSML 风格的标记块（含未闭合的尾部）。"""
    while True:
        match = _DSML_TAG_RE.search(text)
        if match is None:
            return text
        open_tag = match.group(0)
        name_match = _DSML_NAME_RE.search(open_tag)
        name = name_match.group(1) if name_match else ""
        if name and not open_tag.startswith("</"):
            close_re = re.compile(
                rf"</[｜|]\s*DSML[｜|]?\s*{re.escape(name)}\s*>", re.IGNORECASE
            )
            closing = close_re.search(text, match.end())
            if closing is not None:
                text = text[: match.start()] + text[closing.end():]
                continue
            # 没闭合的工具标记：从标记处截到结尾，别把半截标记或参数发给用户
            return text[: match.start()].rstrip()
        text = text[: match.start()] + text[match.end():]


def strip_tool_markup(text: str) -> str:
    """剥离正文里的工具调用标记 / JSON 工具块；普通文本原样返回。"""
    if not text:
        return ""
    cleaned = str(text).strip()
    if not cleaned:
        return ""
    # 整段就是一条工具调用 JSON：直接丢弃
    try:
        parsed = json.loads(cleaned)
    except (ValueError, TypeError):
        parsed = None
    if parsed is not None and _is_tool_call_payload(parsed):
        return ""
    cleaned = _strip_dsml(cleaned)
    cleaned = _TOOL_TAG_RE.sub("", cleaned)

    def _drop_tool_fence(match: re.Match[str]) -> str:
        body = match.group(1).strip()
        try:
            payload = json.loads(body)
        except (ValueError, TypeError):
            return match.group(0)
        return "" if _is_tool_call_payload(payload) else match.group(0)

    cleaned = _FENCED_BLOCK_RE.sub(_drop_tool_fence, cleaned)
    kept: list[str] = []
    for line in cleaned.splitlines():
        stripped = line.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                payload = json.loads(stripped)
            except (ValueError, TypeError):
                payload = None
            if payload is not None and _is_tool_call_payload(payload):
                continue
        kept.append(line)
    return "\n".join(kept).strip()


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
        """本轮要发出去的消息：框架切出了多段就按段，否则整条回复算一条。"""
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
    # 身份 / 时间 / 场景人设等额外指引段（按顺序拼在 system 段里）
    extra_directives: tuple[str, ...] = ()
    # 本轮归属键（开启会话键命名空间时为 principal_id；留空时退回 events[0].user_id）
    owner_id: str = ""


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
        segment_min_chars: int = 4,
        tool_call_timeout: float = DEFAULT_TOOL_CALL_TIMEOUT,
        tool_loop_budget: float = DEFAULT_TOOL_LOOP_BUDGET,
        vision: bool = True,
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
        self._segment_min_chars = segment_min_chars
        self._tool_call_timeout = tool_call_timeout
        self._tool_loop_budget = tool_loop_budget
        self._vision = bool(vision)
        self._llm_request_runner: Callable[[LLMRequest], Awaitable[None]] | None = None

    def set_vision(self, enabled: bool) -> None:
        """配置热更：素材多模态输入开关。"""
        self._vision = bool(enabled)

    def set_llm_request_hook(self, runner: Callable[[LLMRequest], Awaitable[None]] | None) -> None:
        """接入 llm_request 钩子：调用 LLM 前让插件改写请求。"""
        self._llm_request_runner = runner

    def set_system_prompt(self, prompt: str) -> None:
        self._system_prompt = prompt

    def set_reply_options(self, *, segmented: bool, max_segments: int, min_chars: int) -> None:
        """配置热更后同步分段回复开关、条数上限与碎片下限。"""
        self._segmented_reply = bool(segmented)
        self._max_segments = max(1, int(max_segments))
        self._segment_min_chars = max(1, int(min_chars))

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
        extra_directives: Sequence[str] | None = None,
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
            extra_directives=tuple(extra_directives or ()),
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
        for directive in inp.extra_directives:
            text = (directive or "").strip()
            if text:
                sections.append(text)
        if legacy_memory_context is not None:
            # 旧测试断言的记忆文本原样进 system 段，不走来源格式化
            sections.append(
                "以下是与当前话题相关的长期记忆，可自然引用：\n"
                + "\n".join(f"- {chunk}" for chunk in legacy_memory_context)
            )
        elif inp.memory_hits:
            owner_id = inp.owner_id or inp.events[0].user_id
            lines = self.format_memory_context(inp.memory_hits, owner_id)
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
                image_urls=[url for event in inp.events for url in event.images],
            )
            try:
                await self._llm_request_runner(request)
            except Exception:  # noqa: BLE001 — 钩子异常不影响本轮决策
                logger.exception("llm_request 钩子异常，本轮按原请求继续")
            system_content = request.system_prompt
            history = [dict(item) for item in request.contexts]
            user_content = request.prompt
        user_message: Any = user_content
        if self._vision:
            media = self._media_parts(inp.events)
            if media:
                # 多模态：文本 + 图片 / 视频内容段（OpenAI 兼容 content 数组）
                user_message = [{"type": "text", "text": user_content}, *media]
        messages: list[Message] = [{"role": "system", "content": system_content}]
        messages.extend(history)
        messages.append({"role": "user", "content": user_message})

        try:
            tools = list(self._tools_provider()) if self._tools_provider is not None else []
            use_tools = bool(tools) and self._tool_runner is not None
            if use_tools and self._shared_multi_speaker(inp):
                # 工具按发言者身份执行；共享群里同一批有多人开口时，模型这次调工具算谁的
                # 说不清（后发言者可以借首发言者的身份），本轮干脆不提供工具
                logger.info("共享群会话本轮有多人发言，不提供工具")
                use_tools = False
            reply = (
                await self._call_with_tools(messages, tools, inp.events[0])
                if use_tools
                else await self._llm.chat(messages)
            )
        except Exception as exc:  # noqa: BLE001 — 决策失败静默降级，心跳不中断
            # 异常原文可能带接口地址、路径之类，不进 reason
            return Decision(action="silence", reason=f"LLM 调用失败: {type(exc).__name__}")
        reply = strip_tool_markup(reply)
        if not reply.strip():
            return Decision(action="silence", reason="模型返回空回复")
        if is_inner_monologue(reply):
            # 「（安静结束，无发送）」这类整条括号内容是模型的内心戏，不是要发出去的话
            logger.info("模型只返回了括号内心戏，本轮不发送")
            return Decision(action="silence", reason="模型表示这轮不发言")
        segments: tuple[str, ...] = ()
        if self._segmented_reply:
            # 分段由框架决定：模型只负责把话说完，切段与防碎片在这里做
            pieces = split_reply(
                reply, max_segments=self._max_segments, min_chars=self._segment_min_chars
            )
            segments = pieces if len(pieces) > 1 else ()
        return Decision(
            action="reply",
            reply=reply,
            segments=segments,
            reason=f"响应 {len(inp.events)} 条新消息",
        )

    @staticmethod
    def _media_parts(events: Sequence[MessageEvent]) -> list[dict[str, Any]]:
        """把事件里的图片 / 视频转成 OpenAI 兼容的内容段；没有媒体返回空列表。"""
        parts: list[dict[str, Any]] = []
        for event in events:
            for url in event.images:
                parts.append({"type": "image_url", "image_url": {"url": url}})
            for url in event.videos:
                parts.append({"type": "video_url", "video_url": {"url": url}})
        return parts

    @staticmethod
    def _shared_multi_speaker(inp: SessionDecisionInput) -> bool:
        """共享群会话（group:<群号> 或 g:<平台>:<实例>:<群号>）里本批是否有多个人发言。"""
        key = inp.session_key
        return (
            is_shared_group_key(key)
            and len({event.user_id for event in inp.events}) > 1
        )

    async def _run_tool_call(
        self,
        call: ToolCall,
        anchor: MessageEvent,
        timeout: float,
    ) -> str:
        """执行一次工具调用并把输出处理成可回喂文本；任何异常都转成模型能读懂的文本。"""
        if self._tool_runner is None:
            return f"工具 {call.name} 当前不可用。"
        try:
            raw = await run_with_timeout(
                self._tool_runner(call, anchor), timeout=timeout
            )
        except asyncio.TimeoutError:
            logger.warning("工具 %s 调用超时（%.1fs）", call.name, timeout)
            return f"工具 {call.name} 执行超时"
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — 工具异常回喂模型，不中断决策
            logger.exception("工具 %s 执行异常", call.name)
            # 异常原文可能带路径 / 接口地址，只回喂类型
            return f"工具 {call.name} 执行失败（{type(exc).__name__}）"
        output = self._clip_tool_output("" if raw is None else str(raw))
        if self._tool_output_filter is not None:
            output = self._tool_output_filter(output, anchor)
        return output

    @staticmethod
    def _call_signature(call: ToolCall) -> str:
        try:
            args = json.dumps(call.arguments, ensure_ascii=False, sort_keys=True, default=str)
        except (TypeError, ValueError):
            args = str(call.arguments)
        return f"{call.name}:{args}"

    async def _call_with_tools(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
        anchor: MessageEvent,
    ) -> str:
        """工具调用循环：模型要调工具就并行执行并回喂，直到它给出最终文本。

        防卡死与防泄漏：
        - 同一轮里的多个工具并行执行（保持 tool 消息顺序），互不阻塞；
        - 单次工具调用与整轮循环都有时间预算，超时回喂错误文本而不是挂住心跳；
        - 同一工具同参数反复调用过多次后，剩余调用直接截断并让模型以无工具方式收尾；
        - 超过最大轮数或收尾失败时返回固定提示，绝不把模型带工具意图的正文发给用户。
        """
        rounds = 0
        started = time.monotonic()
        seen_calls: dict[str, int] = {}
        repeated = False
        while True:
            result = await self._llm.chat_with_tools(messages, tools)
            if not result.tool_calls:
                return result.content
            rounds += 1
            if rounds > self._max_tool_rounds:
                logger.warning("工具调用超过 %d 轮，终止循环", self._max_tool_rounds)
                return _TOOL_LIMIT_REPLY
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
                                "arguments": json.dumps(
                                    call.arguments, ensure_ascii=False, default=str
                                ),
                            },
                        }
                        for call in result.tool_calls
                    ],
                }
            )
            pending: list[tuple[int, ToolCall]] = []
            outputs: list[str] = []
            for index, call in enumerate(result.tool_calls):
                signature = self._call_signature(call)
                seen_calls[signature] = seen_calls.get(signature, 0) + 1
                if seen_calls[signature] > MAX_IDENTICAL_TOOL_CALLS:
                    repeated = True
                    logger.warning("工具 %s 同参数重复调用，已截断", call.name)
                    outputs.append(f"工具 {call.name} 相同参数已多次调用，本次跳过，请直接基于已有结果回答。")
                    continue
                pending.append((index, call))
                outputs.append("")
            elapsed = time.monotonic() - started
            remaining = self._tool_loop_budget - elapsed
            if pending and remaining <= 0:
                logger.warning("工具循环超过 %.1fs 预算，终止", self._tool_loop_budget)
                return _TOOL_BUDGET_REPLY
            if pending:
                timeout = min(self._tool_call_timeout, remaining) if remaining > 0 else self._tool_call_timeout
                results = await asyncio.gather(
                    *(self._run_tool_call(call, anchor, timeout) for _index, call in pending),
                    return_exceptions=False,
                )
                for (index, _call), output in zip(pending, results):
                    outputs[index] = output
            for call, output in zip(result.tool_calls, outputs):
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "name": call.name,
                        "content": output,
                    }
                )
            if repeated:
                # 重复调用已截断：不再给工具，让模型基于已有结果收尾（超预算也按预算提示）
                if time.monotonic() - started > self._tool_loop_budget:
                    return _TOOL_BUDGET_REPLY
                final = await self._llm.chat_with_tools(messages, [])
                if final.tool_calls:
                    return _TOOL_REPEAT_REPLY
                return final.content

    @staticmethod
    def _history_window(history: list[Message], limit: int = 20) -> int:
        return min(len(history), limit)
