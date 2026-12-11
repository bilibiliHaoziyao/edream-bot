"""消息事件与注意力队列。

「让 AI 能停下来，看看你的消息」的落点：
消息不直接触发回复，而是先进入队列，由心跳唤醒大脑后统一决策。
"""

from __future__ import annotations

import itertools
import time
from collections import deque
from dataclasses import dataclass, field

_id_counter = itertools.count(1)


def new_event_id() -> str:
    return f"evt-{next(_id_counter)}"


@dataclass(frozen=True)
class MessageEvent:
    """来自任意平台的一条入站消息。"""

    platform: str
    user_id: str
    content: str
    timestamp: float = field(default_factory=time.time)
    event_id: str = field(default_factory=new_event_id)
    group_id: str = ""
    sender_name: str = ""
    chat_type: str = ""  # "private" | "group"；空表示未知（M0-M2 构造点）

    def describe(self) -> str:
        """身份标注只进内部 prompt；无身份字段时保持 M0-M2 的原格式。"""
        if not self.sender_name and not self.group_id:
            return f"[{self.platform}:{self.user_id}] {self.content}"
        if self.chat_type == "group" and self.group_id:
            return f"[群:{self.group_id}·{self.sender_name or self.user_id}] {self.content}"
        return f"[私聊:{self.sender_name or self.user_id}] {self.content}"


class AttentionQueue:
    """有界注意力队列：线程安全可选，M0 阶段为单 asyncio 循环使用。

    - 超出容量时丢弃最旧事件（陪伴场景下旧消息价值衰减）。
    - snapshot() 供决策引擎查看，drain() 供消费。
    """

    def __init__(self, maxsize: int = 256) -> None:
        if maxsize <= 0:
            raise ValueError("maxsize 必须大于 0")
        self._maxsize = maxsize
        self._items: deque[MessageEvent] = deque(maxlen=maxsize)

    def submit(self, event: MessageEvent) -> None:
        self._items.append(event)

    def __len__(self) -> int:
        return len(self._items)

    def snapshot(self) -> list[MessageEvent]:
        """查看当前队列内容，不消费。"""
        return list(self._items)

    def drain(self, limit: int | None = None) -> list[MessageEvent]:
        """取出并清空队列，最多 limit 条。"""
        limit = len(self._items) if limit is None else min(limit, len(self._items))
        taken = [self._items.popleft() for _ in range(limit)]
        return taken
