"""提示词身份上下文：当前时间、对话对象昵称 / 头像、私聊 / 群聊场景人设。"""

from __future__ import annotations

from datetime import datetime

from edream.core.events import one_line

_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def format_current_time(timezone: str = "", now: datetime | None = None) -> str:
    """把当前时间格式化成提示词里的一行（时区留空用系统本地时区）。"""
    tz_name = (timezone or "").strip()
    if now is None:
        if tz_name:
            from zoneinfo import ZoneInfo

            now = datetime.now(ZoneInfo(tz_name))
        else:
            now = datetime.now().astimezone()
    elif tz_name:
        from zoneinfo import ZoneInfo

        now = now.astimezone(ZoneInfo(tz_name))
    weekday = _WEEKDAYS[now.weekday()]
    return f"当前时间：{now.strftime('%Y-%m-%d %H:%M')}（{weekday}）"


def build_scene_directive(chat_type: str, private_prompt: str, group_prompt: str) -> str:
    """按私聊 / 群聊场景追加对应的人设微调（留空不追加）。"""
    if chat_type == "group":
        extra = (group_prompt or "").strip()
        if extra:
            return f"群聊场景补充设定：{extra}"
        return ""
    extra = (private_prompt or "").strip()
    if extra:
        return f"私聊场景补充设定：{extra}"
    return ""


def build_identity_lines(
    speakers: list[tuple[str, str, str]],
) -> list[str]:
    """当前对话对象：昵称、user_id 与头像（均为空时不注入）。

    speakers 为 (user_id, nickname, avatar) 列表，全部经 one_line 压成单行，
    防止昵称 / 头像里的换行伪造身份行。
    """
    lines: list[str] = []
    seen: set[str] = set()
    for user_id, nickname, avatar in speakers:
        uid = one_line(user_id)
        if not uid or uid in seen:
            continue
        seen.add(uid)
        name = one_line(nickname) or uid
        line = f"正在和你对话的人：昵称「{name}」（user_id: {uid}）"
        avatar_url = one_line(avatar)
        if avatar_url:
            line += f"，头像：{avatar_url}"
        lines.append(line)
    return lines
