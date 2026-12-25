"""阶段七：插件配置（声明式表单）、群聊主动回复独立开关、OneBot 自动同意好友、表情包系统。"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest

from edream.adapters.onebot import OneBotAdapter, build_image_segment, build_send_image_msg
from edream.config import AppConfig, MemoryConfig, ProactiveConfig, QQOneBotConfig, StickersConfig
from edream.core import AgentCore, MessageEvent
from edream.llm import MockProvider
from edream.plugins import PluginError, PluginHost, PluginManager
from edream.plugins.plugin_config import (
    ConfigField,
    coerce_value,
    default_values,
    merge_values,
    normalize_astrbot_schema,
    normalize_native_schema,
)
from edream.stickers import StickerStore, choose_sticker, strip_marks
from edream.webui_api import create_webui_app


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:6185"
    )


# ---------- 插件配置 schema / 值校验 ----------


def test_native_schema_normalization_and_defaults():
    fields = normalize_native_schema(
        [
            {"key": "greeting", "label": "问候语", "type": "str", "default": "你好"},
            {"key": "count", "label": "次数", "type": "int", "default": 3},
            {"key": "enabled", "label": "启用", "type": "bool", "default": True},
            {"key": "mode", "label": "模式", "type": "select", "options": ["a", "b"], "default": "a"},
            {"key": "tags", "label": "标签", "type": "strlist", "default": ["x"]},
            {"key": "bad", "label": "坏选项", "type": "nope", "default": "v"},
            {"key": "greeting", "label": "重复", "type": "str"},
            {"label": "缺 key"},
        ]
    )
    keys = [f.key for f in fields]
    assert keys == ["greeting", "count", "enabled", "mode", "tags", "bad"]
    assert fields[3].type == "select"
    assert fields[3].options == (("a", "a"), ("b", "b"))
    assert fields[5].type == "str"  # 未知类型退化为 str
    defaults = default_values(fields)
    assert defaults == {
        "greeting": "你好",
        "count": 3,
        "enabled": True,
        "mode": "a",
        "tags": ["x"],
        "bad": "v",
    }


def test_astrbot_schema_normalization():
    fields = normalize_astrbot_schema(
        {
            "api_key": {"type": "string", "description": "API Key", "default": ""},
            "limit": {"type": "integer", "description": "条数", "default": 5},
            "enable": {"type": "bool", "description": "启用", "default": False},
            "level": {"type": "string", "description": "级别", "options": ["low", "high"], "default": "low"},
            "skip": "not a dict",
        }
    )
    by_key = {f.key: f for f in fields}
    assert set(by_key) == {"api_key", "limit", "enable", "level"}
    assert by_key["limit"].type == "int"
    assert by_key["enable"].type == "bool"
    assert by_key["level"].type == "select"
    assert by_key["level"].options == (("low", "low"), ("high", "high"))


def test_coerce_value_and_merge():
    text_field = ConfigField("name", "名称", "str")
    int_field = ConfigField("n", "数量", "int")
    bool_field = ConfigField("on", "开关", "bool")
    select_field = ConfigField("mode", "模式", "select", options=(("a", "A"), ("b", "B")))
    list_field = ConfigField("tags", "标签", "strlist")
    float_field = ConfigField("p", "概率", "float")

    assert coerce_value(text_field, 123) == "123"
    assert coerce_value(int_field, "42") == 42
    assert coerce_value(bool_field, "true") is True
    assert coerce_value(bool_field, "false") is False
    assert coerce_value(select_field, "b") == "b"
    assert coerce_value(list_field, "a\nb\n\n") == ["a", "b"]
    assert coerce_value(float_field, "0.5") == 0.5
    with pytest.raises(ValueError):
        coerce_value(int_field, "abc")
    with pytest.raises(ValueError):
        coerce_value(bool_field, 3)
    with pytest.raises(ValueError):
        coerce_value(select_field, "c")

    fields = [text_field, int_field, bool_field]
    merged = merge_values(fields, {"name": "新", "n": "bad", "unknown": 1})
    assert merged == {"name": "新", "n": 0, "on": False}  # 非法值回退默认、未知键忽略


# ---------- 插件管理器：schema 发现 / 读写 / AstrBot 配置 ----------


def make_manager(tmp_path: Path) -> PluginManager:
    plugins_dir = tmp_path / "plugins"
    host = PluginHost(
        agent=type("A", (), {"deliver_proactive": None, "deliver_reply": None})(),
        config=AppConfig(),
        profiles=None,
        plugins_dir=plugins_dir,
    )
    return PluginManager(host, plugins_dir)


def write_native_with_config(plugins_dir: Path, name: str) -> Path:
    target = plugins_dir / name
    target.mkdir(parents=True, exist_ok=True)
    (target / "plugin.toml").write_text(
        f'''name = "{name}"
version = "1.0.0"
description = "带配置的插件"
permissions = ["commands"]

[[config]]
key = "greeting"
label = "问候语"
type = "str"
default = "你好"

[[config]]
key = "times"
label = "次数"
type = "int"
default = 2

[[config]]
key = "loud"
label = "大声"
type = "bool"
default = false
''',
        encoding="utf-8",
    )
    (target / "__init__.py").write_text(
        '''def setup(ctx):
    cfg = ctx.plugin_config

    async def handler(_ctx, event, args):
        return f"{cfg.get('greeting', '')}x{cfg.get('times', 0)}"

    ctx.register_command("greet", handler)
    return object()
''',
        encoding="utf-8",
    )
    return target


async def test_manager_discovers_plugin_config_and_persists(tmp_path):
    manager = make_manager(tmp_path)
    write_native_with_config(manager.plugins_dir, "greeter")
    await manager.load_all()

    described = manager.describe("greeter")
    assert [f["key"] for f in described["config"]["fields"]] == ["greeting", "times", "loud"]
    assert described["config"]["values"] == {"greeting": "你好", "times": 2, "loud": False}
    assert manager.plugin_config("greeter") == {"greeting": "你好", "times": 2, "loud": False}

    saved = manager.set_plugin_config("greeter", {"greeting": "早上好", "times": "5", "loud": True, "bogus": 1})
    assert saved == {"greeting": "早上好", "times": 5, "loud": True}
    assert manager.plugin_config("greeter") == saved
    config_path = manager.plugins_dir / ".data" / "greeter" / "config.json"
    assert json.loads(config_path.read_text(encoding="utf-8")) == saved

    # 重新加载后读回保存的值
    restarted = make_manager(tmp_path)
    write_native_with_config(restarted.plugins_dir, "greeter")
    await restarted.load_all()
    assert restarted.plugin_config("greeter") == saved

    with pytest.raises(PluginError, match="类型|整数|只能是|不合法"):
        manager.set_plugin_config("greeter", {"times": "abc"})
    with pytest.raises(PluginError, match="不存在"):
        manager.set_plugin_config("nope", {})


async def test_plugin_config_endpoints(tmp_path):
    manager = make_manager(tmp_path)
    write_native_with_config(manager.plugins_dir, "greeter")
    await manager.load_all()
    config = AppConfig(memory=MemoryConfig(enabled=False))
    agent = AgentCore(config=config, llm=MockProvider())
    app = create_webui_app(agent, config, plugin_manager=manager)
    async with _client(app) as client:
        fetched = await client.get("/api/plugins/greeter/config")
        assert fetched.status_code == 200
        assert [f["key"] for f in fetched.json()["fields"]] == ["greeting", "times", "loud"]

        updated = await client.put("/api/plugins/greeter/config", json={"values": {"greeting": "嗨"}})
        assert updated.status_code == 200
        assert updated.json()["saved"] is True
        assert updated.json()["config"]["values"]["greeting"] == "嗨"

        bad = await client.put("/api/plugins/greeter/config", json={"values": {"times": "x"}})
        assert bad.status_code == 400

        missing = await client.get("/api/plugins/nope/config")
        assert missing.status_code == 404


async def test_astrbot_conf_schema_and_plugin_config(tmp_path):
    manager = make_manager(tmp_path)
    target = manager.plugins_dir / "aastar"
    target.mkdir(parents=True, exist_ok=True)
    (target / "metadata.yaml").write_text("name: aastar\nversion: 1.0.0\ndesc: astrbot plugin\n", encoding="utf-8")
    (target / "_conf_schema.json").write_text(
        json.dumps(
            {
                "api_key": {"type": "string", "description": "API Key", "default": ""},
                "limit": {"type": "integer", "description": "条数", "default": 5},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (target / "main.py").write_text(
        '''from astrbot.api.star import Star, register

@register("aastar", "me", "desc", "1.0.0")
class AAStar(Star):
    def __init__(self, context, config=None):
        super().__init__(context, config)
        self.seen_limit = (config or {}).get("limit")

    async def initialize(self):
        return None
''',
        encoding="utf-8",
    )
    await manager.load_all()
    described = manager.describe("aastar")
    assert [f["key"] for f in described["config"]["fields"]] == ["api_key", "limit"]
    assert described["config"]["values"] == {"api_key": "", "limit": 5}

    saved = manager.set_plugin_config("aastar", {"api_key": "sk", "limit": "8"})
    assert saved == {"api_key": "sk", "limit": 8}
    await manager.reload("aastar")
    instance = manager._records["aastar"].instance
    assert instance.seen_limit == 8


# ---------- 群聊主动回复独立开关 ----------


def test_group_proactive_switch_default_off(tmp_path):
    config = AppConfig(memory=MemoryConfig(enabled=False))
    assert config.proactive.group_reply_enabled is False
    config.validate()
    with pytest.raises(ValueError):
        AppConfig(proactive=ProactiveConfig(group_reply_enabled="yes")).validate()


async def test_group_proactive_disabled_by_default_and_enabled_when_configured(tmp_path, monkeypatch):
    import time as time_mod

    from edream.core.proactive import ProactiveSession
    from edream.memory.profile import UserProfileStore

    async def run(enabled: bool) -> list[str]:
        config = AppConfig(
            memory=MemoryConfig(enabled=False),
            proactive=ProactiveConfig(group_reply_enabled=enabled),
        )
        profiles = UserProfileStore(tmp_path / f"p-{enabled}.db")
        agent = AgentCore(config=config, llm=MockProvider(), profiles=profiles)
        profiles.update(
            "u1",
            {"affinity": 90.0, "trust": 90.0, "score": 90.0, "tier": "close", "last_scored_at": 1.0},
        )
        delivered: list[str] = []

        async def spy(*args, **kwargs):
            delivered.append(kwargs.get("session_key") or "")
            return True

        agent.deliver_proactive = spy  # type: ignore[method-assign]
        monkeypatch.setattr("edream.core.proactive.time.time", lambda: 100_000.0)
        monkeypatch.setattr(
            "edream.core.proactive.time.localtime",
            lambda *_a: time_mod.struct_time((2025, 1, 1, 12, 0, 0, 0, 0, 0)),
        )
        agent.proactive.register_session(
            ProactiveSession("group:555", "qq", "group", "555", "u1")
        )
        agent.proactive.note_inbound("group:555", 10_000.0)
        await agent.proactive._check_once()
        state = agent.proactive.state("group:555")
        return delivered, state

    delivered_off, state_off = await run(False)
    assert delivered_off == []
    assert state_off.next_due_at == 0.0  # 关闭时不算到期

    delivered_on, state_on = await run(True)
    assert delivered_on == ["group:555"]
    assert state_on.next_due_at > 0.0


# ---------- OneBot 自动同意好友 ----------


class FakeWs:
    """记录发出的帧，并按 echo 自动回 ok。"""

    def __init__(self, sink: list[dict]):
        self.sink = sink

    async def send(self, raw: str) -> None:
        frame = json.loads(raw)
        self.sink.append(frame)

    async def close(self) -> None:
        return None


async def test_onebot_friend_request_auto_accept_switch(tmp_path):
    import asyncio

    config = AppConfig(memory=MemoryConfig(enabled=False))
    agent = AgentCore(config=config, llm=MockProvider())

    def make(flag_enabled: bool):
        adapter = OneBotAdapter(
            QQOneBotConfig(ws_url="ws://fake", auto_accept_friend=flag_enabled), agent
        )
        sent: list[dict] = []
        adapter._ws = FakeWs(sent)
        return adapter, sent

    import asyncio as _asyncio

    original_send_frame = OneBotAdapter._send_frame

    async def fake_send_frame(self, ws, payload, echo, error_prefix):
        ws.sink.append(payload)
        return None

    OneBotAdapter._send_frame = fake_send_frame  # type: ignore[method-assign]
    try:
        adapter_off, sent_off = make(False)
        adapter_off._dispatch_frame({"post_type": "request", "request_type": "friend", "flag": "f1"})
        await asyncio.sleep(0.01)
        assert sent_off == []

        adapter_on, sent_on = make(True)
        adapter_on._dispatch_frame({"post_type": "request", "request_type": "friend", "flag": "f2"})
        await asyncio.sleep(0.01)
        assert sent_on == [{"action": "set_friend_add_request", "params": {"flag": "f2", "approve": True}}]
    finally:
        OneBotAdapter._send_frame = original_send_frame  # type: ignore[method-assign]


# ---------- 表情包系统 ----------


def _write_png(path: Path, data: bytes = b"\x89PNG\r\n\x1a\nfake") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_sticker_store_lists_matches_and_strips(tmp_path):
    directory = tmp_path / "stickers"
    _write_png(directory / "开心_偷笑.png")
    _write_png(directory / "cat-smile.jpg")
    _write_png(directory / "too_big.png", b"x" * 50_000)
    (directory / "notes.txt").write_text("ignored", encoding="utf-8")

    store = StickerStore(StickersConfig(enabled=True, dir=str(directory), max_size_kb=16))
    items = store.list()
    names = sorted(item["name"] for item in items)
    assert names == ["cat-smile", "开心_偷笑"]  # 超限与文本被跳过
    happy = next(item for item in items if item["name"] == "开心_偷笑")
    assert happy["keywords"] == ["开心", "偷笑"]
    assert happy["mime"] == "image/png"
    cat = next(item for item in items if item["name"] == "cat-smile")
    assert cat["keywords"] == ["cat", "smile"]

    assert store.find("开心_偷笑") is not None
    assert store.find("nope") is None
    explicit = store.match_text("好的 [表情:开心_偷笑]")
    assert len(explicit) == 1 and explicit[0]["file"] == "开心_偷笑.png"
    assert strip_marks("好的 [表情:开心_偷笑]") == "好的"
    assert store.pick_by_keywords("今天 cat 很可爱")["file"] == "cat-smile.jpg"
    assert choose_sticker(store, "没提到任何东西") is None
    assert choose_sticker(store, "[sticker:cat-smile]")["file"] == "cat-smile.jpg"
    assert store.random_pick() is not None


async def test_sticker_sent_after_text_and_marks_stripped(tmp_path):
    directory = tmp_path / "stickers"
    _write_png(directory / "开心_偷笑.png")

    class StickerAdapter:
        platform_type = "qq_onebot"

        def __init__(self):
            self.texts: list[str] = []
            self.stickers: list[str] = []

        async def handle(self, event, reply):
            self.texts.append(reply)

        async def send_sticker(self, event, image_path):
            self.stickers.append(image_path)
            return True

    config = AppConfig(
        memory=MemoryConfig(enabled=False),
        stickers=StickersConfig(enabled=True, dir=str(directory)),
    )
    agent = AgentCore(config=config, llm=MockProvider())
    adapter = StickerAdapter()
    agent.register_reply_handler("qq", adapter.handle)
    event = MessageEvent(platform="qq", user_id="u1", content="hi", chat_type="private")
    ok = await agent._dispatch_segments(event, ("好呀 [表情:开心_偷笑]",))
    assert ok is True
    assert adapter.texts == ["好呀"]
    assert len(adapter.stickers) == 1 and adapter.stickers[0].endswith("开心_偷笑.png")

    # 关闭表情包：占位被剥掉但不发图片
    agent._config.stickers.enabled = False
    adapter.texts.clear()
    adapter.stickers.clear()
    await agent._dispatch_segments(event, ("嗯嗯 [表情:开心_偷笑]",))
    assert adapter.texts == ["嗯嗯"]
    assert adapter.stickers == []


async def test_sticker_platform_without_support_still_sends_text(tmp_path):
    directory = tmp_path / "stickers"
    _write_png(directory / "wow.png")
    config = AppConfig(
        memory=MemoryConfig(enabled=False),
        stickers=StickersConfig(enabled=True, dir=str(directory)),
    )
    agent = AgentCore(config=config, llm=MockProvider())
    plain: list[str] = []

    async def handler(event, reply):
        plain.append(reply)

    agent.register_reply_handler("console", handler)
    event = MessageEvent(platform="console", user_id="u1", content="hi", chat_type="private")
    assert await agent._dispatch_segments(event, ("哇 [表情:wow]",)) is True
    assert plain == ["哇"]


def test_onebot_image_payload_builders(tmp_path):
    segment = build_image_segment(b"PNG")
    assert segment[0]["type"] == "image"
    assert segment[0]["data"]["file"].startswith("base64://")
    frame = build_send_image_msg("private", "10001", b"PNG", "e1")
    assert frame["action"] == "send_private_msg" and frame["params"]["user_id"] == 10001
    group = build_send_image_msg("group", "555", b"PNG", "e2")
    assert group["action"] == "send_group_msg" and group["params"]["group_id"] == 555

    # 上传 / 列表 / 删除接口
    directory = tmp_path / "stickers"
    config = AppConfig(
        memory=MemoryConfig(enabled=False),
        stickers=StickersConfig(enabled=True, dir=str(directory), max_size_kb=16),
    )
    agent = AgentCore(config=config, llm=MockProvider())
    app = create_webui_app(agent, config)
    import asyncio

    async def flow():
        async with _client(app) as client:
            listed = await client.get("/api/stickers")
            assert listed.status_code == 200 and listed.json()["items"] == []
            uploaded = await client.post(
                "/api/stickers",
                json={"filename": "开心_偷笑.png", "content_b64": base64.b64encode(b"\x89PNG fake").decode()},
            )
            assert uploaded.status_code == 200
            assert [it["name"] for it in uploaded.json()["items"]] == ["开心_偷笑"]
            bad_suffix = await client.post(
                "/api/stickers",
                json={"filename": "a.txt", "content_b64": base64.b64encode(b"x").decode()},
            )
            assert bad_suffix.status_code == 400
            bad_b64 = await client.post(
                "/api/stickers", json={"filename": "a.png", "content_b64": "!!!"}
            )
            assert bad_b64.status_code == 400
            too_big = await client.post(
                "/api/stickers",
                json={"filename": "big.png", "content_b64": base64.b64encode(b"x" * 50_000).decode()},
            )
            assert too_big.status_code == 400
            deleted = await client.request(
                "DELETE", "/api/stickers", json={"file": "开心_偷笑.png"}
            )
            assert deleted.status_code == 200 and deleted.json()["items"] == []
            missing = await client.request(
                "DELETE", "/api/stickers", json={"file": "开心_偷笑.png"}
            )
            assert missing.status_code == 404

    asyncio.run(flow())


def test_stickers_config_validation():
    StickersConfig().validate()
    with pytest.raises(ValueError):
        StickersConfig(auto_probability=1.5).validate()
    with pytest.raises(ValueError):
        StickersConfig(max_size_kb=1).validate()
