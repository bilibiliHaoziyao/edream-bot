"""平台 adapter 的运行时托管：配置改了就在运行中启停 / 重建，不用重启服务。

`edream start` 启动时用它拉起所有启用的 adapter；WebUI 改了 `adapters.*` 之后，
配置热更把变更交给它按平台对齐——停掉被关的、重建参数变了的、启动新开的。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Callable, Iterable

from edream.adapters.base import QQAdapter
from edream.adapters.official import QQOfficialAdapter
from edream.adapters.onebot import OneBotAdapter
from edream.config import AppConfig
from edream.core.agent import AgentCore

logger = logging.getLogger("edream.adapters")

PLATFORMS = ("qq_official", "qq_onebot")

Builder = Callable[[AppConfig, AgentCore], QQAdapter]


def default_builders() -> dict[str, Builder]:
    return {
        "qq_official": lambda config, agent: QQOfficialAdapter(
            config.adapters.qq_official, agent
        ),
        "qq_onebot": lambda config, agent: OneBotAdapter(config.adapters.qq_onebot, agent),
    }


class AdapterSupervisor:
    """按配置对齐 adapter 生命周期；`adapters` 是原地维护的活列表，供状态展示读取。"""

    def __init__(
        self,
        config: AppConfig,
        agent: AgentCore,
        builders: dict[str, Builder] | None = None,
    ) -> None:
        self._config = config
        self._agent = agent
        self._builders = builders or default_builders()
        self._running: dict[str, QQAdapter] = {}
        self._lock = asyncio.Lock()
        self.adapters: list[QQAdapter] = []

    def _wanted(self) -> list[str]:
        """当前配置下应该跑着的平台（保持固定顺序）。"""
        return [
            platform
            for platform in PLATFORMS
            if getattr(self._config.adapters, platform).enabled
        ]

    def _touched(self, changed: Iterable[str]) -> set[str]:
        touched: set[str] = set()
        for path in changed:
            parts = path.split(".")
            if len(parts) > 1 and parts[0] == "adapters" and parts[1] in PLATFORMS:
                touched.add(parts[1])
        return touched

    def _sync_list(self) -> None:
        self.adapters[:] = list(self._running.values())

    async def _start_one(self, platform: str) -> None:
        build = self._builders.get(platform)
        if build is None:
            logger.warning("未知的平台接入: %s", platform)
            return
        adapter: QQAdapter | None = None
        try:
            adapter = build(self._config, self._agent)
            await adapter.start()
        except Exception:  # noqa: BLE001 — 单个平台起不来不影响其它平台与服务
            logger.exception("平台接入 %s 启动失败", platform)
            # 启动失败可能已经挂了出站通道：必须摘掉，否则回复会发给一个没跑起来的接入
            self._agent.unregister_reply_handler(platform)
            if adapter is not None:
                try:
                    await adapter.stop()
                except Exception:  # noqa: BLE001
                    logger.exception("平台接入 %s 启动失败后的清理异常", platform)
            return
        self._running[platform] = adapter
        self._sync_list()
        logger.info("平台接入 %s 已启动", platform)

    async def _stop_one(self, platform: str) -> None:
        adapter = self._running.pop(platform, None)
        if adapter is not None:
            try:
                await adapter.stop()
            except Exception:  # noqa: BLE001 — 停不掉也要把出站通道摘掉，避免回给已停的接入
                logger.exception("平台接入 %s 停止失败", platform)
        # 没有运行记录也要摘：启动失败留下的悬挂通道只有这里能清
        self._agent.unregister_reply_handler(platform)
        self._sync_list()
        if adapter is not None:
            logger.info("平台接入 %s 已停止", platform)

    async def apply(self, changed: Iterable[str] | None = None) -> None:
        """按当前配置对齐；`changed` 给配置点路径时只动受影响的平台。"""
        wanted = self._wanted()
        touched = None if changed is None else self._touched(changed)
        async with self._lock:
            for platform in PLATFORMS:
                if touched is not None and platform not in touched:
                    continue
                if platform in wanted:
                    # 连接参数在构造期捕获：先停旧的再按新配置重建
                    await self._stop_one(platform)
                    await self._start_one(platform)
                else:
                    await self._stop_one(platform)

    async def start_all(self) -> None:
        await self.apply()

    async def stop_all(self) -> None:
        async with self._lock:
            for platform in PLATFORMS:
                await self._stop_one(platform)
