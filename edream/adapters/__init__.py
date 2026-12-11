"""adapters 模块：QQ 官方 Bot 与 OneBot v11 双轨接入。"""

from edream.adapters.base import ParsedInbound, QQAdapter, ReplyTarget, strip_mention
from edream.adapters.official import QQOfficialAdapter, QQOfficialClient
from edream.adapters.onebot import OneBotAdapter

__all__ = [
    "OneBotAdapter",
    "ParsedInbound",
    "QQAdapter",
    "QQOfficialAdapter",
    "QQOfficialClient",
    "ReplyTarget",
    "strip_mention",
]
