"""情绪引擎：标签分类、强度区间、LLM 兜底与解析。"""

from edream.emotion.engine import (
    EmotionEngine,
    EmotionState,
    LLMEmotionFallback,
    directive_for,
    parse_fallback_reply,
    rules_analyze,
)


def _label_of(text: str) -> str:
    return rules_analyze(text).label


def test_happy_classification():
    for text in ("今天太开心了！", "哈哈这个好笑", "我高兴得睡不着"):
        assert _label_of(text) == "happy", text


def test_sad_classification():
    for text in ("我有点难过", "今天哭了一场", "感觉好孤独"):
        assert _label_of(text) == "sad", text


def test_angry_classification():
    for text in ("气死我了", "真的让人愤怒", "太可恶了"):
        assert _label_of(text) == "angry", text


def test_anxious_classification():
    for text in ("最近很焦虑", "有点担心明天的面试", "压力好大"):
        assert _label_of(text) == "anxious", text


def test_help_classification():
    for text in ("帮帮我吧", "这可怎么办", "请教一个问题"):
        assert _label_of(text) == "help", text


def test_neutral_classification():
    for text in ("今天星期三", "天气预报说多云", ""):
        assert _label_of(text) == "neutral", text


def test_intensity_within_range():
    import pytest

    for text in ("", "开心", "开心开心哈哈太棒了哈哈哈", "气死我了真的愤怒可恶"):
        state = rules_analyze(text)
        assert 0.0 <= state.intensity <= 1.0, state


def test_intensity_grows_with_keyword_hits():
    low = rules_analyze("有点开心")
    high = rules_analyze("太开心了哈哈好耶幸福快乐兴奋")
    assert high.intensity > low.intensity
    assert high.intensity == 1.0  # 饱和


def test_rules_analyze_pure_function():
    s1 = rules_analyze("我很开心")
    s2 = rules_analyze("我很开心")
    assert s1 == s2


async def test_llm_fallback_disabled_by_default():
    class NeverCalled:
        async def refine(self, text):  # pragma: no cover
            raise AssertionError("未开启兜底不应被调用")

    engine = EmotionEngine(fallback=NeverCalled())
    state = await engine.analyze("难过得不行")
    assert state.label == "sad"


async def test_llm_fallback_refines_above_threshold():
    class FakeFallback:
        async def refine(self, text):
            return EmotionState(label="anxious", intensity=0.9)

    config = _config(llm_fallback=True, threshold=0.3)
    engine = EmotionEngine(config, fallback=FakeFallback())
    state = await engine.analyze("紧张担心")  # 规则命中 anxious，兜底改为更高强度
    assert state.label == "anxious"
    assert state.intensity == 0.9


async def test_llm_fallback_skipped_below_threshold():
    class NeverCalled:
        async def refine(self, text):  # pragma: no cover
            raise AssertionError("低于阈值不应触发兜底")

    config = _config(llm_fallback=True, threshold=0.9)
    engine = EmotionEngine(config, fallback=NeverCalled())
    state = await engine.analyze("有点喜欢")  # 弱命中，强度低于阈值
    assert state.label == "happy"


async def test_llm_fallback_failure_falls_back_to_rules():
    class BrokenFallback:
        async def refine(self, text):
            raise RuntimeError("boom")

    config = _config(llm_fallback=True, threshold=0.3)
    engine = EmotionEngine(config, fallback=BrokenFallback())
    state = await engine.analyze("伤心欲绝")
    assert state.label == "sad"


def test_parse_fallback_reply_valid():
    state = parse_fallback_reply('好的，结果：{"label": "sad", "intensity": 0.7}')
    assert state is not None and state.label == "sad" and state.intensity == 0.7


def test_parse_fallback_reply_rejects_invalid():
    assert parse_fallback_reply("完全不是 JSON") is None
    assert parse_fallback_reply('{"label": "unknown_label", "intensity": 0.5}') is None
    assert parse_fallback_reply('{"label": "sad", "intensity": 5.0}') is None
    assert parse_fallback_reply('{"label": "sad"}') is None


async def test_llm_fallback_with_mock_provider():
    from edream.llm import MockProvider

    fallback = LLMEmotionFallback(MockProvider())
    state = await fallback.refine("我很开心")  # mock 不输出 JSON，回退规则结果
    assert state.label == "happy"


def test_directive_for():
    text = directive_for(EmotionState(label="sad", intensity=0.8))
    assert "关怀" in text
    assert "sad" in text
    neutral = directive_for(EmotionState(label="neutral", intensity=0.0))
    assert "平稳" in neutral


def _config(llm_fallback: bool, threshold: float):
    from edream.config import EmotionConfig

    return EmotionConfig(enabled=True, llm_fallback=llm_fallback, threshold=threshold)
