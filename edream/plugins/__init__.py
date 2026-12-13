"""plugins 模块：内置插件与用户插件（可安装 / 可自编写）。"""

from edream.plugins.base import Plugin
from edream.plugins.context import HookResult, PluginContext, PluginHost
from edream.plugins.feed_video import BilibiliClient, FeedDedupStore, FeedVideoPlugin
from edream.plugins.manager import PluginManager, default_plugins_dir
from edream.plugins.manifest import PluginError, PluginManifest, load_manifest
from edream.plugins.registry import PluginRegistry
from edream.plugins.version import compare_versions, is_newer, parse_version

__all__ = [
    "BilibiliClient",
    "FeedDedupStore",
    "FeedVideoPlugin",
    "HookResult",
    "Plugin",
    "PluginContext",
    "PluginError",
    "PluginHost",
    "PluginManager",
    "PluginManifest",
    "PluginRegistry",
    "compare_versions",
    "default_plugins_dir",
    "is_newer",
    "load_manifest",
    "parse_version",
]
