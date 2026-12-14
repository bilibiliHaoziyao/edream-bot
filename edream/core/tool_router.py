"""工具路由：把多个工具来源（插件 / Agent 内置 / MCP）合并成一份给模型的工具表。

每个来源只要实现 ``tool_schemas()`` 与 ``run_tool_call(call, event)``；
同名工具先到先得，冲突只记日志，不影响其余来源。
"""

from __future__ import annotations
from edream.async_utils import run_with_timeout

import asyncio
import logging
from typing import Any, Sequence

logger = logging.getLogger("edream.core")

DEFAULT_TOOL_TIMEOUT = 60.0


class ToolRouter:
    def __init__(self, sources: Sequence[Any]) -> None:
        self._sources = list(sources)

    @property
    def sources(self) -> list[Any]:
        return list(self._sources)

    def tool_schemas(self) -> list[dict[str, Any]]:
        schemas: list[dict[str, Any]] = []
        seen: set[str] = set()
        for source in self._sources:
            provider = getattr(source, "tool_schemas", None)
            if not callable(provider):
                continue
            try:
                items = provider() or []
            except Exception:  # noqa: BLE001 — 单个来源异常不影响其余工具
                logger.exception("工具来源 %s 提供工具表失败", _source_name(source))
                continue
            for schema in items:
                name = _schema_name(schema)
                if not name:
                    continue
                if name in seen:
                    logger.warning(
                        "工具名 %s 已被其他来源占用，忽略 %s 提供的同名工具",
                        name,
                        _source_name(source),
                    )
                    continue
                seen.add(name)
                schemas.append(schema)
        return schemas

    async def run_tool_call(self, call: Any, event: Any) -> str:
        for source in self._sources:
            runner = getattr(source, "run_tool_call", None)
            if not callable(runner):
                continue
            if not _provides(source, call.name):
                continue
            try:
                # 超时解析也算这个来源的一部分：属性缺失/类型不对不能掀掉整轮决策
                timeout = float(getattr(source, "tool_timeout", DEFAULT_TOOL_TIMEOUT))
                if timeout <= 0:
                    timeout = DEFAULT_TOOL_TIMEOUT
                result = await run_with_timeout(runner(call, event), timeout=timeout)
            except asyncio.TimeoutError:
                logger.warning("工具 %s（来源 %s）超时", call.name, _source_name(source))
                return f"工具 {call.name} 执行超时"
            except Exception as exc:  # noqa: BLE001 — 工具异常回喂模型，不中断决策
                logger.exception("工具 %s（来源 %s）异常", call.name, _source_name(source))
                # 异常原文可能带路径、地址之类，只回喂类型
                return f"工具 {call.name} 执行失败（{type(exc).__name__}）"
            return "" if result is None else str(result)
        return f"工具 {call.name} 不存在或已停用"


def _source_name(source: Any) -> str:
    return str(getattr(source, "name", None) or type(source).__name__)


def _schema_name(schema: dict[str, Any]) -> str:
    function = schema.get("function") if isinstance(schema, dict) else None
    return str(function.get("name") or "") if isinstance(function, dict) else ""


def _provides(source: Any, name: str) -> bool:
    try:
        return any(_schema_name(schema) == name for schema in source.tool_schemas() or [])
    except Exception:  # noqa: BLE001 — 查询失败按「不提供」处理
        logger.exception("查询来源 %s 的工具表失败", _source_name(source))
        return False
