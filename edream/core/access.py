"""记忆访问上下文与确定性访问策略（0.7.2）。

只做确定性判断，不调用 LLM：给定一条记忆记录与一次访问上下文，返回是否允许进入上下文。
主链路在检索前用 ``AccessContext`` 做候选层预过滤（``LongTermMemory.search_scoped``），
并在注入 prompt 前用 ``PolicyService.filter_context`` 做最后断言。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

logger = logging.getLogger("edream.access")

# 访问目的：不同目的对应不同的披露边界
PURPOSES = ("reply", "proactive", "reflect", "admin")
# 作用域类型
SCOPE_TYPES = ("principal", "space", "shared", "global")
# 敏感度等级
SENSITIVITIES = ("normal", "private", "sensitive")


@dataclass(frozen=True)
class AccessContext:
    """一次记忆访问的上下文：谁、在哪个空间、面向谁、为什么、什么时候。"""

    requester_principal_id: str
    space_id: str = ""
    space_type: str = "private"
    audience_principal_ids: tuple[str, ...] = field(default_factory=tuple)
    purpose: str = "reply"
    now: float = 0.0
    audience_complete: bool = False
    authorized_shared_memory_ids: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class PolicyDecision:
    """访问判定结果；``reason`` 稳定可测，供日志与测试断言。"""

    allow: bool
    reason: str


@dataclass(frozen=True)
class MemoryRecordView:
    """策略判定所需的记忆字段（避免 access ↔ store 循环导入）。"""

    memory_id: str = ""
    source_principal_id: str = ""
    subject_ids: tuple[str, ...] = field(default_factory=tuple)
    scope_type: str = "principal"
    scope_id: str = ""
    sensitivity: str = "private"
    status: str = "active"
    expires_at: float | None = None
    valid_until: float | None = None


def _deny(reason: str) -> PolicyDecision:
    return PolicyDecision(allow=False, reason=reason)


class PolicyService:
    """记忆访问策略：状态/有效期 → 作用域 → 受众 → 敏感度 → 第三方主体。

    规则表（确定性，不调模型）：

    - ``principal`` 作用域：只有本人可读；
    - ``space`` 作用域：同空间成员可读，但只限 ``normal`` 敏感度；
    - ``global`` 作用域：可读（0.7.2 尚无写入方）；
    - 受众（``audience_principal_ids``）：一次访问还面向其他人时（如群聊回复，
      听众除提问者之外还有人），个人作用域记忆与 ``private`` / ``sensitive``
      记忆一律不得带出，避免把私密内容说给第三方听；
    - ``sensitive``：仅本人 + ``principal`` 作用域 + ``reply`` + 私聊；
    - ``private``：仅本人 + 私聊（``reply`` / ``proactive``），绝不进群或他人上下文；
    - 第三方主体：非 ``space`` 记录的主体含他人时拒绝（``space`` 豁免）。
    """

    def check_memory(
        self, record: MemoryRecordView, ctx: AccessContext
    ) -> PolicyDecision:
        if record.status != "active":
            return _deny(f"status_{record.status}")

        now = ctx.now
        if record.expires_at is not None and now and record.expires_at <= now:
            return _deny("expired")
        if record.valid_until is not None and now and record.valid_until <= now:
            return _deny("invalid")

        scope = record.scope_type
        requester = ctx.requester_principal_id
        if scope == "principal":
            if not requester or requester != record.scope_id:
                return _deny("scope_principal")
        elif scope == "space":
            if not ctx.space_id or ctx.space_id != record.scope_id:
                return _deny("scope_space")
        elif scope == "shared":
            if record.memory_id not in ctx.authorized_shared_memory_ids:
                return _deny("sharing_grant_required")
        elif scope == "global":
            pass
        else:
            return _deny(f"scope_{scope}")

        # 受众校验：还有别的听众时，个人作用域和私密级记忆都不能带出来
        audience = tuple(a for a in ctx.audience_principal_ids if a and a != requester)
        if audience and (scope == "principal" or record.sensitivity != "normal"):
            return _deny("audience_restricted")

        owner = bool(requester) and requester == record.source_principal_id
        if record.sensitivity == "sensitive" and not (
            owner
            and scope == "principal"
            and ctx.purpose == "reply"
            and ctx.space_type == "private"
        ):
            return _deny("sensitive")
        if record.sensitivity == "private" and scope != "shared" and not (
            owner
            and ctx.space_type == "private"
            and ctx.purpose in ("reply", "proactive")
        ):
            return _deny("private")

        if scope not in ("space", "shared") and any(
            subject and subject != requester for subject in record.subject_ids
        ):
            return _deny("subject_third_party")

        return PolicyDecision(allow=True, reason="allow")

    def filter_context(
        self,
        hits: list,
        ctx: AccessContext,
    ) -> tuple[list, int]:
        """最后断言：逐条判定，丢弃被拒记录并返回 ``(allowed, denied_count)``。"""
        allowed = []
        denied = 0
        for hit in hits:
            decision = self.check_memory(record_of(hit), ctx)
            if decision.allow:
                allowed.append(hit)
                continue
            denied += 1
            logger.info(
                "记忆预过滤后断言拦截: memory_id=%s reason=%s",
                getattr(hit, "memory_id", "") or getattr(hit, "id", ""),
                decision.reason,
            )
        return allowed, denied


def record_of(hit) -> MemoryRecordView:
    """从 ``MemoryHit`` 或同结构对象取出判定所需字段。"""
    return MemoryRecordView(
        memory_id=str(getattr(hit, "memory_id", "") or ""),
        source_principal_id=str(getattr(hit, "source_principal_id", "") or ""),
        subject_ids=tuple(getattr(hit, "subject_ids", ()) or ()),
        scope_type=str(getattr(hit, "scope_type", "principal") or "principal"),
        scope_id=str(getattr(hit, "scope_id", "") or ""),
        sensitivity=str(getattr(hit, "sensitivity", "private") or "private"),
        status=str(getattr(hit, "status", "active") or "active"),
        expires_at=getattr(hit, "expires_at", None),
        valid_until=getattr(hit, "valid_until", None),
    )


default_policy = PolicyService()
