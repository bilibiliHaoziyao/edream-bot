"""会话层：会话键、窗口解析、分片写入与 B4 兼容视图。"""

import pytest

from edream.config import AppConfig, ConversationConfig, GroupConversationConfig, MemoryConfig
from edream.core import AgentCore, MessageEvent
from edream.core.conversation import (
    LEGACY_KEY,
    SHARED_PRIVATE_UID,
    ConversationStore,
    build_session_key,
    resolve_session_window,
    session_key_of,
)
from edream.llm import MockProvider


def test_build_session_key_all_branches():
    assert build_session_key("private", "u1") == "private:u1"
    assert build_session_key("private", "u1", private_isolated=False) == f"private:{SHARED_PRIVATE_UID}"
    assert build_session_key("group", "u1", "555", isolated=True) == "group:555:u1"
    assert build_session_key("group", "u1", "555", isolated=False) == "group:555"
    with pytest.raises(ValueError, match="无法生成会话键"):
        build_session_key("group", "u1", "555")  # isolated=None 未解析，不静默兜底
    assert build_session_key("private", "u1", compat_mode=True) == LEGACY_KEY
    with pytest.raises(ValueError, match="无法生成会话键"):
        build_session_key("unknown", "u1")
    with pytest.raises(ValueError, match="无法生成会话键"):
        build_session_key("group", "u1", "")


def test_session_key_of_uses_group_config_and_compat():
    config = ConversationConfig(
        default_group_isolated=True,
        groups={"555": GroupConversationConfig(isolated=False, context_window=50)},
    )
    assert session_key_of(MessageEvent("qq", "u1", "a", group_id="555", chat_type="group"), config) == "group:555"
    assert session_key_of(
        MessageEvent("qq", "u2", "b", group_id="456", chat_type="group"), config
    ) == "group:456:u2"
    assert session_key_of(MessageEvent("qq", "u1", "a"), config) == "private:u1"
    config.enabled = False
    assert session_key_of(MessageEvent("qq", "u1", "a"), config) == LEGACY_KEY


def test_window_resolution_and_fixed_maxlen():
    config = ConversationConfig(
        default_group_context_window=4,
        groups={"555": GroupConversationConfig(context_window=2)},
    )
    store = ConversationStore(default_window=3)
    store.bind_config(config)
    assert store.window_for("private:u1") == 3
    assert store.window_for("group:555") == 2
    assert store.window_for("group:555:u1") == 2
    assert store.window_for(LEGACY_KEY) == 3
    with pytest.raises(ValueError, match="会话窗口必须大于 0"):
        resolve_session_window(ConversationConfig(default_group_context_window=0), 3, "group:9")

    for i in range(5):
        store.append("private:u1", {"role": "user", "content": str(i)})
    assert [m["content"] for m in store.get_history("private:u1")] == ["2", "3", "4"]
    # 首次写入后窗口固定，配置变更不影响已建会话
    config.default_group_context_window = 10
    assert store.window_for("private:u1") == 3


def test_store_copy_reset_and_active_view():
    store = ConversationStore(5)
    store.append_pair("private:a", "a1", "r1")
    store.append_pair("private:b", "b1", "r2")
    assert store.size() == 2
    assert set(store.keys()) == {"private:a", "private:b"}
    snapshot = store.get_history("private:a")
    snapshot[0]["content"] = "篡改"
    assert store.get_history("private:a")[0]["content"] == "a1"
    assert store.active_history()[-1]["content"] == "r2"  # 最近写入的是 b 会话的回复
    store.reset("private:b")
    assert store.active_history()[-1]["content"] == "r1"
    store.reset_all()
    assert store.keys() == [] and store.active_history() == []
    with pytest.raises(ValueError, match="非法的消息角色"):
        store.append("private:a", {"role": "tool", "content": "x"})


async def test_b4_agent_history_and_reset_memory():
    agent = AgentCore(config=AppConfig(memory=MemoryConfig(enabled=False)), llm=MockProvider())

    async def handler(event, reply):
        return None

    agent.register_reply_handler("qq", handler)
    agent.submit(MessageEvent("qq", "u1", "你好"))
    await agent.run_once()
    assert [m["role"] for m in agent.history] == ["user", "assistant"]
    assert agent.history_for("private:u1") == agent.history
    agent.reset_memory()
    assert agent.history == []
    assert agent.conversation_store.keys() == []
