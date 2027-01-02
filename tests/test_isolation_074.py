import sqlite3
from unittest.mock import AsyncMock

import pytest

from edream.config import (
    AppConfig,
    ConversationConfig,
    GroupConversationConfig,
    MemoryConfig,
)
from edream.core import AgentCore, MessageEvent
from edream.core.access import MemoryRecordView, default_policy
from edream.llm import MockProvider
from edream.memory import ReflectionTask, UserProfileStore


def make_agent(tmp_path, namespace=False, observe=True, persist=True, prefilter=True):
    db = tmp_path / "mem.db"
    group = GroupConversationConfig(
        observe_enabled=observe, observe_policy={"allow_principals": ["admin"]}
    )
    cfg = AppConfig(
        memory=MemoryConfig(db_path=str(db), enabled=True, prefilter=prefilter),
        conversation=ConversationConfig(groups={"555": group}),
    )
    cfg.core.session_key_namespace = namespace
    cfg.events.persist = persist
    return AgentCore(cfg, MockProvider(), profiles=UserProfileStore(db))


def event(instance="a", kind="qq", user="42", group="555"):
    return MessageEvent(
        platform=instance,
        platform_type=kind,
        user_id=user,
        sender_name="小明",
        content="我喜欢天文摄影",
        group_id=group,
        chat_type="group" if group else "private",
    )


@pytest.mark.parametrize("namespace", [False, True])
@pytest.mark.parametrize("observe", [False, True])
@pytest.mark.parametrize("persist", [False, True])
async def test_identity_matrix(tmp_path, namespace, observe, persist):
    agent = make_agent(tmp_path, namespace, observe, persist)
    private = event(group="")
    group = event()
    other = event(user="43")
    peers = [group, event("b"), event("c", "other")]
    owner = agent._owner_of(private)
    space = agent._space_key_for(group)
    assert owner == agent._owner_of(group) and owner.startswith("pr_")
    assert len({agent._owner_of(e) for e in peers}) == 3
    assert len({agent._space_key_for(e) for e in peers}) == 3
    assert len({agent._key_for(e) for e in peers}) == 3
    assert agent._key_for(private) != agent._key_for(event('b', group=''))
    ctx = agent._access_context_for([group, other], agent._key_for(group))
    assert (ctx.requester_principal_id, ctx.space_id) == (owner, space)
    assert ctx.audience_principal_ids == (agent._owner_of(other),)
    assert (
        default_policy.check_memory(MemoryRecordView(scope_id=owner), ctx).reason
        == "audience_restricted"
    )
    agent.submit(private)
    agent.submit(group)
    assert agent.profiles.get(owner)["nickname"] == "小明"
    await agent._remember_user_message(private)
    agent._observe_asleep(group)
    with sqlite3.connect(tmp_path / "mem.db") as db:
        assert db.execute(
            "SELECT source_principal_id,space_id FROM events ORDER BY rowid"
        ).fetchall() == ([(owner, ""), (owner, space)] if persist else [])
        assert db.execute(
            "SELECT target_principal_id FROM memory_candidates"
        ).fetchall() == ([(owner,)] if observe else [])
    assert (await agent.drain_observations())["accepted"] == int(observe)
    for e in [private, *peers]:
        hits = await agent._recall_grouped([e], agent._key_for(e))
        assert [h.source_principal_id for h in hits] == (
            [owner] if e is private or (e is group and observe) else []
        )
    assert make_agent(tmp_path, not namespace)._owner_of(private) == owner


@pytest.mark.parametrize("method", ["get_or_create_binding", "get_or_create_space"])
@pytest.mark.parametrize("prefilter", [True, False])
async def test_unresolved(tmp_path, monkeypatch, method, prefilter):
    agent = make_agent(tmp_path, prefilter=prefilter)
    e = event()
    await agent._remember_user_message(event(user="43"))

    def fail(*args):
        raise RuntimeError

    monkeypatch.setattr(agent.identity, method, fail)
    agent.submit(e)
    agent._observe_asleep(e)
    await agent._remember_user_message(e)
    assert not agent._persisted_event_id(e)
    assert not agent._observer.list_observations()
    assert agent.memory.count() == 1
    assert not await agent._recall_grouped([e], agent._key_for(e))
    assert not await agent._recall_legacy([e])
    assert "" not in agent.profiles.all_user_ids(10)


async def test_compat_recall(tmp_path):
    agent = make_agent(tmp_path, prefilter=False)
    private = event(group="")
    for e in [event(), event("b", group=""), event("b")]:
        await agent._remember_user_message(e)
    assert not await agent._recall_grouped([private], agent._key_for(private))
    assert not await agent._recall_legacy([private])
    assert len(await agent._recall_grouped([event()], agent._key_for(event()))) == 1


async def test_observe_interrupted(tmp_path, monkeypatch):
    agent = make_agent(tmp_path)
    agent._observe_asleep(event())
    add = agent.memory.add

    async def interrupt(*args, **kwargs):
        mid = await add(*args, **kwargs)
        assert agent.set_group_observe(
            "555", "admin", False, platform="a", platform_type="qq"
        )
        return mid

    monkeypatch.setattr(agent.memory, "add", interrupt)
    assert await agent.drain_observations() == {"accepted": 0, "rejected": 1}
    assert not agent.memory.count()
    restarted = make_agent(tmp_path)
    restarted._observe_asleep(event())
    restarted._observe_asleep(event("b"))
    assert restarted._observer.status()["candidates_pending"] == 1
    assert restarted._observer.status()["group_off"] == [agent._space_key_for(event())]


def test_observe_save_failure(tmp_path):
    agent = make_agent(tmp_path)
    agent._observer._conn.execute("PRAGMA query_only=ON")
    assert not agent.set_group_observe(
        "555", "admin", False, platform="a", platform_type="qq"
    )
    assert not agent._observer.status()["group_off"]


async def test_reflection_input(tmp_path):
    agent = make_agent(tmp_path)
    e = event(group="")
    owner, meta = agent._memory_write_target(e, "user_message")
    memory = agent.memory
    await agent._remember_user_message(e)
    await agent._remember_reply(e, "回复")
    await agent._remember_user_message(event())
    memory.delete(await memory.add("删除", owner, meta))
    for options in [
        {"expires_at": 1},
        {"valid_until": 1},
        {"subject_ids": ["other"]},
        {"scope_id": "other"},
        {"epistemic_status": "INFERRED"},
    ]:
        await memory.add("不应出现", owner, meta, **options)
    llm = AsyncMock()
    llm.chat.return_value = "{}"
    await ReflectionTask(memory, agent.profiles, llm).reflect()
    llm.chat.assert_awaited_once()
    assert llm.chat.call_args.args[0][-1]["content"].splitlines()[1:] == [
        f"[{owner}] {e.content}"
    ]
