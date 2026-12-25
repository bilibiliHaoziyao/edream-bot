"""阶段六：思考强度、DeepSeek 闲时高峰与余额、/model、图片与视频识别、TTS。"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from edream.adapters.base import ParsedInbound
from edream.adapters.base import BaseAdapter
from edream.adapters.onebot import (
    OneBotAdapter,
    build_send_voice_msg,
    build_voice_segment,
    extract_onebot_media,
    parse_onebot_event,
)
from edream.config import AppConfig, LLMConfig, MemoryConfig, ProviderConfig, QQOneBotConfig, TtsConfig
from edream.core import AgentCore, MessageEvent
from edream.core.decision import DecisionEngine, SessionDecisionInput
from edream.llm import MockProvider, build_provider
from edream.llm.deepseek_status import fetch_balance, peak_state
from edream.llm.openai_compat import OpenAICompatProvider
from edream.llm.thinking import thinking_payload
from edream.plugins import PluginHost, PluginManager
from edream.plugins import system as system_plugin
from edream.tts import TtsClient, TtsError, clean_speak_text, resolve_api_style, should_synthesize
from edream.webui_api import create_webui_app

_BEIJING = timezone(timedelta(hours=8))


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:6185"
    )


# ---------- 思考强度 ----------


def test_thinking_effort_validation_and_defaults():
    cfg = AppConfig()
    assert cfg.llm.thinking_effort == "default"
    assert cfg.llm.thinking_effort_custom == ""
    assert cfg.llm.vision is True
    cfg.validate()
    with pytest.raises(ValueError, match="thinking_effort"):
        AppConfig(llm=LLMConfig(thinking_effort="turbo")).validate()


def test_thinking_payload_mapping():
    assert thinking_payload("https://api.deepseek.com", "default") == {}
    assert thinking_payload("https://api.deepseek.com", "off") == {"thinking": {"type": "disabled"}}
    assert thinking_payload("https://api.deepseek.com", "low") == {
        "thinking": {"type": "enabled"},
        "reasoning_effort": "low",
    }
    assert thinking_payload("https://api.deepseek.com", "xhigh")["reasoning_effort"] == "max"
    assert thinking_payload("https://api.deepseek.com", "medium")["reasoning_effort"] == "medium"
    assert thinking_payload("https://api.openai.com/v1", "high") == {"reasoning_effort": "high"}
    assert thinking_payload("https://api.openai.com/v1", "off") == {"reasoning_effort": "none"}
    assert thinking_payload("https://api.openai.com/v1", "custom", "minimal") == {
        "reasoning_effort": "minimal"
    }
    assert thinking_payload("https://api.openai.com/v1", "custom", "  ") == {}


async def test_openai_compat_sends_thinking_and_provider_override_wins():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    llm = LLMConfig(
        base_url="https://api.deepseek.com",
        api_key="sk-test",
        model="deepseek-chat",
        thinking_effort="high",
    )
    provider = build_provider(
        llm,
        ProviderConfig(id="ds", base_url="https://api.deepseek.com", api_key="sk-test", model="m"),
    )
    assert isinstance(provider, OpenAICompatProvider)
    provider._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://api.deepseek.com"
    )
    await provider.chat([{"role": "user", "content": "hi"}])
    await provider.close()
    assert seen[-1]["thinking"] == {"type": "enabled"}
    assert seen[-1]["reasoning_effort"] == "high"

    # 服务单独覆盖：off 关掉思考
    override = build_provider(
        LLMConfig(base_url="https://api.deepseek.com", api_key="k", model="m", thinking_effort="high"),
        ProviderConfig(
            id="ds", base_url="https://api.deepseek.com", api_key="k", model="m", thinking_effort="off"
        ),
    )
    override._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://api.deepseek.com"
    )
    await override.chat([{"role": "user", "content": "hi"}])
    await override.close()
    assert seen[-1].get("thinking") == {"type": "disabled"}
    assert "reasoning_effort" not in seen[-1]


async def test_openai_compat_drops_thinking_when_rejected():
    calls = {"n": 0}
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        body = json.loads(request.content)
        bodies.append(body)
        if calls["n"] == 1:
            return httpx.Response(
                400,
                json={"error": {"message": "Unrecognized parameter: reasoning_effort"}},
            )
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    provider = OpenAICompatProvider(
        LLMConfig(
            base_url="https://api.example.com/v1",
            api_key="k",
            model="m",
            thinking_effort="high",
        )
    )
    provider._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://api.example.com/v1"
    )
    reply = await provider.chat([{"role": "user", "content": "hi"}])
    await provider.close()
    assert reply == "ok"
    assert bodies[0]["reasoning_effort"] == "high"
    assert "reasoning_effort" not in bodies[1]
    assert provider._send_thinking is False  # 成功后记住降级


# ---------- DeepSeek 闲时高峰与余额 ----------


def test_peak_state_windows():
    def at(day: int, hour: int, minute: int = 0) -> datetime:
        # 2026-12-21 是周一
        return datetime(2026, 12, 21 + day, hour, minute, tzinfo=_BEIJING)

    assert peak_state(at(0, 9, 0)).peak is True
    assert peak_state(at(0, 11, 59)).peak is True
    assert peak_state(at(0, 12, 0)).peak is False
    assert peak_state(at(0, 13, 59)).peak is False
    assert peak_state(at(0, 14, 0)).peak is True
    assert peak_state(at(0, 17, 59)).peak is True
    assert peak_state(at(0, 18, 0)).peak is False
    assert peak_state(at(5, 10, 0)).peak is False  # 周六
    assert peak_state(at(6, 15, 0)).peak is False  # 周日
    state = peak_state(at(0, 8, 0))
    assert "高峰从" in state.window
    assert peak_state(at(0, 12, 30)).window == "高峰从 12-21 14:00 开始"
    late = peak_state(at(4, 20, 0))  # 周五 20 点：下一个高峰是周一 9 点
    assert "12-28 09:00" in late.window


async def test_fetch_balance_parses_response():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/user/balance")
        assert request.headers["Authorization"] == "Bearer sk-test"
        return httpx.Response(
            200,
            json={
                "is_available": True,
                "balance_infos": [
                    {
                        "currency": "CNY",
                        "total_balance": "110.00",
                        "granted_balance": "10.00",
                        "topped_up_balance": "100.00",
                    }
                ],
            },
        )

    real_client = httpx.AsyncClient

    class PatchedClient(real_client):  # type: ignore[misc,valid-type]
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    import edream.llm.deepseek_status as ds_module

    monkeypatch_target = ds_module.httpx.AsyncClient
    ds_module.httpx.AsyncClient = PatchedClient
    try:
        data = await fetch_balance("https://api.deepseek.com", "sk-test")
    finally:
        ds_module.httpx.AsyncClient = monkeypatch_target
    assert data["is_available"] is True
    assert data["balances"][0]["total"] == "110.00"

    with pytest.raises(ValueError):
        await fetch_balance("", "")


# ---------- /model 指令 ----------


async def _make_agent_with_system(tmp_path):
    config = AppConfig(
        memory=MemoryConfig(enabled=False),
        llm=LLMConfig(
            providers=[
                ProviderConfig(
                    id="deepseek",
                    base_url="https://api.deepseek.com",
                    api_key="k1",
                    model="deepseek-chat",
                    models=["deepseek-chat", "deepseek-reasoner"],
                ),
                ProviderConfig(
                    id="offline",
                    type="mock",
                ),
            ],
            active="deepseek",
        ),
    )
    agent = AgentCore(config=config, llm=MockProvider())
    host = PluginHost(
        agent=agent,
        config=config,
        profiles=None,
        plugins_dir=tmp_path / "plugins",
        config_path=tmp_path / "edream.toml",
    )
    manager = PluginManager(host, host.plugins_dir)
    manager.register_builtin(system_plugin.MANIFEST, system_plugin.setup, yield_commands=True)
    await manager.load_all()
    agent.attach_plugin_manager(manager)
    replies: list[str] = []

    async def handler(event, reply):
        replies.append(reply)

    agent.register_reply_handler("console", handler)
    return agent, config, replies, manager


async def test_model_command_lists_and_switches(tmp_path):
    agent, config, replies, _manager = await _make_agent_with_system(tmp_path)
    await agent.run_for_event(MessageEvent(platform="console", user_id="me", content="/model"))
    assert "deepseek" in replies[-1] and "deepseek-reasoner" in replies[-1]
    assert "当前模型服务：deepseek" in replies[-1]

    await agent.run_for_event(
        MessageEvent(platform="console", user_id="me", content="/model deepseek deepseek-reasoner")
    )
    assert "已切换到模型服务 deepseek（deepseek-reasoner）" in replies[-1]
    assert config.llm.active_provider().model == "deepseek-reasoner"
    assert config.llm.model == "deepseek-reasoner"

    await agent.run_for_event(MessageEvent(platform="console", user_id="me", content="/model offline"))
    assert config.llm.active == "offline"

    await agent.run_for_event(MessageEvent(platform="console", user_id="me", content="/model nope"))
    assert "没有叫 nope 的模型服务" in replies[-1]


# ---------- 图片 / 视频识别 ----------


def test_onebot_extract_media_from_segments_and_cq():
    segments = [
        {"type": "text", "data": {"text": "看看这个"}},
        {"type": "image", "data": {"url": "https://img/a.png"}},
        {"type": "video", "data": {"file": "https://cdn/v.mp4"}},
    ]
    images, videos = extract_onebot_media(segments)
    assert images == ("https://img/a.png",)
    assert videos == ("https://cdn/v.mp4",)
    assert extract_onebot_media("[CQ:image,file=a.jpg,url=https://img/b.jpg]看") == (
        ("https://img/b.jpg",),
        (),
    )
    assert extract_onebot_media("[CQ:video,file=local.mp4]") == ((), ())
    # base64:// 的图片段转 data URI
    images, _ = extract_onebot_media(
        [{"type": "image", "data": {"file": "base64://aGVsbG8="}}]
    )
    assert images[0].startswith("data:application/octet-stream;base64,")
    assert parse_onebot_event(
        {
            "post_type": "message",
            "message_type": "private",
            "user_id": 10001,
            "message": [{"type": "image", "data": {"url": "https://img/a.png"}}],
        }
    ) is not None


async def test_decision_builds_multimodal_content_and_respects_vision_switch():
    captured: list[list[dict]] = []

    class Provider(MockProvider):
        async def chat(self, messages, **kwargs):
            captured.append(messages)
            return "看到了"

    event = MessageEvent(
        platform="qq",
        user_id="u1",
        content="帮我看看这张图",
        images=("https://img/a.png",),
        videos=("https://cdn/v.mp4",),
    )
    inp = SessionDecisionInput(
        session_key="private:u1",
        events=(event,),
        history=(),
        memory_hits=None,
        relation_directive="",
    )
    engine = DecisionEngine(llm=Provider(), system_prompt="sys", vision=True)
    await engine.decide_batch(inp)
    content = captured[-1][-1]["content"]
    assert isinstance(content, list)
    assert content[0]["type"] == "text" and "帮我看看这张图" in content[0]["text"]
    assert content[1] == {"type": "image_url", "image_url": {"url": "https://img/a.png"}}
    assert content[2] == {"type": "video_url", "video_url": {"url": "https://cdn/v.mp4"}}

    engine.set_vision(False)
    await engine.decide_batch(inp)
    assert isinstance(captured[-1][-1]["content"], str)


async def test_media_only_event_gets_placeholder_and_llm_request_hook_sees_urls():
    captured: list[list[dict]] = []
    hook_urls: list[list[str]] = []

    class Provider(MockProvider):
        async def chat(self, messages, **kwargs):
            captured.append(messages)
            return "看到了"

    engine = DecisionEngine(llm=Provider(), system_prompt="sys", vision=True)

    async def hook(request):
        hook_urls.append(list(request.image_urls))

    engine.set_llm_request_hook(hook)
    event = MessageEvent(platform="qq", user_id="u1", content="", images=("https://img/a.png",))
    inp = SessionDecisionInput(
        session_key="private:u1",
        events=(event,),
        history=(),
        memory_hits=None,
        relation_directive="",
    )
    decision = await engine.decide_batch(inp)
    assert decision.action == "reply"
    assert "[图片×1]" in event.describe()
    assert hook_urls == [["https://img/a.png"]]


async def test_inbound_images_flow_through_adapter_ingest():
    config = AppConfig(memory=MemoryConfig(enabled=False))
    agent = AgentCore(config=config, llm=MockProvider())
    adapter = OneBotAdapter(QQOneBotConfig(ws_url="ws://fake"), agent)
    event = adapter.ingest(
        ParsedInbound(
            "private",
            "10001",
            "10001",
            "看图",
            images=("https://img/a.png",),
            videos=("https://cdn/v.mp4",),
        )
    )
    assert event.images == ("https://img/a.png",)
    assert event.videos == ("https://cdn/v.mp4",)
    queued = agent.queue.snapshot()[0]
    assert queued.images == ("https://img/a.png",)


# ---------- TTS ----------


def test_tts_config_and_should_synthesize():
    cfg = TtsConfig()
    assert cfg.mode == "off" and cfg.enabled is False
    cfg.validate()
    with pytest.raises(ValueError, match="tts.mode"):
        TtsConfig(mode="maybe").validate()
    with pytest.raises(ValueError, match="tts.probability"):
        TtsConfig(probability=2.0).validate()
    with pytest.raises(ValueError, match="tts.api_style"):
        TtsConfig(api_style="x").validate()

    assert should_synthesize(TtsConfig(mode="off")) is False
    assert should_synthesize(TtsConfig(mode="always")) is True

    class Rng:
        def __init__(self, value):
            self.value = value

        def random(self):
            return self.value

    cfg = TtsConfig(mode="probability", probability=0.5)
    assert should_synthesize(cfg, Rng(0.49)) is True
    assert should_synthesize(cfg, Rng(0.5)) is False


def test_tts_helpers():
    assert resolve_api_style(TtsConfig(api_style="auto", base_url="https://api.xiaomimimo.com/v1")) == "mimo_chat"
    assert resolve_api_style(TtsConfig(api_style="auto", base_url="https://api.openai.com/v1")) == "openai_speech"
    assert resolve_api_style(
        TtsConfig(api_style="openai_speech", base_url="https://api.xiaomimimo.com/v1")
    ) == "openai_speech"
    assert clean_speak_text("你好\n```python\nprint(1)\n```\n世界", 100) == "你好 世界"
    assert clean_speak_text("字" * 30, 10).endswith("…")


async def test_tts_client_mimo_chat_and_openai_speech():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"path": request.url.path, "body": json.loads(request.content)})
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {"message": {"audio": {"data": base64.b64encode(b"WAVDATA").decode()}}}
                    ]
                },
            )
        return httpx.Response(200, content=b"MP3DATA")

    config = TtsConfig(
        mode="always",
        api_style="mimo_chat",
        base_url="https://api.xiaomimimo.com/v1",
        api_key="k",
        model="mimo-v2.5-tts",
        voice="mimo_default",
        format="mp3",
        style_prompt="语气轻快",
    )
    client = TtsClient(config)
    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://api.xiaomimimo.com/v1"
    )
    audio, fmt = await client.synthesize("你好呀")
    assert audio == b"WAVDATA" and fmt == "mp3"
    assert seen[-1]["path"].endswith("/chat/completions")
    assert seen[-1]["body"]["audio"] == {"format": "mp3", "voice": "mimo_default"}
    assert seen[-1]["body"]["messages"][0] == {"role": "user", "content": "语气轻快"}
    assert seen[-1]["body"]["messages"][1] == {"role": "assistant", "content": "你好呀"}

    config2 = TtsConfig(
        mode="always",
        api_style="openai_speech",
        base_url="https://api.example.com/v1",
        api_key="k",
        model="tts-1",
        voice="alloy",
        format="mp3",
    )
    client2 = TtsClient(config2)
    client2._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://api.example.com/v1"
    )
    audio, fmt = await client2.synthesize("你好")
    assert audio == b"MP3DATA" and fmt == "mp3"

    # 空响应 / 缺字段 → TtsError
    def bad(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {}}]})

    client3 = TtsClient(config)
    client3._client = httpx.AsyncClient(
        transport=httpx.MockTransport(bad), base_url="https://api.xiaomimimo.com/v1"
    )
    with pytest.raises(TtsError):
        await client3.synthesize("你好")
    with pytest.raises(TtsError):
        await client3.synthesize("  ")


def test_onebot_voice_payload_builders():
    segment = build_voice_segment(b"RIFF")
    assert segment[0]["type"] == "record"
    assert segment[0]["data"]["file"].startswith("base64://")
    frame = build_send_voice_msg("private", "10001", b"RIFF", "e1")
    assert frame["action"] == "send_private_msg"
    assert frame["params"]["user_id"] == 10001
    group = build_send_voice_msg("group", "555", b"RIFF", "e2")
    assert group["action"] == "send_group_msg"
    assert group["params"]["group_id"] == 555


async def test_agent_voice_success_and_text_fallback(tmp_path):
    class VoiceAdapter:
        platform_type = "qq_onebot"

        def __init__(self):
            self.voice_calls: list[bytes] = []
            self.text_calls: list[str] = []

        async def handle(self, event, reply):
            self.text_calls.append(reply)

        async def send_voice(self, event, audio, fmt="wav"):
            self.voice_calls.append(audio)
            return True

    config = AppConfig(memory=MemoryConfig(enabled=False), tts=TtsConfig(mode="always"))
    agent = AgentCore(config=config, llm=MockProvider())
    adapter = VoiceAdapter()
    agent.register_reply_handler("qq", adapter.handle)

    from edream.tts import TtsClient

    async def fake_synth(text):
        return b"AUDIO", "wav"

    agent._tts = TtsClient(config.tts)
    agent._tts.synthesize = fake_synth  # type: ignore[method-assign]
    agent._tts_config = config.tts

    event = MessageEvent(platform="qq", user_id="u1", content="你好", chat_type="private")
    delivered = await agent._dispatch_segments(event, ("你好呀",))
    assert delivered is True
    assert adapter.voice_calls == [b"AUDIO"]
    assert adapter.text_calls == []

    # 平台不支持语音（没有 send_voice）→ 降级文本
    plain: list[str] = []

    class PlainAdapter:
        platform_type = "qq_onebot"

        async def handle(self, event, reply):
            plain.append(reply)

    agent.register_reply_handler("console", PlainAdapter().handle)
    event2 = MessageEvent(platform="console", user_id="u1", content="你好", chat_type="private")
    assert await agent._dispatch_segments(event2, ("文本兜底",)) is True
    assert plain == ["文本兜底"]

    # 合成失败 → 降级文本
    async def broken_synth(text):
        raise TtsError("合成失败")

    agent._tts.synthesize = broken_synth  # type: ignore[method-assign]
    assert await agent._dispatch_segments(event, ("失败兜底",)) is True
    assert adapter.text_calls == ["失败兜底"]


async def test_tts_preview_endpoint(tmp_path):
    config = AppConfig(memory=MemoryConfig(enabled=False), tts=TtsConfig(mode="always"))
    agent = AgentCore(config=config, llm=MockProvider())
    app = create_webui_app(agent, config)
    from edream.tts import TtsClient

    async def fake_synth(self, text):
        return b"WAVDATA", "wav"

    original = TtsClient.synthesize
    TtsClient.synthesize = fake_synth  # type: ignore[method-assign]
    try:
        async with _client(app) as client:
            resp = await client.post("/api/tts/preview")
    finally:
        TtsClient.synthesize = original  # type: ignore[method-assign]
    assert resp.status_code == 200
    body = resp.json()
    assert body["format"] == "wav"
    assert body["mime"] == "audio/wav"
    assert base64.b64decode(body["audio_b64"]) == b"WAVDATA"


# ---------- DeepSeek 状态端点 ----------


async def test_deepseek_status_endpoint_reports_peak_and_balance(tmp_path, monkeypatch):
    config = AppConfig(
        memory=MemoryConfig(enabled=False),
        llm=LLMConfig(
            providers=[
                ProviderConfig(
                    id="ds",
                    base_url="https://api.deepseek.com",
                    api_key="sk-test",
                    model="deepseek-chat",
                )
            ],
            active="ds",
        ),
    )
    agent = AgentCore(config=config, llm=MockProvider())
    app = create_webui_app(agent, config)

    import edream.llm.deepseek_status as ds_module

    async def fake_fetch(base_url, api_key, **kwargs):
        return {"is_available": True, "balances": [{"currency": "CNY", "total": "12.00", "granted": "0", "topped_up": "12.00"}]}

    monkeypatch.setattr(ds_module, "fetch_balance", fake_fetch)
    async with _client(app) as client:
        body = (await client.get("/api/providers/deepseek-status")).json()
    assert body["is_deepseek"] is True
    assert body["label"] in ("高峰时段", "空闲时段")
    assert body["balance"]["balances"][0]["total"] == "12.00"


async def test_providers_api_roundtrips_thinking_effort(tmp_path):
    config = AppConfig(memory=MemoryConfig(enabled=False), llm=LLMConfig(providers=[], active=""))
    agent = AgentCore(config=config, llm=MockProvider())
    app = create_webui_app(agent, config, config_path=tmp_path / "edream.toml")
    async with _client(app) as client:
        resp = await client.post(
            "/api/providers",
            json={
                "id": "ds",
                "base_url": "https://api.deepseek.com",
                "api_key": "sk-test",
                "model": "deepseek-chat",
                "thinking_effort": "xhigh",
                "activate": True,
            },
        )
    assert resp.status_code == 200
    item = resp.json()["providers"][0]
    assert item["thinking_effort"] == "xhigh"
    assert config.llm.providers[0].thinking_effort == "xhigh"
    assert resp.json()["params"]["thinking_effort"] == "default"
