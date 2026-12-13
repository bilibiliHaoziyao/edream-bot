"""AstrBot 插件转译层：让 AstrBot 生态的插件能在忆梦里加载运行。

- ``shim``：``astrbot.api.*`` 桩模块（组件、消息链、事件、上下文、Star、装饰器）
- ``loader``：metadata.yaml 解析、导入 main.py、找到 Star 子类、适配注册
"""

from edream.plugins.astrbot.loader import (
    METADATA_FILENAMES,
    LoadedAstrBotPlugin,
    load_astrbot_plugin,
    parse_metadata_yaml,
)

__all__ = [
    "METADATA_FILENAMES",
    "LoadedAstrBotPlugin",
    "load_astrbot_plugin",
    "parse_metadata_yaml",
]
