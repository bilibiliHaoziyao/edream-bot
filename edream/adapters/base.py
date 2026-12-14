"""QQ 接入适配层：官方开放平台 Bot 与 OneBot v11 双轨共享的基类。

分层方向：adapter -> core -> memory/llm，禁止反向依赖。
"""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass

from edream.core.agent import AgentCore
from edream.core.events import MessageEvent

logger = logging.getLogger("edream.adapters")

# 出站目标映射上限：防止长时间运行下泄漏
_MAX_PENDING_TARGETS = 1024


@dataclass(frozen=True)
class ReplyTarget:
    """一条消息的出站回复目标。"""

    chat_type: str  # private / group
    chat_id: str
    msg_id: str = ""  # 被动回复所需的来源消息 id（官方平台用）


@dataclass(frozen=True)
class ParsedInbound:
    """解析后的入站消息（平台无关）。"""

    chat_type: str  # private / group
    chat_id: str
    sender_id: str
    content: str
    msg_id: str = ""
    sender_name: str = ""
    is_at: bool = False  # 这条消息是否 @ 了机器人自己


class QQAdapter(ABC):
    """QQ 接入基类：入站 -> MessageEvent -> AgentCore；出站经 reply handler。"""

    platform = "qq"

    def __init__(self, agent: AgentCore) -> None:
        self._agent = agent
        self._running = False
        self._targets: dict[str, ReplyTarget] = {}

    # ---------- 装配 ----------

    def register(self) -> None:
        """把出站回复处理器挂到 AgentCore（幂等）。"""
        self._agent.register_reply_handler(self.platform, self._handle_reply)

    @property
    def running(self) -> bool:
        """接入是否处于运行状态（WebUI 状态展示用）。"""
        return self._running

    # ---------- 入站 ----------

    def ingest(self, parsed: ParsedInbound) -> MessageEvent:
        """解析结果 -> MessageEvent -> 注意力队列，并记录出站目标。"""
        event = MessageEvent(
            platform=self.platform,
            user_id=parsed.sender_id,
            content=parsed.content,
            group_id=parsed.chat_id if parsed.chat_type == "group" else "",
            sender_name=parsed.sender_name,
            chat_type=parsed.chat_type,
            is_at=parsed.is_at,
        )
        if len(self._targets) >= _MAX_PENDING_TARGETS:
            # 淘汰最早一批记录（dict 保持插入序）
            for key in list(self._targets)[: len(self._targets) // 2]:
                self._targets.pop(key, None)
        self._targets[event.event_id] = ReplyTarget(
            parsed.chat_type, parsed.chat_id, msg_id=parsed.msg_id
        )
        self._agent.submit(event)
        return event

    # ---------- 出站 ----------

    def discard_targets(self, event_ids: list[str]) -> int:
        """清掉共享会话中非锚点事件的出站目标，返回清除数量。"""
        removed = 0
        for event_id in event_ids:
            if self._targets.pop(event_id, None) is not None:
                removed += 1
        return removed

    async def _handle_reply(self, event: MessageEvent, reply: str) -> None:
        # 只读不弹出：分段回复会对同一个 event 连发多条，弹掉第一条的目标后，
        # 后面的段就丢了 msg_id（官方平台被动回复必须带 msg_id）。
        # 目标由 AgentCore 在本轮出站结束后通过 discard_targets 统一清理。
        target = self._targets.get(event.event_id)
        if target is None and event.chat_type == "group" and event.group_id:
            # 主动消息无登记目标：按事件自带的群信息构造出站目标
            target = ReplyTarget("group", event.group_id)
        if target is None:
            # 兜底：未记录目标时按私聊用户回复
            target = ReplyTarget("private", event.user_id)
        await self.send(target, reply)

    @abstractmethod
    async def send(self, target: ReplyTarget, text: str) -> None:
        """把回复发送到指定目标（私聊用户 / 群）。"""
        raise NotImplementedError

    # ---------- 生命周期 ----------

    @abstractmethod
    async def start(self) -> None:
        """启动接入（幂等）。"""
        raise NotImplementedError

    @abstractmethod
    async def stop(self) -> None:
        """停止接入并释放资源（幂等）。"""
        raise NotImplementedError


def strip_mention(content: str) -> str:
    """去掉群消息开头的 @ 提及标记与空白，得到纯文本。"""
    cleaned = re.sub(r"<@!\w+>|<@\w+>", " ", content, count=1)
    cleaned = cleaned.strip()
    if cleaned.startswith("@"):
        cleaned = cleaned[1:].strip()
    return cleaned


MAX_INBOUND_CHARS = 4000


def clamp_inbound(content: str) -> str:
    """入站正文限长：超长消息截断，避免单条消息把事件循环和上下文撑爆。"""
    text = content or ""
    if len(text) <= MAX_INBOUND_CHARS:
        return text
    return text[:MAX_INBOUND_CHARS] + "…（消息过长，已截断）"
