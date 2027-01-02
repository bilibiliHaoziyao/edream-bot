"""主动层：静默追踪、三道闸门、退避计数、内容生成与撞车节流。"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from edream.async_utils import run_with_timeout
from edream.config import ProactiveConfig
from edream.core.access import AccessContext, default_policy
from edream.core.conversation import SessionKey, parse_session_key
from edream.core.decision import DecisionEngine
from edream.core.privacy import PrivacySanitizer, RecipientRef, SourceMemoryRef
from edream.core.relation import RelationEngine, RelationTier
from edream.llm.base import Message
from edream.memory.store import LongTermMemory, MemoryHit, same_group_hits

if TYPE_CHECKING:  # 避免 core 内部循环导入
    from edream.core.agent import AgentCore
    from edream.memory.sharing import SharingGrantStore

logger = logging.getLogger("edream.core")

# 会话状态表上限：用户 / 群来去不停，状态只增不减会慢慢吃内存
_MAX_SESSIONS = 5000

_COMPOSE_DIRECTIVE = (
    "像朋友惦记，不像客服跟进。语气自然，不重复最近说过的话；"
    "如果引用记忆里的内容，按标注如实区分是谁的经历。"
)


@dataclass(frozen=True)
class ProactiveSession:
    session_key: SessionKey
    platform: str
    chat_type: str
    chat_id: str
    user_id: str
    # 画像 / 关系归属键：开启会话键命名空间时为 principal_id，默认与 user_id 相同
    owner_id: str = ""

    @property
    def owner(self) -> str:
        return self.owner_id or self.user_id


@dataclass(frozen=True)
class ProactiveSessionState:
    session_key: SessionKey
    platform: str
    chat_type: str
    chat_id: str
    user_id: str
    tier: RelationTier
    score: float
    last_interaction_at: float
    last_proactive_at: float
    last_proactive_attempt_at: float
    unanswered_proactive: int
    paused: bool
    next_due_at: float


@dataclass
class _Record:
    session_key: SessionKey
    platform: str
    chat_type: str
    chat_id: str
    user_id: str
    owner_id: str = ""
    last_interaction_at: float = 0.0
    last_proactive_at: float = 0.0
    last_proactive_attempt_at: float = 0.0
    unanswered_proactive: int = 0
    paused: bool = False
    locked: bool = False


class ProactiveEngine:
    """每会话一个静默状态；所有时间戳只增不减。"""

    def __init__(
        self,
        config: ProactiveConfig,
        agent: AgentCore,
        relation: RelationEngine,
        memory: LongTermMemory | None,
        sharing: SharingGrantStore | None = None,
    ) -> None:
        self._config = config
        self._agent = agent
        self._relation = relation
        self._memory = memory
        self._sharing = sharing
        self._records: dict[SessionKey, _Record] = {}
        self._sanitizer = PrivacySanitizer(agent._llm)
        self._task: asyncio.Task[None] | None = None

    # ---------- 生命周期 ----------

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        task = self._task
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await self._check_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — 主动检查轮次异常只记类型
                logger.warning("主动检查轮次异常: reason=%s", "check_error")
            # 每轮重新读配置：check_interval_seconds 支持配置热更
            interval = self._config.check_interval_seconds
            await asyncio.sleep(interval)

    # ---------- 注册与时间戳 ----------

    def _placeholder(self, key: SessionKey) -> _Record:
        chat_type, chat_id, user_id = parse_session_key(key)
        return _Record(key, "", chat_type, chat_id, user_id)

    def _record_for(self, session_key: str) -> _Record:
        """取会话状态；没有就建一条（到上限时淘汰最久没互动的那条）。"""
        record = self._records.get(session_key)
        if record is not None:
            return record
        if len(self._records) >= _MAX_SESSIONS:
            oldest = min(self._records.values(), key=lambda item: item.last_interaction_at)
            self._records.pop(oldest.session_key, None)
        record = self._placeholder(session_key)
        self._records[session_key] = record
        return record

    def register_session(self, session: ProactiveSession) -> None:
        record = self._records.get(session.session_key)
        if record is None:
            self._record_for(session.session_key)
            record = self._records[session.session_key]
            record.platform = session.platform
            record.chat_type = session.chat_type
            record.chat_id = session.chat_id
            record.user_id = session.user_id
            record.owner_id = session.owner_id
            return
        record.platform = session.platform
        record.chat_type = session.chat_type
        record.chat_id = session.chat_id
        record.user_id = session.user_id
        record.owner_id = session.owner_id

    def note_inbound(self, session_key: str, ts: float) -> None:
        record = self._record_for(session_key)
        record.last_interaction_at = max(record.last_interaction_at, ts)
        record.unanswered_proactive = 0
        record.paused = False

    def note_delivery(self, session_key: str, ts: float) -> None:
        record = self._record_for(session_key)
        record.last_proactive_at = max(record.last_proactive_at, ts)
        record.last_interaction_at = max(record.last_interaction_at, ts)
        record.unanswered_proactive += 1
        threshold = (
            self._config.group_unanswered_pause_after
            if record.chat_type == "group"
            else self._config.unanswered_pause_after
        )
        if record.unanswered_proactive >= threshold:
            record.paused = True

    def mark_attempt(self, session_key: str, ts: float, *, bypass_gap: bool = False) -> bool:
        """同步检查+占位；失败也保留 attempt 时间戳，防抖优先。

        ``bypass_gap``：插件 / 投喂明确要发的消息跳过最小间隔（仍然记账）。
        """
        record = self._record_for(session_key)
        gap = self._config.min_gap_seconds
        if not bypass_gap and gap > 0 and ts - record.last_proactive_attempt_at < gap:
            return False
        record.last_proactive_attempt_at = max(record.last_proactive_attempt_at, ts)
        return True

    def can_attempt(self, session_key: str, ts: float) -> bool:
        """只读判断是否还在最小间隔内：生成内容前先问一句，免得白烧一次 LLM。"""
        record = self._records.get(session_key)
        if record is None:
            return True
        gap = self._config.min_gap_seconds
        return not (gap > 0 and ts - record.last_proactive_attempt_at < gap)

    def try_acquire(self, session_key: str) -> bool:
        record = self._records.get(session_key)
        if record is None or record.locked:
            return False
        record.locked = True
        return True

    def release(self, session_key: str) -> None:
        record = self._records.get(session_key)
        if record is not None:
            record.locked = False

    # ---------- 状态 ----------

    def _snapshot(self, record: _Record) -> ProactiveSessionState:
        owner = record.owner_id or record.user_id
        state = self._relation.get(owner) if record.user_id else None
        tier: RelationTier = state.tier if state else "stranger"
        score = state.score if state else 0.0
        interval = self._config.tiers.get(tier, 0)
        if record.chat_type == "group":
            interval = (
                int(interval * self._config.group_interval_multiplier)
                if self._config.group_reply_enabled
                else 0
            )
        due = 0.0
        if (
            interval > 0
            and not record.paused
            and score >= self._config.min_score_to_activate
            # 从没互动过的会话（时间戳还是 0）不算「已经静默了很久」，否则刚登记就到期
            and record.last_interaction_at > 0
        ):
            due = max(record.last_interaction_at, record.last_proactive_at) + interval
        return ProactiveSessionState(
            session_key=record.session_key,
            platform=record.platform,
            chat_type=record.chat_type,
            chat_id=record.chat_id,
            user_id=record.user_id,
            tier=tier,
            score=score,
            last_interaction_at=record.last_interaction_at,
            last_proactive_at=record.last_proactive_at,
            last_proactive_attempt_at=record.last_proactive_attempt_at,
            unanswered_proactive=record.unanswered_proactive,
            paused=record.paused,
            next_due_at=due,
        )

    def state(self, session_key: str) -> ProactiveSessionState | None:
        record = self._records.get(session_key)
        return self._snapshot(record) if record is not None else None

    def all_states(self, limit: int = 100) -> list[ProactiveSessionState]:
        keys = sorted(self._records)[:max(0, limit)]
        return [self._snapshot(self._records[key]) for key in keys]

    # ---------- 闸门与生成 ----------

    def _gates_pass(self, session: ProactiveSession, now: float) -> bool:
        record = self._records.get(session.session_key)
        if record is None or record.paused:
            return False
        group = session.chat_type == "group"
        start = self._config.group_quiet_hours_start if group else self._config.quiet_hours_start
        end = self._config.group_quiet_hours_end if group else self._config.quiet_hours_end
        if start == end:
            return True
        hour = time.localtime(now).tm_hour
        in_quiet = start <= hour < end if start < end else (hour >= start or hour < end)
        return not in_quiet

    async def _compose(self, session: ProactiveSession) -> str | None:
        store = self._agent.conversation_store
        history = store.get_history(session.session_key)
        recent = [msg["content"] for msg in history[-6:]]
        query = "\n".join(recent) or session.user_id
        hits: list[MemoryHit] = []
        limit = min(self._agent._config.memory.top_k, 10)
        in_group = session.chat_type == "group"
        owner = session.owner
        memory_cfg = self._agent._config.memory
        ctx = AccessContext(
            requester_principal_id=owner,
            space_id=session.chat_id if in_group else "",
            space_type="group" if in_group else "private",
            purpose="proactive",
        )
        if self._memory is not None:
            try:
                if memory_cfg.prefilter:
                    hits = await self._memory.search_scoped(
                        ctx,
                        query,
                        limit=limit,
                        window_days=memory_cfg.recall_window_days,
                        top_k_scan=memory_cfg.max_recall_rows,
                    )
                    if self._sharing is not None:
                        ctx = replace(
                            ctx,
                            authorized_shared_memory_ids=self._sharing.authorized_ids(hits, ctx),
                        )
                    hits, _denied = default_policy.filter_context(hits, ctx)
                    if self._sharing is not None:
                        hits = self._sharing.filter_hits(hits, ctx)
                else:
                    hits = await self._memory.search_global(
                        query,
                        top_k=limit * 5 if in_group else limit,
                        max_rows=memory_cfg.max_recall_rows,
                        window_days=memory_cfg.recall_window_days,
                    )
                    if in_group:
                        # 群里的主动消息同样所有人可见：私聊记忆一律不进
                        hits = same_group_hits(hits, session.chat_id)
                    else:
                        # 关闭预过滤也只放开打分前的过滤：私聊跨用户召回仍禁止
                        hits = [
                            hit
                            for hit in hits
                            if hit.user_id == owner or hit.scope_type == "shared"
                        ]
                    if self._sharing is not None:
                        ctx = replace(
                            ctx,
                            authorized_shared_memory_ids=self._sharing.authorized_ids(hits, ctx),
                        )
                        hits = self._sharing.filter_hits(hits, ctx)
            except Exception:  # noqa: BLE001 — 召回失败不阻塞主动生成
                logger.warning("主动召回失败: reason=recall_error")
                hits = []
        hits = hits[:limit]
        state = self._relation.get(owner)
        lines = DecisionEngine.format_memory_context(hits, owner)
        system = (
            f"{getattr(self._agent, 'persona_prompt', '')}\n"
            f"{self._relation.directive(owner)}\n{_COMPOSE_DIRECTIVE}"
        )
        user_parts = ["最近聊过：" + ("；".join(recent) if recent else "暂无")]
        if lines:
            user_parts.extend(lines)
        messages: list[Message] = [
            {"role": "system", "content": system},
            {"role": "user", "content": "\n".join(user_parts)},
        ]
        try:
            text = await run_with_timeout(
                self._agent._llm.chat(messages, temperature=0.9, max_tokens=256),
                timeout=self._config.compose_timeout_seconds,
            )
        except asyncio.TimeoutError:
            logger.warning("主动生成超时: reason=llm_timeout")
            return None
        except Exception:  # noqa: BLE001 — 不发送半成品
            logger.warning("主动生成失败: reason=llm_error")
            return None
        if not text.strip():
            return None
        others = tuple(hit for hit in hits if hit.user_id != owner)
        if not others:
            return text.strip()
        sanitized = await self._sanitizer.sanitize(
            text.strip(),
            SourceMemoryRef(
                recipient=RecipientRef(owner),
                hits=others,
                tier=state.tier,
                disclose_private_memory=self._agent._config.relation.disclose_private_memory,
            ),
        )
        return sanitized

    async def _check_once(self) -> None:
        now = time.time()
        for key in list(self._records):
            record = self._records[key]
            if not record.user_id:
                continue
            if record.chat_type == "group" and not self._config.group_reply_enabled:
                continue
            if not self.try_acquire(key):
                continue
            try:
                now = time.time()
                state = self._relation.get(record.owner_id or record.user_id)
                interval = self._config.tiers.get(state.tier, 0)
                if record.chat_type == "group":
                    interval = int(interval * self._config.group_interval_multiplier)
                if (
                    state.score < self._config.min_score_to_activate
                    or interval <= 0
                    or record.last_interaction_at <= 0
                    or now - record.last_interaction_at < interval
                ):
                    continue
                session = ProactiveSession(
                    key, record.platform, record.chat_type, record.chat_id, record.user_id,
                    record.owner_id,
                )
                if not self._gates_pass(session, now):
                    continue
                if not self.can_attempt(key, now):
                    # 上一次尝试还在最小间隔内：投递失败后的重试不该每轮都重新生成一遍
                    continue
                interaction_at = record.last_interaction_at
                content = await self._compose(session)
                if not content:
                    continue
                # 生成期间用户可能已经回过话、或到了免打扰时间：再确认一次，不能紧跟着抢话
                fresh = self._records.get(key)
                if (
                    fresh is None
                    or fresh.paused
                    or fresh.last_interaction_at > interaction_at
                    or not self._gates_pass(session, time.time())
                ):
                    continue
                await self._agent.deliver_proactive(
                    session.platform, session.user_id, content,
                    chat_type=session.chat_type, group_id=session.chat_id,
                    session_key=key,
                )
            except Exception:  # noqa: BLE001 — 单会话失败不影响其余会话
                logger.warning("主动投递跳过: reason=session_error")
            finally:
                self.release(key)
