"""脱敏层：自己记忆不改写、按段 fail-closed、残留 token 丢段（含变异验证）。"""

import asyncio

import pytest

from edream.core.privacy import (
    PrivacySanitizer,
    RecipientRef,
    SourceMemoryRef,
    _has_residual,
)
from edream.core.relation import RelationScorer
from edream.llm import LLMProvider
from edream.memory.store import MemoryHit


class ScriptedProvider(LLMProvider):
    name = "scripted"

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = 0

    async def chat(self, messages, **kwargs):
        self.calls += 1
        if not self.outputs:
            raise AssertionError("意外的 LLM 调用")
        value = self.outputs.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


def _hit(user_id="10001", name="小明", text="小明说他养了猫"):
    return MemoryHit(text=text, score=0.5, metadata={"group_id": "555"}, user_id=user_id, sender_name=name)


def _ref(hits, recipient_id="20002", recipient_name="小寒", disclose=True):
    return SourceMemoryRef(
        recipient=RecipientRef(recipient_id, recipient_name),
        hits=tuple(hits),
        tier="close",
        disclose_private_memory=disclose,
    )


async def test_no_source_returns_verbatim_without_llm():
    provider = ScriptedProvider([])
    sanitizer = PrivacySanitizer(provider)
    assert await sanitizer.sanitize("我和你说过我的猫", None) == "我和你说过我的猫"
    assert await sanitizer.sanitize("", None) is None
    assert provider.calls == 0


async def test_own_memory_not_sanitized():
    provider = ScriptedProvider([])
    sanitizer = PrivacySanitizer(provider)
    own = _hit(user_id="20002", name="小寒", text="我自己养了猫")
    result = await sanitizer.sanitize("- 小寒养了猫", _ref([own]))
    assert result == "- 小寒养了猫"
    assert provider.calls == 0


async def test_third_party_segment_rewritten_others_untouched():
    provider = ScriptedProvider(["有朋友提过类似的事。"])
    sanitizer = PrivacySanitizer(provider)
    reply = "是小寒的猫。\n[来源：小明(10001)] 小明养了猫"
    result = await sanitizer.sanitize(reply, _ref([_hit()]))
    assert result == "是小寒的猫。\n有朋友提过类似的事。"
    assert "[来源：" not in result
    assert provider.calls == 1


async def test_disclose_disabled_drops_only_foreign_segments():
    provider = ScriptedProvider([])
    sanitizer = PrivacySanitizer(provider)
    reply = "我挺好的。\n[来源：小明(10001)] 小明养了猫"
    result = await sanitizer.sanitize(reply, _ref([_hit()], disclose=False))
    assert result == "我挺好的。"
    assert provider.calls == 0
    assert await sanitizer.sanitize("[来源：小明(10001)] 小明养了猫", _ref([_hit()], disclose=False)) is None


async def test_residual_token_drops_segment_and_all_dropped_returns_none():
    provider = ScriptedProvider(["小明（10001）说过他有猫"])
    sanitizer = PrivacySanitizer(provider)
    reply = "[来源：小明(10001)] 小明养了猫"
    assert await sanitizer.sanitize(reply, _ref([_hit()])) is None


async def test_numeric_and_time_residual_are_rejected():
    provider = ScriptedProvider(["2024年3月5日 12:30 有朋友说过一件事"])
    sanitizer = PrivacySanitizer(provider)
    assert await sanitizer.sanitize("小明养了猫", _ref([_hit()])) is None


def test_12_digit_group_id_residual_is_rejected():
    """群号可达 12 位；LLM 改写残留 12 位裸数字时硬规则必须扫出（Spec §5.3）。"""
    assert _has_residual("有朋友在 123456789012 群里提过", (), RecipientRef("20002")) is True
    assert _has_residual("有朋友提过一件事", (), RecipientRef("20002")) is False


async def test_recipient_own_token_not_treated_as_residual():
    provider = ScriptedProvider(["你（20002）和有朋友聊过"])
    sanitizer = PrivacySanitizer(provider)
    result = await sanitizer.sanitize("你和小明聊过", _ref([_hit()], recipient_id="20002"))
    assert result == "你（20002）和有朋友聊过"


async def test_llm_failure_fail_closed():
    sanitizer = PrivacySanitizer(ScriptedProvider([asyncio.TimeoutError()]))
    assert await sanitizer.sanitize("小明养了猫", _ref([_hit()])) is None


def test_mutation_guard_hard_scan_is_load_bearing(monkeypatch):
    """把硬规则扫描去掉后，同一个残留用例必须失去防护（变异验证）。"""
    token_ref = _ref([_hit()])
    assert _has_residual("有朋友提过小明的事", ("小明", "10001"), token_ref.recipient) is True
    monkeypatch.setattr("edream.core.privacy._has_residual", lambda *args: False)
    from edream.core import privacy

    async def probe():
        sanitizer = PrivacySanitizer(ScriptedProvider(["有朋友提过小明的事"]))
        return await sanitizer.sanitize("小明养了猫", token_ref)

    assert asyncio.run(probe()) == "有朋友提过小明的事"
    assert privacy._has_residual  # 恢复由 monkeypatch 生命周期完成
