"""0.7.2 记忆访问策略：确定性判断（作用域 / 敏感度 / 第三方主体 / 有效期）。"""

from __future__ import annotations

import logging

from edream.core.access import AccessContext, MemoryRecordView, PolicyService, record_of

POLICY = PolicyService()


def _ctx(**kwargs) -> AccessContext:
    kwargs.setdefault("requester_principal_id", "alice")
    return AccessContext(**kwargs)


def _record(**kwargs) -> MemoryRecordView:
    kwargs.setdefault("memory_id", "mr_1")
    kwargs.setdefault("source_principal_id", "alice")
    kwargs.setdefault("subject_ids", ("alice",))
    kwargs.setdefault("scope_type", "principal")
    kwargs.setdefault("scope_id", "alice")
    kwargs.setdefault("sensitivity", "private")
    return MemoryRecordView(**kwargs)


def test_principal_scope_only_self():
    own = POLICY.check_memory(_record(), _ctx())
    assert own.allow and own.reason == "allow"
    other = POLICY.check_memory(_record(scope_id="bob"), _ctx())
    assert not other.allow and other.reason == "scope_principal"


def test_space_scope_requires_same_space():
    record = _record(
        scope_type="space", scope_id="G1", sensitivity="normal", subject_ids=("alice", "bob")
    )
    same = POLICY.check_memory(record, _ctx(space_id="G1", space_type="group"))
    assert same.allow, same.reason
    other_group = POLICY.check_memory(record, _ctx(space_id="G2", space_type="group"))
    assert not other_group.allow and other_group.reason == "scope_space"
    private = POLICY.check_memory(record, _ctx())
    assert not private.allow and private.reason == "scope_space"


def test_space_scope_exempt_from_third_party_subject_rule():
    """规则 5 对 space 豁免：群内空间记忆不因主体是他人而拒绝。"""
    record = _record(
        scope_type="space", scope_id="G1", sensitivity="normal", subject_ids=("bob",)
    )
    decision = POLICY.check_memory(record, _ctx(space_id="G1", space_type="group"))
    assert decision.allow, decision.reason


def test_principal_scope_rejects_third_party_subject():
    record = _record(subject_ids=("alice", "bob"))
    decision = POLICY.check_memory(record, _ctx())
    assert not decision.allow and decision.reason == "subject_third_party"


def test_global_scope_allowed_but_unknown_scope_denied():
    assert POLICY.check_memory(_record(scope_type="global", scope_id=""), _ctx()).allow
    shared = POLICY.check_memory(_record(scope_type="shared", scope_id="x"), _ctx())
    assert not shared.allow and shared.reason == "sharing_grant_required"


def test_sensitive_only_in_private_reply_by_owner():
    record = _record(sensitivity="sensitive")
    allowed = POLICY.check_memory(record, _ctx(purpose="reply", space_type="private"))
    assert allowed.allow, allowed.reason
    for ctx in (
        _ctx(purpose="proactive", space_type="private"),
        _ctx(purpose="reply", space_id="G1", space_type="group"),
        _ctx(purpose="reflect", space_type="private"),
    ):
        decision = POLICY.check_memory(record, ctx)
        assert not decision.allow and decision.reason == "sensitive"
    stranger = POLICY.check_memory(record, _ctx(requester_principal_id="bob"))
    assert not stranger.allow


def test_status_and_expiry_rules():
    deleted = POLICY.check_memory(_record(status="deleted"), _ctx())
    assert not deleted.allow and deleted.reason == "status_deleted"
    expired = POLICY.check_memory(_record(expires_at=100.0), _ctx(now=200.0))
    assert not expired.allow and expired.reason == "expired"
    fresh = POLICY.check_memory(_record(expires_at=300.0), _ctx(now=200.0))
    assert fresh.allow
    invalid = POLICY.check_memory(_record(valid_until=100.0), _ctx(now=200.0))
    assert not invalid.allow and invalid.reason == "invalid"


def test_filter_context_keeps_allowed_and_counts_denied(caplog):
    hits = [
        _record(memory_id="mr_ok"),
        _record(memory_id="mr_cross", scope_id="bob"),
    ]
    with caplog.at_level(logging.INFO, logger="edream.access"):
        allowed, denied = POLICY.filter_context(hits, _ctx())
    assert [hit.memory_id for hit in allowed] == ["mr_ok"]
    assert denied == 1
    assert any("记忆预过滤后断言拦截" in rec.getMessage() for rec in caplog.records)


def test_record_of_reads_hit_fields():
    class _Hit:
        memory_id = "mr_x"
        source_principal_id = "alice"
        subject_ids = ("alice",)
        scope_type = "principal"
        scope_id = "alice"
        sensitivity = "private"
        status = "active"
        expires_at = None
        valid_until = None

    view = record_of(_Hit())
    assert view.memory_id == "mr_x" and view.subject_ids == ("alice",)
    assert view.status == "active" and view.scope_type == "principal"


# ---------- 0.7.3.1 权限补强：private 不在空间范围生效 + 受众校验 ----------


def test_private_sensitivity_blocked_in_space_scope():
    """群空间里标成 private 的记忆不能因为同群就默认对成员可见。"""
    record = _record(
        scope_type="space",
        scope_id="G1",
        source_principal_id="alice",
        sensitivity="private",
        subject_ids=("alice",),
    )
    same_group = POLICY.check_memory(record, _ctx(space_id="G1", space_type="group"))
    assert not same_group.allow and same_group.reason == "private"
    # 哪怕换成私聊上下文，非 principal 作用域的 private 记忆同样出不去
    private_ctx = POLICY.check_memory(record, _ctx(purpose="reply", space_type="private"))
    assert not private_ctx.allow


def test_private_principal_scope_only_owner_in_private_chat():
    record = _record(sensitivity="private")
    assert POLICY.check_memory(record, _ctx(purpose="reply", space_type="private")).allow
    assert POLICY.check_memory(record, _ctx(purpose="proactive", space_type="private")).allow
    for ctx, reason in (
        (_ctx(purpose="reflect", space_type="private"), "private"),
        (_ctx(purpose="reply", space_id="G1", space_type="group"), "private"),
        (_ctx(requester_principal_id="bob", purpose="reply", space_type="private"), "scope_principal"),
    ):
        decision = POLICY.check_memory(record, ctx)
        assert not decision.allow and decision.reason == reason


def test_audience_blocks_private_and_principal_memories():
    """还有别的听众时：个人作用域 / 非 normal 敏感度记忆一律不得带出。"""
    shared_ctx = _ctx(
        space_id="G1",
        space_type="group",
        audience_principal_ids=("bob",),
    )
    # 空间 normal 记忆可以讲给群里的人听
    space_normal = _record(
        scope_type="space", scope_id="G1", sensitivity="normal", subject_ids=("alice",)
    )
    assert POLICY.check_memory(space_normal, shared_ctx).allow
    # 个人作用域记忆不行
    principal = _record(scope_type="principal", scope_id="alice", sensitivity="private")
    decision = POLICY.check_memory(principal, _ctx(audience_principal_ids=("bob",)))
    assert not decision.allow and decision.reason == "audience_restricted"
    # 受众里只有自己 = 没有别的听众，不拦
    only_self = POLICY.check_memory(
        principal, _ctx(audience_principal_ids=("alice",))
    )
    assert only_self.allow


def test_audience_blocks_space_private_memory_for_non_owner():
    space_private = _record(
        scope_type="space", scope_id="G1", source_principal_id="alice", sensitivity="private"
    )
    ctx = _ctx(space_id="G1", space_type="group", audience_principal_ids=("bob",))
    decision = POLICY.check_memory(space_private, ctx)
    assert not decision.allow
    assert decision.reason in ("audience_restricted", "private")
