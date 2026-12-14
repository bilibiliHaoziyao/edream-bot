"""管理员判定：谁能执行敏感指令。

全局 ``[admin] users`` 与 AstrBot 转译层的 ``[plugins.astrbot] admins`` 取并集，
这样老配置里的 AstrBot 管理员升级后仍然是管理员。
"""

from __future__ import annotations

from typing import Any

# 控制台（面板对话 / CLI）没有平台身份，始终是管理员
CONSOLE_PLATFORM = "console"


def admin_ids(config: Any) -> set[str]:
    """当前配置里的全部管理员用户 id。"""
    ids: set[str] = set()
    ids.update(str(item) for item in getattr(getattr(config, "admin", None), "users", None) or ())
    astrbot = getattr(getattr(config, "plugins", None), "astrbot", None)
    ids.update(str(item) for item in getattr(astrbot, "admins", None) or ())
    return {item for item in ids if item}


def is_admin(config: Any, event: Any) -> bool:
    """事件发起者是否是管理员。"""
    if str(getattr(event, "platform", "")) == CONSOLE_PLATFORM:
        return True
    return str(getattr(event, "user_id", "")) in admin_ids(config)
