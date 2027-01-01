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
    """记忆访问策略：状态/有效期 → 作用域 → 敏感度 → 第三方主体。"""

    def check_memory(self, record: MemoryRecordView, ctx: AccessContext) -> PolicyDecision:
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
        elif scope == "global":
            pass
        else:
            # shared 等需要 SharingGrant 的作用域在 0.7.5 之前一律拒绝
            return _deny(f"scope_{scope}")

        if record.sensitivity == "sensitive":
            owner = bool(requester) and requester == record.source_principal_id
            private_scope = scope == "principal"
            if not (
                owner
                and private_scope
                and ctx.purpose == "reply"
                and ctx.space_type == "private"
            ):
                return _deny("sensitive")

        if scope != "space" and any(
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
