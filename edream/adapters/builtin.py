"""内置平台类型清单与默认注册表。"""

from __future__ import annotations

from edream.adapters.base import AdapterTypeSpec
from edream.adapters.bilibili import BILIBILI_SPEC
from edream.adapters.douyin import DOUYIN_SPEC
from edream.adapters.official import QQ_OFFICIAL_SPEC
from edream.adapters.onebot import ONEBOT_SPEC
from edream.adapters.registry import AdapterRegistry
from edream.adapters.wechat import WECHAT_ILINK_SPEC
from edream.adapters.wecom import WECOM_SPEC


def builtin_specs() -> list[AdapterTypeSpec]:
    """随主程序发布的平台类型。"""
    return [
        QQ_OFFICIAL_SPEC,
        ONEBOT_SPEC,
        WECHAT_ILINK_SPEC,
        WECOM_SPEC,
        DOUYIN_SPEC,
        BILIBILI_SPEC,
    ]


def default_registry() -> AdapterRegistry:
    registry = AdapterRegistry()
    for spec in builtin_specs():
        registry.register(spec)
    return registry
