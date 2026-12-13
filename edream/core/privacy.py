"""对外脱敏层：内部 prompt 可带来源，对外 reply 按段 fail-closed。

用户聊自己的记忆不进脱敏层（source_memory=None 时原样返回，零 LLM 调用）。
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

from edream.async_utils import run_with_timeout
from edream.core.relation import RelationTier
from edream.llm.base import LLMProvider, Message
from edream.memory.store import MemoryHit

logger = logging.getLogger("edream.core")

_ID_RE = re.compile(r"(?<!\d)\d{5,12}(?!\d)")  # QQ号5-11位、群号可达12位（与 Spec §5.3 一致）
_TIME_RES = (
    re.compile(r"\d{4}年\d{1,2}月\d{1,2}日"),
    re.compile(r"\d{1,2}[:：]\d{2}"),
)
_REWRITE_PROMPT = (
    "把文本里的第三人称来源身份泛化成「有朋友」或「之前听说」。"
    "保留第一人称、当前对话对象、情绪与语气，不得新增事实。"
    "只输出改写后的文本，不要解释、不要来源标记。"
)


@dataclass(frozen=True)
class RecipientRef:
    user_id: str
    sender_name: str = ""


@dataclass(frozen=True)
class SourceMemoryRef:
    recipient: RecipientRef
    hits: tuple[MemoryHit, ...]
    tier: RelationTier
    disclose_private_memory: bool = True


def _third_party_tokens(ref: SourceMemoryRef) -> tuple[str, ...]:
    """只收集他人身份 token；本人 token 不参与泛化。

    同名昵称（群里很常见）也要收进来：它属于别人，只是恰好和接收者重名。
    接收者自己的名字在 _has_residual 里会先被抹掉，不会因此误判。
    """
    recipient = ref.recipient
    tokens: set[str] = set()
    for hit in ref.hits:
        if hit.user_id == recipient.user_id and hit.user_id:
            continue
        name = hit.sender_name.strip()
        if len(name) >= 2:
            tokens.add(name)
        if hit.user_id and hit.user_id != recipient.user_id:
            tokens.add(hit.user_id)
        group_id = str(hit.metadata.get("group_id", ""))
        if group_id and group_id != recipient.user_id:
            tokens.add(group_id)
    return tuple(sorted(tokens, key=lambda token: (-len(token), token)))


def _has_residual(text: str, tokens: tuple[str, ...], recipient: RecipientRef) -> bool:
    """硬规则二次扫描；接收者自己的身份不算他人残留。"""
    scan = text
    for own in (recipient.user_id, recipient.sender_name):
        if own:
            scan = scan.replace(own, "")
    if any(token and token in scan for token in tokens):
        return True
    if _ID_RE.search(scan):
        return True
    return any(pattern.search(scan) for pattern in _TIME_RES)


def mask_identifiers(text: str) -> str:
    """工具输出兜底脱敏：把疑似 QQ/群号与具体时间替换成占位符（不调 LLM、不丢段）。

    工具输出不像回复那样带记忆来源，无法走按段改写；这里只做最常见的编号/时间兜底，
    由 `core.sanitize_tool_output` 开关控制（默认关闭，避免误伤正常工具输出）。
    """
    masked = _ID_RE.sub("[编号]", text)
    for pattern in _TIME_RES:
        masked = pattern.sub("[时间]", masked)
    return masked


class PrivacySanitizer:
    """LLM 改写 + 硬规则二次扫描；残留即丢段，全丢返回 None。"""

    def __init__(self, llm: LLMProvider, timeout_s: float = 8.0) -> None:
        self._llm = llm
        self._timeout_s = timeout_s

    async def sanitize(self, reply: str, source_memory: SourceMemoryRef | None) -> str | None:
        """返回 None 表示整条丢弃；无他人来源时原样返回。"""
        if not reply.strip():
            return None
        if source_memory is None:
            return reply
        tokens = _third_party_tokens(source_memory)
        if not tokens:
            return reply

        kept: list[str] = []
        dropped = 0
        reason = "none"
        for segment in reply.split("\n"):
            if not any(token in segment for token in tokens):
                kept.append(segment)
                continue
            if not source_memory.disclose_private_memory:
                dropped += 1
                reason = "disclose_disabled"
                continue
            rewritten = await self._rewrite(segment, source_memory)
            if rewritten is None:
                dropped += 1
                reason = "llm_failed"
                continue
            if _has_residual(rewritten, tokens, source_memory.recipient):
                dropped += 1
                reason = "residual_token"
                continue
            kept.append(rewritten)

        # 日志只记计数与原因，不记原文、昵称、QQ 号、群号
        logger.info(
            "脱敏完成: segments_total=%d, segments_dropped=%d, reason=%s",
            len(reply.split("\n")), dropped, reason,
        )
        if not kept:
            return None
        return "\n".join(kept)

    async def _rewrite(self, segment: str, ref: SourceMemoryRef) -> str | None:
        """一段一次改写，零重试；失败/超时/空输出返回 None 由调用方丢段。"""
        system = _REWRITE_PROMPT
        if ref.recipient.sender_name:
            system += f"当前对话对象是「{ref.recipient.sender_name}」，保留对他的称呼。"
        messages: list[Message] = [
            {"role": "system", "content": system},
            {"role": "user", "content": segment},
        ]
        try:
            text = await run_with_timeout(
                self._llm.chat(messages, temperature=0.0, max_tokens=256),
                timeout=self._timeout_s,
            )
        except asyncio.TimeoutError:
            logger.warning("脱敏改写超时: reason=llm_timeout")
            return None
        except Exception as exc:  # noqa: BLE001 — 只记异常类型，不记内容
            logger.warning("脱敏改写失败: reason=%s", type(exc).__name__)
            return None
        text = text.strip()
        return text or None
