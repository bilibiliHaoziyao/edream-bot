"""关系层：D0 分档边界、配置校验、LLM 增量与规则兜底、冷却与超时。"""

import asyncio
import time

import pytest

from edream.config import AppConfig, ProactiveConfig, RelationConfig
from edream.core.relation import (
    RelationEngine,
    RelationScorer,
    ScoreDelta,
    ScoreTurn,
)
from edream.llm import LLMProvider, MockProvider
from edream.memory.profile import UserProfileStore


def _engine(tmp_path, config=None):
    config = config or AppConfig()
    profiles = UserProfileStore(tmp_path / "profiles.db")
    engine = RelationEngine(config.relation, profiles, config.proactive.tiers)
    return engine, profiles


def _turn(user="u1", emotion="happy") -> ScoreTurn:
    return ScoreTurn(user, "今天很开心", "回复", emotion, 3, 2)


def test_tier_boundaries_are_single_source(tmp_path):
    engine, _ = _engine(tmp_path)
    boundaries = engine._boundaries
    cases = [
        (29.99, "stranger"), (30.0, "familiar"), (39.99, "familiar"),
        (40.0, "familiar"), (59.99, "familiar"), (60.0, "close"),
        (84.99, "close"), (85.0, "bestie"),
    ]
    for score, expected in cases:
        assert RelationEngine.tier_of(score, boundaries) == expected
    # 初始中性分是 familiar，但低于主动激活线 40
    assert engine.get("new-user").tier == "familiar"
    assert engine.get("new-user").score == 50.0  # 默认中性分；35 分场景单独验证激活闸门


def test_config_validation():
    cfg = RelationConfig(affinity_weight=0.4, trust_weight=0.7)
    with pytest.raises(ValueError, match="必须约等于 1"):
        cfg.validate()
    with pytest.raises(ValueError, match="tier_boundaries"):
        RelationConfig(tier_boundaries={"familiar": 30.0, "close": 85.0, "bestie": 60.0}).validate()
    with pytest.raises(ValueError, match="min_score_to_activate"):
        AppConfig(proactive=ProactiveConfig(min_score_to_activate=20.0)).validate()
    with pytest.raises(ValueError, match="tiers"):
        ProactiveConfig(tiers={"stranger": 0, "familiar": 100}).validate()


def test_parse_llm_reply_strict():
    valid = '前言 {"affinity_delta": 2.5, "trust_delta": -1.0, "reason": "积极"} 后记'
    parsed = RelationScorer.parse_llm_reply(valid)
    assert parsed is not None and parsed.affinity_delta == 2.5 and parsed.source == "llm"
    for bad in (
        '{"affinity_delta": NaN, "trust_delta": 0, "reason": "x"}',
        '{"affinity_delta": 99, "trust_delta": 0, "reason": "x"}',
        '{"affinity_delta": 1, "trust_delta": Infinity, "reason": "x"}',
        '{"affinity_delta": 1, "trust_delta": 0, "reason": 123}',
        '{"affinity_delta": 1, "trust_delta": 0, "reason": "' + "x" * 201 + '"}',
        "没有 JSON",
    ):
        assert RelationScorer.parse_llm_reply(bad) is None


async def test_llm_scoring_and_cooldown(tmp_path):
    class CountingProvider(LLMProvider):
        name = "counting"

        def __init__(self):
            self.calls = 0

        async def chat(self, messages, **kwargs):
            self.calls += 1
            assert kwargs.get("temperature") == 0.0 and kwargs.get("max_tokens") == 128
            return '{"affinity_delta": 2.0, "trust_delta": 1.0, "reason": "聊得不错"}'

    llm = CountingProvider()
    config = AppConfig()
    engine, profiles = _engine(tmp_path, config)
    scorer = RelationScorer(llm, config.relation, engine)

    delta = await scorer.score(_turn())
    assert delta.source == "llm" and delta.affinity_delta == 2.0
    state = engine.apply("u1", delta, time.time())
    assert state.affinity == 52.0 and state.trust == 51.0 and state.score == 51.5
    cached = await scorer.score(_turn())
    assert cached.source == "rule" and llm.calls == 1  # 300s 冷却内不再调 LLM


async def test_llm_timeout_and_invalid_json_fallback(tmp_path):
    class SlowProvider(LLMProvider):
        name = "slow"

        def __init__(self):
            self.calls = 0

        async def chat(self, messages, **kwargs):
            self.calls += 1
            await asyncio.sleep(0.5)
            return "{}"

    llm = SlowProvider()
    config = AppConfig()
    config.relation.scoring_timeout_seconds = 0.05
    config.relation.scoring_cooldown_seconds = 0
    engine, _ = _engine(tmp_path, config)
    scorer = RelationScorer(llm, config.relation, engine)
    delta = await scorer.score(_turn(emotion="sad"))
    assert delta.source == "rule" and delta.affinity_delta == -1.0
    assert llm.calls == 1  # 零重试


def test_rule_fallback_trust_rules(tmp_path):
    engine, _ = _engine(tmp_path)
    delta = RelationScorer.rule_fallback(
        ScoreTurn("u1", "我要投诉，别烦我", "回复", "angry", 12, 21)
    )
    assert delta.source == "rule"
    assert delta.affinity_delta == -1.0
    assert delta.trust_delta == 0.0  # +0.5 +0.5 -1.0
    high = RelationEngine(
        AppConfig().relation, UserProfileStore(tmp_path / "p2.db"), AppConfig().proactive.tiers
    )
    high._profiles.update("u1", {"affinity": 90.0, "trust": 90.0, "score": 90.0, "last_scored_at": 1.0})
    assert high.get("u1").tier == "bestie"
    lowered = high.apply("u1", ScoreDelta(-40.0, -40.0, "下降", "rule"), time.time())
    assert lowered.tier in ("stranger", "familiar")
    assert "模糊片段" in high.directive("u1")  # 降到 familiar，指令段自动收紧


def test_rule_fallback_does_not_extend_llm_cooldown(tmp_path):
    """冷却内的规则兜底只改分数：不能把 last_scored_at 续上，否则活跃用户永远轮不到 LLM 打分。"""
    engine, profiles = _engine(tmp_path)
    engine.apply("u1", ScoreDelta(1.0, 0.0, "llm", "llm"), 1000.0)

    state = engine.apply("u1", ScoreDelta(0.5, 0.0, "规则", "rule"), 1060.0, refresh=False)

    assert state.last_scored_at == 1000.0
    assert state.last_delta_at == 1060.0
    assert profiles.get("u1")["last_scored_at"] == 1000.0
    assert state.affinity == pytest.approx(51.5)


async def test_scheduled_rule_score_keeps_last_scored_at(tmp_path):
    """后台打分任务拿到规则兜底结果时，同样不能刷新冷却时间戳。"""
    from edream.config import MemoryConfig
    from edream.core import AgentCore, MessageEvent
    from edream.core.relation import ScoreDelta

    config = AppConfig(memory=MemoryConfig(enabled=False))
    profiles = UserProfileStore(tmp_path / "scheduled.db")
    agent = AgentCore(config=config, llm=MockProvider(), profiles=profiles)

    class RuleScorer:
        async def score(self, turn):
            return ScoreDelta(0.5, 0.0, "规则", "rule")

    agent.relation_scorer = RuleScorer()  # type: ignore[assignment]
    agent._schedule_scoring([MessageEvent("qq", "u1", "你好")], "回复", [])
    for _ in range(5):
        await asyncio.sleep(0)

    assert profiles.get("u1")["last_scored_at"] == 0.0
    assert profiles.get("u1")["affinity"] == pytest.approx(50.5)
