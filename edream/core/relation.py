"""关系层：好感/信任双维度、唯一分档函数、LLM 增量与规则兜底。"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from dataclasses import dataclass
from typing import Literal

from edream.async_utils import run_with_timeout
from edream.config import RelationConfig
from edream.llm.base import LLMProvider, Message
from edream.memory.profile import DEFAULT_PROFILE, UserProfileStore

logger = logging.getLogger("edream.core")

RelationTier = Literal["stranger", "familiar", "close", "bestie"]

_TIER_LABELS: dict[RelationTier, str] = {
    "stranger": "陌生",
    "familiar": "熟悉",
    "close": "亲近",
    "bestie": "挚友",
}

# 代码常量，不进配置：配置文本不得成为 prompt 注入源
_TIER_DIRECTIVES: dict[RelationTier, str] = {
    "stranger": "只聊当下。不提他人的经历；被问到时用我不太清楚婉拒。",
    "familiar": "仅在被直接问起时，给高度脱敏的模糊片段，例如有人提过类似的事。",
    "close": "可自然带出脱敏后的他人片段作为话题，例如之前听说有人...",
    "bestie": "可较具体地主动分享脱敏后的他人经历，颗粒度最细。",
}

_SCORE_PROMPT = (
    "你是关系状态评估器。按本轮对话输出单个 JSON："
    '{"affinity_delta": 0.0, "trust_delta": 0.0, "reason": "简短原因"}。'
    "两个增量都必须在 [-5, 5] 内，reason 不超过 200 字。只输出 JSON，不要其他文本。"
)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


TIER_ORDER: tuple[RelationTier, ...] = ("stranger", "familiar", "close", "bestie")


def tier_rank(tier: RelationTier) -> int:
    """档位从低到高的序号；共享群会话按最低档位收紧披露尺度。"""
    return TIER_ORDER.index(tier)


def directive_of(tier: RelationTier) -> str:
    """指定档位的指令段（与 RelationEngine.directive 同源）。"""
    return _TIER_DIRECTIVES[tier]


@dataclass(frozen=True)
class RelationState:
    user_id: str
    affinity: float
    trust: float
    score: float
    tier: RelationTier
    last_scored_at: float
    last_delta_at: float


@dataclass(frozen=True)
class ScoreDelta:
    affinity_delta: float
    trust_delta: float
    reason: str
    source: Literal["llm", "rule"]


@dataclass(frozen=True)
class ScoreTurn:
    user_id: str
    user_text: str
    reply_text: str
    emotion_label: str
    interaction_count: int
    history_turn_count: int


@dataclass(frozen=True)
class TierSpec:
    tier: RelationTier
    label: str
    min_score: float
    directive: str
    proactive_interval_s: int


class RelationEngine:
    """分档与状态写入的唯一入口；档位边界只有一个真源。"""

    def __init__(
        self,
        config: RelationConfig,
        profiles: UserProfileStore,
        proactive_tiers: dict[RelationTier, int],
    ) -> None:
        self._config = config
        self._profiles = profiles
        self._proactive_tiers = proactive_tiers
        self._boundaries: dict[RelationTier, float] = {
            "familiar": float(config.tier_boundaries["familiar"]),
            "close": float(config.tier_boundaries["close"]),
            "bestie": float(config.tier_boundaries["bestie"]),
        }

    def set_tier_boundaries(self, boundaries: dict[str, float]) -> None:
        """热更档位边界副本（app config 是唯一真源，引擎持有副本）。"""
        self._boundaries = {
            "familiar": float(boundaries["familiar"]),
            "close": float(boundaries["close"]),
            "bestie": float(boundaries["bestie"]),
        }

    def get(self, user_id: str) -> RelationState:
        profile = self._profiles.get(user_id)
        pristine = (
            profile.get("interactions", 0) == 0
            and float(profile.get("last_scored_at", 0.0)) == 0.0
            and float(profile.get("affinity", 0.0)) == DEFAULT_PROFILE["affinity"]
            and float(profile.get("trust", 0.0)) == DEFAULT_PROFILE["trust"]
            and not profile.get("relation")
        )
        # 未打过分的画像使用配置的初始值；已有分数沿用画像持久化值。
        # 初始值同时写进两个维度，否则第一次 apply() 按 composite() 重算会把分数打回 50。
        affinity = float(profile.get("affinity", DEFAULT_PROFILE["affinity"]))
        trust = float(profile.get("trust", DEFAULT_PROFILE["trust"]))
        if pristine:
            affinity = trust = float(self._config.initial_score)
        score = float(self._config.initial_score) if pristine else float(profile.get("score", 50.0))
        return RelationState(
            user_id=user_id,
            affinity=affinity,
            trust=trust,
            score=score,
            tier=self.tier_of(score, self._boundaries),
            last_scored_at=float(profile.get("last_scored_at", 0.0)),
            last_delta_at=float(profile.get("last_delta_at", 0.0)),
        )

    def composite(self, affinity: float, trust: float) -> float:
        total = self._config.affinity_weight + self._config.trust_weight
        if total <= 0:
            return 0.0
        return (
            affinity * self._config.affinity_weight + trust * self._config.trust_weight
        ) / total

    @staticmethod
    def tier_of(score: float, boundaries: dict[RelationTier, float]) -> RelationTier:
        """从高到低短路；边界值归高档。"""
        if score >= boundaries["bestie"]:
            return "bestie"
        if score >= boundaries["close"]:
            return "close"
        if score >= boundaries["familiar"]:
            return "familiar"
        return "stranger"

    def tier_spec(self, user_id: str) -> TierSpec:
        tier = self.get(user_id).tier
        return TierSpec(
            tier=tier,
            label=_TIER_LABELS[tier],
            # stranger 档没有边界值（低于 familiar 门槛），取 0 而不是抛 KeyError
            min_score=float(self._boundaries.get(tier, 0.0)),
            directive=_TIER_DIRECTIVES[tier],
            proactive_interval_s=int(self._proactive_tiers.get(tier, 0)),
        )

    def directive(self, user_id: str) -> str:
        return _TIER_DIRECTIVES[self.get(user_id).tier]

    def apply(
        self, user_id: str, delta: ScoreDelta, scored_at: float, *, refresh: bool = True
    ) -> RelationState:
        """clamp 后重算综合分与档位；分数下降时指令段自动收紧。

        ``refresh=False``：只改分数，不动 ``last_scored_at``（规则兜底不该续上 LLM 打分冷却）。
        """
        before = self.get(user_id)
        affinity = _clamp(before.affinity + delta.affinity_delta, 0.0, 100.0)
        trust = _clamp(before.trust + delta.trust_delta, 0.0, 100.0)
        score = self.composite(affinity, trust)
        tier = self.tier_of(score, self._boundaries)
        last_scored = scored_at if refresh else before.last_scored_at
        self._profiles.apply_relation_delta(
            user_id, affinity, trust, score, tier, scored_at, last_scored_at=last_scored
        )
        return RelationState(
            user_id=user_id,
            affinity=affinity,
            trust=trust,
            score=score,
            tier=tier,
            last_scored_at=last_scored,
            last_delta_at=scored_at,
        )


class RelationScorer:
    """共用主 LLM provider；冷却/超时/解析失败一律规则兜底，零重试。"""

    def __init__(self, llm: LLMProvider, config: RelationConfig, engine: RelationEngine) -> None:
        self._llm = llm
        self._config = config
        self._engine = engine
        # 冷却占位：并发会话同时打分时，先占位再调 LLM，避免冷却被并发绕过
        self._reserved: dict[str, float] = {}

    def _try_reserve(self, user_id: str, now: float) -> bool:
        last = float(self._engine._profiles.get_relation(user_id).get("last_scored_at", 0.0))
        # 过期的占位顺手清掉：用户来来去去，占位表不能只增不减
        cooldown = self._config.scoring_cooldown_seconds
        self._reserved = {
            key: stamp for key, stamp in self._reserved.items() if now - stamp < cooldown
        }
        last = max(last, self._reserved.get(user_id, 0.0))
        if last > 0 and now - last < cooldown:
            return False
        self._reserved[user_id] = now
        return True

    async def score(self, turn: ScoreTurn) -> ScoreDelta:
        fallback = self.rule_fallback(turn, self._config.delta_limit)
        if not self._config.llm_scoring:
            return fallback
        if not self._try_reserve(turn.user_id, time.time()):
            return fallback
        payload = {
            "affinity": self._engine.get(turn.user_id).affinity,
            "trust": self._engine.get(turn.user_id).trust,
            "emotion_label": turn.emotion_label,
            "user_text": turn.user_text,
            "reason_hint": "结合当前情绪与互动质量给出小幅增量",
        }
        messages: list[Message] = [
            {"role": "system", "content": _SCORE_PROMPT},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]
        try:
            reply = await run_with_timeout(
                self._llm.chat(messages, temperature=0.0, max_tokens=128),
                timeout=self._config.scoring_timeout_seconds,
            )
        except asyncio.TimeoutError:
            logger.warning("关系打分超时，回退规则: reason=timeout")
            return fallback
        except Exception as exc:  # noqa: BLE001 — 异常对象不进日志正文，只记类型
            logger.warning("关系打分失败，回退规则: reason=%s", type(exc).__name__)
            return fallback
        parsed = self.parse_llm_reply(reply, self._config.delta_limit)
        if parsed is None:
            logger.warning("关系打分返回无效 JSON，回退规则: reason=invalid_reply")
            return fallback
        return parsed

    @staticmethod
    def parse_llm_reply(text: str, delta_limit: float = 5.0) -> ScoreDelta | None:
        """正则截首个 JSON 对象后严格校验；NaN / Inf 一律拒绝。"""
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match is None:
            return None
        try:
            data = json.loads(match.group(0))
            affinity = float(data["affinity_delta"])
            trust = float(data["trust_delta"])
            reason = data["reason"]
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            return None
        if not (math.isfinite(affinity) and math.isfinite(trust)):
            return None
        if abs(affinity) > delta_limit or abs(trust) > delta_limit:
            return None
        if not isinstance(reason, str) or len(reason) > 200:
            return None
        return ScoreDelta(affinity, trust, reason, "llm")

    @staticmethod
    def rule_fallback(turn: ScoreTurn, delta_limit: float = 5.0) -> ScoreDelta:
        """保守增量：情绪定好感，互动与历史定信任，负面词扣信任。"""
        if turn.emotion_label == "happy":
            affinity = 1.0
        elif turn.emotion_label in ("sad", "angry", "anxious"):
            affinity = -1.0
        else:
            affinity = 0.0
        trust = 0.0
        if turn.interaction_count >= 10:
            trust += 0.5
        if turn.history_turn_count >= 20:
            trust += 0.5
        if any(word in turn.user_text for word in ("投诉", "讨厌", "别烦")):
            trust -= 1.0
        affinity = _clamp(affinity, -delta_limit, delta_limit)
        trust = _clamp(trust, -delta_limit, delta_limit)
        return ScoreDelta(affinity, trust, "规则兜底：情绪与互动统计", "rule")
