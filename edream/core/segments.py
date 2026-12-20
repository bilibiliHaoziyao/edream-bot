"""分段回复：由框架按标点把一次回复切成多条，按顺序、模拟打字间隔地逐条发出。

分段是框架行为，不是模型的自由裁量（参考 AstrBot 的 segmented_reply）：模型只负责
把话说完，框架按句末标点与换行切段，并把过短的碎片并入相邻段——这样既不会出现
模型忘了分段、一大段全塞一条，也不会出现「？」这种碎片单独发出去（截图中即为此类）。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Iterable, Sequence

from edream.core.events import MessageEvent

logger = logging.getLogger("edream.core")

# 句末标点：切在标点之后，标点留在前一段末尾。
# 不用半角 "."：会切碎小数、域名、文件名与英文缩写。
SENTENCE_ENDS = "。！？!?…~～"

# 每多一个字多停多久（秒）：把停顿从 base 线性拉到 cap
SECONDS_PER_CHAR = 0.03

Dispatch = Callable[[MessageEvent, str], Awaitable[bool]]


def split_reply(text: str, *, max_segments: int = 6, min_chars: int = 4) -> tuple[str, ...]:
    """把一段回复按句末标点与换行切成多条。

    min_chars 是碎片下限：切出来不足这么多字的片段不单独发，并入前一段（没有前一段
    就并入后一段）。代码块（```）整条不切，否则会把代码拦腰截断。
    """
    body = (text or "").strip()
    if not body:
        return ()
    if "```" in body:
        return (body,)
    pieces: list[str] = []
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        start = 0
        for index, char in enumerate(line):
            if char not in SENTENCE_ENDS:
                continue
            if index + 1 < len(line) and line[index + 1] in SENTENCE_ENDS:
                continue  # 「？！」「……」「?!」这类连写，等最后一个标点再切
            pieces.append(line[start : index + 1].strip())
            start = index + 1
        tail = line[start:].strip()
        if tail:
            pieces.append(tail)
    pieces = [piece for piece in pieces if piece]
    if not pieces:
        return ()
    merged = _merge_short(pieces, max(1, int(min_chars)))
    return clamp_segments(merged, max(1, int(max_segments)))


def _merge_short(pieces: list[str], min_chars: int) -> list[str]:
    """把过短的片段并进相邻段：优先并到前一段，首段过短则并进下一段。"""
    merged: list[str] = []
    for piece in pieces:
        if merged and len(piece) < min_chars:
            merged[-1] += piece
        else:
            merged.append(piece)
    while len(merged) > 1 and len(merged[0]) < min_chars:
        merged[1] = merged[0] + merged[1]
        del merged[0]
    return merged


def clamp_segments(messages: Iterable[object], limit: int) -> tuple[str, ...]:
    """去空、裁到 limit 条，超出的并入最后一条（防止刷屏）。"""
    cleaned = [text.strip() for text in messages if isinstance(text, str) and text.strip()]
    if not cleaned:
        return ()
    if len(cleaned) <= limit:
        return tuple(cleaned)
    return (*cleaned[: limit - 1], "\n".join(cleaned[limit - 1 :]))


def segment_pause(text: str, base: float, cap: float) -> float:
    """上一段发出后要停多久：按字数从 base 线性增长到 cap。"""
    if cap <= base:
        return max(0.0, base)
    return min(cap, max(0.0, base) + len(text) * SECONDS_PER_CHAR)


async def send_segments(
    dispatch: Dispatch,
    event: MessageEvent,
    segments: Sequence[str],
    *,
    base: float,
    cap: float,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> bool:
    """逐条调用 dispatch，段与段之间按上一段字数停顿；中途失败即停并返回 False。

    出站异常（平台未连接、接口报错）在这里吞掉并返回 False，不让它冒到心跳把
    同一批次里其它会话的消息一起带下水。
    """
    for index, segment in enumerate(segments):
        if index:
            await sleep(segment_pause(segments[index - 1], base, cap))
        try:
            delivered = await dispatch(event, segment)
        except Exception:  # noqa: BLE001 — 单段出站失败只记日志
            logger.exception("分段回复第 %d/%d 段投递失败", index + 1, len(segments))
            return False
        if not delivered:
            return False
    return True