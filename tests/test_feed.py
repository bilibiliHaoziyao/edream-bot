"""视频投喂插件（M2）：B 站解析、打分、去重、频率控制与失败降级。"""

import asyncio
import json
import sqlite3

import httpx
import pytest

from edream.config import AppConfig, FeedConfig, MemoryConfig
from edream.core import AgentCore
from edream.llm import MockProvider
from edream.memory import UserProfileStore
from edream.plugins.feed_video import (
    BilibiliAPIError,
    BilibiliClient,
    FeedDedupStore,
    FeedVideoPlugin,
)

_POPULAR_ITEMS = [
    {
        "bvid": "BV1astro001",
        "title": "夏季银河观测指南",
        "desc": "一次天文观测入门分享",
        "owner": {"name": "星空君"},
    },
    {
        "bvid": "BV1cook002",
        "title": "家常菜入门",
        "desc": "简单好吃的三道菜",
        "owner": {"name": "厨房猫"},
    },
    {
        "bvid": "BV1astro003",
        "title": "<em class=\"keyword\">天文</em>摄影后期全流程",
        "desc": "从堆栈到输出",
        "owner": {"name": "星空君"},
    },
]


def make_transport(handler) -> httpx.AsyncHTTPTransport:
    return httpx.MockTransport(handler)


def popular_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={"code": 0, "message": "0", "data": {"list": _POPULAR_ITEMS}},
    )


def make_client(handler=None) -> BilibiliClient:
    return BilibiliClient(transport=make_transport(handler or popular_handler))


def make_plugin(tmp_path, handler=None, feed_config: FeedConfig | None = None, agent=None):
    profiles = UserProfileStore(tmp_path / "state.db")
    dedup = FeedDedupStore(tmp_path / "state.db")
    client = make_client(handler)
    config = feed_config or FeedConfig(keywords=["天文"])
    plugin = FeedVideoPlugin(
        config=config, profiles=profiles, dedup=dedup, client=client, agent=agent
    )
    return plugin, profiles, dedup, client


# ---------- bilibili.py ----------


async def test_popular_parse_fields():
    client = make_client()
    videos = await client.popular()
    assert {v.bvid for v in videos} == {"BV1astro001", "BV1cook002", "BV1astro003"}
    assert videos[0].author == "星空君"
    assert videos[0].desc == "一次天文观测入门分享"
    await client.aclose()


async def test_search_strips_em_tags_and_parses():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["keyword"] == "天文"
        assert request.url.params["search_type"] == "video"
        return httpx.Response(
            200,
            json={"code": 0, "data": {"result": _POPULAR_ITEMS[:1] + _POPULAR_ITEMS[2:]}},
        )

    client = make_client(handler)
    videos = await client.search("天文")
    assert len(videos) == 2
    assert all("<em" not in v.title for v in videos)
    assert videos[1].title == "天文摄影后期全流程"
    await client.aclose()


async def test_search_result_uses_description_field():
    """搜索接口的简介字段是 description（热门列表才是 desc）；null 不能变成字面量 'None'。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "result": [
                        {
                            "bvid": "BV1search01",
                            "title": "搜索结果",
                            "author": "星空君",
                            "description": "搜索接口的简介",
                        },
                        {"bvid": "BV1search02", "title": "没有简介", "author": "星空君", "desc": None},
                    ]
                },
            },
        )

    client = make_client(handler)
    videos = await client.search("天文")
    assert [v.desc for v in videos] == ["搜索接口的简介", ""]
    await client.aclose()


async def test_bad_code_raises_api_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": -412, "message": "请求被拦截"})

    client = make_client(handler)
    with pytest.raises(BilibiliAPIError):
        await client.popular()
    with pytest.raises(BilibiliAPIError):
        await client.search("x")
    await client.aclose()


async def test_user_agent_declares_bot():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["ua"] = request.headers.get("user-agent", "")
        return httpx.Response(200, json={"code": 0, "data": {"list": []}})

    client = make_client(handler)
    await client.popular()
    assert "EDreamCompanion" in captured["ua"]
    await client.aclose()


# ---------- feed.py ----------


def make_agent(tmp_path):
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "state.db")))
    agent = AgentCore(config=config, llm=MockProvider())
    sent: list[tuple[str, str]] = []

    async def console_handler(event, text: str) -> None:
        sent.append((event.user_id, text))

    agent.register_reply_handler("console", console_handler)
    return agent, sent


async def test_scoring_ranks_and_limits(tmp_path):
    agent, sent = make_agent(tmp_path)
    plugin, profiles, dedup, client = make_plugin(
        tmp_path, feed_config=FeedConfig(keywords=["天文"], max_push=1), agent=agent
    )
    pushed = await plugin.feed("u1", force=True)
    assert len(pushed) == 1
    # 两条天文候选中打分更高/更靠前的入选；非天文候选不入选
    assert pushed[0].bvid == "BV1astro001"
    assert sent and sent[0][0] == "u1" and "夏季银河观测指南" in sent[0][1]
    await plugin.aclose()


async def test_profile_preferences_used_over_config_fallback(tmp_path):
    agent, sent = make_agent(tmp_path)
    plugin, profiles, dedup, client = make_plugin(
        tmp_path, feed_config=FeedConfig(keywords=["天文"], max_push=5), agent=agent
    )
    profiles.update("u1", {"preferences": ["家常菜"]})
    pushed = await plugin.feed("u1", force=True)
    assert [v.bvid for v in pushed] == ["BV1cook002"]
    await plugin.aclose()


async def test_dedup_no_repeat_feed(tmp_path):
    agent, _ = make_agent(tmp_path)
    plugin, profiles, dedup, client = make_plugin(tmp_path, agent=agent)
    first = await plugin.feed("u1", force=True)
    second = await plugin.feed("u1", force=True)
    assert len(first) >= 1
    assert second == []  # 同一 bvid 不重复投喂
    assert dedup.already_pushed(first[0].bvid, "u1")
    await plugin.aclose()


async def test_dedup_is_isolated_per_user(tmp_path):
    """去重键是 (bvid, user_id)：A 用户已收到的视频不挡 B 用户。"""
    agent, sent = make_agent(tmp_path)
    plugin, profiles, dedup, client = make_plugin(
        tmp_path, feed_config=FeedConfig(keywords=["天文"], max_push=5), agent=agent
    )
    pushed_u1 = await plugin.feed("u1", force=True)
    assert len(pushed_u1) >= 1
    # u2 无天文偏好，改走家常菜画像 → 拿到不同 bvid；若去重误用全局 bvid 键，这里会是空列表
    profiles.update("u2", {"preferences": ["家常菜"]})
    pushed_u2 = await plugin.feed("u2", force=True)
    assert len(pushed_u2) >= 1
    assert pushed_u2[0].bvid != pushed_u1[0].bvid
    assert dedup.already_pushed(pushed_u2[0].bvid, "u2")
    # u1 收过的视频对 u2 未投递过
    assert not dedup.already_pushed(pushed_u1[0].bvid, "u2")
    await plugin.aclose()


async def test_frequency_control_blocks_early_auto_feed(tmp_path):
    agent, _ = make_agent(tmp_path)
    plugin, profiles, dedup, client = make_plugin(
        tmp_path, feed_config=FeedConfig(interval_minutes=60, keywords=["天文"]), agent=agent
    )
    first = await plugin.feed("u1", force=False)
    assert len(first) >= 1
    second = await plugin.feed("u1", force=False)
    assert second == []  # 未到间隔
    await plugin.aclose()


async def test_client_failure_degrades_to_empty(tmp_path):
    def broken_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("network unreachable")

    agent, _ = make_agent(tmp_path)
    plugin, profiles, dedup, client = make_plugin(tmp_path, handler=broken_handler, agent=agent)
    pushed = await plugin.feed("u1", force=True)
    assert pushed == []
    assert dedup.last_push_at("u1") == 0.0
    await plugin.aclose()


async def test_no_keywords_skips_feed(tmp_path):
    agent, sent = make_agent(tmp_path)
    plugin, profiles, dedup, client = make_plugin(
        tmp_path, feed_config=FeedConfig(keywords=[]), agent=agent
    )
    assert plugin.keywords_for("u1") == []
    pushed = await plugin.feed("u1", force=True)
    assert pushed == []
    assert sent == []
    await plugin.aclose()


async def test_no_reply_handler_drops_delivery(tmp_path):
    # agent 无 console 处理器：投递失败 -> 不记去重、不更新频率状态
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "state.db")))
    agent = AgentCore(config=config, llm=MockProvider())
    plugin, profiles, dedup, client = make_plugin(tmp_path, agent=agent)
    pushed = await plugin.feed("u1", force=True)
    assert pushed == []
    assert dedup.last_push_at("u1") == 0.0
    await plugin.aclose()


async def test_auto_check_feeds_known_users(tmp_path):
    agent, sent = make_agent(tmp_path)
    plugin, profiles, dedup, client = make_plugin(tmp_path, agent=agent)
    profiles.update("u1", {})  # 建画像
    await plugin.auto_check()
    assert sent and sent[0][0] == "u1"
    await plugin.aclose()


async def test_aclose_closes_dedup_store(tmp_path):
    """去重库连接必须随插件一起释放，否则长跑会一直占着 sqlite 句柄。"""
    plugin, profiles, dedup, client = make_plugin(tmp_path)
    await plugin.aclose()
    with pytest.raises(sqlite3.ProgrammingError):
        dedup.last_push_at("u1")


async def test_concurrent_feed_does_not_push_twice(tmp_path):
    """「检查到期 → 投递 → 记录」整轮互斥：并发 feed 不会把同一条视频推两次。"""
    agent, sent = make_agent(tmp_path)
    plugin, profiles, dedup, client = make_plugin(
        tmp_path, feed_config=FeedConfig(keywords=["天文"], max_push=2), agent=agent
    )
    batches = await asyncio.gather(*(plugin.feed("u1", force=True) for _ in range(3)))
    pushed = [video.bvid for batch in batches for video in batch]
    assert pushed
    assert len(pushed) == len(set(pushed))
    assert len(sent) == len(pushed)
    await plugin.aclose()
