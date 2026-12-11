"""主动层：三道闸门、退避与清零、60s 节流、群间隔、时间戳单调。"""

import asyncio
import time

from edream.config import (
    AppConfig,
    ConversationConfig,
    GroupConversationConfig,
    MemoryConfig,
    ProactiveConfig,
)
from edream.core import AgentCore, MessageEvent
from edream.core.proactive import ProactiveSession
from edream.llm import MockProvider
from edream.memory.profile import UserProfileStore


def _make_agent(tmp_path, proactive_config=None):
    config = AppConfig(
        memory=MemoryConfig(enabled=False),
        proactive=proactive_config or ProactiveConfig(),
    )
    profiles = UserProfileStore(tmp_path / "profiles.db")
    agent = AgentCore(config=config, llm=MockProvider(), profiles=profiles)
    return agent, profiles


def _score(profiles, user="u1", score=90.0, tier="close"):
    profiles.update(
        user,
        {
            "affinity": score, "trust": score, "score": score,
            "tier": tier, "last_scored_at": 1.0,
        },
    )


def test_quiet_hours_and_pause_gates(tmp_path, monkeypatch):
    agent, _ = _make_agent(tmp_path)
    private = ProactiveSession("private:u1", "qq", "private", "", "u1")
    group = ProactiveSession("group:555", "qq", "group", "555", "u1")
    agent.proactive.register_session(private)
    agent.proactive.register_session(group)

    def set_hour(hour):
        monkeypatch.setattr(
            "edream.core.proactive.time.localtime",
            lambda *_args: time.struct_time((2025, 1, 1, hour, 0, 0, 0, 0, 0)),
        )

    # 私聊 23:00-08:00 免打扰，跨午夜判定
    for hour, expected in ((23, False), (3, False), (12, True)):
        set_hour(hour)
        assert agent.proactive._gates_pass(private, 1000.0) is expected
    # 群聊 22:00-09:00 更严
    set_hour(21)
    assert agent.proactive._gates_pass(group, 1000.0) is True
    set_hour(23)
    assert agent.proactive._gates_pass(group, 1000.0) is False

    agent.proactive.note_delivery("private:u1", 1000.0)
    agent.proactive.note_delivery("private:u1", 1100.0)
    agent.proactive.note_delivery("private:u1", 1200.0)
    assert agent.proactive.state("private:u1").paused is True
    set_hour(12)
    assert agent.proactive._gates_pass(private, 1000.0) is False
    agent.proactive.note_inbound("private:u1", 1300.0)
    assert agent.proactive.state("private:u1").paused is False
    assert agent.proactive.state("private:u1").unanswered_proactive == 0


def test_group_backoff_threshold_and_timestamps_only_increase(tmp_path):
    agent, _ = _make_agent(tmp_path)
    proactive = agent.proactive
    proactive.register_session(ProactiveSession("group:555", "qq", "group", "555", "u1"))
    proactive.note_delivery("group:555", 1000.0)
    proactive.note_delivery("group:555", 1100.0)
    assert proactive.state("group:555").paused is True  # 群 K=2
    proactive.note_inbound("group:555", 50.0)  # 晚到的旧事件不能回拨
    state = proactive.state("group:555")
    assert state.last_interaction_at == 1100.0  #  deliveries 也刷新静默时间，旧事件不能回拨
    assert state.last_proactive_at == 1100.0
    assert state.paused is False

    assert proactive.mark_attempt("group:555", 2000.0) is True
    assert proactive.mark_attempt("group:555", 2059.9) is False
    assert proactive.mark_attempt("group:555", 2060.0) is True
    assert proactive.mark_attempt("group:555", 100.0) is False
    assert proactive.state("group:555").last_proactive_attempt_at == 2060.0


def test_group_interval_doubled_and_activation_floor(tmp_path, monkeypatch):
    agent, profiles = _make_agent(
        tmp_path,
        proactive_config=ProactiveConfig(),
    )
    agent._config.conversation = ConversationConfig(
        groups={"555": GroupConversationConfig(isolated=False)}
    )
    agent.conversation_store.bind_config(agent._config.conversation)
    proactive = agent.proactive
    monkeypatch.setattr("edream.core.proactive.time.time", lambda: 100_000.0)
    monkeypatch.setattr(
        "edream.core.proactive.time.localtime",
        lambda *_args: time.struct_time((2025, 1, 1, 12, 0, 0, 0, 0, 0)),
    )
    delivered = []

    async def spy(*args, **kwargs):
        delivered.append(kwargs.get("session_key"))
        return True

    agent.deliver_proactive = spy  # type: ignore[method-assign]

    _score(profiles, "u1", 35.0, "familiar")
    agent.submit(MessageEvent("qq", "u1", "你好", timestamp=70_000.0))
    asyncio.run(proactive._check_once())
    assert delivered == []  # 35 分是 familiar，但低于主动激活线 40

    _score(profiles, "u1", 40.0, "familiar")
    agent.submit(MessageEvent("qq", "u1", "又来了", timestamp=70_000.0))
    asyncio.run(proactive._check_once())
    assert delivered == ["private:u1"]
    private_state = proactive.state("private:u1")
    assert private_state.next_due_at == private_state.last_interaction_at + 28800

    agent.submit(
        MessageEvent("qq", "u2", "群消息", group_id="555", chat_type="group", timestamp=70_000.0)
    )
    _score(profiles, "u2", 40.0, "familiar")
    group_state = proactive.state("group:555")
    assert group_state.next_due_at == group_state.last_interaction_at + 28800 * 2


async def test_deliver_proactive_single_gate_and_failure_no_refresh(tmp_path):
    agent, _ = _make_agent(tmp_path)
    sent = []

    async def handler(event, reply):
        sent.append(reply)

    agent.register_reply_handler("qq", handler)
    key = "private:u1"
    assert await agent.deliver_proactive("qq", "u1", "第一条", session_key=key) is True
    assert await agent.deliver_proactive("qq", "u1", "第二条", session_key=key) is False
    assert sent == ["第一条"]
    state = agent.proactive.state(key)
    assert state.last_proactive_at > 0 and state.unanswered_proactive == 1

    async def broken(event, reply):
        raise RuntimeError("平台不可用")

    agent.register_reply_handler("qq_broken", broken)
    broken_key = "private:u2"
    assert await agent.deliver_proactive("qq_broken", "u2", "失败", session_key=broken_key) is False
    failed_state = agent.proactive.state(broken_key)
    assert failed_state.last_proactive_at == 0.0
    assert failed_state.last_proactive_attempt_at > 0  # 失败也占 attempt


def test_acquire_release_and_official_group_guard(tmp_path):
    agent, _ = _make_agent(tmp_path)
    proactive = agent.proactive
    proactive.register_session(ProactiveSession("private:u1", "qq", "private", "", "u1"))
    assert proactive.try_acquire("private:u1") is True
    assert proactive.try_acquire("private:u1") is False
    proactive.release("private:u1")
    assert proactive.try_acquire("private:u1") is True

    ok = asyncio.run(
        agent.deliver_proactive("qq_official", "u1", "群消息", chat_type="group", group_id="555")
    )
    assert ok is False  # allow_official_group_push 默认 False
