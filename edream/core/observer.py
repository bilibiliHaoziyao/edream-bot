"""群聊被动观察器：把「听见」和「开口」彻底拆开（0.7.3）。

- 观察只写 ``group_observations``：短期、可过期、会清理，**不是**长期记忆；
- 候选只写 ``memory_candidates``（pending）：要经过 0.7.2 的访问策略审核，
  审核通过才会写进 ``memory_records``；
- 默认全关：``observe_enabled=False`` 时 ``observe`` 直接返回 None，行为与旧版一致；
- 不调用模型：观察摘要与候选都是规则抽取，不会触发任何 LLM 请求。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from edream.config.m3 import GroupConversationConfig
from edream.core.access import (
    AccessContext,
    MemoryRecordView,
    PolicyDecision,
    PolicyService,
    default_policy,
)
from edream.core.events import one_line
from edream.memory.migrations import run_migrations

logger = logging.getLogger("edream.core.observer")

if TYPE_CHECKING:  # 避免 core -> memory -> core 的运行时循环导入
    from edream.core.events import MessageEvent

# 默认敏感词：命中即拒绝观察（不进观察表、不进候选）
DEFAULT_SENSITIVE_WORDS: tuple[str, ...] = (
    "身份证",
    "银行卡",
    "密码",
    "验证码",
    "住址",
    "家庭地址",
    "手机号",
    "护照号",
)
# 长数字串 / 邮箱等默认按敏感拒绝
_SENSITIVE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<!\d)\d{11}(?!\d)"),
    re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
)
# 观察单条内容上限：超长直接拒绝，不截断入库
MAX_OBSERVATION_CHARS: int = 500
# 摘要最多保留的字符数（进 obs.summary，可解释但不存原文长文）
SUMMARY_MAX_CHARS: int = 120
# 同一群两次候选之间的最小间隔：默认 5 分钟最多 1 条
PROPOSE_INTERVAL_SECONDS: float = 300.0
# 显式「记住」类句式：命中即生成候选
_REMEMBER_HINTS: tuple[str, ...] = ("记住", "记一下", "记下来", "帮我记")
# 第一人称事实句：只说「我」自己的事才能记到发言者名下
_FACT_RE = re.compile(
    r"我(?:叫|是|住在|来自|喜欢|爱吃|爱喝|讨厌|不喜欢|的\S{1,8}(?:是|叫|在))"
)
# 第三人称事实句：说的不是发言者自己，无法确认主体归属，不自动生成候选
_THIRD_PARTY_FACT_RE = re.compile(
    r"(?:他|她|@\S{1,20})(?:叫|是|喜欢|住在|来自|爱吃|爱喝|讨厌|不喜欢)"
)


def _clean(text: str) -> str:
    """压成单行并去掉首尾空白：观察摘要与候选内容都只存一行。"""
    return one_line(text or "").strip()


def is_sensitive(content: str, extra_words: tuple[str, ...] = ()) -> bool:
    """是否命中敏感规则：默认词表 + 配置追加词 + 号码 / 邮箱模式。"""
    text = content or ""
    for word in (*DEFAULT_SENSITIVE_WORDS, *extra_words):
        if word and word in text:
            return True
    return any(pattern.search(text) for pattern in _SENSITIVE_PATTERNS)


@dataclass(frozen=True)
class Observation:
    """一条短期观察记录（可过期，非长期记忆）。"""

    obs_id: str
    space_id: str
    event_id: str
    principal_id: str
    content_hash: str
    summary: str
    observed_at: float
    expires_at: float
    status: str = "buffered"


@dataclass(frozen=True)
class MemoryCandidate:
    """一条待审核的记忆候选：默认 pending，审核通过才写 memory_records。"""

    cand_id: str
    obs_id: str
    target_principal_id: str
    content: str
    candidate_type: str = "fact"
    epistemic_status: str = "INFERRED"
    score: float = 0.0
    status: str = "pending"
    created_at: float = 0.0


def _str_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(str(item) for item in value if isinstance(item, str) and item)


@dataclass(frozen=True)
class GroupObservationPolicy:
    """单个群的观察准入：由 GroupConversationConfig + space 的 policy_id 决定。

    ``mode``：``all`` 默认允许（除拒绝名单） / ``allowlist`` 仅白名单 /
    ``denylist`` 拒绝名单 / ``off`` 关闭。``space_policy_id`` 命中
    ``space_policies`` 时按对应规则覆盖。
    """

    observe_enabled: bool = False
    mode: str = "all"
    allow_principals: tuple[str, ...] = ()
    deny_principals: tuple[str, ...] = ()
    sensitive_words: tuple[str, ...] = ()
    space_policy_id: str = ""

    @classmethod
    def from_config(
        cls,
        config: GroupConversationConfig | None,
        *,
        space_policy_id: str | None = None,
    ) -> GroupObservationPolicy:
        if config is None:
            return cls()
        raw: dict[str, Any] = (
            config.observe_policy if isinstance(config.observe_policy, dict) else {}
        )
        rule = raw
        overrides = raw.get("space_policies")
        if (
            space_policy_id
            and isinstance(overrides, dict)
            and isinstance(overrides.get(space_policy_id), dict)
        ):
            merged = {key: value for key, value in raw.items() if key != "space_policies"}
            merged.update(overrides[space_policy_id])
            rule = merged
        return cls(
            observe_enabled=bool(config.observe_enabled),
            mode=str(rule.get("mode") or "all"),
            allow_principals=_str_tuple(rule.get("allow_principals")),
            deny_principals=_str_tuple(rule.get("deny_principals")),
            sensitive_words=_str_tuple(rule.get("sensitive_words")),
            space_policy_id=str(space_policy_id or ""),
        )

    def allows(self, principal_id: str = "") -> bool:
        """是否允许观察该发言者；默认（未开观察）一律拒绝。"""
        if not self.observe_enabled:
            return False
        if self.mode == "off":
            return False
        if self.mode == "allowlist":
            return bool(principal_id) and principal_id in self.allow_principals
        return not (principal_id and principal_id in self.deny_principals)

    def can_manage(self, principal_id: str) -> bool:
        """0.7.3 的 /observe off 管理权限：先以配置白名单（allow_principals）近似管理员。"""
        return bool(principal_id) and principal_id in self.allow_principals

    def check_candidate(
        self,
        candidate: MemoryCandidate,
        *,
        space_id: str,
        policy: PolicyService | None = None,
        now: float | None = None,
    ) -> PolicyDecision:
        """候选审核：先过群观察开关，再交 0.7.2 访问策略判定（敏感内容会被拒）。"""
        if not self.observe_enabled:
            return PolicyDecision(allow=False, reason="observe_disabled")
        if candidate.status != "pending":
            return PolicyDecision(allow=False, reason=f"candidate_{candidate.status}")
        content = _clean(candidate.content)
        if not content:
            return PolicyDecision(allow=False, reason="empty")
        target = candidate.target_principal_id or ""
        sensitive = is_sensitive(content, self.sensitive_words)
        record = MemoryRecordView(
            memory_id="",
            source_principal_id=target,
            subject_ids=(target,) if target else (),
            scope_type="space",
            scope_id=space_id,
            sensitivity="sensitive" if sensitive else "normal",
            status="active",
        )
        ctx = AccessContext(
            requester_principal_id=target,
            space_id=space_id,
            space_type="group",
            purpose="reflect",
            now=time.time() if now is None else now,
        )
        return (policy or default_policy).check_memory(record, ctx)


def _new_obs_id() -> str:
    return f"obs-{uuid.uuid4().hex}"


def _new_cand_id() -> str:
    return f"cand-{uuid.uuid4().hex}"


def _content_hash(space_id: str, event_id: str, content: str) -> str:
    raw = f"{space_id}|{event_id}|{content}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class PassiveObserver:
    """群聊被动观察器：只记录观察、生成候选，不触发任何决策或模型调用。"""

    def __init__(
        self,
        db_path: str | Path,
        conversation: Any,
        *,
        identity: Any | None = None,
        propose_interval: float = PROPOSE_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._path = Path(db_path).expanduser()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        run_migrations(self._conn)
        self._conversation = conversation  # ConversationConfig 引用：热更就地看着新值
        self._identity = identity
        self._propose_interval = float(propose_interval)
        self._clock = clock
        self._last_propose: dict[str, float] = {}
        # 运行时 /observe off 的状态从库里恢复：重启后关闭仍然有效
        self._group_off: set[str] = self._load_group_off()

    def _load_group_off(self) -> set[str]:
        """读取持久化的关闭状态；表不存在（旧库）时按无关闭处理。"""
        try:
            rows = self._conn.execute(
                "SELECT space_id FROM group_observe_state WHERE observe_off = 1"
            ).fetchall()
        except sqlite3.Error:  # 旧库未迁移时降级为无关闭
            return set()
        return {str(row[0]) for row in rows if row[0]}

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:  # noqa: BLE001 — 关闭失败不影响停机
            logger.warning("关闭群观察库连接失败")

    def set_identity(self, identity: Any | None) -> None:
        """身份库在热更时才补建：补挂引用后 space policy_id 才能生效。"""
        self._identity = identity

    def set_conversation(self, conversation: Any) -> None:
        """热更后换绑会话配置对象（按群读取 observe_* 字段都走它）。"""
        self._conversation = conversation

    # ---------- 配置解析 ----------

    def _group_config(self, group_id: str) -> GroupConversationConfig | None:
        groups = getattr(self._conversation, "groups", None) or {}
        cfg = groups.get(group_id)
        return cfg if isinstance(cfg, GroupConversationConfig) else None

    def _space_policy_id(self, event: MessageEvent, group_id: str) -> str:
        """按平台查 space 的 policy_id；没有身份库或查不到时返回空串。"""
        identity = self._identity
        if identity is None:
            return ""
        getter = getattr(identity, "get_space_by_external", None)
        if not callable(getter):
            return ""
        try:
            space = getter(event.platform, event.platform_type, group_id)
        except Exception:  # noqa: BLE001 — 查不到 space 不影响观察判定
            return ""
        return str(getattr(space, "policy_id", "") or "") if space is not None else ""

    def _space_id_for(self, event: MessageEvent, group_id: str) -> str:
        """外部群号 → 内部空间键；无身份库时沿用外部群号，解析失败返回空串（失败关闭）。"""
        identity = self._identity
        if identity is None:
            return group_id
        creator = getattr(identity, "get_or_create_space", None)
        if not callable(creator):
            return group_id
        try:
            space = creator(event.platform, event.platform_type or event.platform, group_id)
        except Exception:  # noqa: BLE001 — 空间不可确认时关闭该群观察
            logger.warning("群观察空间解析失败，已跳过: reason=space_error")
            return ""
        return str(getattr(space, "space_id", "") or "")

    def _space_policy_id_by_space(self, space_id: str) -> str:
        """按内部空间键查 policy_id；没有身份库或查不到时返回空串。"""
        identity = self._identity
        if identity is None:
            return ""
        getter = getattr(identity, "get_space", None)
        if not callable(getter):
            return ""
        try:
            space = getter(space_id)
        except Exception:  # noqa: BLE001 — 查不到 space 不影响观察判定
            return ""
        return str(getattr(space, "policy_id", "") or "") if space is not None else ""

    def _group_config_for_space(self, space_id: str) -> GroupConversationConfig | None:
        """按内部空间键反查外部群号再取群配置；无身份库时空间键即外部群号。"""
        identity = self._identity
        external = space_id
        if identity is not None:
            getter = getattr(identity, "get_space", None)
            if callable(getter):
                try:
                    space = getter(space_id)
                except Exception:  # noqa: BLE001 — 反查失败按群号原样查
                    space = None
                if space is not None:
                    external = str(getattr(space, "external_space_id", "") or "") or space_id
        return self._group_config(external)

    def _external_id_for(self, space_id: str) -> str:
        """内部空间键反查外部群号；无身份库或查不到时原样返回。"""
        identity = self._identity
        if identity is None:
            return space_id
        getter = getattr(identity, "get_space", None)
        if not callable(getter):
            return space_id
        try:
            space = getter(space_id)
        except Exception:  # noqa: BLE001 — 反查失败按原值比较
            return space_id
        if space is None:
            return space_id
        return str(getattr(space, "external_space_id", "") or "") or space_id

    def _space_ids_for_external(self, external_id: str) -> set[str]:
        """按外部群号列出所有平台的内部空间键（跨平台隔离，用于状态展示与反查）。"""
        if not external_id:
            return set()
        try:
            rows = self._conn.execute(
                "SELECT space_id FROM chat_spaces WHERE external_space_id = ?",
                (external_id,),
            ).fetchall()
        except sqlite3.Error:
            return set()
        return {str(row[0]) for row in rows if row[0]}

    def _is_group_off(self, space_id: str, external_id: str = "") -> bool:
        """关闭状态命中判断：按内部空间键精确命中；旧版按外部群号写的行仍按群号兜底（失败关闭）。"""
        if space_id and space_id in self._group_off:
            return True
        return bool(external_id and external_id in self._group_off)

    def _resolve_space_id(
        self, group_id: str, platform: str = "", platform_type: str = ""
    ) -> str:
        """外部群号 → 内部空间键。

        无身份库时沿用外部群号；有身份库时必须能按平台确认空间，否则返回空串（失败关闭），
        不把「群号相同但平台未知」当成同一个空间。
        """
        identity = self._identity
        if identity is None:
            return group_id
        if not platform:
            matches = self._space_ids_for_external(group_id)
            if len(matches) == 1:
                return next(iter(matches))
            if len(matches) > 1:
                # 多个平台共用同一个群号：无法判断要关哪一个，拒绝而不是乱关
                return ""
            # 身份库还没有该群的任何空间：按群号记一条遗留键，观察时按外部群号兜底命中
            return group_id
        getter = getattr(identity, "get_space_by_external", None)
        if callable(getter):
            try:
                space = getter(platform, platform_type or platform, group_id)
            except Exception:  # noqa: BLE001 — 查不到按空间不可确认处理
                space = None
            if space is not None:
                return str(getattr(space, "space_id", "") or "")
        creator = getattr(identity, "get_or_create_space", None)
        if not callable(creator):
            return ""
        try:
            space = creator(platform, platform_type or platform, group_id)
        except Exception:  # noqa: BLE001 — 空间不可确认时失败关闭
            logger.warning("群空间解析失败，已跳过: reason=space_error")
            return ""
        return str(getattr(space, "space_id", "") or "")

    def policy_for(self, event: MessageEvent) -> GroupObservationPolicy:
        """该消息所属群的观察策略（桌面配置 + space policy_id）。"""
        group_id = event.group_id if event.chat_type == "group" else ""
        if not group_id:
            return GroupObservationPolicy()
        cfg = self._group_config(group_id)
        return GroupObservationPolicy.from_config(
            cfg, space_policy_id=self._space_policy_id(event, group_id)
        )

    # ---------- 观察 ----------

    def observe(
        self,
        event: MessageEvent,
        *,
        principal_id: str = "",
        event_id: str = "",
    ) -> Observation | None:
        """记录一条群消息为短期观察；不满足条件（默认关闭 / 敏感 / 超长）返回 None。"""
        if event.chat_type != "group" or not event.group_id:
            return None
        group_id = str(event.group_id)
        space_id = self._space_id_for(event, group_id)
        if not space_id or self._is_group_off(space_id, group_id):
            return None
        cfg = self._group_config(group_id)
        policy = GroupObservationPolicy.from_config(
            cfg, space_policy_id=self._space_policy_id(event, group_id)
        )
        if cfg is None or not policy.observe_enabled:
            return None
        speaker = str(principal_id or event.user_id or "")
        if not policy.allows(speaker):
            return None
        content = _clean(event.content)
        if not content or len(content) > MAX_OBSERVATION_CHARS:
            return None
        if is_sensitive(content, policy.sensitive_words):
            return None
        now = self._clock()
        expires_at = now + int(cfg.observe_retention_hours) * 3600.0
        summary = content if len(content) <= SUMMARY_MAX_CHARS else content[:SUMMARY_MAX_CHARS]
        persisted_event_id = str(event_id or event.event_id or "")
        observation = Observation(
            obs_id=_new_obs_id(),
            space_id=space_id,
            event_id=persisted_event_id,
            principal_id=speaker,
            content_hash=_content_hash(space_id, persisted_event_id, content),
            summary=summary,
            observed_at=now,
            expires_at=expires_at,
        )
        try:
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO group_observations "
                "(obs_id, space_id, event_id, principal_id, content_hash, summary, "
                " observed_at, expires_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    observation.obs_id,
                    observation.space_id,
                    observation.event_id,
                    observation.principal_id,
                    observation.content_hash,
                    observation.summary,
                    observation.observed_at,
                    observation.expires_at,
                    observation.status,
                ),
            )
            if cursor.rowcount == 0:
                self._conn.rollback()
                return None
            self._trim_buffer(space_id, max(1, int(cfg.observe_max_buffer)))
            self._conn.commit()
        except Exception:  # noqa: BLE001 — 观察写入失败不阻断主流程
            self._conn.rollback()
            logger.warning("群观察写入失败: reason=observe_insert_error")
            return None
        return observation

    def _trim_buffer(self, space_id: str, limit: int) -> None:
        """单群观察缓冲上限：超出的最旧记录直接删掉（短期缓冲，不是档案）。"""
        rows = self._conn.execute(
            "SELECT obs_id FROM group_observations WHERE space_id = ? "
            "ORDER BY observed_at DESC, rowid DESC LIMIT -1 OFFSET ?",
            (space_id, limit),
        ).fetchall()
        if not rows:
            return
        self._conn.executemany(
            "DELETE FROM group_observations WHERE obs_id = ?",
            [(row[0],) for row in rows],
        )

    # ---------- 候选 ----------

    def propose(
        self,
        event: MessageEvent,
        observation: Observation | None = None,
    ) -> MemoryCandidate | None:
        """从观察里抽取记忆候选（含明确主体 + 事实句，或显式「记住」）。

        最多每群每 N 分钟 1 条；只写 memory_candidates(pending)，绝不直接写长期记忆。
        """
        if observation is None:
            observation = self.observe(event)
        if observation is None:
            return None
        content = _clean(event.content)
        if not content or len(content) > MAX_OBSERVATION_CHARS:
            return None
        # 归属优先：句子说的是别人（「他喜欢喝茶」/@某人）时无法确认主体，不自动生成候选，
        # 否则会把别人的事实记到发言者名下。
        if _THIRD_PARTY_FACT_RE.search(content):
            return None
        explicit = any(hint in content for hint in _REMEMBER_HINTS)
        fact = bool(_FACT_RE.search(content))
        if not explicit and not fact:
            return None
        # 去掉「记住」类提示词后必须以「我」开头：只说自己的事才记到发言者名下
        stripped = content
        for hint in _REMEMBER_HINTS:
            stripped = stripped.replace(hint, "", 1)
        first_person = stripped.strip(" ，,：:。·、~").startswith("我")
        if not first_person:
            return None
        now = self._clock()
        last = self._last_propose.get(observation.space_id)
        if (
            self._propose_interval > 0
            and last is not None
            and now - last < self._propose_interval
        ):
            return None
        candidate = MemoryCandidate(
            cand_id=_new_cand_id(),
            obs_id=observation.obs_id,
            target_principal_id=observation.principal_id,
            content=content,
            candidate_type="fact",
            epistemic_status="SELF_REPORTED",
            score=0.9 if explicit else 0.6,
            status="pending",
            created_at=now,
        )
        self._conn.execute(
            "INSERT INTO memory_candidates "
            "(cand_id, obs_id, target_principal_id, content, candidate_type, "
            " epistemic_status, score, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                candidate.cand_id,
                candidate.obs_id,
                candidate.target_principal_id,
                candidate.content,
                candidate.candidate_type,
                candidate.epistemic_status,
                candidate.score,
                candidate.status,
                candidate.created_at,
            ),
        )
        self._conn.commit()
        self._last_propose[observation.space_id] = now
        return candidate

    async def drain_candidates(
        self,
        memory: Any,
        *,
        policy: PolicyService | None = None,
        now: float | None = None,
        limit: int = 50,
    ) -> dict[str, int]:
        """审核待处理候选：只有通过观察策略 + 0.7.2 Policy 的才写长期记忆。"""
        result = {"accepted": 0, "rejected": 0}
        if memory is None:
            return result
        at = self._clock() if now is None else now
        rows = self._conn.execute(
            "SELECT cand_id, obs_id, target_principal_id, content, candidate_type, "
            " epistemic_status, score, status, created_at FROM memory_candidates "
            "WHERE status = 'pending' ORDER BY created_at ASC, rowid ASC LIMIT ?",
            (limit,),
        ).fetchall()
        for row in rows:
            candidate = MemoryCandidate(
                cand_id=row[0],
                obs_id=row[1],
                target_principal_id=row[2],
                content=row[3],
                candidate_type=row[4],
                epistemic_status=row[5],
                score=float(row[6]),
                status=row[7],
                created_at=float(row[8]),
            )
            observation = self._get_observation(candidate.obs_id)
            if observation is None:
                self._set_candidate_status(candidate.cand_id, "rejected")
                result["rejected"] += 1
                continue
            # 群观察已被 /observe off 关闭：积压候选一并作废，绝不再写长期记忆
            if self._is_group_off(
                observation.space_id, self._external_id_for(observation.space_id)
            ):
                self._set_candidate_status(candidate.cand_id, "rejected")
                result["rejected"] += 1
                continue
            cfg = self._group_config_for_space(observation.space_id)
            group_policy = GroupObservationPolicy.from_config(
                cfg, space_policy_id=self._space_policy_id_by_space(observation.space_id)
            )
            if not group_policy.observe_enabled:
                # 群配置已关闭/移除：排队中的候选同样作废，不落长期记忆
                self._set_candidate_status(candidate.cand_id, "rejected")
                result["rejected"] += 1
                continue
            decision = group_policy.check_candidate(
                candidate, space_id=observation.space_id, policy=policy, now=at
            )
            if not decision.allow:
                self._set_candidate_status(candidate.cand_id, "rejected")
                result["rejected"] += 1
                continue
            target = candidate.target_principal_id or observation.principal_id
            if not target:
                self._set_candidate_status(candidate.cand_id, "rejected")
                result["rejected"] += 1
                continue
            metadata = {
                "user_id": target,
                "sender_name": "",
                "chat_type": "group",
                "group_id": observation.space_id,
                "type": "user_message",
            }
            evidence = [observation.event_id] if observation.event_id else None
            try:
                written_id = await memory.add(
                    candidate.content,
                    user_id=target,
                    metadata=metadata,
                    evidence_event_ids=evidence,
                    scope_type="space",
                    scope_id=observation.space_id,
                    sensitivity="normal",
                    subject_ids=[target],
                    # 候选的认知状态与置信度原样进记忆库，不再由 add() 猜
                    epistemic_status=candidate.epistemic_status,
                    confidence=candidate.score,
                )
            except Exception:  # noqa: BLE001 — 写记忆失败保持 pending，下轮再试
                self._conn.rollback()
                continue
            # 审核写入期间可能被 /observe off 打断：写入完成后复检，已关闭则立即撤回
            if self._is_group_off(
                observation.space_id, self._external_id_for(observation.space_id)
            ):
                try:
                    memory.delete(written_id)
                except Exception:  # noqa: BLE001 — 撤回失败仍需把候选置为拒绝
                    logger.warning("关闭观察后撤回写入记忆失败: reason=rollback_error")
                self._set_candidate_status(candidate.cand_id, "rejected")
                result["rejected"] += 1
                continue
            self._set_candidate_status(candidate.cand_id, "accepted")
            self._conn.execute(
                "UPDATE group_observations SET status = 'accepted' WHERE obs_id = ?",
                (observation.obs_id,),
            )
            self._conn.commit()
            result["accepted"] += 1
        return result

    def _set_candidate_status(self, cand_id: str, status: str) -> None:
        self._conn.execute(
            "UPDATE memory_candidates SET status = ? WHERE cand_id = ?",
            (status, cand_id),
        )
        self._conn.commit()

    def _get_observation(self, obs_id: str) -> Observation | None:
        row = self._conn.execute(
            "SELECT obs_id, space_id, event_id, principal_id, content_hash, summary, "
            " observed_at, expires_at, status FROM group_observations WHERE obs_id = ?",
            (obs_id,),
        ).fetchone()
        if row is None:
            return None
        return Observation(
            obs_id=row[0],
            space_id=row[1],
            event_id=row[2],
            principal_id=row[3],
            content_hash=row[4],
            summary=row[5],
            observed_at=float(row[6]),
            expires_at=float(row[7]),
            status=row[8],
        )

    # ---------- 清理 / 状态 / 管理 ----------

    def prune_expired(self, now: float | None = None) -> int:
        """按 retention 清理过期观察；关联丢失的待审核候选一并拒绝。"""
        at = self._clock() if now is None else now
        cursor = self._conn.execute(
            "DELETE FROM group_observations WHERE expires_at <= ?", (at,)
        )
        removed = max(0, int(cursor.rowcount))
        self._conn.execute(
            "UPDATE memory_candidates SET status = 'rejected' "
            "WHERE status = 'pending' AND obs_id NOT IN (SELECT obs_id FROM group_observations)"
        )
        self._conn.commit()
        return removed

    def set_group_off(
        self,
        group_id: str,
        principal_id: str,
        *,
        platform: str = "",
        platform_type: str = "",
    ) -> bool:
        """群成员 /observe off：0.7.3 先按配置白名单（allow_principals）近似管理员。

        先解析到内部空间键并持久化到 ``group_observe_state``（迁移 v6），成功后才更新
        内存态并作废排队候选；空间不可确认或未持久化时返回 False，不谎报关闭成功。
        """
        key = self._resolve_space_id(group_id, platform, platform_type)
        if not key:
            logger.warning("群观察关闭跳过: reason=space_unresolved")
            return False
        cfg = self._group_config_for_space(key)
        policy = GroupObservationPolicy.from_config(cfg)
        if not policy.can_manage(principal_id):
            return False
        if not self._save_group_state(key, True, principal_id):
            return False
        self._group_off.add(key)
        self._reject_pending_for_space(key)
        return True

    def set_group_on(
        self,
        group_id: str,
        principal_id: str,
        *,
        platform: str = "",
        platform_type: str = "",
    ) -> bool:
        key = self._resolve_space_id(group_id, platform, platform_type)
        if not key:
            logger.warning("群观察开启跳过: reason=space_unresolved")
            return False
        cfg = self._group_config_for_space(key)
        policy = GroupObservationPolicy.from_config(cfg)
        if not policy.can_manage(principal_id):
            return False
        if not self._save_group_state(key, False, principal_id):
            return False
        self._group_off.discard(key)
        return True

    def _save_group_state(self, space_id: str, observe_off: bool, principal_id: str) -> bool:
        """写关闭状态；失败回滚并返回 False（调用方不得据此改动内存态）。"""
        try:
            self._conn.execute(
                "INSERT INTO group_observe_state "
                "(space_id, observe_off, updated_at, updated_by) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(space_id) DO UPDATE SET observe_off = excluded.observe_off, "
                "updated_at = excluded.updated_at, updated_by = excluded.updated_by",
                (space_id, 1 if observe_off else 0, self._clock(), str(principal_id or "")),
            )
            self._conn.commit()
        except Exception:  # noqa: BLE001 — 持久化失败必须如实报错，不能假装关闭成功
            self._conn.rollback()
            logger.warning("群观察关闭状态持久化失败: reason=observe_state_error")
            return False
        return True

    def _reject_pending_for_space(self, space_id: str) -> int:
        """关闭观察时把该群仍在排队的待审核候选全部作废（不留到关闭之后入库）。

        ``space_id`` 是内部空间键；无身份库时即外部群号，与 observation.space_id 一致。
        """
        if not space_id:
            return 0
        cursor = self._conn.execute(
            "UPDATE memory_candidates SET status = 'rejected' WHERE status = 'pending' "
            "AND obs_id IN (SELECT obs_id FROM group_observations WHERE space_id = ?)",
            (space_id,),
        )
        self._conn.commit()
        return max(0, int(cursor.rowcount))

    def enabled_groups(self) -> list[str]:
        groups = getattr(self._conversation, "groups", None) or {}
        result: list[str] = []
        for gid, cfg in groups.items():
            if not (isinstance(cfg, GroupConversationConfig) and cfg.observe_enabled):
                continue
            if self._is_group_off(gid, gid):
                continue
            spaces = self._space_ids_for_external(gid)
            if spaces and all(sid in self._group_off for sid in spaces):
                continue
            result.append(gid)
        return sorted(result)

    def list_observations(self, space_id: str = "", limit: int = 50) -> list[Observation]:
        sql = (
            "SELECT obs_id, space_id, event_id, principal_id, content_hash, summary, "
            " observed_at, expires_at, status FROM group_observations"
        )
        args: tuple[Any, ...] = ()
        if space_id:
            sql += " WHERE space_id = ?"
            args = (space_id,)
        sql += " ORDER BY observed_at DESC, rowid DESC LIMIT ?"
        args = (*args, limit)
        rows = self._conn.execute(sql, args).fetchall()
        return [
            Observation(
                obs_id=row[0],
                space_id=row[1],
                event_id=row[2],
                principal_id=row[3],
                content_hash=row[4],
                summary=row[5],
                observed_at=float(row[6]),
                expires_at=float(row[7]),
                status=row[8],
            )
            for row in rows
        ]

    def status(self) -> dict[str, Any]:
        """只读状态快照（WebUI 观察面板用）。"""
        obs = self._conn.execute(
            "SELECT COUNT(*) FROM group_observations WHERE expires_at > ?",
            (self._clock(),),
        ).fetchone()[0]
        counts = {
            row[0]: int(row[1])
            for row in self._conn.execute(
                "SELECT status, COUNT(*) FROM memory_candidates GROUP BY status"
            ).fetchall()
        }
        return {
            "enabled_groups": self.enabled_groups(),
            "group_off": sorted(self._group_off),
            "observations": int(obs),
            "candidates_pending": counts.get("pending", 0),
            "candidates_accepted": counts.get("accepted", 0),
            "candidates_rejected": counts.get("rejected", 0),
        }

    def debug_dump(self) -> str:
        """排障用 JSON 摘要（不含完整候选正文）。"""
        return json.dumps(self.status(), ensure_ascii=False)
