"""adapters 模块：平台接入（内置平台 + 插件注册的平台，添加式实例）。"""

from edream.adapters.base import (
    AdapterTypeSpec,
    BaseAdapter,
    FieldSpec,
    ParsedInbound,
    QQAdapter,
    ReplayGuard,
    ReplyTarget,
    strip_mention,
)
from edream.adapters.bilibili import BilibiliDMAdapter
from edream.adapters.builtin import builtin_specs, default_registry
from edream.adapters.douyin import DouyinAdapter
from edream.adapters.official import QQOfficialAdapter, QQOfficialClient
from edream.adapters.onebot import OneBotAdapter
from edream.adapters.registry import AdapterRegistry
from edream.adapters.supervisor import AdapterState, AdapterSupervisor
from edream.adapters.wechat import WeChatILinkAdapter
from edream.adapters.wecom import WeComAdapter

__all__ = [
    "AdapterRegistry",
    "AdapterState",
    "AdapterSupervisor",
    "AdapterTypeSpec",
    "BaseAdapter",
    "BilibiliDMAdapter",
    "DouyinAdapter",
    "FieldSpec",
    "OneBotAdapter",
    "ParsedInbound",
    "QQAdapter",
    "QQOfficialAdapter",
    "QQOfficialClient",
    "ReplayGuard",
    "ReplyTarget",
    "WeChatILinkAdapter",
    "WeComAdapter",
    "builtin_specs",
    "default_registry",
    "strip_mention",
]
