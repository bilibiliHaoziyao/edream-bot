"""定时重启计划：按「固定间隔」或「每天固定时刻」决定什么时候重启服务。

纯函数实现，服务主循环每几十秒轮询一次；配置热更后下一轮轮询自动按新值计算。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_hhmm(text: str) -> tuple[int, int] | None:
    """解析 ``HH:MM``；空串或格式不对返回 None。"""
    match = _HHMM_RE.match((text or "").strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def valid_hhmm(text: str) -> bool:
    """空串（不启用）或合法的 ``HH:MM``。"""
    raw = (text or "").strip()
    return raw == "" or parse_hhmm(raw) is not None


def next_restart_at(
    now: datetime,
    *,
    started_at: datetime,
    last_triggered: datetime | None,
    interval_hours: float,
    at: str,
) -> datetime | None:
    """下一次应触发重启的时刻；两条规则都没启用时返回 None。

    - ``interval_hours > 0``：从上次重启（没有则从本次启动）起算的固定间隔；
    - ``at = "HH:MM"``：每天这个时刻重启一次；服务在该时刻之后才启动的，今天不再补触发。
    """
    candidates: list[datetime] = []
    if interval_hours > 0:
        base = last_triggered or started_at
        candidates.append(base + timedelta(hours=float(interval_hours)))
    hh, mm = parse_hhmm(at) or (-1, -1)
    if hh >= 0:
        today = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        # 今天这个时刻已经触发过，或者启动时就已经过了这个时刻 → 挪到明天
        if today > started_at and (last_triggered is None or last_triggered < today):
            candidates.append(today)
        else:
            candidates.append(today + timedelta(days=1))
    return min(candidates) if candidates else None


def restart_due(
    now: datetime,
    *,
    started_at: datetime,
    last_triggered: datetime | None,
    interval_hours: float,
    at: str,
) -> bool:
    """现在是否到了重启时刻。"""
    target = next_restart_at(
        now,
        started_at=started_at,
        last_triggered=last_triggered,
        interval_hours=interval_hours,
        at=at,
    )
    return target is not None and now >= target
