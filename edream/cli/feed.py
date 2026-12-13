"""edream feed：手动触发一次视频投喂（CLI 入口）。"""

from __future__ import annotations

import argparse
import asyncio

from edream.cli.start import build_feed_plugin
from edream.config import AppConfig
from edream.core.agent import AgentCore
from edream.llm import create_provider
from edream.memory.persona import PersonaStore
from edream.memory.profile import UserProfileStore


async def run_feed(args: argparse.Namespace) -> int:
    user_id = str(args.user or "").strip()
    if not user_id:
        raise ValueError("--user 不能为空")
    config = AppConfig.load(args.config)
    config.validate()
    provider = create_provider(config.llm)
    profiles = UserProfileStore(config.memory.db_path)
    persona_store = PersonaStore(config.memory.db_path)
    agent = AgentCore(config=config, llm=provider, profiles=profiles, persona_store=persona_store)

    async def print_proactive(event, text: str) -> None:
        print(f"\n{config.persona.name}（主动投喂）: {text}")

    agent.register_reply_handler("console", print_proactive)

    plugin = build_feed_plugin(config, agent, profiles)
    pushed = []
    try:
        pushed = await plugin.feed(user_id, force=True)
    finally:
        await plugin.aclose()
        await provider.close()
        profiles.close()
        persona_store.close()
        if agent.memory is not None:
            agent.memory.close()

    if pushed:
        print(f"已为用户 {args.user} 投喂 {len(pushed)} 个视频：")
        for video in pushed:
            print(f"  - 《{video.title}》（{video.bvid}）UP 主：{video.author}")
    else:
        print(f"本轮没有为用户 {args.user} 找到匹配兴趣的新视频。")
    return 0
