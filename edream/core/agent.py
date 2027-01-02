"""Agent Core：会话分组决策、关系/脱敏/主动钩子与统一出站收口。"""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from typing import Any

from edream.config import AppConfig
from edream.config.persona_default import migrate_persona_prompt
from edream.core.access import AccessContext, default_policy
from edream.core.agent_delivery import AgentDeliveryMixin
from edream.core.conversation import (
    LEGACY_KEY,
    ConversationStore,
    SessionKey,
    is_shared_group_key,
    parse_session_key,
    session_group_id,
    session_key_of,
    session_key_v2,
)
from edream.core.decision import Decision, DecisionEngine, SessionDecisionInput
from edream.core.event_store import EventStore
from edream.core.events import AttentionQueue, MessageEvent
from edream.core.identity import IdentityStore
from edream.core.observer import PassiveObserver
from edream.core.privacy import (
    PrivacySanitizer,
    RecipientRef,
    SourceMemoryRef,
    mask_identifiers,
)
from edream.core.proactive import ProactiveEngine, ProactiveSession
from edream.core.prompt_context import (
    build_identity_lines,
    build_scene_directive,
    format_current_time,
)
from edream.core.relation import (
    RelationEngine,
    RelationScorer,
    RelationTier,
    directive_of,
    tier_rank,
)
from edream.core.segments import send_segments
from edream.core.tool_router import ToolRouter
from edream.core.wake import evaluate, unknown_commands
from edream.emotion.engine import EmotionEngine, LLMEmotionFallback
from edream.llm import LLMProvider, Message
from edream.llm.router import LLMRouter
from edream.memory.embedder import HashingEmbedder, OpenAIEmbedder
from edream.memory.persona import PersonaStore
from edream.memory.profile import UserProfileStore
from edream.memory.reflect import ReflectionTask
from edream.memory.store import LongTermMemory, MemoryHit, same_group_hits

logger = logging.getLogger("edream.core")

ReplyHandler = Callable[[MessageEvent, str], Awaitable[None]]

# 同一会话连续处理失败的上限：确定性异常（坏画像、坏配置）每轮重试都是白烧 LLM，
# 队列满时还会顶掉别人的消息
_MAX_GROUP_FAILURES = 3
# 内存事件 id（evt-...）到持久化事件 id（ev-...）的映射上限：只用于写记忆证据
_MAX_EVENT_ID_CACHE = 4096


def _log_spawned_error(task: asyncio.Task[None]) -> None:
    """热更挂出去的后台任务：异常没人取会变成「never retrieved」，这里统一记一行。"""
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.error("热更后台任务失败: %s", error)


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
    except Exception:
        logger.exception("长期记忆初始化失败，本次运行将以无长期记忆模式运行")
        return None


def _build_identity(config: AppConfig) -> IdentityStore | None:
    """按配置构建身份存储（与记忆库共用 SQLite 文件）；失败降级为 None 不阻塞启动。"""
    try:
        return IdentityStore(db_path=config.memory.db_path)
    except Exception:
        logger.exception("身份存储初始化失败，本次运行将退回原始 user_id 归属")
        return None


def _build_event_store(config: AppConfig) -> EventStore | None:
    """按配置构建事件存储（与记忆库共用 SQLite 文件）；关闭或失败返回 None。"""
    if not config.events.persist or not config.memory.enabled:
        return None
    try:
        store = EventStore(db_path=config.memory.db_path)
    except Exception:  # 事件库初始化失败降级为不记录事件
        logger.exception("事件存储初始化失败，本次运行将不记录入站事件")
        return None
    if config.events.retention_days > 0:
        try:
            store.prune(config.events.retention_days)
        except Exception:  # noqa: BLE001 — 清理失败不影响启动
            logger.warning("事件记录清理失败: reason=event_store_error")
    return store


def _observe_configured(config: AppConfig) -> bool:
    """是否有任意群开启了被动观察（默认全关）。"""
    groups = config.conversation.groups
    return any(bool(getattr(cfg, "observe_enabled", False)) for cfg in groups.values())


def _build_observer(
    config: AppConfig, identity: IdentityStore | None = None
) -> PassiveObserver | None:
    """按配置构建群被动观察器；没开观察或初始化失败返回 None（不阻塞主流程）。"""
    if not config.memory.enabled or not _observe_configured(config):
        return None
    try:
        return PassiveObserver(
            db_path=config.memory.db_path,
            conversation=config.conversation,
            identity=identity,
        )
    except Exception:  # 观察器初始化失败降级为不观察
        logger.exception("群被动观察器初始化失败，本次运行将不记录群观察")
        return None


class AgentCore(AgentDeliveryMixin):
    def __init__(
        self,
        config: AppConfig,
        llm: LLMProvider,
        memory: LongTermMemory | None = None,
        profiles: UserProfileStore | None = None,
        persona_store: PersonaStore | None = None,
        identity: IdentityStore | None = None,
    ) -> None:
        config.validate()
        self._config = config
        self._llm = llm
        self._llm_router = llm if isinstance(llm, LLMRouter) else None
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
            segment_min_chars=config.reply.segment_min_chars,
            vision=config.llm.vision,
        )
        self.conversation_store = ConversationStore(config.core.short_term_window)
        self.conversation_store.bind_config(config.conversation)
        self._running = False
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._bg_tasks: set[asyncio.Task[None]] = set()
        self._reply_handlers: dict[str, ReplyHandler] = {}
        self._adapter_supervisor: Any | None = None
        self.runtime_control: Any | None = (
            None  # RuntimeControl：/restart 等指令或后台任务请求重启
        )
        self._group_failures: dict[SessionKey, int] = {}  # 会话键 -> 连续处理失败轮数
        self.memory = memory if memory is not None else _build_memory(config)
        self.profiles = profiles
        self.persona_store = persona_store
        # 身份库默认启用（不再跟随会话键开关）：归属键与群空间键统一由身份库解析，
        # 只有记忆关闭且未开命名空间的降级场景才不打开数据库文件
        self.identity = (
            identity
            if identity is not None
            else (
                _build_identity(config)
                if (config.memory.enabled or config.core.session_key_namespace)
                else None
            )
        )
        self._principal_cache: dict[tuple[str, str, str], str] = {}
        self._session_origins: dict[str, tuple[str, str]] = {}
        self.event_store = _build_event_store(config)
        self._event_ids: OrderedDict[str, str] = OrderedDict()
        self._observer: PassiveObserver | None = _build_observer(config, self.identity)
        self.sharing = None
        if self.memory is not None:
            from edream.memory.sharing import SharingGrantStore

            self.sharing = SharingGrantStore(config.memory.db_path)

        self.relation_engine: RelationEngine | None = None
        self.relation_scorer: RelationScorer | None = None
        if config.relation.enabled and profiles is not None:
            self.relation_engine = RelationEngine(
                config.relation, profiles, config.proactive.tiers
            )
            self.relation_scorer = RelationScorer(
                llm, config.relation, self.relation_engine
            )
        self.privacy = PrivacySanitizer(llm)
        self.proactive: ProactiveEngine | None = None
        if (
            config.proactive.enabled
            and profiles is not None
            and self.relation_engine is not None
        ):
            self.proactive = ProactiveEngine(
                config.proactive,
                self,
                self.relation_engine,
                self.memory,
                sharing=self.sharing,
            )

        if persona_store is not None:
            restored = persona_store.get()
            if restored:
                # 人格库里的旧版出厂人设（群友玩梗角色卡）也一并迁移到新默认
                migrated = migrate_persona_prompt(restored)
                self.set_persona_prompt(migrated or restored)
                if migrated and migrated != restored:
                    try:
                        persona_store.save(migrated)
                    except Exception:
                        logger.exception("旧版默认人格迁移落库失败")
        self.reflection: ReflectionTask | None = None
        if (
            config.memory.enabled
            and config.memory.reflect_interval_hours > 0
            and self.memory is not None
            and profiles is not None
        ):
            self.reflection = self._build_reflection()
        self._tts: Any | None = None
        self._tts_config: Any | None = None
        self._sticker_store_cache: Any | None = None
        self._sticker_config: Any | None = None

    # ---------- 装配 ----------

    def _build_reflection(self) -> ReflectionTask | None:
        """按当前配置构建反思任务（未启用长期记忆 / 无画像时返回 None）。"""
        if self.memory is None or self.profiles is None:
            return None
        return ReflectionTask(
            memory=self.memory,
            profiles=self.profiles,
            llm=self._llm,
            agent=self,
            persona_store=self.persona_store,
            interval=self._config.memory.reflect_interval_hours * 3600.0,
            recent_count=self._config.memory.reflect_recent_count,
        )

    def _sync_reflection(self) -> None:
        """反思周期 / 条数热更：启用时按新间隔重新计时，关闭时停掉循环。"""
        memory = self._config.memory
        if not memory.enabled or self.memory is None or self.profiles is None:
            return
        if memory.reflect_interval_hours <= 0:
            if self.reflection is not None and self.reflection.running:
                if self._running:
                    self._spawn(self.reflection.stop())
                else:
                    self.reflection.cancel()
            return
        if self.reflection is None:
            self.reflection = self._build_reflection()
            if self.reflection is not None and self._running:
                self.reflection.start()
            return
        self.reflection.configure(
            interval=memory.reflect_interval_hours * 3600.0,
            recent_count=memory.reflect_recent_count,
        )
        if self._running and not self.reflection.running:
            self.reflection.start()

    async def reflect_now(self) -> Any:
        """立即执行一次反思（WebUI 手动触发）；仅启用长期记忆与画像时可用。"""
        if (
            not self._config.memory.enabled
            or self.memory is None
            or self.profiles is None
        ):
            raise ValueError("长期记忆或用户画像未启用，无法执行反思")
        task = self.reflection or self._build_reflection()
        if task is None:
            raise ValueError("无法构建反思任务")
        # 用当前配置刷新一次，避免不重启时仍按旧条数反思
        task.configure(
            interval=self._config.memory.reflect_interval_hours * 3600.0,
            recent_count=self._config.memory.reflect_recent_count,
        )
        return await task.reflect()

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
            if self.persona_store is not None:
                # 用户在面板里改的人格要落进人格库，否则重启会被旧的进化记录覆盖回去
                try:
                    self.persona_store.save(self._config.persona.prompt)
                except Exception:
                    logger.exception("人格落库失败，重启后可能恢复为旧人格")
        if any(key.startswith("reply.") for key in keys):
            self.decision_engine.set_reply_options(
                segmented=self._config.reply.segmented,
                max_segments=self._config.reply.max_segments,
                min_chars=self._config.reply.segment_min_chars,
            )
        if any(key.startswith("core.") for key in keys):
            # 工具输出上限在装配时被快照进决策引擎，热更要重新下发
            self.decision_engine.set_tool_output_policy(
                self._filter_tool_output, self._config.core.max_tool_output_chars
            )
            if (
                "core.session_key_namespace" in keys
                and self._config.core.session_key_namespace
                and self.identity is None
            ):
                # 开关热更打开时补建身份库（原先关闭时未打开记忆库文件）
                self.identity = _build_identity(self._config)
                if self._observer is not None:
                    self._observer.set_identity(self.identity)
        if any(key.startswith("conversation.") for key in keys):
            # 已有会话的窗口在首次写入时固定，热更要按新窗口重建
            self.conversation_store.rebind(self._config.conversation)
            if self._observer is None and _observe_configured(self._config):
                # 开关热更打开时补建观察器（原先全关时未打开观察表）
                self._observer = _build_observer(self._config, self.identity)
            elif self._observer is not None:
                self._observer.set_conversation(self._config.conversation)
                self._observer.set_identity(self.identity)
                if not _observe_configured(self._config):
                    self._observer.close()
                    self._observer = None
        adapter_keys = [key for key in keys if key.startswith("adapters.")]
        if adapter_keys and self._adapter_supervisor is not None:
            self._spawn(self._adapter_supervisor.apply(adapter_keys))
        if any(key.startswith("llm.") for key in keys) and self._llm_router is not None:
            # 模型服务热切换：重建失败时路由器保持原服务不动，只记日志
            self._spawn(self.reload_llm())
        if any(key.startswith("llm.") for key in keys):
            self.decision_engine.set_vision(self._config.llm.vision)
        if any(key.startswith("emotion.") for key in keys):
            if self._config.emotion.enabled:
                fallback = (
                    LLMEmotionFallback(self._llm)
                    if self._config.emotion.llm_fallback
                    else None
                )
                self.decision_engine.set_emotion_engine(
                    EmotionEngine(self._config.emotion, fallback=fallback)
                )
            else:
                self.decision_engine.set_emotion_engine(None)
        if "relation.tier_boundaries" in keys and self.relation_engine is not None:
            self.relation_engine.set_tier_boundaries(
                self._config.relation.tier_boundaries
            )
        if any(key.startswith("search.") for key in keys) and self._plugins is not None:
            # 搜索后端开 / 关会增删 web_search 工具：重载内置搜索插件让工具表跟着变
            self._spawn(self._reload_builtin_plugin("web_search"))
        reflect_keys = {"memory.reflect_interval_hours", "memory.reflect_recent_count"}
        if reflect_keys & keys:
            self._sync_reflection()
        logger.info("运行时配置已热更: %s", ",".join(sorted(keys)))

    async def _reload_builtin_plugin(self, name: str) -> None:
        """重载指定内置插件；插件不存在或未注册时静默跳过。"""
        reload = getattr(self._plugins, "reload", None)
        if not callable(reload):
            return
        try:
            await reload(name)
        except Exception as exc:  # noqa: BLE001 — 内置插件不存在（未注册）或重载失败只记日志
            logger.info("内置插件 %s 未重载: %s", name, exc)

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
        task.add_done_callback(_log_spawned_error)

    async def reload_llm(self) -> None:
        """按当前配置热切换模型服务；构建失败时抛出，由调用方决定怎么提示。"""
        if self._llm_router is not None:
            await self._llm_router.reload(self._config.llm)

    @property
    def persona_prompt(self) -> str:
        return self._config.persona.prompt

    @property
    def persona_name(self) -> str:
        return self._config.persona.name

    def register_reply_handler(self, platform: str, handler: ReplyHandler) -> None:
        self._reply_handlers[platform] = handler

    def unregister_reply_handler(self, platform: str, *, only_if: Any = None) -> None:
        """平台接入停掉后摘掉出站通道，避免把回复发给已经停掉的 adapter。

        ``only_if``：只有当前通道就是它时才摘。启动被取消留下的孤儿实例、被踢下线的旧
        连接不能把重建后新实例的通道摘掉。
        """
        current = self._reply_handlers.get(platform)
        if only_if is not None and current != only_if:
            return
        self._reply_handlers.pop(platform, None)

    def report_adapter_failure(self, instance_id: str, reason: str) -> None:
        """运行中的平台实例自己掉了：交给托管器停掉、摘通道、记错误。"""
        supervisor = self._adapter_supervisor
        if supervisor is not None:
            supervisor.report_failure(instance_id, reason)

    def attach_adapter_supervisor(self, supervisor: Any) -> None:
        """接入平台托管：adapters.* 热更后由它按平台启停 / 重建。"""
        self._adapter_supervisor = supervisor

    def attach_plugin_manager(self, manager: Any) -> None:
        """接入插件管理器：工具进决策引擎，指令与钩子由心跳路径驱动。"""
        self._plugins = manager
        self.decision_engine.set_llm_request_hook(
            getattr(manager, "run_llm_request_hooks", None)
        )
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
        cfg = self._config.conversation
        kind = event.platform_type or event.platform
        origin = (kind, event.platform)
        key = session_key_of(event, cfg)
        # 旧格式只归首个来源使用，同号的其他平台或实例另开会话。
        if (
            not self._config.core.session_key_namespace or key == LEGACY_KEY
        ) and self._session_origins.setdefault(key, origin) == origin:
            return key
        if key == LEGACY_KEY:
            return f"legacy:{kind}:{event.platform}"
        from dataclasses import replace

        return session_key_v2(replace(event, platform_type=kind), cfg)

    def _principal_of(self, event: MessageEvent, *, platform_type: str = "") -> str:
        """事件对应的 principal：先查缓存，未命中按 (平台类型, 实例, 账号) 建 binding。

        有身份库但解析失败时返回空串（失败关闭），不再退回原始 user_id 混用。
        """
        if self.identity is None:
            if self._config.memory.enabled or self._config.core.session_key_namespace:
                return ""
            return event.user_id
        kind_hint = event.platform_type or platform_type
        kind = (kind_hint or event.platform or "").strip()
        cache_key = (kind, event.platform, event.user_id)
        cached = self._principal_cache.get(cache_key)
        if cached:
            return cached
        try:
            binding = self.identity.get_or_create_binding(
                event.platform, kind_hint, event.user_id
            )
        except Exception:  # noqa: BLE001 — 身份解析失败关闭相关路径，不退回原始 user_id
            logger.warning("身份解析失败，相关路径已关闭: reason=identity_error")
            return ""
        self._principal_cache[cache_key] = binding.principal_id
        return binding.principal_id

    def _owner_of(self, event: MessageEvent, *, platform_type: str = "") -> str:
        """画像 / 关系 / 记忆的归属键：始终走身份库（无身份库的降级场景才用原始 user_id）。"""
        return self._principal_of(event, platform_type=platform_type)

    def _space_key_for(self, event: MessageEvent, group_id: str = "") -> str:
        """群事件的内部空间键；身份库解析失败 / 空间不可确认时返回空串（失败关闭）。"""
        gid = str(group_id or event.group_id or "").strip()
        if not gid:
            return ""
        identity = self.identity
        if identity is None:
            return (
                ""
                if self._config.memory.enabled
                or self._config.core.session_key_namespace
                else gid
            )
        try:
            space = identity.get_or_create_space(
                event.platform, event.platform_type or event.platform, gid
            )
        except Exception:  # noqa: BLE001 — 空间无法确认时关闭相关路径
            logger.warning("群空间解析失败，相关路径已关闭: reason=space_error")
            return ""
        return str(space.space_id or "")

    # ---------- 入站 ----------

    def _record_event(self, event: MessageEvent) -> bool:
        """写入事件表；重复事件返回 False。事件库异常降级为不记录但照常投递。"""
        store = self.event_store
        if store is None:
            return True
        owner = self._owner_of(event)
        if not owner:
            # 身份解析失败：不写入带原始 user_id 的事件，避免跨平台混用
            logger.warning("事件记录跳过: reason=owner_unresolved")
            return True
        space_id = ""
        if event.chat_type == "group" or event.group_id:
            space_id = self._space_key_for(event)
            if not space_id:
                logger.warning("事件记录跳过: reason=space_unresolved")
                return True
        try:
            event_id = store.record(
                event,
                principal_id=owner,
                space_id=space_id,
            )
        except Exception:  # noqa: BLE001 — 事件记录失败不阻断入站
            logger.warning("事件记录失败: reason=event_store_error")
            return True
        if event_id is None:
            logger.info("重复入站事件已丢弃: reason=event_dedup")
            return False
        self._event_ids[event.event_id] = event_id
        while len(self._event_ids) > _MAX_EVENT_ID_CACHE:
            self._event_ids.popitem(last=False)
        return True

    def _persisted_event_id(self, event: MessageEvent) -> str | None:
        """内存事件 id（evt-...）对应的持久化事件 id（ev-...）；未记录时为 None。"""
        return self._event_ids.get(event.event_id)

    def _evidence_ids(self, event: MessageEvent) -> list[str]:
        """写记忆证据链用的事件 id 列表；事件未落盘时为空（不伪造来源）。"""
        event_id = self._event_ids.get(event.event_id)
        return [event_id] if event_id else []

    def _mark_event(self, event: MessageEvent, status: str) -> None:
        """回写事件处理状态；状态更新失败只记原因，不阻断主链路。"""
        store = self.event_store
        event_id = self._event_ids.get(event.event_id)
        if store is None or not event_id:
            return
        try:
            store.mark_processed(event_id, status)
        except Exception:  # noqa: BLE001 — 状态回写失败不阻断主链路
            logger.warning("事件状态更新失败: reason=event_store_error")

    def _mark_dropped(
        self, before: Sequence[MessageEvent], after: Sequence[MessageEvent]
    ) -> None:
        """插件接管并丢弃的事件记为 skipped。"""
        kept = {event.event_id for event in after}
        for event in before:
            if event.event_id not in kept:
                self._mark_event(event, "skipped")

    def submit(self, event: MessageEvent) -> None:
        """唯一入站收口：先记事件去重，再刷新静默状态并放入注意力队列。"""
        if not self._record_event(event):
            self._release_target(event)
            return
        key = self._key_for(event)
        owner = self._owner_of(event)
        self._remember_identity(event)
        if self.proactive is not None and owner:
            chat_type = event.chat_type or ("group" if event.group_id else "private")
            self.proactive.register_session(
                ProactiveSession(
                    key, event.platform, chat_type, event.group_id, event.user_id, owner
                )
            )
            self.proactive.note_inbound(key, event.timestamp)
        self.queue.submit(event)

    # ---------- 决策 ----------

    async def run_once(self) -> Decision | None:
        """单次心跳：兼容模式走旧广播；否则一次 drain 后按会话分组决策。

        单个会话处理失败只影响它自己：异常记日志、该会话的消息放回队列，
        其余会话照常处理（批次已经 drain 出队，不隔离就会整批静默丢失）。
        """
        if not self._config.conversation.enabled:
            return await self._run_legacy()
        batch = self.queue.drain(limit=self._config.core.decision_batch_size)
        if not batch:
            return None
        batch = self._absorb_asleep(batch)
        if not batch:
            return Decision(action="silence", reason="没有消息唤醒忆梦")
        if self._plugins is not None:
            kept = await self._plugins.filter_inbound(batch)
            self._mark_dropped(batch, kept)
            batch = kept
            if not batch:
                return Decision(action="silence", reason="消息已由插件处理")
        batch = self._drop_stray_commands(batch)
        if not batch:
            return Decision(action="silence", reason="只有没登记的指令，本轮不处理")
        groups: dict[SessionKey, list[MessageEvent]] = {}
        for event in batch:
            groups.setdefault(self._key_for(event), []).append(event)
        first: Decision | None = None
        scored_users: set[str] = set()
        for key, events in groups.items():
            try:
                decision = await self._run_group(key, events, scored_users)
            except Exception:
                count = self._group_failures.get(key, 0) + 1
                if count >= _MAX_GROUP_FAILURES:
                    # 确定性异常（坏画像、坏配置）每轮重试都是白烧 LLM，队列满时还会顶掉别人
                    self._group_failures.pop(key, None)
                    logger.error(
                        "会话 %s 连续 %d 轮处理失败，丢弃本批 %d 条消息",
                        key,
                        count,
                        len(events),
                    )
                    for event in events:
                        self._release_target(event)
                        self._mark_event(event, "failed")
                    continue
                self._group_failures[key] = count
                logger.exception("会话 %s 本轮处理失败，消息已放回队列", key)
                for event in events:
                    self.queue.submit(event)
                continue
            self._group_failures.pop(key, None)
            if first is None and decision.action != "silence":
                first = decision
        return first or Decision(action="silence", reason="所有会话本轮沉默")

    async def run_for_event(self, event: MessageEvent) -> Decision:
        """直接处理单条事件（不进注意力队列）。

        WebUI 对话用：与心跳抢队列会拿到别的会话的决策（跨会话串线），
        自己处理这一条则结果确定。指令与钩子照常先跑。
        """
        key = self._key_for(event)
        if not self._record_event(event):
            self._release_target(event)
            return Decision(action="silence", reason="重复事件")
        owner = self._owner_of(event)
        self._remember_identity(event)
        if self.proactive is not None and owner:
            chat_type = event.chat_type or ("group" if event.group_id else "private")
            self.proactive.register_session(
                ProactiveSession(
                    key, event.platform, chat_type, event.group_id, event.user_id, owner
                )
            )
            self.proactive.note_inbound(key, event.timestamp)
        events = [event]
        if not self._absorb_asleep(events):
            return Decision(action="silence", reason="这条消息没有唤醒忆梦")
        if self._plugins is not None:
            remaining = list(await self._plugins.filter_inbound(events))
            self._mark_dropped(events, remaining)
            if not remaining:
                return Decision(action="silence", reason="消息已由插件处理")
            events = remaining
        events = self._drop_stray_commands(events)
        if not events:
            return Decision(action="silence", reason="这条没登记的指令不交给模型")
        return await self._run_group(key, events, set())

    def _drop_stray_commands(self, events: list[MessageEvent]) -> list[MessageEvent]:
        """没登记的 ``/指令``（@ 的不是忆梦）不交给模型：直接放掉，不回复。

        群里给别的机器人 / 群友发的 ``/指令`` 交给模型只会编出错误内容（用户实际
        遇到的是假抽卡结果）。已登记但过滤器不匹配的指令（AstrBot 平台 / 权限谓词）
        不算「没登记」，照旧交给模型，避免把消息静默吞掉。
        """
        strays = unknown_commands(events, self._config.wake)
        if not strays:
            return events
        strays = [
            event
            for event in strays
            if self._plugins is None or self._plugins.match_command(event) is None
        ]
        if not strays:
            return events
        stray_ids = {event.event_id for event in strays}
        for event in strays:
            logger.info("未登记的指令，本轮不交给模型: reason=unknown_command")
            self._release_target(event)
            self._mark_event(event, "skipped")
        return [event for event in events if event.event_id not in stray_ids]

    def _absorb_asleep(self, events: list[MessageEvent]) -> list[MessageEvent]:
        """唤醒门控：没叫到忆梦的消息只进短期上下文，返回被唤醒的消息（保持原顺序）。

        未唤醒的消息不触发模型决策、不写长期记忆、不动关系分，只作为前情留在会话窗口里。
        """
        woken: list[MessageEvent] = []
        for event in events:
            if evaluate(event, self._config.wake).woken:
                woken.append(event)
                continue
            # 入队时（AgentCore.submit）已校验过会话键，这里不会失败
            self.conversation_store.append(
                self._key_for(event), {"role": "user", "content": event.describe()}
            )
            self._observe_asleep(event)
            self._release_target(event)
            self._mark_event(event, "skipped")
        return woken

    def _observe_asleep(self, event: MessageEvent) -> None:
        """群聊被动观察：只记录短期观察 / 待审核候选，不触发决策也不调模型。

        默认关闭；观察器未启用或异常时静默跳过，不改动唤醒与回复判定。
        """
        observer = self._observer
        if observer is None:
            return
        try:
            owner = self._owner_of(event)
            if not owner:
                return
            observation = observer.observe(
                event,
                principal_id=owner,
                event_id=self._persisted_event_id(event) or "",
            )
            if observation is not None:
                observer.propose(event, observation)
        except Exception:  # noqa: BLE001 — 观察失败只记原因，不阻断主流程
            logger.warning("群观察记录失败: reason=observe_error")

    def set_group_observe(
        self,
        group_id: str,
        principal_id: str,
        enabled: bool,
        *,
        platform: str = "",
        platform_type: str = "",
    ) -> bool:
        """群成员 /observe on|off：0.7.3 先按观察白名单近似管理员，无权限返回 False。"""
        observer = self._observer
        if observer is None or not group_id:
            return False
        if enabled:
            return observer.set_group_on(
                group_id, principal_id, platform=platform, platform_type=platform_type
            )
        return observer.set_group_off(
            group_id, principal_id, platform=platform, platform_type=platform_type
        )

    async def drain_observations(self) -> dict[str, int]:
        """审核待处理记忆候选：通过 0.7.2 访问策略的才写长期记忆。"""
        observer = self._observer
        if observer is None or self.memory is None:
            return {"accepted": 0, "rejected": 0}
        try:
            result = await observer.drain_candidates(self.memory)
            observer.prune_expired()
        except Exception:  # noqa: BLE001 — 候选审核失败下轮再试
            logger.warning("记忆候选审核失败: reason=candidate_review_error")
            return {"accepted": 0, "rejected": 0}
        if result["accepted"] or result["rejected"]:
            logger.info(
                "记忆候选审核完成: accepted=%d rejected=%d",
                result["accepted"],
                result["rejected"],
            )
        return result

    def _remember_identity(self, event: MessageEvent) -> None:
        """把平台给的昵称 / 头像记进用户画像（只在有变化时写盘）。"""
        if self.profiles is None:
            return
        if not event.sender_name and not event.avatar:
            return
        try:
            owner = self._owner_of(event)
            if owner:
                self.profiles.remember_identity(
                    owner, nickname=event.sender_name, avatar=event.avatar
                )
        except Exception:  # noqa: BLE001 — 身份写入失败只记原因，不记昵称 / 头像
            logger.warning("用户身份写入失败: reason=profile_write_error")

    def _prompt_directives(self, events: Sequence[MessageEvent]) -> tuple[str, ...]:
        """本轮 system 段的额外指引：时间、对话对象昵称 / 头像、私聊 / 群聊场景人设。"""
        persona = self._config.persona
        directives: list[str] = []
        if persona.show_time:
            try:
                directives.append(format_current_time(persona.timezone))
            except Exception:  # noqa: BLE001 — 时区异常只跳过时间注入
                logger.warning("当前时间注入失败: 时区配置不可用")
        speakers: list[tuple[str, str, str]] = []
        for event in events:
            nickname = event.sender_name
            avatar = event.avatar
            if self.profiles is not None:
                try:
                    profile = self.profiles.get(self._owner_of(event))
                except Exception:  # noqa: BLE001 — 画像读取失败时退回事件自带身份
                    profile = {}
                nickname = nickname or str(profile.get("nickname") or "")
                avatar = avatar or str(profile.get("avatar") or "")
            speakers.append((event.user_id, nickname, avatar))
        directives.extend(build_identity_lines(speakers))
        chat_type = (
            "group"
            if any(event.chat_type == "group" or event.group_id for event in events)
            else "private"
        )
        scene = build_scene_directive(
            chat_type, persona.private_prompt, persona.group_prompt
        )
        if scene:
            directives.append(scene)
        return tuple(directives)

    async def _run_legacy(self) -> Decision | None:
        """conversation.enabled=False：旧行为原样保留，本分支不跑关系与主动。"""
        batch_size = self._config.core.decision_batch_size
        pending = self.queue.drain(limit=batch_size)
        if not pending:
            return None
        remaining = self._absorb_asleep(pending)
        if not remaining:
            return None
        if self._plugins is not None:
            filtered = list(await self._plugins.filter_inbound(remaining))
            self._mark_dropped(remaining, filtered)
            remaining = filtered
            if not remaining:
                return Decision(action="silence", reason="消息已由插件处理")
        remaining = self._drop_stray_commands(remaining)
        if not remaining:
            return Decision(action="silence", reason="只有没登记的指令，本轮不处理")
        groups: dict[str, list[MessageEvent]] = {}
        for event in remaining:
            groups.setdefault(self._key_for(event), []).append(event)
        decision = None
        for key, batch in groups.items():
            decision = await self._legacy_batch(key, batch, batch_size)
        return decision

    async def _legacy_batch(
        self, key: str, remaining: list[MessageEvent], batch_size: int
    ) -> Decision | None:
        history = self.conversation_store.get_history(key)
        memory_context = await self._recall_legacy(remaining)
        staged = AttentionQueue(maxsize=max(1, len(remaining)))
        for event in remaining:
            staged.submit(event)
        decision, events = await self.decision_engine.decide(
            queue=staged,
            history=history,
            batch_size=batch_size,
            memory_context=memory_context or None,
            extra_directives=self._prompt_directives(remaining),
        )
        if decision.action == "reply" and decision.reply and events:
            for event in events:
                delivered = await self._dispatch_segments(event, decision.messages())
                self._release_target(event)
                if delivered:
                    self.conversation_store.append_pair(
                        key, event.content, decision.reply
                    )
                    await self._remember_user_message(event)
                    await self._remember_reply(event, decision.reply)
        for event in remaining:
            self._mark_event(event, "processed")
        return decision if events else None

    async def _run_group(
        self,
        key: SessionKey,
        events: list[MessageEvent],
        scored_users: set[str] | None = None,
    ) -> Decision:
        # 决策异常时保留出站目标，供队列重试。
        decision = await self._decide_group(key, events, scored_users)
        # 无论走哪条出口（沉默、脱敏丢弃、未送达）都要清掉这一轮全部事件的出站目标，
        # 否则官方平台的 msg_id 会一直滞留到目标表上限
        for event in events:
            self._release_target(event)
            self._mark_event(event, "processed")
        return decision

    async def _decide_group(
        self,
        key: SessionKey,
        events: list[MessageEvent],
        scored_users: set[str] | None = None,
    ) -> Decision:
        history = self.conversation_store.get_history(key)
        hits = await self._recall_grouped(events, key)
        owner = self._owner_of(events[0])
        others = tuple(hit for hit in hits if hit.user_id != owner)
        tier = self._disclosure_tier(key, events)
        directive = directive_of(tier) if self.relation_engine else ""
        decision = await self.decision_engine.decide_batch(
            SessionDecisionInput(
                session_key=key,
                events=tuple(events),
                history=tuple(history),
                memory_hits=tuple(hits) or None,
                relation_directive=directive,
                extra_directives=self._prompt_directives(events),
                owner_id=owner,
            )
        )
        if decision.action != "reply" or not decision.reply:
            return decision
        segments = decision.messages()
        reply = decision.reply
        if others:
            ref = SourceMemoryRef(
                recipient=RecipientRef(owner, events[0].sender_name),
                hits=others,
                tier=tier,
                disclose_private_memory=self._config.relation.disclose_private_memory,
            )
            cleaned: list[str] = []
            for segment in segments:
                sanitized = await self.privacy.sanitize(segment, ref)
                if sanitized is None:
                    # 整条丢弃：不发送、不写历史，返回值也不能带原文（WebUI 会直接回显）
                    logger.info("脱敏层整条丢弃: reason=privacy_drop")
                    return replace(
                        decision,
                        action="silence",
                        reply=None,
                        segments=(),
                        reason="脱敏丢弃",
                    )
                if sanitized.strip():
                    cleaned.append(sanitized)
            if not cleaned:
                return replace(
                    decision,
                    action="silence",
                    reply=None,
                    segments=(),
                    reason="脱敏丢弃",
                )
            segments = tuple(cleaned)
            reply = "\n".join(segments)
            decision = replace(decision, reply=reply, segments=segments)
        anchor = min(events, key=lambda event: (event.timestamp, event.event_id))
        delivered = await self._dispatch_segments(anchor, segments)
        self._release_target(anchor)
        if not delivered:
            return decision  # 未送达不写记忆；决策结果仍按 M0-M2 语义返回
        self.conversation_store.append_pair(
            key,
            "\n".join(event.content or event.media_placeholders() for event in events),
            reply,
        )
        for event in events:
            self._bump_profile(event)
            await self._remember_user_message(event)
        await self._remember_reply(anchor, reply)
        if self.relation_scorer is not None:
            self._schedule_scoring(events, reply, history, scored_users)
        return decision

    def _disclosure_tier(
        self, key: SessionKey, events: list[MessageEvent]
    ) -> RelationTier:
        """本轮披露尺度：共享群会话取所有发言者里最低的档位。

        否则挚友先发言就能让同批里的陌生人拿到 bestie 级指令。
        """
        if self.relation_engine is None:
            return "familiar"
        speakers = {self._owner_of(event) for event in events}
        shared_group = is_shared_group_key(key)
        if shared_group and len(speakers) > 1:
            return min(
                (self.relation_engine.get(owner).tier for owner in speakers),
                key=tier_rank,
            )
        return self.relation_engine.get(self._owner_of(events[0])).tier

    def _release_target(self, event: MessageEvent) -> None:
        """出站完成（含分段全部发完）后清掉这条事件的回复目标，避免目标表无限增长。"""
        handler = self._reply_handlers.get(event.platform)
        adapter = getattr(handler, "__self__", None)
        discard = getattr(adapter, "discard_targets", None)
        if callable(discard):
            discard([event.event_id])

    def _access_context_for(
        self,
        events: Sequence[MessageEvent],
        key: SessionKey,
        *,
        purpose: str = "reply",
    ) -> AccessContext:
        """构造本轮记忆访问上下文：谁在问、在哪个空间、面向谁、为什么。

        归属与空间按身份库解析，与会话键格式无关。
        群受众仅列本轮其他发言人，不代表完整成员名单。
        私聊：space_type 为 private、space_id 为空，只允许访问自己的个人记忆。
        """
        first = events[0] if events else None
        requester = self._owner_of(first) if first is not None else ""
        in_group = (
            bool(first and (first.group_id or first.chat_type == "group"))
            or parse_session_key(key)[0] == "group"
        )
        group_id = session_group_id(key)
        if in_group and not group_id:
            group_id = (first.group_id if first is not None else "") or ""
        if in_group:
            # 群空间统一用内部空间键；解析失败（空串）时 requester 置空，策略侧失败关闭
            space_id = self._space_key_for(first, group_id) if first is not None else ""
            if not space_id:
                logger.warning(
                    "群访问上下文空间不可确认，本轮拒绝记忆检索: reason=space_unresolved"
                )
                return AccessContext(
                    requester_principal_id="",
                    space_id="",
                    space_type="group",
                    audience_principal_ids=(),
                    purpose=purpose,
                    now=time.time(),
                    audience_complete=False,
                )
            audience = tuple(
                dict.fromkeys(
                    owner
                    for owner in (self._owner_of(event) for event in events)
                    if owner and owner != requester
                )
            )
            return AccessContext(
                requester_principal_id=requester,
                space_id=space_id,
                space_type="group",
                audience_principal_ids=audience,
                purpose=purpose,
                now=time.time(),
                audience_complete=False,
            )
        return AccessContext(
            requester_principal_id=requester,
            space_id="",
            space_type="private",
            purpose=purpose,
            now=time.time(),
        )

    async def _recall_legacy(self, pending: list[MessageEvent]) -> list[str]:
        if self.memory is None or not pending:
            return []
        owner = self._owner_of(pending[0])
        query = "\n".join(event.content for event in pending)
        first = pending[0]
        in_group = first.chat_type == "group" and bool(first.group_id)
        key = self._key_for(first)
        ctx = self._access_context_for(pending, key, purpose="reply")
        if not ctx.requester_principal_id:
            return []
        try:
            if self._config.memory.prefilter:
                hits = await self.memory.search_scoped(
                    ctx,
                    query,
                    limit=self._config.memory.top_k,
                    window_days=self._config.memory.recall_window_days,
                    top_k_scan=self._config.memory.max_recall_rows,
                )
            else:
                hits = await self.memory.search(
                    query, user_id=owner, top_k=self._config.memory.top_k
                )
                # prefilter=False 只放开打分前的过滤，跨用户召回永远不允许：
                # 私聊只看 requester 自己的记忆，群里只看本群产生的记忆（内部空间键）
                if in_group:
                    space_id = self._space_key_for(first)
                    hits = same_group_hits(hits, space_id) if space_id else []
                else:
                    hits = [
                        hit
                        for hit in hits
                        if hit.scope_type == "shared" or hit.user_id == owner
                    ]
            if self.sharing is not None:
                ctx = replace(
                    ctx,
                    authorized_shared_memory_ids=self.sharing.authorized_ids(hits, ctx),
                )
            hits, _denied = default_policy.filter_context(hits, ctx)
            if self.sharing is not None:
                hits = self.sharing.filter_hits(hits, ctx)
        except Exception:
            logger.exception("长期记忆检索失败，本轮跳过记忆注入")
            return []
        return [hit.text for hit in hits]

    async def _recall_grouped(
        self, events: list[MessageEvent], key: SessionKey
    ) -> list[MemoryHit]:
        if self.memory is None or not events:
            return []
        query = "\n".join(event.content for event in events)
        limit = min(self._config.memory.top_k, 10)
        in_group = parse_session_key(key)[0] == "group"
        ctx = self._access_context_for(events, key, purpose="reply")
        if not ctx.requester_principal_id:
            return []
        try:
            if self._config.memory.prefilter:
                hits = await self.memory.search_scoped(
                    ctx,
                    query,
                    limit=limit,
                    window_days=self._config.memory.recall_window_days,
                    top_k_scan=self._config.memory.max_recall_rows,
                )
            else:
                # 回退旧路径：完整扫描 + 应用层筛，但跨用户 / 跨群泄露的口子不再放开
                hits = await self.memory.search_global(
                    query,
                    top_k=limit * 5 if in_group else limit,
                    max_rows=self._config.memory.max_recall_rows,
                    window_days=self._config.memory.recall_window_days,
                )
                if in_group:
                    # 群过滤统一用内部空间键；空间不可确认时不返回任何群记忆
                    hits = same_group_hits(hits, ctx.space_id) if ctx.space_id else []
                else:
                    hits = [
                        hit
                        for hit in hits
                        if hit.scope_type == "shared"
                        or hit.user_id == ctx.requester_principal_id
                    ]
            if self.sharing is not None:
                ctx = replace(
                    ctx,
                    authorized_shared_memory_ids=self.sharing.authorized_ids(hits, ctx),
                )
            hits, _denied = default_policy.filter_context(hits, ctx)
            if self.sharing is not None:
                hits = self.sharing.filter_hits(hits, ctx)
        except Exception:
            logger.exception("全局记忆检索失败，本轮跳过记忆注入")
            return []
        return hits[:limit]

    async def _dispatch_reply(self, event: MessageEvent, reply: str) -> bool:
        if self._plugins is not None:
            reply = await self._plugins.apply_reply_hooks(event, reply)
        handler = self._reply_handlers.get(event.platform)
        if handler is None:
            logger.warning("平台 %s 未注册回复处理器，回复被丢弃", event.platform)
            return False
        try:
            await handler(event, reply)
        except Exception:
            logger.exception("平台 %s 出站失败，回复未送达", event.platform)
            return False
        return True

    async def _dispatch_segments(
        self, event: MessageEvent, segments: Sequence[str]
    ) -> bool:
        """分段回复：段与段之间按上一段字数停顿；单条走原路径，不引入等待。"""
        if not segments:
            return False
        if await self._try_voice(event, segments):
            return True
        texts, sticker = self._prepare_stickers(event, segments)
        if len(texts) == 1:
            delivered = await self._dispatch_reply(event, texts[0])
        else:
            delivered = await send_segments(
                self._dispatch_reply,
                event,
                texts,
                base=self._config.reply.segment_delay,
                cap=self._config.reply.segment_delay_max,
            )
        if delivered and sticker is not None:
            await self._send_sticker(event, sticker)
        return delivered

    def _sticker_store(self) -> Any | None:
        stickers = self._config.stickers
        if not stickers.enabled:
            return None
        from edream.stickers import StickerStore

        if self._sticker_store_cache is None or self._sticker_config != stickers:
            self._sticker_store_cache = StickerStore(stickers)
            self._sticker_config = copy.copy(stickers)
        return self._sticker_store_cache

    def _prepare_stickers(
        self, event: MessageEvent, segments: Sequence[str]
    ) -> tuple[list[str], dict | None]:
        """剥掉回复里的 [表情:名字] 占位，并挑一张要附带的表情（没有就 None）。"""
        from edream.stickers import choose_sticker, strip_marks

        texts = [strip_marks(part) for part in segments if part]
        texts = [part for part in texts if part.strip()]
        if not texts:
            texts = [part for part in segments if part]
        store = self._sticker_store()
        if store is None:
            return texts, None
        chosen = choose_sticker(store, "\n".join(segments))
        if chosen is None and self._config.stickers.auto_probability > 0:
            import random

            if random.random() < self._config.stickers.auto_probability:
                chosen = store.random_pick()
        return texts, chosen

    async def _send_sticker(self, event: MessageEvent, sticker: dict) -> bool:
        """附带表情：适配器支持发图就发，否则静默跳过（文字照常送达）。"""
        handler = self._reply_handlers.get(event.platform)
        adapter = getattr(handler, "__self__", None)
        send_sticker = getattr(adapter, "send_sticker", None)
        if not callable(send_sticker):
            return False
        try:
            return bool(await send_sticker(event, sticker.get("path", "")))
        except Exception as exc:  # noqa: BLE001 — 表情发送失败不影响文字送达
            logger.warning("表情发送失败: %s", type(exc).__name__)
            return False

    def _tts_client(self) -> Any | None:
        """按当前配置构建 TTS 客户端（关闭时返回 None）。"""
        tts = self._config.tts
        if not tts.enabled:
            return None
        from edream.tts import TtsClient

        if self._tts is None or self._tts_config != tts:
            self._tts = TtsClient(tts)
            self._tts_config = copy.copy(tts)
        return self._tts

    async def _try_voice(self, event: MessageEvent, segments: Sequence[str]) -> bool:
        """TTS 语音发送：条件满足且平台支持时用语音代替文本；任何失败都降级为文本。"""
        from edream.tts import TtsError, should_synthesize

        config = self._config.tts
        if not should_synthesize(config):
            return False
        handler = self._reply_handlers.get(event.platform)
        adapter = getattr(handler, "__self__", None)
        send_voice = getattr(adapter, "send_voice", None)
        if not callable(send_voice):
            return False
        from edream.stickers import strip_marks

        text = " ".join(strip_marks(part) for part in segments if part).strip()
        if not text:
            return False
        client = self._tts_client()
        if client is None:
            return False
        try:
            audio, fmt = await client.synthesize(text)
            sent = await send_voice(event, audio, fmt)
        except TtsError as exc:
            logger.warning("语音合成失败，降级为文本：%s", exc)
            return False
        except Exception as exc:  # noqa: BLE001 — 语音链路异常一律降级文本
            logger.warning("语音发送失败，降级为文本：%s", type(exc).__name__)
            return False
        return bool(sent)

    async def deliver_reply(
        self, event: MessageEvent, reply: str, *, remember: bool = True
    ) -> bool:
        """插件指令/钩子触发的直接回复：走统一钩子与出站收口，并写入会话历史。"""
        delivered = await self._dispatch_reply(event, reply)
        self._release_target(event)
        if not delivered:
            return False
        if remember and self._config.conversation.enabled:
            self.conversation_store.append_pair(
                self._key_for(event), event.content, reply
            )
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
                "反思任务已启动（间隔 %.1f 小时）",
                self._config.memory.reflect_interval_hours,
            )
        if self.proactive is not None:
            await self.proactive.start()
        logger.info(
            "忆梦大脑已启动（心跳间隔 %.1fs）", self._config.core.heartbeat_interval
        )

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
        if self._tts is not None:
            try:
                await self._tts.close()
            except Exception:  # noqa: BLE001 — 关闭 TTS 连接失败不影响停机
                logger.warning("关闭 TTS 连接失败")
            self._tts = None
            self._tts_config = None
        if self.sharing is not None:
            self.sharing.close()
            self.sharing = None
        if self.event_store is not None:
            try:
                self.event_store.close()
            except Exception:  # noqa: BLE001 — 关闭事件库失败不影响停机
                logger.warning("关闭事件库失败")
            self.event_store = None
        if self._observer is not None:
            try:
                self._observer.close()
            except Exception:  # noqa: BLE001 — 关闭观察器失败不影响停机
                logger.warning("关闭群观察器失败")
            self._observer = None
        logger.info("忆梦大脑已停止")

    async def _heartbeat_loop(self) -> None:
        interval = self._config.core.heartbeat_interval
        while self._running:
            try:
                await self.run_once()
            except Exception:
                logger.exception("心跳轮次异常，将在下一轮恢复")
            # 观察候选审核：独立于回复路径，没开观察时是空操作
            try:
                await self.drain_observations()
            except Exception:  # noqa: BLE001 — 审核异常不影响心跳
                logger.warning("观察候选审核异常: reason=observe_review_error")
            await asyncio.sleep(interval)
