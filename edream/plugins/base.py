"""插件基类：WebUI 插件列表与生命周期统一接口。"""

from __future__ import annotations


class Plugin:
    """所有插件的公共基类：name/description/enabled 供 /api/plugins 展示。"""

    name: str = "plugin"
    description: str = ""
    enabled: bool = True
