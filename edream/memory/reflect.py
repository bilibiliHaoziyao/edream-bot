"""反思任务：周期性从长期记忆蒸馏「用户画像更新 + 人格微调建议」。

链路：取近期记忆 -> LLM 蒸馏出结构化 JSON -> 应用画像 patch + 人格进化
（agent.set_persona_prompt 生效并经 PersonaStore 持久化，重启恢复）。
LLM 失败 / 解析失败一律静默降级：记日志、跳过本轮，不写任何状态。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from edream.memory.persona import PersonaStore
from edream.memory.profile import UserProfileStore
from edream.memory.store import LongTermMemory
from edream.llm.base import LLMProvider, Message

if TYPE_CHECKING:  # 仅类型标注：memory 层不反向 import core
    from edream.core.agent import AgentCore

logger = logging.getLogger("edream.memory")

# 人格进化记录：反思建议追加在基础人格之后，累计上限（字符），超限丢最旧的建议。
# 基础人格（用户写的角色卡）永远原样保留，不参与截断。
MAX_PERSONA_NOTES_LEN = 2000
_EVOLUTION_HEADER = "【反思进化记录】"

_SYSTEM_PROMPT = (
    "你是记忆蒸馏器。根据给定的近期对话记忆，输出 JSON，格式：\n"
    '{"persona_suggestion": "对 AI 人格的一段微调补充（结合用户偏好，1-3 句话，没有就输出空字符串）",\n'
    ' "profile_updates": {"<user_id>": {"nickname": "昵称或空", "preferences": ["兴趣关键词"], "relation": "关系概述或空"}},\n'
    ' "insights": ["稳定事实结论", ...]}\n'
    "只输出 JSON，不要输出其他内容。画像只写有依据的更新，没有依据的用户不要出现在 profile_updates 里。"
)

# 画像允许被反思更新的字段（interactions 等运行时字段由互动链路维护，禁止覆盖）
_ALLOWED_PROFILE_KEYS = {"nickname", "preferences", "relation"}
# 蒸馏输入里单条记忆的字符上限
_MAX_MEMORY_LINE_CHARS = 500


@dataclass(frozen=True)
class ReflectionResult:
    """一次反思的结构化产出。"""

    insights: list[str] = field(default_factory=list)
    profile_updates: dict[str, dict] = field(default_factory=dict)
    persona_prompt: str | None = None


def extract_json(text: str) -> dict | None:
    """从 LLM 回复中提取首个 JSON 对象；失败返回 None。"""
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def sanitize_profile_patch(patch: object) -> dict:
    """过滤画像 patch：只保留白名单字段且类型正确。"""
    if not isinstance(patch, dict):
        return {}
    clean: dict = {}
    for key in _ALLOWED_PROFILE_KEYS:
        value = patch.get(key)
        if key == "preferences":
            if isinstance(value, list) and all(isinstance(v, str) for v in value):
                clean[key] = [v.strip() for v in value if v.strip()]
        elif isinstance(value, str) and value.strip():
            clean[key] = value.strip()
    return clean


def build_next_persona_prompt(current: str | None, suggestion: str) -> str:
    """把人格微调建议追加到现有 prompt 之后；建议区超限时丢最旧的，基础人格原样保留。"""
    note = suggestion.strip()
    if not current:
        return note
    base, notes = _split_persona(current)
    notes.append(note)
    kept: list[str] = []
    budget = MAX_PERSONA_NOTES_LEN
    for item in reversed(notes):
        if len(item) > budget:
            break
        budget -= len(item)
        kept.append(item)
    if not kept:  # 单条建议就超限时只保留它自己（截断）
        kept.append(notes[-1][:MAX_PERSONA_NOTES_LEN])
    kept.reverse()
    return f"{base}\n{_EVOLUTION_HEADER}\n" + "\n".join(kept)


def _split_persona(prompt: str) -> tuple[str, list[str]]:
    """拆出基础人格与已累积的进化记录（没有记录时整体都是基础人格）。"""
    base, marker, tail = prompt.partition(f"\n{_EVOLUTION_HEADER}\n")
    if not marker:
        return prompt, []
    return base, [line.strip() for line in tail.splitlines() if line.strip()]


class ReflectionTask:
    """周期性反思：蒸馏长期记忆，更新画像与人格；失败静默跳过本轮。"""

    def __init__(
        self,
        memory: LongTermMemory,
        profiles: UserProfileStore,
        llm: LLMProvider,
        agent: "AgentCore | None" = None,
        persona_store: PersonaStore | None = None,
        interval: float = 86400.0,
        recent_count: int = 50,
    ) -> None:
        self._memory = memory
        self._profiles = profiles
        self._llm = llm
        self._agent = agent
        self._persona_store = persona_store
        self._interval = interval
        self._recent_count = recent_count
        self._task: asyncio.Task[None] | None = None

    # ---------- 蒸馏 ----------

    async def reflect(self) -> ReflectionResult:
        """执行一次反思，返回结构化结果；无记忆或失败时返回空结果。"""
        recent = self._memory.recent(limit=self._recent_count)
        if not recent:
            logger.debug("反思任务：近期无记忆，跳过本轮")
            return ReflectionResult()

        # 单条记忆限长并压成一行：超长消息 × N 条会把蒸馏上下文撑爆，也会伪造结构行
        user_lines = "\n".join(
            f"[{hit.user_id or 'unknown'}] {' '.join(hit.text.split())[:_MAX_MEMORY_LINE_CHARS]}"
            for hit in recent
        )
        messages: list[Message] = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": f"近期记忆：\n{user_lines}"},
        ]
        try:
            reply = await self._llm.chat(messages, temperature=0.2)
        except Exception as exc:  # noqa: BLE001 — LLM 失败静默降级，跳过本轮
            logger.warning("反思任务 LLM 调用失败，跳过本轮: %s", exc)
            return ReflectionResult()

        data = extract_json(reply)
        if data is None:
            logger.warning("反思任务 LLM 输出无法解析为 JSON，跳过本轮")
            return ReflectionResult()

        applied: dict[str, dict] = {}
        for user_id, patch in (data.get("profile_updates") or {}).items():
            clean = sanitize_profile_patch(patch)
            if not user_id or not clean:
                continue
            try:
                applied[user_id] = self._profiles.update(user_id, clean)
            except Exception:  # noqa: BLE001 — 单个用户画像更新失败不影响其余
                logger.exception("反思任务更新用户画像失败: %s", user_id)

        persona_prompt: str | None = None
        suggestion = data.get("persona_suggestion")
        if isinstance(suggestion, str) and suggestion.strip():
            persona_prompt = build_next_persona_prompt(self._current_persona(), suggestion)
            if self._persona_store is not None:
                self._persona_store.save(persona_prompt)
            if self._agent is not None:
                self._agent.set_persona_prompt(persona_prompt)

        insights = [
            str(item).strip()
            for item in (data.get("insights") or [])
            if str(item).strip()
        ]
        return ReflectionResult(insights=insights, profile_updates=applied, persona_prompt=persona_prompt)

    def _current_persona(self) -> str | None:
        if self._agent is not None:
            return self._agent.persona_prompt
        if self._persona_store is not None:
            return self._persona_store.get()
        return None

    # ---------- 调度 ----------

    async def run_loop(self) -> None:
        """反思主循环，按 interval 周期执行，永不因单轮异常中断。"""
        while True:
            try:
                await self.reflect()
            except Exception:  # noqa: BLE001 — 反思失败不影响主循环
                logger.exception("反思任务异常，将在下一周期重试")
            await asyncio.sleep(self._interval)

    def start(self) -> None:
        """启动后台反思循环（幂等）。"""
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self.run_loop())

    async def stop(self) -> None:
        """停止后台反思循环。"""
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None
