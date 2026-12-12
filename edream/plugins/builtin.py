"""内置插件：把 feed_video 接到插件接口上（指令 + 定时），同时充当新接口的活样本。

内置插件不走磁盘扫描，由 PluginManager.register_builtin 注册；卸载/安装接口对它们
返回「内置插件不可卸载」。
"""

from __future__ import annotations

from typing import Any

MANIFEST: dict[str, Any] = {
    "name": "feed_video",
    "version": "0.2.0",
    "description": "按用户兴趣画像从 B 站挑选视频，主动投喂（去重 + 频率控制）",
    "author": "MuHan Studio",
    "api_version": 1,
    "permissions": ["commands", "schedule", "network", "messages"],
}


def setup(ctx: Any) -> Any:
    from edream.plugins.feed_video import (
        BilibiliClient,
        FeedDedupStore,
        FeedVideoPlugin,
    )

    if ctx.profiles is None:
        ctx.logger.warning("缺少用户画像存储，feed_video 不启用")
        return None

    config = ctx.config.feed
    plugin = FeedVideoPlugin(
        config=config,
        profiles=ctx.profiles,
        dedup=FeedDedupStore(ctx.config.memory.db_path),
        client=BilibiliClient(),
        agent=ctx.agent,
        platform="console",
    )

    async def _feed_command(_ctx: Any, event: Any, args: str) -> str:
        pushed = await plugin.feed(event.user_id, force=True)
        if not pushed:
            return "这次没挑到合适的视频。"
        return "\n".join(plugin.render(video) for video in pushed)

    ctx.register_command(
        "feed", _feed_command, description="立刻投喂一轮 B 站视频", usage="/feed"
    )

    if config.interval_minutes > 0:

        async def _auto_feed(_ctx: Any) -> None:
            await plugin.auto_check()

        ctx.schedule(config.interval_minutes * 60, _auto_feed, name="auto_feed")

    return plugin
