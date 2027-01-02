import time

import httpx
import pytest

from edream.config import AppConfig, MemoryConfig, WebUIConfig
from edream.core import AgentCore
from edream.core.access import AccessContext, MemoryRecordView, default_policy
from edream.llm import MockProvider
from edream.memory import HashingEmbedder, LongTermMemory
from edream.memory.sharing import SharingGrantStore
from edream.webui_api import create_webui_app


def seed(path, user, chat="private", group=""):
    from edream.core.events import MessageEvent

    memory = LongTermMemory(path, embedder=HashingEmbedder())
    event = MessageEvent("qq", user, "我喜欢天文", chat_type=chat, group_id=group)
    metadata = {
        "user_id": user,
        "sender_name": user,
        "chat_type": chat,
        "group_id": group,
        "type": "user_message",
        "category": "preferences",
    }
    return memory, event, metadata


async def test_webui_does_not_impersonate_subject(tmp_path):
    path = tmp_path / "sharing.db"
    cfg = AppConfig(
        memory=MemoryConfig(enabled=True, db_path=str(path)),
        webui=WebUIConfig(enabled=True, token="admin-token"),
    )
    agent = AgentCore(cfg, MockProvider())
    app = create_webui_app(agent, cfg)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        headers = {"Authorization": "Bearer admin-token"}
        assert (
            await client.get("/api/sharing?user_id=alice", headers=headers)
        ).status_code == 403
        assert (
            await client.post(
                "/api/sharing", headers=headers, json={"grantor_user_id": "alice"}
            )
        ).status_code == 403
        assert (
            await client.delete("/api/sharing/sg_fake?user_id=alice", headers=headers)
        ).status_code == 403
        assert (await client.post("/api/sharing")).status_code == 401
    agent.sharing.close()
    agent.memory.close()


async def test_grant_lifecycle(tmp_path):
    from edream.core.identity import IdentityStore

    path = tmp_path / "sharing.db"
    ids = IdentityStore(path)
    alice = ids.get_or_create_binding("qq", "qq", "alice").principal_id
    bob = ids.get_or_create_binding("qq", "qq", "bob").principal_id
    memory, e, m = seed(path, alice)
    m["user_id"] = alice
    mid = await memory.add(e.content, alice, m, sensitivity="normal")
    grants = SharingGrantStore(path)
    base = {
        "grantor_principal_id": alice,
        "recipient_principal_id": bob,
        "memory_id": mid,
        "purpose": "reply",
        "expires_at": time.time() + 60,
        "confirmed": True,
    }
    with pytest.raises(ValueError):
        grants.create(**(base | {"confirmed": False}))
    with pytest.raises(ValueError):
        grants.create(**(base | {"grantor_principal_id": "bob"}))
    with pytest.raises(ValueError):
        grants.create(**(base | {"expires_at": time.time() - 1}))
    with pytest.raises(ValueError):
        grants.create(**(base | {"purpose": "admin"}))
    gid = grants.create(**base)
    ctx = AccessContext(bob, purpose="reply", now=time.time())
    record = MemoryRecordView(
        memory_id=mid,
        source_principal_id=alice,
        scope_type="shared",
        scope_id=alice,
        sensitivity="normal",
    )
    assert grants.allows(record, ctx, category="self_reported_fact")
    assert default_policy.check_memory(record, ctx).reason == "sharing_grant_required"
    ctx = AccessContext(
        bob, purpose="reply", now=time.time(), authorized_shared_memory_ids=(mid,)
    )
    assert default_policy.check_memory(record, ctx).allow
    assert grants.revoke(gid, alice)
    assert not grants.allows(record, ctx, category="preferences")
    assert not grants.revoke(gid, bob)
    second = grants.create(
        **(base | {"recipient_principal_id": bob, "expires_at": time.time() + 60})
    )
    assert grants.revoke(second, alice)
    assert not grants.allows(record, ctx, category="self_reported_fact")
    sensitive = await memory.add("敏感", alice, m, sensitivity="sensitive")
    with pytest.raises(ValueError):
        grants.create(**(base | {"memory_id": sensitive}))
    ids.close()
    grants.close()
    memory.close()


async def test_agent_shared_recall_matches_prefilter_modes(tmp_path):
    from edream.config import AppConfig, MemoryConfig
    from edream.core import AgentCore
    from edream.core.events import MessageEvent
    from edream.core.identity import IdentityStore
    from edream.llm import MockProvider

    path = tmp_path / "agent-sharing.db"
    ids = IdentityStore(path)
    alice = ids.get_or_create_binding("qq", "qq", "alice").principal_id
    bob = ids.get_or_create_binding("qq", "qq", "bob").principal_id
    store = LongTermMemory(path, embedder=HashingEmbedder())
    metadata = {
        "user_id": alice,
        "sender_name": "alice",
        "chat_type": "private",
        "group_id": "",
        "type": "user_message",
    }
    memory_id = await store.add("我的授权记忆", alice, metadata, sensitivity="private")
    grants = SharingGrantStore(path)
    grant_id = grants.create(
        grantor_principal_id=alice,
        recipient_principal_id=bob,
        memory_id=memory_id,
        purpose="reply",
        expires_at=time.time() + 60,
        confirmed=True,
    )

    for prefilter in (True, False):
        agent = AgentCore(
            AppConfig(memory=MemoryConfig(db_path=str(path), prefilter=prefilter)),
            MockProvider(),
            memory=store,
        )
        event = MessageEvent("qq", "bob", "授权记忆")
        hits = await agent._recall_grouped([event], "private:bob")
        assert [hit.memory_id for hit in hits] == [memory_id]
        # 授权人自己不能因为记忆变成 shared 就失去访问权
        owner_hits = await agent._recall_grouped(
            [MessageEvent("qq", "alice", "授权记忆")], "private:alice"
        )
        assert [hit.memory_id for hit in owner_hits] == [memory_id]

    assert grants.revoke(grant_id, alice)
    agent = AgentCore(
        AppConfig(memory=MemoryConfig(db_path=str(path), prefilter=False)),
        MockProvider(),
        memory=store,
    )
    assert await agent._recall_grouped([MessageEvent("qq", "bob", "授权记忆")], "private:bob") == []
    grants.close()
    ids.close()
    store.close()


async def test_prepare_confirm_duplicate_and_expiry(tmp_path):
    from edream.core.identity import IdentityStore

    path = tmp_path / "sharing.db"
    ids = IdentityStore(path)
    alice = ids.get_or_create_binding("qq", "qq", "alice").principal_id
    bob = ids.get_or_create_binding("qq", "qq", "bob").principal_id
    memory, e, m = seed(path, alice)
    m["user_id"] = alice
    mid = await memory.add(e.content, alice, m, sensitivity="normal")
    grants = SharingGrantStore(path)
    base = {
        "grantor_principal_id": alice,
        "recipient_principal_id": bob,
        "memory_id": mid,
        "purpose": "reply",
        "expires_at": time.time() + 60,
    }
    code = grants.prepare(**base, now=100.0)
    assert grants.list_for_grantor(alice) == []
    with pytest.raises(ValueError, match="不属于当前用户"):
        grants.confirm(code, grantor_principal_id=bob, now=101.0)
    gid = grants.confirm(code, grantor_principal_id=alice, now=101.0)
    assert grants.list_for_grantor(alice)[0]["grant_id"] == gid
    with pytest.raises(ValueError, match="无效或已过期"):
        grants.confirm(code, grantor_principal_id=alice, now=102.0)
    assert grants.create(**base, confirmed=True, now=102.0) == gid
    assert len(grants.list_for_grantor(alice)) == 1

    # 只能分享仅涉及授权人本人的记忆
    other = await memory.add(
        "和她一起的事",
        alice,
        {**m, "user_id": alice},
        subject_ids=[alice, bob],
        sensitivity="normal",
    )
    with pytest.raises(ValueError, match="仅涉及本人"):
        grants.create(**(base | {"memory_id": other}), confirmed=True, now=103.0)

    # 过期后自动撤销并恢复为个人作用域
    assert grants.expire(now=time.time() + 61) == 1
    row = memory.get(mid)
    assert row is not None and row.scope_type == "principal"
    assert not grants.allows(
        MemoryRecordView(
            memory_id=mid,
            source_principal_id=alice,
            scope_type="shared",
            sensitivity="normal",
        ),
        AccessContext(bob, purpose="reply", now=time.time() + 62),
        category="self_reported_fact",
    )
    ids.close()
    grants.close()
    memory.close()


async def test_share_command_private_only_and_requires_confirm(tmp_path):
    from edream.core.events import MessageEvent
    from edream.core.identity import IdentityStore
    from edream.plugins import PluginHost, PluginManager
    from edream.plugins import system as system_plugin

    path = tmp_path / "cmd.db"
    ids = IdentityStore(path)
    alice = ids.get_or_create_binding("qq", "qq", "alice").principal_id
    bob = ids.get_or_create_binding("qq", "qq", "bob").principal_id
    memory, e, m = seed(path, alice)
    m["user_id"] = alice
    mid = await memory.add(e.content, alice, m, sensitivity="normal")
    cfg = AppConfig(memory=MemoryConfig(enabled=True, db_path=str(path)))
    agent = AgentCore(cfg, MockProvider())
    plugins_dir = tmp_path / "plugins"
    host = PluginHost(
        agent=agent,
        config=cfg,
        profiles=None,
        plugins_dir=plugins_dir,
        config_path=tmp_path / "edream.toml",
    )
    manager = PluginManager(host, plugins_dir)
    manager.register_builtin(system_plugin.MANIFEST, system_plugin.setup, yield_commands=True)
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    replies: list[str] = []

    async def handler(_event, reply: str) -> None:
        replies.append(reply)

    agent.register_reply_handler("qq", handler)
    agent.register_reply_handler("console", handler)

    def event(content: str, user: str = "alice", **kwargs) -> MessageEvent:
        kwargs.setdefault("chat_type", "private")
        return MessageEvent("qq", user, content, **kwargs)

    await agent.run_for_event(event(f"/share grant {mid} {bob} reply 1"))
    text = replies[-1]
    assert "一次性确认码" in text
    code = text.split("确认码：", 1)[1].split("（", 1)[0]
    assert agent.sharing.list_for_grantor(alice) == []

    await agent.run_for_event(event(f"/share confirm {code}", user="bob"))
    assert "不属于当前用户" in replies[-1]
    await agent.run_for_event(event(f"/share confirm {code}"))
    assert "已创建分享授权" in replies[-1]

    await agent.run_for_event(event("/share list"))
    assert mid in replies[-1]
    await agent.run_for_event(event("/share list", chat_type="group", group_id="g1"))
    assert "只能在私聊" in replies[-1]
    await agent.run_for_event(MessageEvent("console", "alice", "/share list", chat_type="private"))
    assert "聊天平台私聊" in replies[-1]
    ids.close()
    agent.sharing.close()
    agent.memory.close()


async def test_proactive_uses_shared_memory_with_matching_purpose(tmp_path):
    from edream.core.identity import IdentityStore
    from edream.core.proactive import ProactiveEngine, ProactiveSession
    from edream.core.relation import RelationEngine
    from edream.memory.profile import UserProfileStore

    class SpyLLM:
        name = "spy"

        def __init__(self) -> None:
            self.messages: list[list[dict]] = []

        async def chat(self, messages, **kwargs):
            self.messages.append(messages)
            return "在的"

    path = tmp_path / "proactive-sharing.db"
    ids = IdentityStore(path)
    alice = ids.get_or_create_binding("qq", "qq", "alice").principal_id
    bob = ids.get_or_create_binding("qq", "qq", "bob").principal_id
    profiles = UserProfileStore(path)
    spy = SpyLLM()
    for prefilter in (True, False):
        memory, _e, m = seed(path, alice)
        m["user_id"] = alice
        mid = await memory.add("授权记忆", alice, m, sensitivity="private")
        grants = SharingGrantStore(path)
        gid = grants.create(
            grantor_principal_id=alice,
            recipient_principal_id=bob,
            memory_id=mid,
            purpose="proactive",
            expires_at=time.time() + 60,
            confirmed=True,
        )
        cfg = AppConfig(
            memory=MemoryConfig(enabled=True, db_path=str(path), prefilter=prefilter),
        )
        agent = AgentCore(cfg, spy, memory=memory, profiles=profiles)
        agent.conversation_store.append("private:bob", {"role": "user", "content": "晚上好"})
        engine = ProactiveEngine(
            cfg.proactive,
            agent,
            RelationEngine(cfg.relation, profiles, cfg.proactive.tiers),
            memory,
            sharing=agent.sharing,
        )
        spy.messages.clear()
        await engine._compose(
            ProactiveSession("private:bob", "qq", "private", "", "bob", owner_id=bob)
        )
        prompt = "\n".join(str(item["content"]) for item in spy.messages[-1])
        assert "授权记忆" in prompt
        grants.revoke(gid, alice)
        spy.messages.clear()
        await engine._compose(
            ProactiveSession("private:bob", "qq", "private", "", "bob", owner_id=bob)
        )
        prompt = "\n".join(str(item["content"]) for item in spy.messages[-1])
        assert "授权记忆" not in prompt
        grants.close()
        agent.sharing.close()
        memory.close()
    ids.close()
    profiles.close()


async def test_search_shared_denied_without_all_recipients(tmp_path):
    from edream.core.identity import IdentityStore

    path = tmp_path / "sharing.db"
    ids = IdentityStore(path)
    alice = ids.get_or_create_binding("qq", "qq", "alice").principal_id
    bob = ids.get_or_create_binding("qq", "qq", "bob").principal_id
    carol = ids.get_or_create_binding("qq", "qq", "carol").principal_id
    memory, e, m = seed(path, alice)
    m["user_id"] = alice
    mid = await memory.add(e.content, alice, m, sensitivity="normal")
    grants = SharingGrantStore(path)
    for who in [bob, carol]:
        grants.create(
            grantor_principal_id=alice,
            recipient_principal_id=who,
            memory_id=mid,
            purpose="reply",
            expires_at=time.time() + 60,
            confirmed=True,
        )
    private = AccessContext(bob, purpose="reply", now=time.time())
    hits = await memory.search_scoped(private, "天文")
    assert [hit.memory_id for hit in hits] == [mid]
    owner = AccessContext(alice, purpose="reply", now=time.time())
    assert [hit.memory_id for hit in await memory.search_scoped(owner, "天文")] == [mid]
    assert grants.allows(
        MemoryRecordView(
            memory_id=mid,
            source_principal_id=alice,
            scope_type="shared",
            sensitivity="normal",
        ),
        private,
        category="self_reported_fact",
    )
    group = AccessContext(
        bob,
        "g1",
        "group",
        (bob, carol),
        purpose="reply",
        now=time.time(),
        audience_complete=False,
    )
    assert not await memory.search_scoped(group, "天文")
    complete = AccessContext(
        bob,
        "g1",
        "group",
        (bob, carol),
        purpose="reply",
        now=time.time(),
        audience_complete=True,
    )
    assert not await memory.search_scoped(complete, "天文")
    bob_grant = next(
        row["grant_id"]
        for row in grants.list_for_grantor(alice)
        if row["recipient_principal_id"] == bob
    )
    assert grants.revoke(bob_grant, alice)
    assert not await memory.search_scoped(private, "天文")
    assert [hit.memory_id for hit in await memory.search_scoped(
        AccessContext(carol, purpose="reply", now=time.time()), "天文"
    )] == [mid]
    ids.close()
    assert not await memory.search_scoped(complete, "天文")
    grants.close()
    memory.close()
