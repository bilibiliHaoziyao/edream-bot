"""唤醒门控：判断一条消息有没有「叫到」忆梦。

默认只有三类消息算唤醒：@ 了机器人、句首是 ``/``（指令）、以及主动引擎自己发起的
搭话（主动路径不经过本模块）。其余消息只进短期上下文，不触发模型决策——被唤醒时
忆梦仍然看得见前情，但不会插话。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from edream.core.events import MessageEvent

# 指令前缀：句首出现即唤醒，并交给指令注册表匹配
COMMAND_PREFIX = "/"
# 控制台（面板对话 / CLI）没有「点名」概念，一律视为已唤醒
CONSOLE_PLATFORM = "console"
# 匹配句首唤醒词时跳过的前导字符：空白与常见标点（「忆梦，在吗」也算点名）
_LEADING_NOISE = " \t\r\n，。！？、,.!?~～:：;；·…—-"


@dataclass(frozen=True)
class WakeDecision:
    """一条消息的唤醒判定。

    addressed 表示被明确点名（@ 或唤醒词）：点名之后可以直接写指令名，不必带 ``/``。
    """

    woken: bool
    addressed: bool
    reason: str  # at / command / word / private / console / disabled / asleep


def is_command(text: str) -> bool:
    """句首（忽略前导空白）是 ``/``。"""
    return (text or "").lstrip().startswith(COMMAND_PREFIX)


def unknown_commands(events: Iterable[MessageEvent], wake: Any) -> list[MessageEvent]:
    """没登记的 ``/指令``（@ 的不是忆梦时）：返回它们，不交给模型自由发挥。

    群里的 ``/指令`` 大多是发给别的机器人或别的群友的；没登记的指令交给模型只会
    编出错误内容（用户实际遇到的是假抽卡结果）。@ 了忆梦自己、或点名后省略斜杠
    的裸指令不在此列——那些照常交给模型判断。
    """
    if not getattr(wake, "enabled", True):
        return []
    strays: list[MessageEvent] = []
    for event in events:
        if event.platform == CONSOLE_PLATFORM:
            continue
        if event.is_at or not is_command(event.content):
            continue
        if leading_wake_word(event.content, getattr(wake, "words", ()) or ()):
            continue
        strays.append(event)
    return strays


def leading_wake_word(text: str, words: Iterable[str]) -> str | None:
    """句首命中的唤醒词（大小写不敏感，多个同时命中取最长）；没命中返回 None。"""
    body = (text or "").lstrip(_LEADING_NOISE).lower()
    if not body:
        return None
    matched: str | None = None
    for raw in words or ():
        word = str(raw).strip().lower()
        if not word or not body.startswith(word):
            continue
        if matched is None or len(word) > len(matched):
            matched = word
    return matched


def strip_wake_word(text: str, words: Iterable[str]) -> str:
    """去掉句首唤醒词及其后的标点空白，得到点名之后的正文。"""
    matched = leading_wake_word(text, words)
    if matched is None:
        return (text or "").strip()
    body = (text or "").lstrip(_LEADING_NOISE)
    return body[len(matched):].lstrip(_LEADING_NOISE).strip()


def evaluate(event: MessageEvent, wake: Any) -> WakeDecision:
    """按唤醒配置判定一条事件；wake 为 WakeConfig（缺字段时按默认值处理）。"""
    if not getattr(wake, "enabled", True):
        return WakeDecision(True, False, "disabled")
    if event.platform == CONSOLE_PLATFORM:
        return WakeDecision(True, False, "console")
    if event.is_at:
        return WakeDecision(True, True, "at")
    if is_command(event.content):
        return WakeDecision(True, False, "command")
    if leading_wake_word(event.content, getattr(wake, "words", ()) or ()):
        return WakeDecision(True, True, "word")
    if getattr(wake, "private_always", True) and not _is_group(event):
        return WakeDecision(True, False, "private")
    return WakeDecision(False, False, "asleep")


def _is_group(event: MessageEvent) -> bool:
    chat_type = event.chat_type or ("group" if event.group_id else "private")
    return chat_type == "group"
