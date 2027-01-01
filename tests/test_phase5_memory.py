"""阶段五：长期记忆编辑 / 搜索 / 删除 / 新增、反思要点注入与版本号、反思周期热更与立即反思。"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from edream.config import AppConfig, MemoryConfig
from edream.core import AgentCore, MessageEvent
from edream.llm import LLMProvider, MockProvider
from edream.memory import HashingEmbedder, LongTermMemory, UserProfileStore
from edream.memory.reflect import ReflectionTask
from edream.webui_api import create_webui_app


class ToggleProvider(LLMProvider):
    """可切换回复的 provider：记录收到的 messages。"""

    name = "toggle"

    def __init__(self, reply: str = "好的。") -> None:
        self.reply = reply
        self.seen: list[list[dict]] = []

    async def chat(self, messages, **kwargs) -> str:
        self.seen.append(messages)
        return self.reply


def _config(tmp_path) -> AppConfig:
    return AppConfig(
        memory=MemoryConfig(
            enabled=True,
            db_path=str(tmp_path / "mem.db"),
            reflect_interval_hours=24.0,
            reflect_recent_count=50,
        )
    )


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:6185"
    )


# ---------- 记忆库增删改查与版本号 ----------


async def test_memory_crud_bumps_version_and_reembeds(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db", embedder=HashingEmbedder())
    assert store.version() == 0
    first = await store.add("我喜欢吃苹果", user_id="u1")
    assert store.version() == 1
    second = await store.add("我的猫叫团子", user_id="u1")
    assert store.version() == 2

    updated = await store.update(first, "我喜欢吃芒果")
    assert updated is not None and updated.id == first and updated.text == "我喜欢吃芒果"
    assert store.version() == 3
    # 重新嵌入后按新内容可检索到
    hits = await store.search("芒果", user_id="u1", top_k=2)
    assert hits and hits[0].id == first and "芒果" in hits[0].text

    assert store.delete(second) is True
    assert store.delete(second) is False  # 已删过
    assert store.version() == 4
    assert store.get(second) is None
    assert store.count() == 1
    store.close()


async def test_memory_update_and_delete_validation(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    with pytest.raises(ValueError):
        await store.update(1, "   ")
    assert await store.update(999, "不存在") is None
    assert store.delete(999) is False
    store.close()


async def test_memory_list_search_admin_and_pagination(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    for index in range(5):
        await store.add(f"第{index}条关于星空的内容", user_id=f"u{index}")
    items = store.list(limit=2, offset=0)
    # memory_id 是随机 mr_ 串，排序按创建时间倒序（越新越前）
    assert len(items) == 2 and items[0].created_at >= items[1].created_at
    assert all(str(item.id).startswith("mr_") for item in items)
    assert len(store.list(limit=10, user_id="u2")) == 1
    hits = await store.search_admin("星空", top_k=10)
    assert len(hits) == 5 and all(hit.id for hit in hits)
    store.close()


async def test_insights_dedup_and_version(tmp_path):
    store = LongTermMemory(tmp_path / "mem.db")
    assert store.add_insight("用户喜欢天文") is True
    assert store.add_insight("用户喜欢天文") is False  # 重复要点不重复写
    assert store.add_insight("   ") is False
    assert store.version() == 1
    assert store.list_insights() == ["用户喜欢天文"]
    assert store.delete_insight("用户喜欢天文") is True
    assert store.delete_insight("用户喜欢天文") is False
    assert store.version() == 2
    store.close()


# ---------- 反思要点注入 + 版本号重注入 ----------


async def _ask(agent: AgentCore, llm: ToggleProvider, content: str = "你好") -> str:
    async def handler(event, reply):
        pass

    agent.register_reply_handler("qq", handler)
    agent.submit(MessageEvent(platform="qq", user_id="u1", content=content))
    await agent.run_once()
    return llm.seen[-1][0]["content"]


async def test_insights_are_injected_and_reinjected_on_version_change(tmp_path):
    memory = LongTermMemory(tmp_path / "mem.db")
    memory.add_insight("用户喜欢天文摄影")
    llm = ToggleProvider()
    agent = AgentCore(config=_config(tmp_path), llm=llm, memory=memory)

    first_version = memory.version()
    system_text = await _ask(agent, llm)
    assert "用户喜欢天文摄影" in system_text
    assert f"记忆库版本 v{first_version}" in system_text

    # 版本不变时用缓存不再读要点表（直接调 _insights_directive 验证）
    await _ask(agent, llm)
    assert "用户喜欢天文摄影" in llm.seen[-1][0]["content"]
    assert f"记忆库版本 v{agent._insights_version}" in llm.seen[-1][0]["content"]
    calls = {"n": 0}
    original = memory.list_insights

    def spy(*args, **kwargs):
        calls["n"] += 1
        return original(*args, **kwargs)

    memory.list_insights = spy  # type: ignore[method-assign]
    try:
        agent._insights_version = memory.version()
        agent._insights_directive()
        assert calls["n"] == 0  # 版本一致时走缓存，不读表
    finally:
        memory.list_insights = original  # type: ignore[method-assign]

    # 记忆库有更新 → 版本号变化 → 重新注入新要点（以注入时的版本为准）
    memory.add_insight("用户养了一只叫团子的猫")
    latest = memory.version()
    system_text = await _ask(agent, llm)
    assert "用户养了一只叫团子的猫" in system_text
    assert "用户喜欢天文摄影" in system_text
    assert f"记忆库版本 v{latest}" in system_text
    assert latest > first_version


async def test_no_insights_no_directive_and_memory_write_bumps_version(tmp_path):
    memory = LongTermMemory(tmp_path / "mem.db")
    llm = ToggleProvider()
    agent = AgentCore(config=_config(tmp_path), llm=llm, memory=memory)
    system_text = await _ask(agent, llm)
    assert "稳定了解" not in system_text
    assert agent._insights_version == 0
    # 对话写入记忆库 → 版本递增，下一轮（仍无要点）不注入要点段
    before = memory.version()
    await memory.add("用户说他住在杭州", user_id="u1")
    assert memory.version() == before + 1
    latest = memory.version()
    system_text = await _ask(agent, llm)
    assert "稳定了解" not in system_text
    assert agent._insights_version == latest > 0


# ---------- 反思任务：要点写入 + 周期热更 ----------


async def test_reflection_stores_insights_and_skips_duplicates(tmp_path):
    memory = LongTermMemory(tmp_path / "mem.db")
    profiles = UserProfileStore(tmp_path / "profiles.db")
    await memory.add("用户说他喜欢天文学", user_id="u1")
    reply = json.dumps(
        {"persona_suggestion": "", "profile_updates": {}, "insights": ["用户喜欢天文"]},
        ensure_ascii=False,
    )
    task = ReflectionTask(memory, profiles, ToggleProvider(reply))
    await task.reflect()
    await task.reflect()
    assert memory.list_insights() == ["用户喜欢天文"]  # 重复结论只存一次
    assert memory.version() >= 2  # 记忆写入一次 + 要点写入一次
    memory.close()
    profiles.close()


async def test_reflect_now_endpoint_and_apply_reflection_flow(tmp_path):
    config = _config(tmp_path)
    config.memory.reflect_interval_hours = 0  # 关闭周期任务，但手动反思仍可用
    memory = LongTermMemory(tmp_path / "mem.db")
    profiles = UserProfileStore(tmp_path / "profiles.db")
    await memory.add("用户说他喜欢天文学", user_id="u1")
    reply = json.dumps(
        {
            "persona_suggestion": "可以多聊星空。",
            "profile_updates": {"u1": {"nickname": "小明"}},
            "insights": ["用户喜欢天文"],
        },
        ensure_ascii=False,
    )
    llm = ToggleProvider(reply)
    agent = AgentCore(config=config, llm=llm, memory=memory, profiles=profiles)
    assert agent.reflection is None  # 周期关闭
    app = create_webui_app(agent, config, config_path=tmp_path / "edream.toml")
    async with _client(app) as client:
        resp = await client.post("/api/memories/reflect")
    assert resp.status_code == 200
    body = resp.json()
    assert body["insights"] == ["用户喜欢天文"]
    assert body["profile_updates"]["u1"]["nickname"] == "小明"
    assert "星空" in agent.persona_prompt
    assert memory.list_insights() == ["用户喜欢天文"]
    assert body["version"] == memory.version()
    memory.close()
    profiles.close()


def test_reflect_hot_reload_fields_and_sync(tmp_path):
    config = _config(tmp_path)
    result = config.apply_runtime_patch(
        {"memory": {"reflect_interval_hours": 6.0, "reflect_recent_count": 20}}
    )
    assert "memory.reflect_interval_hours" in result.reloaded
    assert "memory.reflect_recent_count" in result.reloaded
    assert result.restart_required == []
    assert config.memory.reflect_interval_hours == 6.0
    assert config.memory.reflect_recent_count == 20


async def test_agent_sync_reflection_interval_and_disable(tmp_path):
    config = _config(tmp_path)
    agent = AgentCore(config=config, llm=MockProvider(), profiles=UserProfileStore(tmp_path / "mem.db"))
    await agent.start()
    try:
        assert agent.reflection is not None
        task = agent.reflection
        result = config.apply_runtime_patch({"memory": {"reflect_interval_hours": 12.0}})
        agent.sync_runtime_config(result.reloaded)
        assert task.interval == 12 * 3600.0
        result = config.apply_runtime_patch({"memory": {"reflect_recent_count": 7}})
        agent.sync_runtime_config(result.reloaded)
        assert task.recent_count == 7
        # 关掉反思：循环停止
        result = config.apply_runtime_patch({"memory": {"reflect_interval_hours": 0}})
        agent.sync_runtime_config(result.reloaded)
        await asyncio.sleep(0.05)
        assert task._task is None
    finally:
        await agent.stop()


async def test_reflection_loop_picks_up_new_interval(tmp_path):
    memory = LongTermMemory(tmp_path / "mem.db")
    profiles = UserProfileStore(tmp_path / "profiles.db")
    await memory.add("用户说他喜欢天文学", user_id="u1")
    provider = ToggleProvider('{"persona_suggestion": "", "profile_updates": {}, "insights": []}')
    task = ReflectionTask(memory, profiles, provider, recent_count=5)
    task.configure(interval=3600.0)
    task.start()
    try:
        await asyncio.sleep(0.05)
        calls_after_first = len(provider.seen)
        task.configure(recent_count=9)
        # 只改条数不重置计时：不会立刻多跑一轮
        await asyncio.sleep(0.05)
        assert len(provider.seen) == calls_after_first
        assert task.recent_count == 9
    finally:
        await task.stop()
    memory.close()
    profiles.close()


# ---------- WebUI API：记忆增删改查 ----------


async def _make_app(tmp_path, reply=None):
    config = _config(tmp_path)
    memory = LongTermMemory(tmp_path / "mem.db")
    profiles = UserProfileStore(tmp_path / "profiles.db")
    llm = ToggleProvider(reply) if reply else MockProvider()
    agent = AgentCore(config=config, llm=llm, memory=memory, profiles=profiles)
    return agent, memory, profiles, create_webui_app(agent, config, config_path=tmp_path / "edream.toml")


async def test_memories_api_crud_flow(tmp_path):
    agent, memory, profiles, app = await _make_app(tmp_path)
    async with _client(app) as client:
        created = await client.post(
            "/api/memories",
            json={"text": "用户喜欢看星空", "user_id": "u1", "sender_name": "小明", "chat_type": "private"},
        )
        assert created.status_code == 200
        item = created.json()["item"]
        assert item["id"] and item["text"] == "用户喜欢看星空" and item["user_id"] == "u1"
        version_after_add = created.json()["version"]
        assert version_after_add == memory.version()

        listed = (await client.get("/api/memories", params={"user_id": "u1"})).json()
        assert listed["total"] == 1 and listed["items"][0]["id"] == item["id"]
        assert listed["version"] == version_after_add

        # 编辑 → 重嵌入 → 版本 +1
        updated = await client.put(f"/api/memories/{item['id']}", json={"text": "用户喜欢看星星"})
        assert updated.status_code == 200
        assert updated.json()["item"]["text"] == "用户喜欢看星星"
        assert updated.json()["version"] == version_after_add + 1
        hits = await memory.search_admin("星星", top_k=5)
        assert hits and hits[0].text == "用户喜欢看星星"

        # 向量搜索（q + search=true）
        found = (await client.get("/api/memories", params={"q": "星星", "search": "true"})).json()
        assert found["items"] and found["items"][0]["id"] == item["id"]
        # 字面过滤（q 不带 search）
        literal = (await client.get("/api/memories", params={"q": "不存在"}))
        assert literal.status_code == 200 and literal.json()["items"] == []

        # 删除 → 版本 +1 → 再删 404
        deleted = await client.delete(f"/api/memories/{item['id']}")
        assert deleted.status_code == 200 and deleted.json()["deleted"] is True
        assert deleted.json()["version"] == version_after_add + 2
        assert (await client.delete(f"/api/memories/{item['id']}")).status_code == 404

        # 校验
        assert (await client.post("/api/memories", json={"text": " ", "user_id": "u1"})).status_code == 400
        assert (await client.post("/api/memories", json={"text": "x", "user_id": ""})).status_code == 400
        assert (await client.put(f"/api/memories/{item['id']}", json={"text": " "})).status_code == 400
        assert (await client.put("/api/memories/999999", json={"text": "不存在的"})).status_code == 404
        assert (await client.get("/api/memories", params={"limit": 0})).status_code == 400
    memory.close()
    profiles.close()


async def test_memories_api_page_validation(tmp_path):
    agent, memory, profiles, app = await _make_app(tmp_path)
    async with _client(app) as client:
        for params in ({"limit": 0}, {"limit": 500}, {"limit": 10, "offset": -1}):
            assert (await client.get("/api/memories", params=params)).status_code == 400
    memory.close()
    profiles.close()
