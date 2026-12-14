"""配置系统：TOML 加载 + 数据类模型，全部字段带默认值。"""

from __future__ import annotations

import dataclasses
import ipaddress
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from edream.config.hot_reload import RuntimeApplyResult, apply_runtime_patch
from edream.config.m3 import (
    ConversationConfig,
    GroupConversationConfig,
    ProactiveConfig,
    RelationConfig,
    _check_types,
    _require_int,
)
from edream.config.persona_default import DEFAULT_PERSONA_PROMPT
from edream.config.presets import PRESET_KEYS

DEFAULT_CONFIG_FILENAME = "edream.toml"
_MCP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
_HOSTNAME_RE = re.compile(
    r"^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)


def _is_valid_host(value: str) -> bool:
    """主机名或 IP 字面量（含 IPv6）；不接受带端口、协议或空格的写法。"""
    text = value.strip()
    if not text or text != value:
        return False
    try:
        ipaddress.ip_address(text.strip("[]"))
        return True
    except ValueError:
        pass
    return bool(_HOSTNAME_RE.match(text))


def _require_http_url(value: str, label: str, schemes: tuple[str, ...]) -> None:
    if not value.lower().startswith(schemes):
        allowed = " / ".join(schemes)
        raise ValueError(f"{label} 必须以 {allowed} 开头，实际 {value!r}")


@dataclass
class LLMConfig:
    """LLM 提供商配置。

    provider:
        - ``mock``       : 离线测试用，无需网络与密钥
        - ``openai_compat``: 任意 OpenAI 兼容 API（含 Ollama 的 /v1 端点）
    """

    provider: str = "mock"
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = "gpt-4o-mini"
    temperature: float = 0.8
    max_tokens: int = 1024
    timeout: float = 60.0

    def validate(self) -> None:
        if self.provider not in ("mock", "openai_compat"):
            raise ValueError(f"未知的 LLM provider: {self.provider!r}，可选: mock / openai_compat")
        if self.provider == "openai_compat":
            if not self.base_url:
                raise ValueError("openai_compat provider 必须配置 base_url")
            _require_http_url(self.base_url, "llm.base_url", ("http://", "https://"))
        if not 0.0 <= self.temperature <= 2.0:
            raise ValueError("temperature 必须在 [0, 2] 区间内")
        if self.max_tokens < 1:
            raise ValueError("llm.max_tokens 必须大于 0")
        if self.timeout <= 0:
            raise ValueError("llm.timeout 必须大于 0")


@dataclass
class CoreConfig:
    """Agent Core 配置：心跳与注意力队列。"""

    heartbeat_interval: float = 30.0
    attention_queue_maxsize: int = 256
    decision_batch_size: int = 16
    short_term_window: int = 20
    max_tool_output_chars: int = 2000  # 工具输出回喂模型的长度上限（<=0 表示不截断）
    sanitize_tool_output: bool = False  # 工具输出进模型前做编号/时间兜底脱敏

    def validate(self) -> None:
        if self.heartbeat_interval <= 0:
            raise ValueError("core.heartbeat_interval 必须大于 0")
        if self.attention_queue_maxsize <= 0:
            raise ValueError("core.attention_queue_maxsize 必须大于 0")
        if self.decision_batch_size <= 0:
            raise ValueError("core.decision_batch_size 必须大于 0")
        if self.short_term_window <= 0:
            raise ValueError("core.short_term_window 必须大于 0")


@dataclass
class ReplyConfig:
    """回复出站配置：分段回复与发送节奏。

    segmented:
        是否给模型 send_message 工具，让它把一次回复拆成多条依次发送。
    segment_delay / segment_delay_max:
        段与段之间的停顿（秒）：按上一段字数从 segment_delay 线性增长到
        segment_delay_max；两者相等即为固定间隔，都为 0 即立即连发。
    max_segments:
        单轮最多发几条，超出的内容并入最后一条（防止刷屏）。
    """

    segmented: bool = True
    segment_delay: float = 0.6
    segment_delay_max: float = 1.5
    max_segments: int = 6

    def validate(self) -> None:
        if self.segment_delay < 0:
            raise ValueError("reply.segment_delay 不能为负数")
        if self.segment_delay_max < self.segment_delay:
            raise ValueError("reply.segment_delay_max 不能小于 reply.segment_delay")
        _require_int(self.max_segments, "reply.max_segments", 1)


@dataclass
class PersonaConfig:
    """人格设定（自我进化的起点，后续由反思任务动态更新）。"""

    name: str = "忆梦"
    prompt: str = DEFAULT_PERSONA_PROMPT


@dataclass
class MemoryConfig:
    """长期记忆配置。

    embedder:
        - ``hashing``: 本地确定性 n-gram 哈希向量（离线可用，默认）
        - ``openai``  : OpenAI 兼容 /embeddings 端点
    """

    enabled: bool = True
    top_k: int = 3
    db_path: str = "~/.edream/memory.db"
    embedder: str = "hashing"
    embedding_model: str = "text-embedding-3-small"
    # 反思任务：间隔小时数（<=0 关闭）+ 每轮取用的近期记忆条数
    reflect_interval_hours: float = 24.0
    reflect_recent_count: int = 50
    # 全局召回双阈值：超限按时间窗预筛，不静默截断
    max_recall_rows: int = 50_000
    recall_window_days: int = 90

    def validate(self) -> None:
        if self.top_k <= 0:
            raise ValueError("memory.top_k 必须大于 0")
        _require_int(self.max_recall_rows, "memory.max_recall_rows", 1)
        _require_int(self.recall_window_days, "memory.recall_window_days", 1)
        if self.embedder not in ("hashing", "openai"):
            raise ValueError(f"未知的 memory.embedder: {self.embedder!r}，可选: hashing / openai")
        if not self.db_path:
            raise ValueError("memory.db_path 不能为空")
        if self.reflect_recent_count <= 0:
            raise ValueError("memory.reflect_recent_count 必须大于 0")
        if self.reflect_recent_count > 500:
            raise ValueError("memory.reflect_recent_count 不能超过 500")


@dataclass
class EmotionConfig:
    """情绪引擎配置。

    llm_fallback 开启时，规则命中强度超过 threshold 的消息会再交给 LLM 精判一次。
    """

    enabled: bool = True
    llm_fallback: bool = False
    threshold: float = 0.55

    def validate(self) -> None:
        if not 0.0 <= self.threshold <= 1.0:
            raise ValueError("emotion.threshold 必须在 [0, 1] 区间内")


@dataclass
class QQOfficialConfig:
    """QQ 官方开放平台 Bot（q.qq.com）配置。

    token 为手动指定的 access_token；留空则用 app_id + secret 自动获取并刷新。
    """

    enabled: bool = False
    app_id: str = ""
    secret: str = ""
    token: str = ""
    webhook_port: int = 8080
    webhook_path: str = "/qq/webhook"
    webhook_host: str = "127.0.0.1"

    def validate(self) -> None:
        if not 1 <= self.webhook_port <= 65535:
            raise ValueError("qq_official.webhook_port 必须在 [1, 65535] 区间内")
        if not self.webhook_path.startswith("/"):
            raise ValueError("qq_official.webhook_path 必须以 / 开头")
        if not _is_valid_host(self.webhook_host):
            raise ValueError(f"qq_official.webhook_host 不是合法的主机名或 IP: {self.webhook_host!r}")
        if self.enabled:
            if not self.app_id:
                raise ValueError("qq_official 启用时必须配置 app_id")
            if not self.secret:
                raise ValueError("qq_official 启用时必须配置 secret")


@dataclass
class QQOneBotConfig:
    """OneBot v11 反向 WebSocket 接入配置。"""

    enabled: bool = False
    ws_url: str = "ws://127.0.0.1:3001"
    access_token: str = ""
    reconnect_interval: float = 5.0

    def validate(self) -> None:
        if self.enabled and not self.ws_url:
            raise ValueError("qq_onebot 启用时必须配置 ws_url")
        if self.ws_url and not self.ws_url.lower().startswith(("ws://", "wss://")):
            raise ValueError(f"qq_onebot.ws_url 必须以 ws:// 或 wss:// 开头，实际 {self.ws_url!r}")
        if self.reconnect_interval < 0:
            raise ValueError("qq_onebot.reconnect_interval 不能为负数")


@dataclass
class FeedConfig:
    """视频投喂插件配置。

    interval_minutes: 自动投喂检查间隔（分钟，<=0 关闭自动投喂，仅保留手动触发）。
    keywords: 兴趣关键词兜底（用户画像无偏好时使用）。
    """

    interval_minutes: int = 120
    keywords: list[str] = field(default_factory=list)
    max_push: int = 3
    # B 站账号 Cookie（SESSDATA 等）；留空为游客模式，配置热更后下次拉取即生效
    cookie: str = ""

    def validate(self) -> None:
        if self.interval_minutes < 0:
            raise ValueError("feed.interval_minutes 不能为负数")
        if self.max_push <= 0:
            raise ValueError("feed.max_push 必须大于 0")
        if any(not kw.strip() for kw in self.keywords):
            raise ValueError("feed.keywords 不能包含空关键词")


@dataclass
class AgentConfig:
    """Agent 文档助手配置（默认关闭）。

    开启后模型可调用内置工具读写沙箱工作区内的文件，并生成 / 读取
    docx、xlsx、pdf 文档。所有路径都限制在 workspace 内，越界一律拒绝。
    Office 与 PDF 依赖是可选项：``pip install "edream[agent]"``。
    """

    enabled: bool = False
    workspace: str = "~/.edream/workspace"
    allow_write: bool = True
    max_tool_rounds: int = 8
    max_read_chars: int = 8000
    max_file_bytes: int = 8 * 1024 * 1024
    max_list_entries: int = 200

    def validate(self) -> None:
        if not self.workspace.strip():
            raise ValueError("agent.workspace 不能为空")
        if self.max_tool_rounds < 1:
            raise ValueError("agent.max_tool_rounds 必须大于 0")
        if self.max_read_chars <= 0:
            raise ValueError("agent.max_read_chars 必须大于 0")
        if self.max_file_bytes <= 0:
            raise ValueError("agent.max_file_bytes 必须大于 0")
        if self.max_list_entries <= 0:
            raise ValueError("agent.max_list_entries 必须大于 0")


@dataclass
class MCPServerConfig:
    """单个 MCP server 的连接配置。

    transport:
        - ``stdio``: 以子进程启动 ``command``（附带 args / env）
        - ``sse``  : 连接 HTTP-SSE 端点 ``url``
        - ``http`` : 连接 Streamable HTTP 端点 ``url``
    """

    name: str = ""
    enabled: bool = True
    transport: str = "stdio"
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""
    timeout: float = 30.0

    def validate(self) -> None:
        if not _MCP_NAME_RE.match(self.name):
            raise ValueError(
                f"mcp.servers 的 name {self.name!r} 不合法：只允许字母、数字、下划线、连字符"
            )
        if self.transport not in ("stdio", "sse", "http"):
            raise ValueError(
                f"mcp.servers[{self.name}].transport 不支持 {self.transport!r}，可选: stdio / sse / http"
            )
        if self.enabled:
            if self.transport == "stdio" and not self.command.strip():
                raise ValueError(f"mcp.servers[{self.name}] 使用 stdio 时必须配置 command")
            if self.transport != "stdio" and not self.url.strip():
                raise ValueError(f"mcp.servers[{self.name}] 使用 {self.transport} 时必须配置 url")
        if self.timeout <= 0:
            raise ValueError(f"mcp.servers[{self.name}].timeout 必须大于 0")


@dataclass
class MCPConfig:
    """MCP 客户端配置（默认关闭）：只做客户端，把 server 的工具暴露给模型。"""

    enabled: bool = False
    servers: list[MCPServerConfig] = field(default_factory=list)
    tool_timeout: float = 60.0

    def validate(self) -> None:
        if self.tool_timeout <= 0:
            raise ValueError("mcp.tool_timeout 必须大于 0")
        names = [server.name for server in self.servers]
        if len(set(names)) != len(names):
            raise ValueError("mcp.servers 的 name 不能重复")
        for server in self.servers:
            server.validate()


@dataclass
class WebUIConfig:
    """WebUI 服务配置（默认关闭；默认仅绑定本机回环地址）。

    token 非空时启用 Bearer Token 鉴权。
    """

    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 6185
    token: str = ""

    def validate(self) -> None:
        if not self.host:
            raise ValueError("webui.host 不能为空")
        if not _is_valid_host(self.host):
            raise ValueError(f"webui.host 不是合法的主机名或 IP: {self.host!r}")
        if not 1 <= self.port <= 65535:
            raise ValueError("webui.port 必须在 [1, 65535] 区间内")


@dataclass
class PresetConfig:
    """预设：三种模式之一（激进 / 均衡 / 经济）。

    这里只记录当前选中的模式；切换时由 ``presets.apply_preset`` 覆盖对应字段。
    """

    mode: str = "balanced"

    def validate(self) -> None:
        if self.mode not in PRESET_KEYS:
            raise ValueError(
                f"preset.mode 必须是 {' / '.join(PRESET_KEYS)} 之一，实际 {self.mode!r}"
            )


@dataclass
class WakeConfig:
    """唤醒门控：哪些消息能让忆梦开口。

    enabled:
        开启后只有「被唤醒」的消息才进模型决策，其余消息只进短期上下文（让忆梦
        被唤醒时看得见前情）；关闭后每条消息都交给模型判断（旧行为）。
    words:
        额外唤醒词：消息句首命中即唤醒（大小写不敏感）。默认空，只认 @ 与 / 指令。
    private_always:
        私聊一律唤醒（默认开启）；群里才需要点名。
    """

    enabled: bool = True
    words: list[str] = field(default_factory=list)
    private_always: bool = True

    def validate(self) -> None:
        for word in self.words:
            if not isinstance(word, str) or not word.strip():
                raise ValueError("wake.words 不能包含空唤醒词")
            if len(word.strip()) > 64:
                raise ValueError("wake.words 的单个唤醒词不能超过 64 个字符")


@dataclass
class AdminConfig:
    """管理员名单：能执行敏感指令的用户 id。

    OneBot 接入填 QQ 号；QQ 官方机器人填 openid。控制台（面板对话 / CLI）始终算管理员。
    """

    users: list[str] = field(default_factory=list)

    def validate(self) -> None:
        for user_id in self.users:
            if not isinstance(user_id, str) or not user_id.strip():
                raise ValueError("admin.users 不能包含空用户 id")
            if any(ch.isspace() for ch in user_id):
                raise ValueError(f"admin.users 的用户 id 不能含空白: {user_id!r}")
            if len(user_id) > 128:
                raise ValueError("admin.users 的单个用户 id 不能超过 128 个字符")


@dataclass
class AstrBotCompatConfig:
    """AstrBot 插件转译层配置。

    admins: 视为 AstrBot「管理员」的用户 id（PermissionType.ADMIN 的指令只对他们生效）；
    控制台（WebUI 对话 / CLI）始终算管理员。
    """

    admins: list[str] = field(default_factory=list)

    def validate(self) -> None:
        if any(not isinstance(item, str) or not item.strip() for item in self.admins):
            raise ValueError("plugins.astrbot.admins 不能包含空用户 id")


@dataclass
class PluginsConfig:
    """插件系统配置。"""

    astrbot: AstrBotCompatConfig = field(default_factory=AstrBotCompatConfig)

    def validate(self) -> None:
        self.astrbot.validate()


@dataclass
class AdaptersConfig:
    """平台接入配置（默认全部关闭）。"""

    qq_official: QQOfficialConfig = field(default_factory=QQOfficialConfig)
    qq_onebot: QQOneBotConfig = field(default_factory=QQOneBotConfig)

    def validate(self) -> None:
        self.qq_official.validate()
        self.qq_onebot.validate()


@dataclass
class AppConfig:
    """忆梦全局配置。"""

    llm: LLMConfig = field(default_factory=LLMConfig)
    core: CoreConfig = field(default_factory=CoreConfig)
    reply: ReplyConfig = field(default_factory=ReplyConfig)
    persona: PersonaConfig = field(default_factory=PersonaConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    emotion: EmotionConfig = field(default_factory=EmotionConfig)
    adapters: AdaptersConfig = field(default_factory=AdaptersConfig)
    feed: FeedConfig = field(default_factory=FeedConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    mcp: MCPConfig = field(default_factory=MCPConfig)
    webui: WebUIConfig = field(default_factory=WebUIConfig)
    conversation: ConversationConfig = field(default_factory=ConversationConfig)
    relation: RelationConfig = field(default_factory=RelationConfig)
    proactive: ProactiveConfig = field(default_factory=ProactiveConfig)
    plugins: PluginsConfig = field(default_factory=PluginsConfig)
    preset: PresetConfig = field(default_factory=PresetConfig)
    wake: WakeConfig = field(default_factory=WakeConfig)
    admin: AdminConfig = field(default_factory=AdminConfig)

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, strict: bool = True) -> "AppConfig":
        """从 dict 构造配置。

        strict=True（默认）时未知键抛 TypeError，WebUI 写入靠它挡住任意键；
        strict=False 时忽略未知键，旧版启动器读新版核心的配置时用。
        """
        if not isinstance(data, dict):
            raise ValueError(f"配置必须是表（dict），实际 {type(data).__name__}")

        def build(klass: type, raw: Any, label: str) -> Any:
            if not isinstance(raw, dict):
                raise ValueError(f"{label} 必须是表（dict），实际 {type(raw).__name__}")
            if not strict:
                known = {spec.name for spec in dataclasses.fields(klass)}
                raw = {key: value for key, value in raw.items() if key in known}
            return klass(**raw)

        cfg = cls()
        if "llm" in data:
            cfg.llm = build(LLMConfig, data["llm"], "llm")
        if "core" in data:
            cfg.core = build(CoreConfig, data["core"], "core")
        if "reply" in data:
            cfg.reply = build(ReplyConfig, data["reply"], "reply")
        if "persona" in data:
            cfg.persona = build(PersonaConfig, data["persona"], "persona")
        if "memory" in data:
            cfg.memory = build(MemoryConfig, data["memory"], "memory")
        if "emotion" in data:
            cfg.emotion = build(EmotionConfig, data["emotion"], "emotion")
        if "adapters" in data:
            adapters = data["adapters"]
            if not isinstance(adapters, dict):
                raise ValueError(f"adapters 必须是表（dict），实际 {type(adapters).__name__}")
            cfg.adapters = AdaptersConfig(
                qq_official=build(
                    QQOfficialConfig, adapters.get("qq_official", {}), "adapters.qq_official"
                ),
                qq_onebot=build(
                    QQOneBotConfig, adapters.get("qq_onebot", {}), "adapters.qq_onebot"
                ),
            )
        if "feed" in data:
            cfg.feed = build(FeedConfig, data["feed"], "feed")
        if "agent" in data:
            cfg.agent = build(AgentConfig, data["agent"], "agent")
        if "mcp" in data:
            raw = data["mcp"]
            if not isinstance(raw, dict):
                raise ValueError(f"mcp 必须是表（dict），实际 {type(raw).__name__}")
            raw_servers = raw.get("servers") or []
            if not isinstance(raw_servers, (list, tuple)):
                raise ValueError("mcp.servers 必须是数组")
            servers = [
                build(MCPServerConfig, item, f"mcp.servers[{index}]")
                for index, item in enumerate(raw_servers)
                if isinstance(item, dict)
            ]
            cfg.mcp = build(
                MCPConfig, {k: v for k, v in raw.items() if k != "servers"}, "mcp"
            )
            cfg.mcp.servers = servers
        if "webui" in data:
            cfg.webui = build(WebUIConfig, data["webui"], "webui")
        if "conversation" in data:
            raw = data["conversation"]
            if not isinstance(raw, dict):
                raise ValueError(f"conversation 必须是表（dict），实际 {type(raw).__name__}")
            raw_groups = raw.get("groups") or {}
            if not isinstance(raw_groups, dict):
                raise ValueError("conversation.groups 必须是表（dict）")
            groups = {
                gid: build(
                    GroupConversationConfig, gv, f"conversation.groups.{gid}"
                )
                for gid, gv in raw_groups.items()
            }
            cfg.conversation = build(
                ConversationConfig,
                {k: v for k, v in raw.items() if k != "groups"},
                "conversation",
            )
            cfg.conversation.groups = groups
        if "relation" in data:
            cfg.relation = build(RelationConfig, data["relation"], "relation")
        if "proactive" in data:
            cfg.proactive = build(ProactiveConfig, data["proactive"], "proactive")
        if "preset" in data:
            cfg.preset = build(PresetConfig, data["preset"], "preset")
        if "wake" in data:
            cfg.wake = build(WakeConfig, data["wake"], "wake")
        if "admin" in data:
            cfg.admin = build(AdminConfig, data["admin"], "admin")
        if "plugins" in data:
            raw = data["plugins"]
            if not isinstance(raw, dict):
                raise ValueError(f"plugins 必须是表（dict），实际 {type(raw).__name__}")
            cfg.plugins = PluginsConfig(
                astrbot=build(
                    AstrBotCompatConfig, raw.get("astrbot", {}), "plugins.astrbot"
                )
            )
        return cfg

    @classmethod
    def load(cls, path: str | Path | None = None) -> "AppConfig":
        """从 TOML 文件加载配置；未传路径时依次探测默认位置，找不到则用全默认。

        显式传入的路径不存在时抛 FileNotFoundError，避免拼错路径后静默用全默认配置跑起来。
        """
        candidates: list[Path] = []
        if path is not None:
            explicit = Path(path).expanduser()
            if not explicit.is_file():
                raise FileNotFoundError(f"配置文件不存在: {explicit}")
            candidates.append(explicit)
        else:
            candidates.append(Path.cwd() / DEFAULT_CONFIG_FILENAME)
            candidates.append(Path.home() / ".edream" / DEFAULT_CONFIG_FILENAME)

        for candidate in candidates:
            if candidate.is_file():
                with open(candidate, "rb") as f:
                    data = tomllib.load(f)
                cfg = cls.from_dict(data)
                cfg.validate()
                return cfg

        cfg = cls()
        cfg.validate()
        return cfg

    def validate(self) -> None:
        _check_types(self, "")
        self.llm.validate()
        self.core.validate()
        self.reply.validate()
        self.memory.validate()
        self.emotion.validate()
        self.adapters.validate()
        self.feed.validate()
        self.agent.validate()
        self.mcp.validate()
        self.webui.validate()
        self.conversation.validate()
        self.relation.validate()
        self.proactive.validate()
        self.plugins.validate()
        self.preset.validate()
        self.wake.validate()
        self.admin.validate()
        if self.proactive.min_score_to_activate < self.relation.tier_boundaries["familiar"]:
            raise ValueError(
                "proactive.min_score_to_activate 必须 >= relation.tier_boundaries.familiar，"
                f"实际 {self.proactive.min_score_to_activate}"
            )

    def apply_runtime_patch(self, patch: dict[str, Any]) -> RuntimeApplyResult:
        """校验并应用运行时配置补丁；实现见 config.hot_reload。"""
        return apply_runtime_patch(self, patch)
