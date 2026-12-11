"""emotion 模块：情绪识别与决策指引。"""

from edream.emotion.engine import (
    EMOTION_DIRECTIVES,
    EmotionEngine,
    EmotionFallback,
    EmotionLabel,
    EmotionState,
    LLMEmotionFallback,
    directive_for,
    parse_fallback_reply,
    rules_analyze,
)

__all__ = [
    "EMOTION_DIRECTIVES",
    "EmotionEngine",
    "EmotionFallback",
    "EmotionLabel",
    "EmotionState",
    "LLMEmotionFallback",
    "directive_for",
    "parse_fallback_reply",
    "rules_analyze",
]
