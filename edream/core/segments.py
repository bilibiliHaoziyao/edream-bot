"""分段回复：模型用 send_message 工具给出多条消息时，按顺序、模拟打字间隔地逐条发出。

模型自己决定要不要分段：一次能说完就正常回复（整条发），想拆成几条才调用
send_message。不支持 function calling 的 provider 看不到工具，自然退回整条回复。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Awaitable, Callable, Iterable, Sequence

from edream.core.events import MessageEvent

SEND_MESSAGE_TOOL_NAME = "send_message"

SEND_MESSAGE_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": SEND_MESSAGE_TOOL_NAME,
        "description": (
            "把这一轮回复拆成多条消息、按顺序发给对方。"
            "一句话能说完就别调用，直接正常回复。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "messages": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "要发送的消息，按发送顺序排列，每条只说一件事",
                }
            },
            "required": ["messages"],
        },
    },
}

SEGMENT_DIRECTIVE = (
    "需要把回复拆成几条依次发送时（先说结论再补一句、想到哪说到哪、连发吐槽），"
    "调用 send_message 工具，messages 数组里每个元素是一条消息；"
    "一次能说完就正常回复，不要调用。"
)

# 每多一个字多停多久（秒）：把停顿从 base 线性拉到 cap
SECONDS_PER_CHAR = 0.03

Dispatch = Callable[[MessageEvent, str], Awaitable[bool]]


def parse_send_message(arguments: dict[str, Any]) -> list[str]:
    """从 send_message 的参数里取出消息数组；不是字符串数组就返回空列表。"""
    raw = arguments.get("messages")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = [raw]
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, str)]


def clamp_segments(messages: Iterable[object], limit: int) -> tuple[str, ...]:
    """去空、裁到 limit 条，超出的并入最后一条（防止模型一次刷几十条）。"""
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
    """逐条调用 dispatch，段与段之间按上一段字数停顿；中途失败即停并返回 False。"""
    for index, segment in enumerate(segments):
        if index:
            await sleep(segment_pause(segments[index - 1], base, cap))
        if not await dispatch(event, segment):
            return False
    return True
