"""0.4.1 后端加固回归：配置校验、TOML 往返、平台接入、记忆库、LLM、情绪、停机。

每条都对应一个真实缺陷，修复前会失败：
- 配置校验被绕过（bool 冒充 int、NaN/inf、巨型数、类型混淆）；
- dump_config_toml 的键不加引号 → 写出的配置无法解析或结构被静默改写；
- 分段回复第 2 段起丢 msg_id（官方平台被动回复必须带）；
- adapter 启动失败留下悬挂出站通道，之后禁用也摘不掉；
- 向量维度不一致 / 坏 blob 抛裸 numpy 异常；
- 画像库坏 JSON 让关系引擎整轮失败；
- 反思蒸馏不截断单条记忆；
- LLM 响应体无上限、畸形 tool_calls 抛 AttributeError；
- 情绪强度接受 bool。
"""

from __future__ import annotations

import json
import tomllib

import httpx
import numpy as np
import pytest

from edream.adapters.base import AdapterTypeSpec, ParsedInbound, QQAdapter
from edream.adapters.registry import AdapterRegistry
from edream.adapters.supervisor import AdapterSupervisor
from edream.cli.start import webui_exposure_problem
from edream.config import AdapterInstanceConfig, AppConfig, LLMConfig, MemoryConfig, WebUIConfig
from edream.config.loader import QQOfficialConfig, QQOneBotConfig
from edream.config.toml_writer import dump_config_toml
from edream.core import AgentCore, MessageEvent
from edream.emotion.engine import parse_fallback_reply
from edream.llm import MockProvider
from edream.llm.openai_compat import OpenAICompatProvider
from edream.memory.profile import UserProfileStore
from edream.memory.reflect import ReflectionTask
from edream.memory.store import LongTermMemory


# ---------- 配置校验 ----------


@pytest.mark.parametrize(
    "patch",
    [
        {"memory": {"top_k": True}},
        {"core": {"attention_queue_maxsize": True}},
        {"webui": {"port": 8080.5}},
        {"llm": {"timeout": float("nan")}},
        {"llm": {"timeout": -5}},
        {"llm": {"max_tokens": -1}},
        {"reply": {"segment_delay": float("inf")}},
        {"mcp": {"tool_timeout": float("inf")}},
        {"memory": {"db_path": 123}},
        {"persona": {"name": 123}},
        {"feed": {"keywords": [123]}},
        {"feed": {"keywords": [None]}},
        {"core": {"decision_batch_size": 0}},
        {"core": {"short_term_window": 0}},
        {"llm": {"provider": "openai_compat", "base_url": "127.0.0.1:11434"}},
        {"webui": {"host": "not a host"}},
        {"conversation": {"groups": {"²": {"isolated": True}}}},
    ],
)
def test_config_validation_rejects_bad_values(patch):
    config = AppConfig()
    with pytest.raises(ValueError):
        config.apply_runtime_patch(patch)


def test_adapter_type_specs_reject_bad_values():
    """平台专有参数由平台类型的字段表与工厂校验（配置层只管结构）。"""
    from edream.adapters.official import QQ_OFFICIAL_SPEC
    from edream.adapters.onebot import ONEBOT_SPEC

    for spec, bad in (
        (QQ_OFFICIAL_SPEC, {"app_id": "a", "secret": "s", "webhook_port": 99999}),
        (QQ_OFFICIAL_SPEC, {"app_id": "a", "secret": "s", "webhook_path": "no-slash"}),
        (ONEBOT_SPEC, {"ws_url": "http://127.0.0.1:3001"}),
    ):
        with pytest.raises(ValueError):
            spec.factory("x", spec.validate_config(bad), None)
    for spec, incomplete in (
        (QQ_OFFICIAL_SPEC, {}),
        (QQ_OFFICIAL_SPEC, {"app_id": "a"}),
        (ONEBOT_SPEC, {"ws_url": ""}),
    ):
        with pytest.raises(ValueError):
            spec.validate_config(incomplete)
    with pytest.raises(ValueError):
        ONEBOT_SPEC.validate_config({"ws_url": "ws://x", "unknown": 1})


def test_config_accepts_ipv6_and_wildcard_hosts():
    for host in ("127.0.0.1", "0.0.0.0", "::1", "::", "localhost", "edream.local"):
        config = AppConfig(webui=WebUIConfig(enabled=True, host=host))
        config.validate()


def test_from_dict_strict_and_lenient():
    with pytest.raises(TypeError):
        AppConfig.from_dict({"llm": {"unknown_field": 1}})
    cfg = AppConfig.from_dict({"llm": {"unknown_field": 1, "model": "qwen"}}, strict=False)
    assert cfg.llm.model == "qwen"


def test_from_dict_rejects_non_dict_sections():
    for data in ({"llm": 5}, {"conversation": 5}, {"adapters": 5}, {"mcp": 5}):
        with pytest.raises(ValueError):
            AppConfig.from_dict(data)


def test_qq_official_webhook_host_defaults_to_loopback():
    config = QQOfficialConfig(app_id="a", secret="s")
    assert config.webhook_host == "127.0.0.1"  # 旧实现硬编码 0.0.0.0
    config.validate()


# ---------- TOML 往返 ----------


def test_toml_writer_quotes_non_bare_keys():
    text = dump_config_toml(
        {
            "mcp": {
                "servers": [
                    {"name": "x", "env": {"MY KEY": "1", "A.B": "2", "键": "3", "": "4"}}
                ]
            }
        }
    )
    data = tomllib.loads(text)  # 旧实现写出的 TOML 这里直接 TOMLDecodeError
    assert data["mcp"]["servers"][0]["env"] == {"MY KEY": "1", "A.B": "2", "键": "3", "": "4"}


def test_toml_writer_quotes_table_headers():
    text = dump_config_toml({"conversation": {"groups": {"²": {"isolated": True}}}})
    data = tomllib.loads(text)
    assert data["conversation"]["groups"]["²"] == {"isolated": True}


# ---------- 热更字段 ----------


def test_webui_token_is_hot():
    config = AppConfig()
    result = config.apply_runtime_patch({"webui": {"token": "new"}})
    assert "webui.token" in result.reloaded
    assert "webui.token" not in result.restart_required
    assert config.webui.token == "new"


def test_tool_output_limit_and_conversation_window_are_hot():
    config = AppConfig()
    result = config.apply_runtime_patch(
        {
            "core": {"max_tool_output_chars": 50},
            "conversation": {"default_group_context_window": 5},
        }
    )
    assert "core.max_tool_output_chars" in result.reloaded
    assert "conversation.default_group_context_window" in result.reloaded


# ---------- 平台接入 ----------


class RecordingAdapter(QQAdapter):
    platform = "qq_official"

    def __init__(self, agent):
        super().__init__(agent)
        self.sent: list[tuple[str, str]] = []

    async def send(self, target, text):
        self.sent.append((target.msg_id, text))

    async def start(self):
        self.register()
        self._running = True

    async def stop(self):
        self._running = False


async def test_segmented_reply_keeps_msg_id_for_every_segment(tmp_path):
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")))
    agent = AgentCore(config=config, llm=MockProvider())
    adapter = RecordingAdapter(agent)
    await adapter.start()
    event = adapter.ingest(ParsedInbound("group", "G1", "U1", "你好", msg_id="m1"))

    ok = await agent._dispatch_segments(event, ("第一段", "第二段", "第三段"))
    assert ok is True
    # 旧实现第一段就 pop 掉目标，后面的段 msg_id 变空（官方平台会被拒绝）
    assert adapter.sent == [("m1", "第一段"), ("m1", "第二段"), ("m1", "第三段")]

    agent._release_target(event)
    assert event.event_id not in adapter._targets


class FailingAdapter(RecordingAdapter):
    async def start(self):
        self.register()  # 先挂了出站通道
        raise RuntimeError("端口被占用")


async def test_supervisor_removes_dangling_handler_after_failed_start(tmp_path):
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")))
    config.adapters.instances = [
        AdapterInstanceConfig(id="qq_official", type="fake", config={})
    ]
    agent = AgentCore(config=config, llm=MockProvider())
    registry = AdapterRegistry()
    registry.register(
        AdapterTypeSpec(type="fake", label="假平台", factory=lambda _id, _cfg, a: FailingAdapter(a))
    )
    supervisor = AdapterSupervisor(config, agent, registry)
    await supervisor.apply()
    assert "qq_official" not in agent._reply_handlers  # 启动失败不能留下能发消息的幽灵
    assert supervisor.adapters == []


async def test_supervisor_stop_unregisters_even_when_not_running(tmp_path):
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")))
    agent = AgentCore(config=config, llm=MockProvider())

    async def handler(event, reply):
        return None

    agent.register_reply_handler("qq_onebot", handler)
    supervisor = AdapterSupervisor(config, agent)
    await supervisor._stop_one("qq_onebot")
    assert "qq_onebot" not in agent._reply_handlers


# ---------- 记忆库 ----------


async def test_memory_add_truncates_overlong_text(tmp_path):
    memory = LongTermMemory(tmp_path / "mem.db")
    await memory.add("字" * 9000, user_id="u1")
    stored = memory.recent(limit=1)[0].text
    assert len(stored) < 9000
    assert stored.endswith("（内容过长，已截断）")
    memory.close()


def test_hits_from_rows_rejects_corrupt_blob_and_dim_mismatch(tmp_path):
    memory = LongTermMemory(tmp_path / "mem.db")
    good_blob = np.zeros(4, dtype=np.float32).tobytes()
    with pytest.raises(ValueError, match="损坏"):
        memory._hits_from_rows([("t", "{}", b"abc", 0.0, "u")], np.zeros(4, dtype=np.float32))
    with pytest.raises(ValueError, match="维度"):
        memory._hits_from_rows([("t", "{}", good_blob, 0.0, "u")], np.zeros(2, dtype=np.float32))
    memory.close()


def test_profile_survives_corrupt_json_and_drops_unknown_keys(tmp_path):
    profiles = UserProfileStore(tmp_path / "profiles.db")
    profiles._conn.execute(
        "INSERT INTO user_profiles (user_id, profile, updated_at) VALUES (?, ?, ?)",
        ("u1", "{不是 JSON", 0.0),
    )
    profiles._conn.commit()
    profile = profiles.get("u1")
    assert profile["affinity"] == 50.0  # 旧实现这里直接抛 JSONDecodeError
    updated = profiles.update("u1", {"affinity": 70.0, "hacker_field": 1})
    assert updated["affinity"] == 70.0
    assert "hacker_field" not in updated
    profiles.close()


async def test_reflection_truncates_long_memory_lines(tmp_path):
    memory = LongTermMemory(tmp_path / "mem.db")
    profiles = UserProfileStore(tmp_path / "profiles.db")
    await memory.add("长" * 3000, user_id="u1")

    captured: list[str] = []

    class CapturingProvider(MockProvider):
        async def chat(self, messages, **kwargs):
            captured.append(messages[-1]["content"])
            return '{"persona_suggestion": "", "profile_updates": {}, "insights": []}'

    task = ReflectionTask(memory, profiles, CapturingProvider(), recent_count=5)
    await task.reflect()
    memory.close()
    profiles.close()
    assert captured
    user_text = captured[0]
    assert "长" * 600 not in user_text
    assert len(user_text.splitlines()[-1]) <= 600


# ---------- LLM / 情绪 ----------


async def test_openai_compat_guards_malformed_responses(monkeypatch):
    provider = OpenAICompatProvider(LLMConfig(base_url="http://127.0.0.1:9/v1"))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "ok",
                            "tool_calls": ["不是对象", {"id": "c1", "function": {"name": "t", "arguments": "{}"}}],
                        }
                    }
                ]
            },
        )

    provider._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://127.0.0.1:9/v1"
    )
    result = await provider.chat_with_tools([{"role": "user", "content": "hi"}], [])
    assert result.content == "ok"
    assert [call.name for call in result.tool_calls] == ["t"]
    await provider.close()

    with pytest.raises(RuntimeError) as excinfo:
        OpenAICompatProvider._first_message({"choices": [], "secret_leak": "sk-xxx"})
    assert "sk-xxx" not in str(excinfo.value)  # 响应体不进异常消息
    assert OpenAICompatProvider._first_message({"choices": ["不是对象"]}) == {}


async def test_openai_compat_caps_response_body(monkeypatch):
    from edream.llm import openai_compat

    monkeypatch.setattr(openai_compat, "MAX_RESPONSE_BYTES", 16)
    provider = OpenAICompatProvider(LLMConfig(base_url="http://127.0.0.1:9/v1"))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "x" * 500}}]})

    provider._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://127.0.0.1:9/v1"
    )
    with pytest.raises(RuntimeError, match="上限"):
        await provider.chat([{"role": "user", "content": "hi"}])
    await provider.close()


async def test_mock_provider_tolerates_messages_without_content():
    reply = await MockProvider().chat([{"role": "assistant", "tool_calls": []}])
    assert reply


def test_emotion_fallback_rejects_bool_intensity():
    assert parse_fallback_reply('{"label": "happy", "intensity": true}') is None
    assert parse_fallback_reply('{"label": "happy", "intensity": 0.5}') is not None


# ---------- 停机与暴露面 ----------


def test_webui_exposure_problem_flags_public_host_without_token():
    exposed = AppConfig(webui=WebUIConfig(enabled=True, host="0.0.0.0", token=""))
    assert webui_exposure_problem(exposed)
    with_token = AppConfig(webui=WebUIConfig(enabled=True, host="0.0.0.0", token="tok"))
    assert webui_exposure_problem(with_token) == ""
    loopback = AppConfig(webui=WebUIConfig(enabled=True, host="127.0.0.1", token=""))
    assert webui_exposure_problem(loopback) == ""
    disabled = AppConfig(webui=WebUIConfig(enabled=False, host="0.0.0.0", token=""))
    assert webui_exposure_problem(disabled) == ""
