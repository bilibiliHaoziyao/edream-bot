"""视频投喂插件：B 站热门/搜索 + 兴趣打分 + 去重投喂。"""

from edream.plugins.feed_video.bilibili import BilibiliAPIError, BilibiliClient, VideoInfo
from edream.plugins.feed_video.feed import FeedDedupStore, FeedVideoPlugin

__all__ = ["BilibiliAPIError", "BilibiliClient", "FeedDedupStore", "FeedVideoPlugin", "VideoInfo"]
