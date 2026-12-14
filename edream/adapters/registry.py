"""平台适配器类型注册表：内置平台与插件提供的平台共用一套「可添加的类型」。

注册表变化（插件装载 / 卸载 / 重载）会通知托管器重新对账：类型消失的实例停掉，
类型新出现或实现变了的实例重建。
"""

from __future__ import annotations

import logging
from typing import Callable

from edream.adapters.base import AdapterTypeSpec

logger = logging.getLogger("edream.adapters")


class AdapterRegistry:
    """type -> AdapterTypeSpec；同名后注册覆盖先注册（内置优先，插件不能抢内置的名字）。"""

    def __init__(self, on_change: Callable[[], None] | None = None) -> None:
        self._specs: dict[str, AdapterTypeSpec] = {}
        self._generation: dict[str, int] = {}
        self._on_change = on_change

    def set_on_change(self, on_change: Callable[[], None] | None) -> None:
        self._on_change = on_change

    def _changed(self) -> None:
        if self._on_change is None:
            return
        try:
            self._on_change()
        except Exception:  # noqa: BLE001 — 通知失败不能影响注册本身
            logger.exception("平台类型变更通知失败")

    def register(self, spec: AdapterTypeSpec, *, replace: bool = False) -> None:
        if spec.factory is None:
            raise ValueError(f"平台类型 {spec.type!r} 缺少工厂函数")
        existing = self._specs.get(spec.type)
        if existing is not None and not replace:
            if existing.plugin == spec.plugin:
                raise ValueError(f"平台类型 {spec.type!r} 已由 {spec.plugin or '内置'} 注册")
            raise ValueError(
                f"平台类型 {spec.type!r} 已被 {existing.plugin or '内置'} 占用，"
                f"插件 {spec.plugin} 不能抢注"
            )
        self._specs[spec.type] = spec
        self._generation[spec.type] = self._generation.get(spec.type, 0) + 1
        self._changed()

    def unregister_plugin(self, plugin: str) -> list[str]:
        """摘掉某个插件注册的全部平台类型，返回被摘掉的 type 列表。"""
        removed = [key for key, spec in self._specs.items() if spec.plugin == plugin]
        for key in removed:
            del self._specs[key]
        if removed:
            self._changed()
        return removed

    def get(self, type_name: str) -> AdapterTypeSpec | None:
        return self._specs.get(type_name)

    def types(self) -> list[AdapterTypeSpec]:
        """全部可添加的平台：内置在前按注册序，插件的按名字排在后面。"""
        return sorted(self._specs.values(), key=lambda spec: (bool(spec.plugin), spec.plugin, spec.type))

    def generation(self, type_name: str) -> int:
        """类型的「实现代次」：每次重新注册 +1，实例据此判断是否需要重建。"""
        return self._generation.get(type_name, 0)
