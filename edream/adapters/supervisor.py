"""平台接入的运行时托管（0.4.6）：按实例对账，添加 / 修改 / 停用 / 删除都即时生效。

配置里的 ``adapters.instances`` 是「期望状态」，这里维护「实际在跑的实例」：
- 期望里有、实际没有 → 启动；
- 实际有、期望里没了或配置 / 实现变了 → 停掉（按新配置重建）；
- 启动失败只记错误，不影响其它实例；同一份配置失败过的不反复重试，改配置或手动重试才再来。

``adapters`` 是原地维护的活列表，供状态展示读取。
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any, Iterable

from edream.adapters.base import AdapterTypeSpec, BaseAdapter
from edream.adapters.registry import AdapterRegistry
from edream.config import AdapterInstanceConfig, AppConfig
from edream.core.agent import AgentCore

logger = logging.getLogger("edream.adapters")


@dataclass(frozen=True)
class AdapterState:
    """一个平台实例的运行状态（面板展示用）。"""

    id: str
    type: str
    name: str
    enabled: bool
    running: bool
    connected: bool
    error: str
    detail: str
    type_available: bool
    config: dict[str, Any]
    callback: dict[str, str]


@dataclass
class _Running:
    adapter: BaseAdapter
    fingerprint: str


class AdapterSupervisor:
    """按配置对齐 adapter 生命周期。"""

    def __init__(
        self,
        config: AppConfig,
        agent: AgentCore,
        registry: AdapterRegistry | None = None,
    ) -> None:
        self._config = config
        self._agent = agent
        self._registry = registry if registry is not None else AdapterRegistry()
        self._running: dict[str, _Running] = {}
        self._errors: dict[str, str] = {}
        self._failures: dict[str, str] = {}  # 实例 id -> 启动失败时的配置指纹
        self._lock = asyncio.Lock()
        self._started = False
        self.adapters: list[BaseAdapter] = []
        self._registry.set_on_change(self.types_changed)

    @property
    def registry(self) -> AdapterRegistry:
        return self._registry

    # ---------- 对账 ----------

    def _fingerprint(self, instance: AdapterInstanceConfig) -> str:
        return json.dumps(
            {
                "type": instance.type,
                "config": instance.config,
                "generation": self._registry.generation(instance.type),
            },
            sort_keys=True,
            ensure_ascii=False,
            default=str,
        )

    def _desired(self) -> dict[str, tuple[AdapterInstanceConfig, AdapterTypeSpec, str]]:
        desired: dict[str, tuple[AdapterInstanceConfig, AdapterTypeSpec, str]] = {}
        for instance in self._config.adapters.instances:
            if not instance.enabled:
                continue
            spec = self._registry.get(instance.type)
            if spec is None:
                continue  # 类型不可用：停掉后由 _mark_unavailable 记错误
            desired[instance.id] = (instance, spec, self._fingerprint(instance))
        return desired

    def _mark_unavailable(self) -> None:
        """启用着、但平台类型不在注册表里的实例记一条错误（插件未加载或已卸载）。"""
        for instance in self._config.adapters.instances:
            if instance.enabled and self._registry.get(instance.type) is None:
                self._errors[instance.id] = (
                    f"平台类型 {instance.type} 不可用（插件未加载或已卸载）"
                )

    def _sync_list(self) -> None:
        self.adapters[:] = [item.adapter for item in self._running.values()]

    async def _start_one(
        self, instance: AdapterInstanceConfig, spec: AdapterTypeSpec, fingerprint: str
    ) -> None:
        adapter: BaseAdapter | None = None
        try:
            adapter = spec.factory(instance.id, spec.validate_config(instance.config), self._agent)
            await adapter.start()
        except Exception as exc:  # noqa: BLE001 — 单个平台起不来不影响其它平台与服务
            logger.exception("平台接入 %s 启动失败", instance.id)
            # 启动失败可能已经挂了出站通道：必须摘掉，否则回复会发给一个没跑起来的接入
            self._agent.unregister_reply_handler(instance.id)
            if adapter is not None:
                try:
                    await adapter.stop()
                except Exception:  # noqa: BLE001
                    logger.exception("平台接入 %s 启动失败后的清理异常", instance.id)
            self._errors[instance.id] = str(exc) or type(exc).__name__
            self._failures[instance.id] = fingerprint
            return
        self._running[instance.id] = _Running(adapter, fingerprint)
        self._errors.pop(instance.id, None)
        self._failures.pop(instance.id, None)
        self._sync_list()
        logger.info("平台接入 %s（%s）已启动", instance.id, spec.label)

    async def _stop_one(self, instance_id: str) -> None:
        current = self._running.pop(instance_id, None)
        if current is not None:
            try:
                await current.adapter.stop()
            except Exception:  # noqa: BLE001 — 停不掉也要把出站通道摘掉，避免回给已停的接入
                logger.exception("平台接入 %s 停止失败", instance_id)
        # 没有运行记录也要摘：启动失败留下的悬挂通道只有这里能清
        self._agent.unregister_reply_handler(instance_id)
        self._errors.pop(instance_id, None)
        self._failures.pop(instance_id, None)
        self._sync_list()
        if current is not None:
            logger.info("平台接入 %s 已停止", instance_id)

    async def apply(self, changed: Iterable[str] | None = None, *, force: set[str] | None = None) -> None:
        """按当前配置对齐。

        ``changed`` 只是配置热更传来的提示：实例列表是单个配置路径，对账本身是增量的
        （指纹没变的实例不动），所以一律全量对账。``force`` 里的实例即使配置没变也重建
        （面板的「重试 / 重启」用）。
        """
        async with self._lock:
            await self._reconcile(force or set())

    async def _reconcile(self, force: set[str]) -> None:
        desired = self._desired()
        for instance in self._config.adapters.instances:
            if not instance.enabled:
                # 停用的实例不保留上一次的报错
                self._errors.pop(instance.id, None)
                self._failures.pop(instance.id, None)
        for instance_id in list(self._running):
            want = desired.get(instance_id)
            if want is None or want[2] != self._running[instance_id].fingerprint or instance_id in force:
                await self._stop_one(instance_id)
        # 必须在停完之后：_stop_one 会清掉错误，而类型不可用的实例正是刚被停掉的那些
        self._mark_unavailable()
        for instance_id, (instance, spec, fingerprint) in desired.items():
            if instance_id in self._running:
                continue
            if self._failures.get(instance_id) == fingerprint and instance_id not in force:
                continue  # 这份配置上次就起不来：等配置变了或手动重试
            await self._start_one(instance, spec, fingerprint)
        known = {instance.id for instance in self._config.adapters.instances}
        for table in (self._errors, self._failures):
            for key in [key for key in table if key not in known]:
                del table[key]

    async def _reconcile_if_started(self) -> None:
        """注册表变化触发的对账：服务已经停机就不再拉起实例。

        关停时插件先卸载（触发对账任务），托管器随后才停实例；任务若排在停机之后执行，
        会把刚停掉的实例全量重启一遍。拿到锁后再查一次，堵住「停机与对账擦肩而过」。
        """
        if not self._started:
            return
        async with self._lock:
            if not self._started:
                return
            await self._reconcile(set())

    def types_changed(self) -> None:
        """平台类型注册表变了（插件装载 / 卸载 / 重载）：重新对账。"""
        if not self._started:
            return  # 启动阶段还没拉起任何实例，start_all 时统一处理
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            logger.warning("当前没有运行中的事件循环，平台类型变更未应用")
            return
        task = asyncio.create_task(self._reconcile_if_started())
        task.add_done_callback(_log_apply_failure)

    def report_failure(self, instance_id: str, reason: str) -> None:
        """运行中的实例自己掉了（端口没监听上、被踢下线、触发风控）。

        停掉它、摘掉出站通道、记一条错误；同一份配置不再自动重试，等配置改了或手动「重启」。
        """
        current = self._running.get(instance_id)
        if current is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.warning("平台接入 %s 已停止（%s），但当前没有事件循环，状态未同步", instance_id, reason)
            return
        task = loop.create_task(self._retire_failed(instance_id, current, reason))
        task.add_done_callback(_log_apply_failure)

    async def _retire_failed(self, instance_id: str, current: _Running, reason: str) -> None:
        async with self._lock:
            if self._running.get(instance_id) is not current:
                return  # 期间已经被对账停掉，或换成了新实例
            await self._stop_one(instance_id)
            if any(item.id == instance_id for item in self._config.adapters.instances):
                self._errors[instance_id] = reason
                self._failures[instance_id] = current.fingerprint
        logger.error("平台接入 %s 已停止: %s", instance_id, reason)

    async def start_all(self) -> None:
        self._started = True
        await self.apply()

    async def stop_all(self) -> None:
        self._started = False
        async with self._lock:
            for instance_id in list(self._running):
                await self._stop_one(instance_id)

    # ---------- 状态 ----------

    def states(self) -> list[AdapterState]:
        """全部实例的当前状态（按配置顺序）。"""
        result: list[AdapterState] = []
        for instance in self._config.adapters.instances:
            spec = self._registry.get(instance.type)
            current = self._running.get(instance.id)
            adapter = current.adapter if current is not None else None
            result.append(
                AdapterState(
                    id=instance.id,
                    type=instance.type,
                    name=instance.name or (spec.label if spec is not None else instance.type),
                    enabled=instance.enabled,
                    running=bool(adapter is not None and adapter.running),
                    connected=bool(adapter is not None and adapter.connected),
                    error=self._errors.get(instance.id, ""),
                    detail=adapter.detail if adapter is not None else "",
                    type_available=spec is not None,
                    config=dict(instance.config),
                    callback=spec.callback(instance.config) if spec is not None else {},
                )
            )
        return result


def _log_apply_failure(task: "asyncio.Task[None]") -> None:
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.error("平台接入对账失败: %s", error)
