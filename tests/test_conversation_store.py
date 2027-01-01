"""会话层：会话键、窗口解析、分片写入与 B4 兼容视图。"""

import pytest

from edream.config import AppConfig, ConversationConfig, GroupConversationConfig, MemoryConfig
from edream.core import AgentCore, MessageEvent
from edream.core.conversation import (
    LEGACY_KEY,
    SHARED_PRIVATE_UID,
    ConversationStore,
    build_session_key,
    is_shared_group_key,
    parse_session_key,
    resolve_session_window,
    session_group_id,
    session_key_of,
    session_key_v2,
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


def test_parse_session_key_new_format_and_unknown_prefix():
    # 新格式：p:{平台类型}:{实例}:{用户} / g:{平台类型}:{实例}:{群号}[:{用户}]
    assert parse_session_key("p:qq_onebot:qq_onebot-1:10001") == ("private", "10001", "10001")
    assert parse_session_key("g:qq_onebot:qq_onebot-1:555") == ("group", "555", "")
    assert parse_session_key("g:qq_onebot:qq_onebot-1:555:10001") == ("group", "555", "10001")
    # 旧格式保持原解析结果
    assert parse_session_key("private:u1") == ("private", "u1", "u1")
    assert parse_session_key("private:__shared__") == ("private", SHARED_PRIVATE_UID, SHARED_PRIVATE_UID)
    assert parse_session_key("group:555") == ("group", "555", "")
    assert parse_session_key("group:555:u1") == ("group", "555", "u1")
    assert parse_session_key(LEGACY_KEY) == ("private", "", "")
    # 未知前缀 / 残缺键保守降级，不抛错、不与已知会话串线
    assert parse_session_key("weird") == ("private", "", "")
    assert parse_session_key("weird:u1:u2") == ("private", "", "")
    assert parse_session_key("p:qq:qq") == ("private", "", "")
    assert parse_session_key("g:qq:qq") == ("private", "", "")
    assert parse_session_key("") == ("private", "", "")


def test_session_key_v2_and_shared_group_helpers():
    config = ConversationConfig(
        default_group_isolated=True,
        groups={
            "555": GroupConversationConfig(isolated=False, context_window=7),
            "456": GroupConversationConfig(isolated=True, context_window=7),
        },
    )
    onebot = MessageEvent("qq_onebot-1", "10001", "a", platform_type="qq_onebot")
    official = MessageEvent("qq_official-1", "10001", "a", platform_type="qq_official")
    assert session_key_v2(onebot, config) == "p:qq_onebot:qq_onebot-1:10001"
    assert session_key_v2(official, config) == "p:qq_official:qq_official-1:10001"
    # 缺平台信息时退化为旧格式
    assert session_key_v2(MessageEvent("", "u1", "a"), config) == "private:u1"
    # 缺 platform_type 时用 platform 兜底实例，仍然带命名空间
    assert session_key_v2(MessageEvent("qq-2", "u1", "a"), config) == "p:qq-2:qq-2:u1"
    # 群键：非隔离 4 段、隔离 5 段（平台类型 / 实例都在 namespace 段）
    shared = session_key_v2(
        MessageEvent("qq-1", "u1", "a", group_id="555", chat_type="group", platform_type="qq_onebot"),
        config,
    )
    isolated = session_key_v2(
        MessageEvent("qq-1", "u1", "a", group_id="456", chat_type="group", platform_type="qq_onebot"),
        config,
    )
    assert shared == "g:qq_onebot:qq-1:555"
    assert isolated == "g:qq_onebot:qq-1:456:u1"
    assert is_shared_group_key(shared) is True
    assert is_shared_group_key("group:555") is True
    assert is_shared_group_key(isolated) is False
    assert is_shared_group_key("group:555:u1") is False
    assert is_shared_group_key("p:qq_onebot:qq-1:10001") is False
    # 群号解析新旧格式统一
    assert session_group_id(shared) == "555"
    assert session_group_id(isolated) == "456"
    assert session_group_id("group:555:u1") == "555"
    assert session_group_id("p:qq_onebot:qq-1:10001") == ""
    # 窗口解析：新格式 group 键同样命中群配置
    store = ConversationStore(default_window=3)
    store.bind_config(config)
    assert store.window_for(shared) == 7
    assert store.window_for(isolated) == 7
    assert store.window_for("g:qq_onebot:qq-1:999") == 20  # 未配置群走默认群窗口
    assert store.window_for("p:qq_onebot:qq-1:10001") == 3
