"""plugins 模块：可扩展插件（M2: feed_video）。"""

from edream.plugins.base import Plugin
from edream.plugins.feed_video import BilibiliClient, FeedDedupStore, FeedVideoPlugin

__all__ = ["BilibiliClient", "FeedDedupStore", "FeedVideoPlugin", "Plugin"]
