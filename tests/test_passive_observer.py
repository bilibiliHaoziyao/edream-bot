"""群聊被动观察（0.7.3）：观察与发言分离，默认全关、候选需审核。"""

from __future__ import annotations

import sqlite3
import time

from edream.config import (
    AppConfig,
    ConversationConfig,
    GroupConversationConfig,
    MemoryConfig,
    WakeConfig,
)
from edream.core import AgentCore, MessageEvent
from edream.core.observer import (
    GroupObservationPolicy,
    MemoryCandidate,
    PassiveObserver,
)
from edream.llm import LLMProvider
from edream.memory.store import LongTermMemory


class CountingProvider(LLMProvider):
    name = "counting"

    def __init__(self) -> None:
        self.calls = 0

    async def chat(self, messages, **kwargs) -> str:
        self.calls += 1
        return "我在"


def _make_agent(tmp_path, groups, *, llm=None):
    memory = MemoryConfig(db_path=str(tmp_path / "mem.db"))
    config = AppConfig(
        memory=memory,
        conversation=ConversationConfig(groups=groups),
        wake=WakeConfig(),
    )
    llm = llm or CountingProvider()
    agent = AgentCore(config=config, llm=llm)
    return agent, llm


def _group(content: str, *, user: str = "u1", group: str = "555", is_at: bool = False):
    return MessageEvent(
        platform="qq",
        user_id=user,
        content=content,
        group_id=group,
        chat_type="group",
        sender_name=user,
        is_at=is_at,
    )


def _observe_group(extra: dict | None = None) -> dict[str, GroupConversationConfig]:
    fields = {"observe_enabled": True}
    fields.update(extra or {})
    return {"555": GroupConversationConfig(**fields)}


def _rows(db_path, sql: str) -> list[tuple]:
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


async def test_default_off_records_nothing(tmp_path):
    agent, llm = _make_agent(tmp_path, {})
    assert agent._observer is None
    agent.submit(_group("大家好，我叫小明"))
    decision = await agent.run_once()
    assert decision is not None and decision.action == "silence"
    assert llm.calls == 0
    assert _rows(tmp_path / "mem.db", "SELECT COUNT(*) FROM group_observations") == [(0,)]
    await agent.stop()


async def test_enabled_observes_without_llm_or_reply(tmp_path):
    agent, llm = _make_agent(tmp_path, _observe_group())
    assert agent._observer is not None
    agent.submit(_group("今天天气不错"))
    decision = await agent.run_once()
    assert decision is not None and decision.action == "silence"
    assert llm.calls == 0
    assert _rows(tmp_path / "mem.db", "SELECT COUNT(*) FROM group_observations") == [(1,)]
    assert _rows(tmp_path / "mem.db", "SELECT COUNT(*) FROM memory_records") == [(0,)]
    await agent.stop()


async def test_candidate_written_but_not_long_term_memory(tmp_path):
    agent, llm = _make_agent(tmp_path, _observe_group())
    agent.submit(_group("我叫小明，我喜欢吃苹果"))
    await agent.run_once()
    assert llm.calls == 0
    rows = _rows(
        tmp_path / "mem.db",
        "SELECT content, candidate_type, epistemic_status, status FROM memory_candidates",
    )
    assert len(rows) == 1
    assert rows[0][0] == "我叫小明，我喜欢吃苹果"
    assert rows[0][3] == "pending"
    assert _rows(tmp_path / "mem.db", "SELECT COUNT(*) FROM memory_records") == [(0,)]
    await agent.stop()


async def test_default_policy_rejects_sensitive_content(tmp_path):
    observer = PassiveObserver(
        db_path=tmp_path / "obs.db",
        conversation=ConversationConfig(groups=_observe_group()),
    )
    event = _group("我的银行卡密码是 123456")
    assert observer.observe(event) is None
    assert observer.propose(event) is None
    assert _rows(tmp_path / "obs.db", "SELECT COUNT(*) FROM group_observations") == [(0,)]
    # 号码 / 邮箱同样默认拒绝
    assert observer.observe(_group("联系我 13800138000")) is None
    assert observer.observe(_group("邮箱是 someone@example.com")) is None
    # 即使候选已落库，策略审核也会拒绝敏感内容
    policy = GroupObservationPolicy(observe_enabled=True)
    candidate = MemoryCandidate(
        cand_id="cand-1",
        obs_id="obs-1",
        target_principal_id="u1",
        content="我的密码是abc123",
    )
    decision = policy.check_candidate(candidate, space_id="555")
    assert decision.allow is False
    assert decision.reason == "sensitive"
    observer.close()


async def test_observation_expires_and_prunes(tmp_path):
    observer = PassiveObserver(
        db_path=tmp_path / "obs.db",
        conversation=ConversationConfig(
            groups={"555": GroupConversationConfig(observe_enabled=True, observe_retention_hours=1)}
        ),
    )
    obs = observer.observe(_group("中午吃面条"))
    assert obs is not None
    assert obs.expires_at == obs.observed_at + 3600.0
    assert observer.prune_expired(now=obs.observed_at + 10) == 0
    assert observer.prune_expired(now=obs.observed_at + 7200) == 1
    assert _rows(tmp_path / "obs.db", "SELECT COUNT(*) FROM group_observations") == [(0,)]
    observer.close()


async def test_groups_are_isolated(tmp_path):
    groups = {
        "555": GroupConversationConfig(observe_enabled=True),
        "666": GroupConversationConfig(observe_enabled=True),
    }
    observer = PassiveObserver(
        db_path=tmp_path / "obs.db", conversation=ConversationConfig(groups=groups)
    )
    first = observer.observe(_group("我叫小红", user="u1", group="555"))
    second = observer.observe(_group("我叫小蓝", user="u2", group="666"))
    assert first is not None and second is not None
    assert [o.summary for o in observer.list_observations("555")] == ["我叫小红"]
    assert [o.summary for o in observer.list_observations("666")] == ["我叫小蓝"]
    assert _rows(
        tmp_path / "obs.db",
        "SELECT space_id, principal_id FROM group_observations ORDER BY space_id",
    ) == [("555", "u1"), ("666", "u2")]
    observer.close()


async def test_private_chat_never_observed(tmp_path):
    observer = PassiveObserver(
        db_path=tmp_path / "obs.db",
        conversation=ConversationConfig(groups=_observe_group()),
    )
    private = MessageEvent(platform="qq", user_id="u1", content="我叫小明", chat_type="private")
    assert observer.observe(private) is None
    assert observer.propose(private) is None
    assert _rows(tmp_path / "obs.db", "SELECT COUNT(*) FROM group_observations") == [(0,)]
    observer.close()


async def test_candidate_becomes_memory_only_after_policy_pass(tmp_path):
    agent, llm = _make_agent(tmp_path, _observe_group())
    agent.submit(_group("我叫小明，我喜欢吃苹果"))
    await agent.run_once()
    assert llm.calls == 0
    assert _rows(tmp_path / "mem.db", "SELECT COUNT(*) FROM memory_records") == [(0,)]
    result = await agent.drain_observations()
    assert result == {"accepted": 1, "rejected": 0}
    rows = _rows(
        tmp_path / "mem.db",
        "SELECT content, scope_type, scope_id, sensitivity, status FROM memory_records",
    )
    assert len(rows) == 1
    space = agent.identity.get_space_by_external("qq", "qq", "555") if agent.identity else None
    expected_scope = space.space_id if space is not None else "555"
    assert rows[0] == ("我叫小明，我喜欢吃苹果", "space", expected_scope, "normal", "active")
    assert _rows(tmp_path / "mem.db", "SELECT status FROM memory_candidates") == [("accepted",)]
    await agent.stop()


async def test_candidate_rejected_when_policy_denies(tmp_path):
    agent, _llm = _make_agent(tmp_path, _observe_group())
    agent.submit(_group("我叫小明，我喜欢吃苹果"))
    await agent.run_once()
    observer = agent._observer
    assert observer is not None
    # 抹掉对应观察记录：候选失去来源，审核必须拒绝且不写长期记忆
    observer._conn.execute("DELETE FROM group_observations")
    observer._conn.commit()
    result = await agent.drain_observations()
    assert result == {"accepted": 0, "rejected": 1}
    assert _rows(tmp_path / "mem.db", "SELECT COUNT(*) FROM memory_records") == [(0,)]
    assert _rows(tmp_path / "mem.db", "SELECT status FROM memory_candidates") == [("rejected",)]
    await agent.stop()


async def test_observe_off_by_admin_whitelist(tmp_path):
    groups = {
        "555": GroupConversationConfig(
            observe_enabled=True,
            observe_policy={"allow_principals": ["admin"]},
        )
    }
    observer = PassiveObserver(
        db_path=tmp_path / "obs.db", conversation=ConversationConfig(groups=groups)
    )
    assert observer.set_group_off("555", "u1") is False
    assert observer.set_group_off("555", "admin") is True
    assert observer.observe(_group("我叫小明")) is None
    assert _rows(tmp_path / "obs.db", "SELECT COUNT(*) FROM group_observations") == [(0,)]
    assert observer.set_group_on("555", "admin") is True
    assert observer.observe(_group("我叫小明")) is not None
    observer.close()


async def test_policy_rejects_when_observe_disabled(tmp_path):
    policy = GroupObservationPolicy(observe_enabled=False)
    candidate = MemoryCandidate(
        cand_id="cand-1", obs_id="obs-1", target_principal_id="u1", content="我叫小明"
    )
    decision = policy.check_candidate(candidate, space_id="555")
    assert decision.allow is False
    assert decision.reason == "observe_disabled"


async def test_observe_space_policy_override(tmp_path):
    groups = {
        "555": GroupConversationConfig(
            observe_enabled=True,
            observe_policy={
                "mode": "all",
                "space_policies": {"strict": {"mode": "allowlist", "allow_principals": ["u1"]}},
            },
        )
    }
    observer = PassiveObserver(
        db_path=tmp_path / "obs.db", conversation=ConversationConfig(groups=groups)
    )
    observer._identity = _FakeIdentity("strict")
    assert observer.observe(_group("我叫小明", user="u1")) is not None
    assert observer.observe(_group("我叫小蓝", user="u2")) is None
    observer.close()


class _FakeSpace:
    def __init__(self, policy_id: str) -> None:
        self.policy_id = policy_id


class _FakeIdentity:
    def __init__(self, policy_id: str) -> None:
        self._policy_id = policy_id

    def get_space_by_external(self, platform: str, platform_type: str, external_id: str):
        return _FakeSpace(self._policy_id)


async def test_access_policy_denies_sensitive_at_drain(tmp_path):
    """通过 PolicyService 时：敏感候选在审核阶段被拒，不落 memory_records。"""
    store = LongTermMemory(tmp_path / "mem.db")
    groups = {
        "555": GroupConversationConfig(observe_enabled=True, observe_policy={"sensitive_words": []})
    }
    observer = PassiveObserver(
        db_path=tmp_path / "mem.db", conversation=ConversationConfig(groups=groups)
    )
    obs = observer.observe(_group("记住 电话 13800138000"))
    # 观察阶段已默认拒绝（号码模式），改为手工塞一条观察验证审核端兜底
    if obs is None:
        obs = observer.observe(_group("记住 我的秘密"))
    assert obs is not None
    observer._conn.execute(
        "INSERT INTO memory_candidates "
        "(cand_id, obs_id, target_principal_id, content, candidate_type, "
        " epistemic_status, score, status, created_at) "
        "VALUES ('cand-s', ?, 'u1', '我的密码是abc123', 'fact', 'INFERRED', 0.5, 'pending', ?)",
        (obs.obs_id, time.time()),
    )
    observer._conn.commit()
    result = await observer.drain_candidates(store)
    assert result == {"accepted": 0, "rejected": 1}
    assert _rows(tmp_path / "mem.db", "SELECT COUNT(*) FROM memory_records") == [(0,)]
    observer.close()
    store.close()


def test_policy_check_candidate_allows_normal_fact():
    policy = GroupObservationPolicy(observe_enabled=True)
    candidate = MemoryCandidate(
        cand_id="cand-1", obs_id="obs-1", target_principal_id="u1", content="我叫小明"
    )
    decision = policy.check_candidate(candidate, space_id="555", now=time.time())
    assert decision.allow is True


# ---------- 0.7.3.1 修复：关闭即作废积压候选 + 关闭状态持久化 ----------


async def test_observe_off_rejects_queued_candidates_and_persists(tmp_path):
    """关闭观察时：积压候选立刻作废、后续审核不再入库；关闭状态写库、重启仍有效。"""
    groups = {
        "555": GroupConversationConfig(
            observe_enabled=True,
            observe_policy={"allow_principals": ["admin"]},
        )
    }
    db = tmp_path / "obs.db"
    observer = PassiveObserver(db_path=db, conversation=ConversationConfig(groups=groups))
    event_1 = _group("我叫小明，我喜欢吃苹果")
    observation = observer.observe(event_1)
    assert observation is not None
    candidate = observer.propose(event_1, observation)
    assert candidate is not None
    assert _rows(db, "SELECT status FROM memory_candidates") == [("pending",)]

    assert observer.set_group_off("555", "admin") is True
    # 关闭那一刻排队中的候选就被作废
    assert _rows(db, "SELECT status FROM memory_candidates") == [("rejected",)]
    # 关闭状态下审核也不再接受任何候选
    store = LongTermMemory(db)
    result = await observer.drain_candidates(store)
    assert result == {"accepted": 0, "rejected": 0}
    assert _rows(db, "SELECT COUNT(*) FROM memory_records") == [(0,)]
    observer.close()

    # 重启（新观察器同一库）：关闭状态仍生效，不再观察/不生成候选
    restarted = PassiveObserver(db_path=db, conversation=ConversationConfig(groups=groups))
    assert restarted.status()["group_off"] == ["555"]
    assert restarted.observe(_group("我叫小红", user="u2")) is None
    # 重新打开后恢复观察，且状态同步落库
    assert restarted.set_group_on("555", "admin") is True
    assert restarted.observe(_group("我叫小红", user="u2")) is not None
    restarted.close()
    store.close()


async def test_observe_off_drains_without_accepting_late_candidates(tmp_path):
    """关闭后再补进来的 pending 候选（积压/并发）在审核时也被拒，绝不写长期记忆。"""
    groups = {"555": GroupConversationConfig(observe_enabled=True, observe_policy={"allow_principals": ["admin"]})}
    db = tmp_path / "obs.db"
    observer = PassiveObserver(db_path=db, conversation=ConversationConfig(groups=groups))
    event = _group("我叫小明")
    observation = observer.observe(event)
    assert observation is not None
    assert observer.set_group_off("555", "u1") is False
    assert observer.set_group_off("555", "admin") is True
    # 手工模拟关闭后仍在队列里的候选
    observer._conn.execute(
        "INSERT INTO memory_candidates "
        "(cand_id, obs_id, target_principal_id, content, candidate_type, "
        " epistemic_status, score, status, created_at) "
        "VALUES ('cand-late', ?, 'u1', '我叫小明', 'fact', 'SELF_REPORTED', 0.6, 'pending', ?)",
        (observation.obs_id, time.time()),
    )
    observer._conn.commit()
    store = LongTermMemory(db)
    result = await observer.drain_candidates(store)
    assert result == {"accepted": 0, "rejected": 1}
    assert _rows(db, "SELECT COUNT(*) FROM memory_records") == [(0,)]
    assert _rows(db, "SELECT status FROM memory_candidates") == [("rejected",)]
    observer.close()
    store.close()


# ---------- 0.7.3.1 修复：归属正确 + 认知状态/置信度落库 ----------


async def test_third_person_fact_is_not_attributed_to_speaker(tmp_path):
    """「他喜欢喝茶」不能记成发言者自己的事实；第一人称才生成候选。"""
    observer = PassiveObserver(
        db_path=tmp_path / "obs.db",
        conversation=ConversationConfig(groups=_observe_group()),
    )
    third = _group("他喜欢喝茶", user="u1")
    obs = observer.observe(third)
    assert obs is not None
    assert observer.propose(third, obs) is None
    assert _rows(tmp_path / "obs.db", "SELECT COUNT(*) FROM memory_candidates") == [(0,)]

    at_other = _group("@小明 喜欢喝茶", user="u1")
    obs2 = observer.observe(at_other)
    assert obs2 is not None
    assert observer.propose(at_other, obs2) is None
    assert _rows(tmp_path / "obs.db", "SELECT COUNT(*) FROM memory_candidates") == [(0,)]
    observer.close()


async def test_candidate_epistemic_and_confidence_stored_in_memory(tmp_path):
    """候选的认知状态与置信度（0.9 = 显式记住，0.6 = 第一人称事实句）真正落库。"""
    store = LongTermMemory(tmp_path / "mem.db")
    observer = PassiveObserver(
        db_path=tmp_path / "mem.db",
        conversation=ConversationConfig(groups=_observe_group()),
    )
    event = _group("记住 我叫小明", user="u1")
    obs = observer.observe(event)
    candidate = observer.propose(event, obs)
    assert candidate is not None
    assert candidate.epistemic_status == "SELF_REPORTED"
    assert candidate.score == 0.9

    result = await observer.drain_candidates(store)
    assert result == {"accepted": 1, "rejected": 0}
    rows = _rows(
        tmp_path / "mem.db",
        "SELECT epistemic_status, confidence FROM memory_records",
    )
    assert rows == [("SELF_REPORTED", 0.9)]
    # 普通第一人称事实句：置信度 0.6
    observer2 = PassiveObserver(
        db_path=tmp_path / "mem.db",
        conversation=ConversationConfig(groups=_observe_group()),
    )
    event2 = _group("我叫小明", user="u2")
    obs2 = observer2.observe(event2)
    candidate2 = observer2.propose(event2, obs2)
    assert candidate2 is not None
    assert candidate2.score == 0.6
    result2 = await observer2.drain_candidates(store)
    assert result2 == {"accepted": 1, "rejected": 0}
    rows2 = _rows(
        tmp_path / "mem.db",
        "SELECT epistemic_status, confidence FROM memory_records WHERE source_principal_id = 'u2'",
    )
    assert rows2 == [("SELF_REPORTED", 0.6)]
    observer.close()
    observer2.close()
    store.close()
