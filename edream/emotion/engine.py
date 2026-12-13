"""情绪引擎 v1：关键词规则打分 + 可选 LLM 兜底精判，纯函数化可测。"""

from __future__ import annotations

import json
import logging
import math
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass

from edream.config import EmotionConfig

logger = logging.getLogger("edream.emotion")

EmotionLabel = str  # happy / sad / angry / anxious / help / neutral

# 每个情绪的关键词与权重；分数 = 命中关键词权重之和
RULES: dict[EmotionLabel, tuple[tuple[str, float], ...]] = {
    "happy": (
        ("开心", 1.0), ("高兴", 1.0), ("快乐", 1.0), ("哈哈", 0.8),
        ("太好了", 1.0), ("兴奋", 0.8), ("幸福", 0.8), ("好耶", 0.8),
        ("棒", 0.6), ("喜欢", 0.5), ("嘻嘻", 0.6), ("太棒", 1.0),
    ),
    "sad": (
        ("难过", 1.0), ("伤心", 1.0), ("哭", 0.8), ("悲伤", 1.0),
        ("失落", 0.8), ("沮丧", 1.0), ("抑郁", 1.0), ("孤独", 0.8),
        ("emo", 0.8), ("好累", 0.7), ("心碎", 1.0),
    ),
    "angry": (
        ("生气", 1.0), ("愤怒", 1.0), ("恼火", 0.8), ("可恶", 0.7),
        ("讨厌", 0.7), ("气死", 1.0), ("滚", 0.8), ("暴躁", 0.8), ("火大", 0.8),
    ),
    "anxious": (
        ("焦虑", 1.0), ("紧张", 0.9), ("担心", 0.8), ("害怕", 0.9),
        ("恐慌", 1.0), ("压力", 0.8), ("不安", 0.8), ("烦躁", 0.8), ("睡不着", 0.7),
    ),
    "help": (
        ("帮帮我", 1.0), ("怎么办", 0.8), ("求助", 1.0), ("请教", 0.7),
        ("怎么解决", 1.0), ("如何", 0.4), ("不会", 0.5), ("帮忙", 0.7), ("支个招", 1.0),
    ),
}

# 各情绪对应的回复指引（注入决策上下文）
EMOTION_DIRECTIVES: dict[EmotionLabel, str] = {
    "happy": "检测到用户情绪高涨，回复可以一起分享喜悦，语气轻快。",
    "sad": "检测到用户情绪低落，回复应先关怀再解决问题，不要急着给建议。",
    "angry": "检测到用户情绪愤怒，回复应先接纳与安抚情绪，不评判、不火上浇油。",
    "anxious": "检测到用户情绪焦虑，回复应先给确定感与陪伴，再温和地帮用户梳理。",
    "help": "检测到用户在求助，回复应先共情一句，再给出清晰可执行的步骤。",
    "neutral": "用户情绪平稳，正常回应即可。",
}


@dataclass(frozen=True)
class EmotionState:
    """一次情绪分析的结果。"""

    label: EmotionLabel
    intensity: float  # [0, 1]


class EmotionFallback(ABC):
    """LLM 兜底精判的抽象接口，避免 emotion 模块直接依赖具体 LLM 实现。"""

    @abstractmethod
    async def refine(self, text: str) -> EmotionState:
        raise NotImplementedError


def rules_analyze(text: str) -> EmotionState:
    """纯规则打分：返回得分最高的情绪标签与归一化强度。"""
    lowered = text.strip().lower()
    if not lowered:
        return EmotionState(label="neutral", intensity=0.0)
    scores: dict[EmotionLabel, float] = {}
    for label, keywords in RULES.items():
        score = sum(weight for keyword, weight in keywords if keyword in lowered)
        if score > 0:
            scores[label] = score
    if not scores:
        return EmotionState(label="neutral", intensity=0.0)
    best_label = max(scores, key=lambda k: scores[k])
    best_score = scores[best_label]
    # 分数饱和到 1：每 4 分权重记为满强度
    intensity = min(1.0, best_score / 4.0)
    return EmotionState(label=best_label, intensity=intensity)


def parse_fallback_reply(text: str) -> EmotionState | None:
    """从 LLM 回复中解析 JSON 情绪判定；解析失败返回 None 由调用方回退规则结果。"""
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
        label = str(data["label"]).strip().lower()
        raw_intensity = data["intensity"]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None
    if label not in RULES and label != "neutral":
        return None
    # bool 不算数值（float(True) 会变成 1.0），非有限值一律拒绝
    if isinstance(raw_intensity, bool) or not isinstance(raw_intensity, (int, float)):
        return None
    intensity = float(raw_intensity)
    if not math.isfinite(intensity) or not 0.0 <= intensity <= 1.0:
        return None
    return EmotionState(label=label, intensity=intensity)


class EmotionEngine:
    """情绪引擎：规则先行，可选 LLM 兜底；离线默认纯规则。"""

    def __init__(
        self,
        config: EmotionConfig | None = None,
        fallback: EmotionFallback | None = None,
    ) -> None:
        self._config = config or EmotionConfig()
        self._fallback = fallback

    async def analyze(self, text: str) -> EmotionState:
        """分析文本情绪；规则命中强度达阈值且开启兜底时交 LLM 精判。"""
        state = rules_analyze(text)
        if (
            self._fallback is None
            or not self._config.llm_fallback
            or state.intensity < self._config.threshold
        ):
            return state
        try:
            refined = await self._fallback.refine(text)
        except Exception as exc:  # noqa: BLE001 — 兜底失败回退规则结果
            logger.warning("情绪 LLM 兜底失败，回退规则结果: %s", exc)
            return state
        if refined is None:
            return state
        return refined


def directive_for(state: EmotionState) -> str:
    """生成注入决策上下文的情绪指引。"""
    return f"（情绪：{state.label}，强度 {state.intensity:.2f}）{EMOTION_DIRECTIVES.get(state.label, EMOTION_DIRECTIVES['neutral'])}"


class LLMEmotionFallback(EmotionFallback):
    """用任意具备 chat 接口的 LLM provider 做情绪精判（鸭子类型，避免硬依赖）。"""

    _PROMPT = (
        "你是情绪分析器。判定用户消息的情绪标签（happy/sad/angry/anxious/help/neutral）"
        "与强度（0 到 1 的小数）。只输出 JSON，格式：{\"label\": \"...\", \"intensity\": 0.0}"
    )

    def __init__(self, llm: object) -> None:  # llm: LLMProvider（鸭子类型）
        self._llm = llm

    async def refine(self, text: str) -> EmotionState:
        reply = await self._llm.chat(  # type: ignore[attr-defined]
            [
                {"role": "system", "content": self._PROMPT},
                {"role": "user", "content": text},
            ],
            temperature=0.0,
        )
        return parse_fallback_reply(reply) or rules_analyze(text)
