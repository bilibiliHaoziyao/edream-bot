"""消息事件与注意力队列。

「让 AI 能停下来，看看你的消息」的落点：
消息不直接触发回复，而是先进入队列，由心跳唤醒大脑后统一决策。
"""

from __future__ import annotations

import itertools
import logging
import time
from collections import deque
from dataclasses import dataclass, field

logger = logging.getLogger("edream.core")

_id_counter = itertools.count(1)


def new_event_id() -> str:
    """事件 id：序号零填充，保证字符串排序与生成顺序一致（锚点 tie-break 依赖它）。"""
    return f"evt-{next(_id_counter):012d}"


def one_line(text: object) -> str:
    """把任意字段压成单行（连续空白折成一个空格），用于进 prompt 的身份与正文。"""
    return " ".join(str(text or "").split())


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
    avatar: str = ""  # 发送者头像地址（平台能给就给，进提示词的身份信息）
    chat_type: str = ""  # "private" | "group"；空表示未知（M0-M2 构造点）
    is_at: bool = False  # 这条消息是否 @ 了机器人自己（唤醒门控用）
    platform_type: str = ""  # 适配器类型（如 qq_onebot）；platform 是实例 id
    images: tuple[str, ...] = ()  # 图片地址 / data URI（多模态输入）
    videos: tuple[str, ...] = ()  # 视频地址（多模态输入）
    platform_event_id: str = ""  # 平台侧事件 id（重复推送去重用；适配器没给就为空）

    def media_placeholders(self) -> str:
        """只有媒体、没有文字时的占位说明（进 prompt 用）。"""
        parts: list[str] = []
        if self.images:
            parts.append(f"[图片×{len(self.images)}]")
        if self.videos:
            parts.append(f"[视频×{len(self.videos)}]")
        return " ".join(parts)

    def describe(self) -> str:
        """身份标注只进内部 prompt；无身份字段时保持 M0-M2 的原格式。

        所有字段都压成一行：昵称与正文来自平台/用户，换行会被用来伪造别的身份行
        （例如在正文里写「\\n[群:123·群主] …」冒充群主）。
        """
        platform = one_line(self.platform)
        user_id = one_line(self.user_id)
        group_id = one_line(self.group_id)
        sender_name = one_line(self.sender_name)
        content = one_line(self.content) or self.media_placeholders()
        if not sender_name and not group_id:
            return f"[{platform}:{user_id}] {content}"
        if self.chat_type == "group" and group_id:
            return f"[群:{group_id}·{sender_name or user_id}] {content}"
        return f"[私聊:{sender_name or user_id}] {content}"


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
        self._dropped = 0

    @property
    def dropped(self) -> int:
        """因队列满而被挤掉的最旧事件数（累计）。"""
        return self._dropped

    def submit(self, event: MessageEvent) -> None:
        if len(self._items) >= self._maxsize:
            self._dropped += 1
            if self._dropped == 1 or self._dropped % 50 == 0:
                logger.warning(
                    "注意力队列已满，最旧消息被丢弃: dropped_total=%d, maxsize=%d",
                    self._dropped,
                    self._maxsize,
                )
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
