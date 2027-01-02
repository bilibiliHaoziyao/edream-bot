"""AgentCore 的出站与记忆写入副职责（mixin），保持主文件单一职责与行数边界。"""

from __future__ import annotations

import asyncio
import logging
import time

from edream.core.conversation import SessionKey
from edream.core.events import MessageEvent
from edream.core.proactive import ProactiveSession
from edream.core.relation import ScoreTurn
from edream.emotion.engine import rules_analyze
from edream.llm.base import Message
from edream.memory.store import build_memory_metadata

logger = logging.getLogger("edream.core")


class AgentDeliveryMixin:
    """主动单收口、来源 metadata 归一、异步打分任务登记。"""

    async def deliver_proactive(
        self,
        platform: str,
        user_id: str,
        content: str,
        *,
        chat_type: str = "private",
        group_id: str = "",
        sender_name: str = "",
        session_key: SessionKey | None = None,
        bypass_gap: bool = False,
    ) -> bool:
        """所有主动消息的唯一出站收口；失败不刷新静默时间戳。

        ``bypass_gap``：插件 / 投喂这类明确要发的消息不受主动层的最小间隔限制
        （同一次调用里连发多条不该只送达第一条）；间隔仍然会记账，主动引擎自己照常受限。
        """
        if not content.strip():
            return False
        # 平台类型取自出站通道所属的适配器：platform 是实例 id，第二个官方实例叫 qq_official-2
        handler = self._reply_handlers.get(platform)  # type: ignore[attr-defined]
        platform_type = str(getattr(getattr(handler, "__self__", None), "platform_type", "") or "")
        event = MessageEvent(
            platform=platform, user_id=user_id, content="",
            chat_type=chat_type, group_id=group_id if chat_type == "group" else "",
            sender_name=sender_name, platform_type=platform_type,
        )
        key = session_key or self._key_for(event)  # type: ignore[attr-defined]
        if (
            chat_type == "group"
            and platform_type == "qq_official"
            and not self._config.proactive.allow_official_group_push  # type: ignore[attr-defined]
        ):
            logger.warning("官方 Bot 群主动推送未开放: reason=not_allowed")
            return False
        proactive = self.proactive  # type: ignore[attr-defined]
        owner_id = self._owner_of(event)  # type: ignore[attr-defined]
        if proactive is not None:
            proactive.register_session(
                ProactiveSession(key, platform, chat_type, event.group_id, user_id, owner_id)
            )
            if not proactive.mark_attempt(key, time.time(), bypass_gap=bypass_gap):
                return False
        try:
            delivered = await self._dispatch_reply(event, content)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 — 平台出站失败只记类型，不重试
            logger.warning("主动投递失败: reason=%s", "dispatch_error")
            delivered = False
        if not delivered:
            return False
        self.conversation_store.append(  # type: ignore[attr-defined]
            key, {"role": "assistant", "content": content}
        )
        # 主动消息没有用户输入，只写回复本身（用户消息是空串，写不进去）
        await self._remember_reply(event, content, memory_type="proactive")
        if proactive is not None:
            proactive.note_delivery(key, time.time())
        return True

    def _bump_profile(self, event: MessageEvent) -> None:
        profiles = self.profiles  # type: ignore[attr-defined]
        if profiles is None:
            return
        try:
            profiles.increment_interaction(self._owner_of(event))  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 — 只记原因，不记用户身份
            logger.warning("用户画像互动计数更新失败: reason=profile_write_error")

    def _memory_write_target(
        self, event: MessageEvent, memory_type: str
    ) -> tuple[str, dict] | None:
        """归属键 + 来源 metadata：用内部 principal / 空间键，解析失败返回 None（失败关闭）。"""
        owner = self._owner_of(event)  # type: ignore[attr-defined]
        if not owner:
            logger.warning("长期记忆写入跳过: reason=owner_unresolved")
            return None
        meta = build_memory_metadata(event, memory_type)
        if owner != event.user_id:
            meta["user_id"] = owner
        if meta.get("chat_type") == "group" or meta.get("group_id"):
            space_id = self._space_key_for(event)  # type: ignore[attr-defined]
            if not space_id:
                logger.warning("长期记忆写入跳过: reason=space_unresolved")
                return None
            meta["group_id"] = space_id
        return owner, meta

    async def _remember_user_message(self, event: MessageEvent) -> None:
        """把用户这条消息写进长期记忆；来源 metadata 由 build_memory_metadata 统一生成。"""
        memory = self.memory  # type: ignore[attr-defined]
        if memory is None or not event.content.strip():
            return
        try:
            target = self._memory_write_target(event, "user_message")
            if target is None:
                return
            owner, meta = target
            await memory.add(
                event.content,
                user_id=owner,
                metadata=meta,
                evidence_event_ids=self._evidence_ids(event),  # type: ignore[attr-defined]
            )
        except Exception:  # noqa: BLE001 — 只记原因，不记记忆正文或身份
            logger.warning("长期记忆写入失败: reason=memory_write_error")

    async def _remember_reply(
        self,
        event: MessageEvent,
        reply: str,
        memory_type: str = "assistant_reply",
    ) -> None:
        """把回复写进长期记忆；同一轮回复只写一次（共享群里多人发言也只记一条）。"""
        memory = self.memory  # type: ignore[attr-defined]
        if memory is None or not reply.strip():
            return
        try:
            target = self._memory_write_target(event, memory_type)
            if target is None:
                return
            owner, meta = target
            # 主动消息没有对应的入站事件，_evidence_ids 返回空列表，不伪造来源
            await memory.add(
                reply,
                user_id=owner,
                metadata=meta,
                evidence_event_ids=self._evidence_ids(event),  # type: ignore[attr-defined]
            )
        except Exception:  # noqa: BLE001 — 只记原因，不记记忆正文或身份
            logger.warning("长期记忆写入失败: reason=memory_write_error")

    def _schedule_scoring(
        self,
        events: list[MessageEvent],
        reply: str,
        history: list[Message],
        scored_users: set[str] | None = None,
    ) -> None:
        scorer = self.relation_scorer  # type: ignore[attr-defined]
        engine = self.relation_engine  # type: ignore[attr-defined]
        if scorer is None or engine is None:
            return
        event = events[-1]
        owner = self._owner_of(event)  # type: ignore[attr-defined]
        if scored_users is not None:
            # 同一轮心跳里同一个用户只排一个打分任务：多会话并发会把限幅按任务数放大
            if owner in scored_users:
                return
            scored_users.add(owner)
        profiles = self.profiles  # type: ignore[attr-defined]
        interactions = profiles.get(owner)["interactions"] if profiles else 0
        turn = ScoreTurn(
            user_id=owner,
            user_text=event.content,
            reply_text=reply,
            emotion_label=rules_analyze(event.content).label,
            interaction_count=int(interactions),
            history_turn_count=len(history) // 2,
        )

        async def score_task() -> None:
            try:
                delta = await scorer.score(turn)
                # 规则兜底（冷却内、超时、解析失败）不刷新 last_scored_at：
                # 否则活跃用户每轮都把冷却续上，LLM 打分永远轮不到
                engine.apply(owner, delta, time.time(), refresh=delta.source == "llm")
            except Exception:  # noqa: BLE001 — 后台任务异常不能变成「never retrieved」
                logger.warning("关系打分任务失败: reason=score_task_error")

        task = asyncio.create_task(score_task())
        self._bg_tasks.add(task)  # type: ignore[attr-defined]
        task.add_done_callback(self._bg_tasks.discard)  # type: ignore[attr-defined]
