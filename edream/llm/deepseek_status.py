"""DeepSeek 服务状态：闲时 / 高峰时段判断 + 账户余额查询。

计费规则（官方文档）：北京时间周一至周五 9:00–12:00、14:00–18:00 为高峰时段，
其余时段（含周末）为空闲时段，空闲价格为高峰的一半。
余额接口：``GET {base_url}/user/balance``。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

# 北京时间固定 UTC+8（不依赖系统时区库）
_BEIJING = timezone(timedelta(hours=8))
_PEAK_WINDOWS = ((9, 0, 12, 0), (14, 0, 18, 0))
_BALANCE_TIMEOUT = 10.0


@dataclass(frozen=True)
class PeakState:
    peak: bool
    label: str
    window: str  # 当前 / 下一时段说明


def is_deepseek_base(base_url: str) -> bool:
    return "deepseek" in (base_url or "").lower()


def peak_state(now: datetime | None = None) -> PeakState:
    """按北京时间判断当前是高峰还是空闲，并给出下一时段切换时间。"""
    current = (now or datetime.now(_BEIJING)).astimezone(_BEIJING)
    weekday = current.weekday()  # 0=周一
    minutes = current.hour * 60 + current.minute
    if weekday >= 5:
        return PeakState(False, "空闲时段", "周末全天空闲")
    for start_h, start_m, end_h, end_m in _PEAK_WINDOWS:
        start = start_h * 60 + start_m
        end = end_h * 60 + end_m
        if start <= minutes < end:
            next_end = current.replace(hour=end_h, minute=end_m, second=0, microsecond=0)
            return PeakState(True, "高峰时段", f"空闲从 {next_end.strftime('%H:%M')} 开始")
    # 在空闲里：找下一个高峰开始
    upcoming = None
    for start_h, start_m, end_h, end_m in _PEAK_WINDOWS:
        start = start_h * 60 + start_m
        if minutes < start:
            upcoming = current.replace(hour=start_h, minute=start_m, second=0, microsecond=0)
            break
    if upcoming is None:
        # 今天高峰已过：下一个工作日 9:00
        days = 1
        while (weekday + days) % 7 >= 5:
            days += 1
        upcoming = (current + timedelta(days=days)).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
    return PeakState(False, "空闲时段", f"高峰从 {upcoming.strftime('%m-%d %H:%M')} 开始")


async def fetch_balance(
    base_url: str, api_key: str, *, timeout: float = _BALANCE_TIMEOUT
) -> dict:
    """查询 DeepSeek 账户余额；返回 {is_available, balances: [{currency, total, granted, topped_up}]}。"""
    if not base_url or not api_key:
        raise ValueError("缺少接口地址或 API 密钥")
    url = base_url.rstrip("/") + "/user/balance"
    async with httpx.AsyncClient(timeout=timeout, trust_env=True) as client:
        resp = await client.get(url, headers={"Authorization": f"Bearer {api_key}"})
        if resp.status_code >= 400:
            raise RuntimeError(f"余额查询失败：HTTP {resp.status_code}")
        data = resp.json()
    infos = data.get("balance_infos") or []
    balances = [
        {
            "currency": str(item.get("currency", "")),
            "total": str(item.get("total_balance", "")),
            "granted": str(item.get("granted_balance", "")),
            "topped_up": str(item.get("topped_up_balance", "")),
        }
        for item in infos
        if isinstance(item, dict)
    ]
    return {"is_available": bool(data.get("is_available", False)), "balances": balances}
