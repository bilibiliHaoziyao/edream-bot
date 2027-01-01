"""反思任务：周期性按用户逐个蒸馏长期记忆，更新该用户自己的画像。

链路：按用户分组取近期记忆 -> 每个用户单独一次 LLM 蒸馏 -> 只应用该用户的画像 patch。
不同用户的记忆绝不放进同一次请求；全局人格自动改写与全局反思要点写入均已停用
（人格微调由管理员在 WebUI 手动触发，见 persona_tune.py）。
LLM 失败 / 解析失败一律静默降级：记日志、跳过该用户，不写任何状态。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from edream.llm.base import LLMProvider, Message
from edream.memory.persona import PersonaStore
from edream.memory.profile import UserProfileStore
from edream.memory.store import LongTermMemory

if TYPE_CHECKING:  # 仅类型标注：memory 层不反向 import core
    from edream.core.agent import AgentCore

logger = logging.getLogger("edream.memory")

# 人格进化记录：人设微调建议追加在基础人格之后，累计上限（字符），超限丢最旧的建议。
# 基础人格（用户写的角色卡）永远原样保留，不参与截断。
MAX_PERSONA_NOTES_LEN = 2000
_EVOLUTION_HEADER = "【反思进化记录】"

_SYSTEM_PROMPT = (
    "你是记忆蒸馏器。下面只给你一位用户自己的近期记忆，输出 JSON，格式：\n"
    '{"profile_updates": {"<user_id>": {"nickname": "昵称或空", "preferences": ["兴趣关键词"], "relation": "关系概述或空"}}}\n'
    "只输出 JSON，不要输出其他内容。画像只写有依据的更新，没有依据就不要出现在 profile_updates 里。"
)
# 单轮反思最多处理多少个用户（近期有记忆的用户按最近活跃排序）
MAX_REFLECT_USERS = 20

# 画像允许被反思更新的字段（interactions 等运行时字段由互动链路维护，禁止覆盖）
_ALLOWED_PROFILE_KEYS = {"nickname", "preferences", "relation"}
# 蒸馏输入里单条记忆的字符上限
_MAX_MEMORY_LINE_CHARS = 500
# 人格建议：限长并拒掉明显的「改写指令」类内容（它会进 system prompt 并持久化）
_MAX_PERSONA_SUGGESTION_CHARS = 200
_INJECTION_MARKERS = (
    "ignore previous",
    "ignore all",
    "disregard",
    "system prompt",
    "忽略之前",
    "忽略以上",
    "忽略上面",
    "系统提示词",
    "系统指令",
)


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


def _sanitize_persona_suggestion(value: object) -> str:
    """反思产出的人格建议要进 system prompt 并落库，先过一遍：压成一行、限长、拒掉
    明显的指令注入。聊天内容能被 LLM 蒸馏成建议，不设防等于给所有人留了持久化后门。
    """
    if not isinstance(value, str):
        return ""
    note = " ".join(value.split())
    if not note or _EVOLUTION_HEADER in note:
        return ""
    lowered = note.lower()
    if any(marker in lowered for marker in _INJECTION_MARKERS):
        logger.warning("反思任务丢弃了疑似指令注入的人格建议")
        return ""
    return note[:_MAX_PERSONA_SUGGESTION_CHARS]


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
        agent: AgentCore | None = None,
        persona_store: PersonaStore | None = None,
        interval: float = 86400.0,
        recent_count: int = 50,
    ) -> None:
        self._memory = memory
        self._profiles = profiles
        self._llm = llm
        self._agent = agent
        self._persona_store = persona_store
        self._interval = float(interval)
        self._recent_count = int(recent_count)
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()

    @property
    def interval(self) -> float:
        return self._interval

    @property
    def recent_count(self) -> int:
        return self._recent_count

    def configure(
        self, *, interval: float | None = None, recent_count: int | None = None
    ) -> None:
        """热更反思周期 / 取用条数；周期变化时按新间隔重新计时。"""
        changed = False
        if interval is not None:
            self._interval = float(interval)
            changed = True
        if recent_count is not None:
            self._recent_count = int(recent_count)
        if changed:
            self._wake.set()

    # ---------- 蒸馏 ----------

    async def reflect(self) -> ReflectionResult:
        """执行一次反思：按用户隔离逐个蒸馏，只更新该用户自己的画像。

        不同用户的记忆绝不进入同一次 LLM 请求；不再产出全局人格建议，也不写全局
        反思要点。无记忆或失败时返回空结果。
        """
        user_ids = self._memory.recent_users(limit=MAX_REFLECT_USERS)
        if not user_ids:
            logger.debug("反思任务：近期无记忆，跳过本轮")
            return ReflectionResult()

        applied: dict[str, dict] = {}
        for user_id in user_ids:
            hits = self._memory.recent(limit=self._recent_count, user_id=user_id)
            if not hits:
                continue
            try:
                update = await self._reflect_one(user_id, hits)
            except Exception:  # noqa: BLE001 — 单个用户失败不影响其余用户
                logger.warning("反思任务单个用户处理失败: reason=reflect_error")
                continue
            if update:
                applied[user_id] = update
        return ReflectionResult(profile_updates=applied)

    async def _reflect_one(self, user_id: str, hits: list) -> dict:
        """对单个用户的近期记忆做一次蒸馏，返回已应用的画像（无更新返回空 dict）。"""
        # 单条记忆限长并压成一行：超长消息 × N 条会把蒸馏上下文撑爆，也会伪造结构行
        user_lines = "\n".join(
            f"[{user_id}] {' '.join(hit.text.split())[:_MAX_MEMORY_LINE_CHARS]}"
            for hit in hits
        )
        messages: list[Message] = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": f"该用户的近期记忆：\n{user_lines}"},
        ]
        try:
            reply = await self._llm.chat(messages, temperature=0.2)
        except Exception as exc:  # noqa: BLE001 — LLM 失败静默降级，跳过本轮
            logger.warning("反思任务 LLM 调用失败，跳过本轮: %s", exc)
            return {}

        data = extract_json(reply)
        if data is None:
            logger.warning("反思任务 LLM 输出无法解析为 JSON，跳过本轮")
            return {}

        applied: dict = {}
        raw_updates = data.get("profile_updates")
        # 只允许改本次反思的这个用户：LLM 输出里的其它 user_id 一律丢弃
        patch = (
            raw_updates.get(user_id) if isinstance(raw_updates, dict) else None
        )
        clean = sanitize_profile_patch(patch)
        if not clean:
            return {}
        try:
            applied = self._profiles.update(user_id, clean)
        except Exception:  # 画像更新失败不影响其余用户
            logger.exception("反思任务更新用户画像失败")
        return applied

    # ---------- 调度 ----------

    async def run_loop(self) -> None:
        """反思主循环，按 interval 周期执行，永不因单轮异常中断。"""
        reschedule = False
        while True:
            if not reschedule:
                try:
                    await self.reflect()
                except Exception:
                    logger.exception("反思任务异常，将在下一周期重试")
            reschedule = await self._wait_next()

    async def _wait_next(self) -> bool:
        """等到下一轮；周期被热更时立刻醒来并按新间隔重新计时（返回 True，不立即反思）。"""
        self._wake.clear()
        if self._interval <= 0:
            await self._wake.wait()
            return True
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=self._interval)
        except TimeoutError:
            return False
        return True

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def cancel(self) -> None:
        """同步取消后台循环（热更关闭反思用，不等循环退出）。"""
        if self._task is None:
            return
        self._task.cancel()
        self._task = None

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
