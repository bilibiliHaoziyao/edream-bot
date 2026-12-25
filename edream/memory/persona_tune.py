"""人设微调：根据 5–10 条他人消息 + 期望输出，让模型蒸馏一段人设补充建议并追加进人格。

复用反思任务的追加与防注入逻辑（build_next_persona_prompt / _sanitize_persona_suggestion）：
建议只追加到基础人格末尾的「反思进化记录」区，不覆盖用户写的基础人设。
LLM 失败 / 解析失败返回空建议，由调用方决定如何提示。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from edream.llm.base import LLMProvider, Message
from edream.memory.reflect import (
    _MAX_PERSONA_SUGGESTION_CHARS,
    _sanitize_persona_suggestion,
    build_next_persona_prompt,
    extract_json,
)

logger = logging.getLogger("edream.memory")

MIN_SAMPLES = 5
MAX_SAMPLES = 10
MAX_SAMPLE_CHARS = 1000

_SYSTEM_PROMPT = (
    "你是人设微调助手。用户会给出若干条「他人说的话」和「期望的回复风格/输出」。\n"
    "请总结为了让 AI 在这些对话里产出期望回复，人格设定还需要补充什么，"
    "写 1-3 句可直接追加到人设里的话（语气、用词、态度、边界），不要复述示例内容。\n"
    '只输出 JSON：{"suggestion": "人设补充，1-3 句话"}'
)


@dataclass(frozen=True)
class PersonaTuneResult:
    """一次人设微调的结果：清洗后的建议 + 追加后的完整人格。"""

    suggestion: str = ""
    persona_prompt: str | None = None


def clean_samples(messages: list[str]) -> list[str]:
    """清洗示例消息：去空白、压成单行、限长、丢弃空行。"""
    cleaned: list[str] = []
    for item in messages:
        text = " ".join(str(item or "").split())
        if text:
            cleaned.append(text[:MAX_SAMPLE_CHARS])
    return cleaned


async def tune_persona(
    llm: LLMProvider,
    current_persona: str,
    messages: list[str],
    expected: str,
) -> PersonaTuneResult:
    """让模型根据示例产出人设补充建议，并返回追加后的完整人格。

    示例条数不在 5–10 之间或期望输出为空时抛 ValueError（由 API 层转 400）。
    """
    samples = clean_samples(messages)
    if not MIN_SAMPLES <= len(samples) <= MAX_SAMPLES:
        raise ValueError(f"需要 {MIN_SAMPLES}–{MAX_SAMPLES} 条他人消息，当前 {len(samples)} 条")
    expectation = " ".join(str(expected or "").split())
    if not expectation:
        raise ValueError("期望输出不能为空")
    example_lines = "\n".join(f"{index}. {text}" for index, text in enumerate(samples, 1))
    user_content = (
        f"当前人格：{current_persona.strip() or '（空）'}\n\n"
        f"他人消息示例：\n{example_lines}\n\n"
        f"期望输出：{expectation}"
    )
    messages_payload: list[Message] = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]
    try:
        reply = await llm.chat(messages_payload, temperature=0.3)
    except Exception:  # noqa: BLE001 — LLM 失败只记类型，不把原文或示例写进日志
        logger.warning("人设微调 LLM 调用失败: reason=llm_error")
        return PersonaTuneResult()
    data = extract_json(reply)
    if data is None:
        logger.warning("人设微调 LLM 输出无法解析为 JSON，已跳过")
        return PersonaTuneResult()
    suggestion = _sanitize_persona_suggestion(data.get("suggestion"))
    if not suggestion:
        return PersonaTuneResult()
    return PersonaTuneResult(
        suggestion=suggestion[:_MAX_PERSONA_SUGGESTION_CHARS],
        persona_prompt=build_next_persona_prompt(current_persona, suggestion),
    )
