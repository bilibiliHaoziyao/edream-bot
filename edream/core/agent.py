"""Agent Core：会话分组决策、关系/脱敏/主动钩子与统一出站收口。"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from typing import Any, Awaitable, Callable, Sequence

from edream.config import AppConfig
from edream.core.agent_delivery import AgentDeliveryMixin
from edream.core.conversation import (
    LEGACY_KEY,
    ConversationStore,
    SessionKey,
    session_key_of,
)
from edream.core.decision import Decision, DecisionEngine, SessionDecisionInput
from edream.core.events import AttentionQueue, MessageEvent
from edream.core.privacy import PrivacySanitizer, RecipientRef, SourceMemoryRef, mask_identifiers
from edream.core.proactive import ProactiveEngine, ProactiveSession
from edream.core.relation import RelationEngine, RelationScorer
from edream.core.segments import send_segments
from edream.core.tool_router import ToolRouter
from edream.emotion.engine import EmotionEngine, LLMEmotionFallback
from edream.llm import LLMProvider, Message
from edream.memory.embedder import HashingEmbedder, OpenAIEmbedder
from edream.memory.persona import PersonaStore
from edream.memory.profile import UserProfileStore
from edream.memory.reflect import ReflectionTask
from edream.memory.store import LongTermMemory

logger = logging.getLogger("edream.core")

ReplyHandler = Callable[[MessageEvent, str], Awaitable[None]]


def _build_memory(config: AppConfig) -> LongTermMemory | None:
    """按配置构建长期记忆；关闭或构建失败时返回 None（不阻塞主流程）。"""
    if not config.memory.enabled:
        return None
    try:
        embedder: HashingEmbedder | OpenAIEmbedder
        if config.memory.embedder == "openai":
            embedder = OpenAIEmbedder(config.llm, config.memory)
        else:
            embedder = HashingEmbedder()
        return LongTermMemory(db_path=config.memory.db_path, embedder=embedder)
    except Exception:  # noqa: BLE001 — 记忆初始化失败降级为无记忆
        logger.exception("长期记忆初始化失败，本次运行将以无长期记忆模式运行")
        return None


class AgentCore(AgentDeliveryMixin):
    def __init__(
        self,
        config: AppConfig,
        llm: LLMProvider,
        memory: LongTermMemory | None = None,
        profiles: UserProfileStore | None = None,
        persona_store: PersonaStore | None = None,
    ) -> None:
        config.validate()
        self._config = config
        self._llm = llm
        self.queue = AttentionQueue(maxsize=config.core.attention_queue_maxsize)
        self._plugins: Any | None = None
        self._agent_toolset: Any | None = None
        emotion_engine: EmotionEngine | None = None
        if config.emotion.enabled:
            fallback = LLMEmotionFallback(llm) if config.emotion.llm_fallback else None
            emotion_engine = EmotionEngine(config.emotion, fallback=fallback)
        self.decision_engine = DecisionEngine(
            llm=llm,
            system_prompt=self._build_system_prompt(),
            emotion_engine=emotion_engine,
            segmented_reply=config.reply.segmented,
            max_segments=config.reply.max_segments,
        )
        self.conversation_store = ConversationStore(config.core.short_term_window)
        self.conversation_store.bind_config(config.conversation)
        self._running = False
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._bg_tasks: set[asyncio.Task[None]] = set()
        self._reply_handlers: dict[str, ReplyHandler] = {}
        self._adapter_supervisor: Any | None = None
        self.memory = memory if memory is not None else _build_memory(config)
        self.profiles = profiles
        self.persona_store = persona_store

        self.relation_engine: RelationEngine | None = None
        self.relation_scorer: RelationScorer | None = None
        if config.relation.enabled and profiles is not None:
            self.relation_engine = RelationEngine(
                config.relation, profiles, config.proactive.tiers
            )
            self.relation_scorer = RelationScorer(llm, config.relation, self.relation_engine)
        self.privacy = PrivacySanitizer(llm)
        self.proactive: ProactiveEngine | None = None
        if config.proactive.enabled and profiles is not None and self.relation_engine is not None:
            self.proactive = ProactiveEngine(
                config.proactive, self, self.relation_engine, self.memory
            )

        if persona_store is not None:
            restored = persona_store.get()
            if restored:
                self.set_persona_prompt(restored)
        self.reflection: ReflectionTask | None = None
        if (
            config.memory.enabled
            and config.memory.reflect_interval_hours > 0
            and self.memory is not None
            and profiles is not None
        ):
            self.reflection = ReflectionTask(
                memory=self.memory, profiles=profiles, llm=llm, agent=self,
                persona_store=persona_store,
                interval=config.memory.reflect_interval_hours * 3600.0,
                recent_count=config.memory.reflect_recent_count,
            )

    # ---------- 装配 ----------

    def _build_system_prompt(self) -> str:
        persona = self._config.persona
        prompt = f"{persona.prompt}\n你现在的名字是「{persona.name}」。"
        directive = self._agent_directive()
        return f"{prompt}\n{directive}" if directive else prompt

    def set_persona_prompt(self, prompt: str) -> None:
        self._config.persona.prompt = prompt
        self.decision_engine.set_system_prompt(self._build_system_prompt())

    def sync_runtime_config(self, reloaded: list[str]) -> None:
        """配置热更后把新值同步进运行时组件（app config 对象本身已就地更新）。

        reloaded 为热更字段的点路径列表，来自 AppConfig.apply_runtime_patch。
        """
        keys = set(reloaded)
        if any(key.startswith("persona.") for key in keys):
            self.set_persona_prompt(self._config.persona.prompt)
        if any(key.startswith("reply.") for key in keys):
            self.decision_engine.set_reply_options(
                segmented=self._config.reply.segmented,
                max_segments=self._config.reply.max_segments,
            )
        adapter_keys = [key for key in keys if key.startswith("adapters.")]
        if adapter_keys and self._adapter_supervisor is not None:
            self._spawn(self._adapter_supervisor.apply(adapter_keys))
        if any(key.startswith("emotion.") for key in keys):
            if self._config.emotion.enabled:
                fallback = (
                    LLMEmotionFallback(self._llm) if self._config.emotion.llm_fallback else None
                )
                self.decision_engine.set_emotion_engine(
                    EmotionEngine(self._config.emotion, fallback=fallback)
                )
            else:
                self.decision_engine.set_emotion_engine(None)
        if "relation.tier_boundaries" in keys and self.relation_engine is not None:
            self.relation_engine.set_tier_boundaries(self._config.relation.tier_boundaries)
        logger.info("运行时配置已热更: %s", ",".join(sorted(keys)))

    def _spawn(self, coro: Any) -> None:
        """把热更产生的异步收尾挂到当前事件循环；没有循环时只记日志，不阻塞调用方。"""
        try:
            task = asyncio.create_task(coro)
        except RuntimeError:
            coro.close()
            logger.warning("当前没有运行中的事件循环，平台接入变更未应用")
            return
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    @property
    def persona_prompt(self) -> str:
        return self._config.persona.prompt

    @property
    def persona_name(self) -> str:
        return self._config.persona.name

    def register_reply_handler(self, platform: str, handler: ReplyHandler) -> None:
        self._reply_handlers[platform] = handler

    def unregister_reply_handler(self, platform: str) -> None:
        """平台接入停掉后摘掉出站通道，避免把回复发给已经停掉的 adapter。"""
        self._reply_handlers.pop(platform, None)

    def attach_adapter_supervisor(self, supervisor: Any) -> None:
        """接入平台托管：adapters.* 热更后由它按平台启停 / 重建。"""
        self._adapter_supervisor = supervisor

    def attach_plugin_manager(self, manager: Any) -> None:
        """接入插件管理器：工具进决策引擎，指令与钩子由心跳路径驱动。"""
        self._plugins = manager
        self.attach_tool_router(ToolRouter([manager]))

    def attach_tool_router(self, router: Any) -> None:
        """接入工具路由：插件工具 + Agent 内置工具 + MCP 工具合并后给模型。"""
        self.decision_engine.set_tool_source(router.tool_schemas, router.run_tool_call)
        self.decision_engine.set_tool_output_policy(
            self._filter_tool_output, self._config.core.max_tool_output_chars
        )
        if self._config.agent.enabled:
            self.decision_engine.set_max_tool_rounds(self._config.agent.max_tool_rounds)

    def attach_agent_toolset(self, toolset: Any) -> None:
        """接入 Agent 内置工具集，并把工作区说明写进 system prompt。"""
        self._agent_toolset = toolset
        self.set_persona_prompt(self._config.persona.prompt)

    def _agent_directive(self) -> str:
        if not self._config.agent.enabled or self._agent_toolset is None:
            return ""
        workspace = self._agent_toolset.workspace
        write_hint = (
            "可用 workspace_write、doc_create_docx、doc_create_xlsx、doc_create_pdf 生成文件。"
            if self._config.agent.allow_write
            else "当前禁止写入，只能读取与搜索。"
        )
        return (
            "你具备文档处理能力：所有文件都放在专属工作区 "
            f"{workspace.root} 内，只能用工作区内的相对路径，不能访问其他位置。"
            "需要查看现有文件用 workspace_list / workspace_read / workspace_search，"
            "读 Office 文档用 doc_read_docx / doc_read_xlsx / doc_read_pdf。"
            f"{write_hint}"
            "完成文件操作后，用一两句话告诉对方文件位置与内容要点。"
        )

    def _filter_tool_output(self, text: str, event: MessageEvent) -> str:
        """工具输出兜底脱敏（core.sanitize_tool_output 开启时生效）。"""
        if not self._config.core.sanitize_tool_output:
            return text
        return mask_identifiers(text)

    def _key_for(self, event: MessageEvent) -> SessionKey:
        return session_key_of(event, self._config.conversation)

    # ---------- 入站 ----------

    def submit(self, event: MessageEvent) -> None:
        """唯一入站收口：先刷新静默状态，再入注意力队列。"""
        key = self._key_for(event)
        if self.proactive is not None:
            chat_type = event.chat_type or ("group" if event.group_id else "private")
            self.proactive.register_session(
                ProactiveSession(key, event.platform, chat_type, event.group_id, event.user_id)
            )
            self.proactive.note_inbound(key, event.timestamp)
        self.queue.submit(event)

    # ---------- 决策 ----------

    async def run_once(self) -> Decision | None:
        """单次心跳：兼容模式走旧广播；否则一次 drain 后按会话分组决策。"""
        if not self._config.conversation.enabled:
            return await self._run_legacy()
        batch = self.queue.drain(limit=self._config.core.decision_batch_size)
        if not batch:
            return None
        if self._plugins is not None:
            batch = await self._plugins.filter_inbound(batch)
            if not batch:
                return Decision(action="silence", reason="消息已由插件处理")
        groups: dict[SessionKey, list[MessageEvent]] = {}
        for event in batch:
            groups.setdefault(self._key_for(event), []).append(event)
        first: Decision | None = None
        for key, events in groups.items():
            decision = await self._run_group(key, events)
            if first is None and decision.action != "silence":
                first = decision
        return first or Decision(action="silence", reason="所有会话本轮沉默")

    async def _run_legacy(self) -> Decision | None:
        """conversation.enabled=False：旧行为原样保留，本分支不跑关系与主动。"""
        history = self.conversation_store.get_history(LEGACY_KEY)
        batch_size = self._config.core.decision_batch_size
        if self._plugins is None:
            pending = self.queue.snapshot()
            if not pending:
                return None
            memory_context = await self._recall_legacy(pending)
            decision, events = await self.decision_engine.decide(
                queue=self.queue,
                history=history,
                batch_size=batch_size,
                memory_context=memory_context or None,
            )
        else:
            pending = self.queue.drain(limit=batch_size)
            if not pending:
                return None
            remaining = await self._plugins.filter_inbound(pending)
            if not remaining:
                return Decision(action="silence", reason="消息已由插件处理")
            memory_context = await self._recall_legacy(remaining)
            staged = AttentionQueue(maxsize=max(1, len(remaining)))
            for event in remaining:
                staged.submit(event)
            decision, events = await self.decision_engine.decide(
                queue=staged,
                history=history,
                batch_size=batch_size,
                memory_context=memory_context or None,
            )
        if decision.action == "reply" and decision.reply and events:
            for event in events:
                if await self._dispatch_segments(event, decision.messages()):
                    self.conversation_store.append_pair(LEGACY_KEY, event.content, decision.reply)
                    await self._remember_long_term(event, decision.reply)
        return decision if events else None

    async def _run_group(self, key: SessionKey, events: list[MessageEvent]) -> Decision:
        history = self.conversation_store.get_history(key)
        hits = await self._recall_grouped(events)
        others = tuple(hit for hit in hits if hit.user_id != events[0].user_id)
        directive = self.relation_engine.directive(events[0].user_id) if self.relation_engine else ""
        decision = await self.decision_engine.decide_batch(
            SessionDecisionInput(
                session_key=key,
                events=tuple(events),
                history=tuple(history),
                memory_hits=tuple(hits) or None,
                relation_directive=directive,
            )
        )
        if decision.action != "reply" or not decision.reply:
            return decision
        segments = decision.messages()
        reply = decision.reply
        if others:
            tier = self.relation_engine.get(events[0].user_id).tier if self.relation_engine else "familiar"
            ref = SourceMemoryRef(
                recipient=RecipientRef(events[0].user_id, events[0].sender_name),
                hits=others,
                tier=tier,
                disclose_private_memory=self._config.relation.disclose_private_memory,
            )
            cleaned: list[str] = []
            for segment in segments:
                sanitized = await self.privacy.sanitize(segment, ref)
                if sanitized is None:
                    return decision  # 整条丢弃：不发送、不写历史，但保留本轮决策结果
                if sanitized.strip():
                    cleaned.append(sanitized)
            if not cleaned:
                return decision
            segments = tuple(cleaned)
            reply = "\n".join(segments)
            decision = replace(decision, reply=reply, segments=segments)
        anchor = min(events, key=lambda event: (event.timestamp, event.event_id))
        if key.startswith("group:") and len(key.split(":")) == 2:  # 共享群会话
            self._discard_extra_targets(events, anchor)
        if not await self._dispatch_segments(anchor, segments):
            return decision  # 未送达不写记忆；决策结果仍按 M0-M2 语义返回
        self.conversation_store.append_pair(
            key, "\n".join(event.content for event in events), reply
        )
        for event in events:
            self._bump_profile(event)
            await self._remember_long_term(event, reply)
        if self.relation_scorer is not None:
            self._schedule_scoring(events, reply, history)
        return decision

    def _discard_extra_targets(self, events: list[MessageEvent], anchor: MessageEvent) -> None:
        handler = self._reply_handlers.get(anchor.platform)
        adapter = getattr(handler, "__self__", None)
        discard = getattr(adapter, "discard_targets", None)
        if callable(discard):
            discard([event.event_id for event in events if event is not anchor])

    async def _recall_legacy(self, pending: list[MessageEvent]) -> list[str]:
        if self.memory is None or not pending:
            return []
        try:
            hits = await self.memory.search(
                "\n".join(event.content for event in pending),
                user_id=pending[0].user_id,
                top_k=self._config.memory.top_k,
            )
        except Exception:  # noqa: BLE001 — 检索失败不阻塞决策
            logger.exception("长期记忆检索失败，本轮跳过记忆注入")
            return []
        return [hit.text for hit in hits]

    async def _recall(self, pending: list[MessageEvent]) -> list[str]:
        return await self._recall_legacy(pending)

    async def _recall_grouped(self, events: list[MessageEvent]) -> list[MemoryHit]:
        if self.memory is None:
            return []
        query = "\n".join(event.content for event in events)
        try:
            return await self.memory.search_global(
                query,
                top_k=min(self._config.memory.top_k, 10),
                max_rows=self._config.memory.max_recall_rows,
                window_days=self._config.memory.recall_window_days,
            )
        except Exception:  # noqa: BLE001 — 全局召回失败不阻塞决策
            logger.exception("全局记忆检索失败，本轮跳过记忆注入")
            return []

    async def _dispatch_reply(self, event: MessageEvent, reply: str) -> bool:
        if self._plugins is not None:
            reply = await self._plugins.apply_reply_hooks(event, reply)
        handler = self._reply_handlers.get(event.platform)
        if handler is None:
            logger.warning("平台 %s 未注册回复处理器，回复被丢弃", event.platform)
            return False
        await handler(event, reply)
        return True

    async def _dispatch_segments(self, event: MessageEvent, segments: Sequence[str]) -> bool:
        """分段回复：段与段之间按上一段字数停顿；单条走原路径，不引入等待。"""
        if not segments:
            return False
        if len(segments) == 1:
            return await self._dispatch_reply(event, segments[0])
        return await send_segments(
            self._dispatch_reply,
            event,
            segments,
            base=self._config.reply.segment_delay,
            cap=self._config.reply.segment_delay_max,
        )

    async def deliver_reply(
        self, event: MessageEvent, reply: str, *, remember: bool = True
    ) -> bool:
        """插件指令/钩子触发的直接回复：走统一钩子与出站收口，并写入会话历史。"""
        if not await self._dispatch_reply(event, reply):
            return False
        if remember and self._config.conversation.enabled:
            self.conversation_store.append_pair(self._key_for(event), event.content, reply)
        return True

    # ---------- 兼容视图（出站与记忆写入见 AgentDeliveryMixin） ----------

    @property
    def history(self) -> list[Message]:
        """最近活跃会话快照；不是决策输入，禁止改成所有会话拼接。"""
        return self.conversation_store.active_history()

    def history_for(self, key: SessionKey) -> list[Message]:
        return self.conversation_store.get_history(key)

    def reset_memory(self) -> None:
        """清空全部分片会话，等价于旧版清空单一 _history。"""
        self.conversation_store.reset_all()

    def reset_conversation(self, key: SessionKey) -> None:
        self.conversation_store.reset(key)

    # ---------- 生命周期 ----------

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        if self.reflection is not None:
            self.reflection.start()
            logger.info(
                "反思任务已启动（间隔 %.1f 小时）", self._config.memory.reflect_interval_hours
            )
        if self.proactive is not None:
            await self.proactive.start()
        logger.info("忆梦大脑已启动（心跳间隔 %.1fs）", self._config.core.heartbeat_interval)

    async def stop(self) -> None:
        self._running = False
        # 先摘主动监听，再停反思与心跳，最后等所有后台任务静止
        if self.proactive is not None:
            await self.proactive.stop()
        if self.reflection is not None:
            await self.reflection.stop()
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
            try:
                await self._heartbeat_task
            except asyncio.CancelledError:
                pass
            self._heartbeat_task = None
        if self._bg_tasks:
            await asyncio.gather(*list(self._bg_tasks), return_exceptions=True)
            self._bg_tasks.clear()
        logger.info("忆梦大脑已停止")

    async def _heartbeat_loop(self) -> None:
        interval = self._config.core.heartbeat_interval
        while self._running:
            try:
                await self.run_once()
            except Exception:  # noqa: BLE001 — 心跳永不中断
                logger.exception("心跳轮次异常，将在下一轮恢复")
            await asyncio.sleep(interval)
