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
    _require_bool,
    _require_int,
    _require_number,
)
from edream.config.persona_default import DEFAULT_PERSONA_PROMPT, migrate_persona_prompt
from edream.config.presets import PRESET_KEYS

DEFAULT_CONFIG_FILENAME = "edream.toml"
# 思考强度可选值：default 不发字段；off 关闭思考；low/medium/high/xhigh 对应服务商档位；
# custom 用 thinking_effort_custom 里的自定义文本原样发送
THINKING_EFFORT_OPTIONS = ("default", "off", "low", "medium", "high", "xhigh", "custom")
_MCP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
# 平台实例 / 模型服务的 id：小写字母、数字、下划线、连字符
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
# 面板对话 / CLI 用的平台标识，平台实例不能占用
RESERVED_ADAPTER_IDS = frozenset({"console"})
# 还没有服务列表（沿用旧 [llm] 配置）时，「当前服务」的占位 id
LEGACY_PROVIDER_ID = "legacy"
_HOSTNAME_RE = re.compile(
    r"^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)


def _require_id(value: str, label: str) -> None:
    if not _ID_RE.match(value):
        raise ValueError(
            f"{label} {value!r} 不合法：只允许小写字母、数字、下划线、连字符，"
            "以字母或数字开头，最长 32 位"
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


# 邮箱地址：只接受 ASCII（smtplib 不支持未协商 SMTPUTF8 的国际化地址）；字符集里
# 没有空白与控制字符，CR / LF 这类邮件头注入的入口直接被挡在外面
_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)


def _require_email(value: str, label: str) -> None:
    if not isinstance(value, str) or len(value) > 254 or not _EMAIL_RE.match(value):
        raise ValueError(f"{label} 不是合法的邮箱地址: {value!r}")
    if len(value.split("@", 1)[0]) > 64:
        raise ValueError(f"{label} 不是合法的邮箱地址（@ 之前超过 64 个字符）: {value!r}")


@dataclass
class ProviderConfig:
    """一个「模型服务」实例（添加式：可以加多个，切换即时生效）。

    type:
        - ``mock``         : 离线测试用，无需网络与密钥
        - ``openai_compat``: 任意 OpenAI 兼容 API（云端厂商 / Ollama / vLLM 等）
    """

    id: str
    type: str = "openai_compat"
    name: str = ""
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    models: list[str] = field(default_factory=list)  # 最近一次拉取到的模型列表（面板下拉用）
    headers: dict[str, str] = field(default_factory=dict)  # 额外请求头（个别服务需要，如 anthropic-version）
    # 模型原生联网：由服务端工具完成搜索（MiMo web_search / DeepSeek deepseek_web_search），
    # 默认关闭——只有明确支持的服务才由用户打开，其它服务收到非 function 工具会 400
    native_search: bool = False
    # 思考强度：留空跟随 llm.thinking_effort；填了就用本服务自己的值
    thinking_effort: str = ""

    def validate(self) -> None:
        label = f"llm.providers[{self.id}]"
        _require_id(self.id, "llm.providers.id")
        if not self.type.strip():
            raise ValueError(f"{label}.type 不能为空")
        if self.type == "openai_compat":
            if not self.base_url:
                raise ValueError(f"{label}.base_url 不能为空（OpenAI 兼容服务必须填接口地址）")
            _require_http_url(self.base_url, f"{label}.base_url", ("http://", "https://"))


@dataclass
class LLMConfig:
    """LLM 接入：服务列表 + 当前服务 + 生成参数。

    ``provider`` / ``base_url`` / ``api_key`` / ``model`` 是「当前服务」的镜像：旧配置、
    旧版启动器与 CLI 覆盖参数都走这四个字段；``providers`` 非空时以服务列表为准，
    由 :meth:`sync_legacy` 把当前服务同步进来。``providers`` 为空表示还在用旧配置。
    """

    provider: str = "mock"
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = "gpt-4o-mini"
    temperature: float = 0.8
    max_tokens: int = 1024
    timeout: float = 60.0
    # 思考强度：default（不发）/ off / low / medium / high / xhigh / custom（填自定义文本）
    thinking_effort: str = "default"
    thinking_effort_custom: str = ""
    # 图片 / 视频识别（多模态输入）：开启后带媒体的消息按 image_url / video_url 发给模型
    vision: bool = True
    providers: list[ProviderConfig] = field(default_factory=list)
    active: str = ""

    def active_provider(self) -> ProviderConfig:
        """当前使用的服务；没有服务列表时把旧字段当成一个服务。"""
        for item in self.providers:
            if item.id == self.active:
                return item
        if self.providers:
            return self.providers[0]
        return ProviderConfig(
            id=LEGACY_PROVIDER_ID,
            type=self.provider,
            name="旧配置",
            base_url=self.base_url,
            api_key=self.api_key,
            model=self.model,
        )

    def sync_legacy(self) -> None:
        """把当前服务同步到四个旧字段。"""
        current = self.active_provider()
        self.provider = current.type
        self.base_url = current.base_url
        self.api_key = current.api_key
        self.model = current.model

    def set_active(self, provider_id: str) -> None:
        if not any(item.id == provider_id for item in self.providers):
            raise ValueError(f"llm.active 指向不存在的服务: {provider_id!r}")
        self.active = provider_id
        self.sync_legacy()

    def validate(self) -> None:
        if not self.providers:
            # 只有旧字段时按旧语义校验
            if self.provider not in ("mock", "openai_compat"):
                raise ValueError(
                    f"未知的 LLM provider: {self.provider!r}，可选: mock / openai_compat"
                )
            if self.provider == "openai_compat":
                if not self.base_url:
                    raise ValueError("openai_compat provider 必须配置 base_url")
                _require_http_url(self.base_url, "llm.base_url", ("http://", "https://"))
        else:
            ids = [item.id for item in self.providers]
            if len(set(ids)) != len(ids):
                raise ValueError("llm.providers 的 id 不能重复")
            for item in self.providers:
                item.validate()
            if self.active not in ids:
                raise ValueError("llm.active 必须是 llm.providers 里某个服务的 id")
        if not 0.0 <= self.temperature <= 2.0:
            raise ValueError("temperature 必须在 [0, 2] 区间内")
        if self.max_tokens < 1:
            raise ValueError("llm.max_tokens 必须大于 0")
        if self.timeout <= 0:
            raise ValueError("llm.timeout 必须大于 0")
        if self.thinking_effort not in THINKING_EFFORT_OPTIONS:
            raise ValueError(
                f"未知的 llm.thinking_effort: {self.thinking_effort!r}，"
                f"可选: {' / '.join(THINKING_EFFORT_OPTIONS)}"
            )


@dataclass
class CoreConfig:
    """Agent Core 配置：心跳与注意力队列。"""

    heartbeat_interval: float = 30.0
    attention_queue_maxsize: int = 256
    decision_batch_size: int = 16
    short_term_window: int = 20
    max_tool_output_chars: int = 2000  # 工具输出回喂模型的长度上限（<=0 表示不截断）
    sanitize_tool_output: bool = False  # 工具输出进模型前做编号/时间兜底脱敏
    session_key_namespace: bool = False  # 会话键带平台命名空间（p:/g: 新格式），默认仍用旧格式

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
        是否把一次回复按标点切成多条依次发送（框架切分，不依赖模型调工具）。
    segment_delay / segment_delay_max:
        段与段之间的停顿（秒）：按上一段字数从 segment_delay 线性增长到
        segment_delay_max；两者相等即为固定间隔，都为 0 即立即连发。
    max_segments:
        单轮最多发几条，超出的内容并入最后一条（防止刷屏）。
    segment_min_chars:
        碎片下限：切出来短于这么多字的片段并入相邻段，避免「？」这类碎片单独成条。
    """

    segmented: bool = True
    segment_delay: float = 0.6
    segment_delay_max: float = 1.5
    max_segments: int = 6
    segment_min_chars: int = 4

    def validate(self) -> None:
        if self.segment_delay < 0:
            raise ValueError("reply.segment_delay 不能为负数")
        if self.segment_delay_max < self.segment_delay:
            raise ValueError("reply.segment_delay_max 不能小于 reply.segment_delay")
        _require_int(self.max_segments, "reply.max_segments", 1)
        _require_int(self.segment_min_chars, "reply.segment_min_chars", 1)


@dataclass
class PersonaConfig:
    """人格设定（自我进化的起点，后续由反思任务动态更新）。

    旧版出厂人设（群友玩梗角色卡）在加载时自动迁移为新默认；用户自定义内容不动。

    private_prompt / group_prompt:
        额外追加的私聊 / 群聊专属设定（留空不追加）；用于让同一人格在不同场景有不同语气。
    timezone:
        注入提示词的时区（如 Asia/Shanghai）；留空用系统本地时区。
    show_time:
        是否在每次决策时把当前时间注入系统提示词。
    """

    name: str = "忆梦"
    prompt: str = DEFAULT_PERSONA_PROMPT
    private_prompt: str = ""
    group_prompt: str = ""
    show_time: bool = True
    timezone: str = ""

    def __post_init__(self) -> None:
        migrated = migrate_persona_prompt(self.prompt)
        if migrated is not None:
            self.prompt = migrated

    def validate(self) -> None:
        if not self.name.strip():
            raise ValueError("persona.name 不能为空")
        if self.timezone.strip():
            try:
                from zoneinfo import ZoneInfo

                ZoneInfo(self.timezone.strip())
            except Exception as exc:  # noqa: BLE001 — 时区名非法要尽早拒绝
                raise ValueError(f"persona.timezone 不是合法时区: {self.timezone!r}") from exc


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
    # 0.7.2 访问策略预过滤：True 走 memory_records 候选层过滤（默认）；
    # False 仅回退到旧检索路径做兼容排查，私聊跨用户召回仍然禁止
    prefilter: bool = True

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
    """QQ 官方开放平台 Bot（q.qq.com）接入参数（由平台实例的 config 构造）。

    token 为手动指定的 access_token；留空则用 app_id + secret 自动获取并刷新。
    """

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


@dataclass
class QQOneBotConfig:
    """OneBot v11 反向 WebSocket 接入参数（由平台实例的 config 构造）。"""

    ws_url: str = "ws://127.0.0.1:3001"
    access_token: str = ""
    reconnect_interval: float = 5.0
    auto_accept_friend: bool = False  # 收到好友请求时自动同意（默认关闭）

    def validate(self) -> None:
        if not self.ws_url:
            raise ValueError("qq_onebot.ws_url 不能为空")
        if not self.ws_url.lower().startswith(("ws://", "wss://")):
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


ALERT_SECURITY_MODES = ("ssl", "starttls", "none")


@dataclass
class AlertsConfig:
    """下线提醒：平台接入从「可连接」掉成「不可连接」时给管理员发邮件。

    enabled 关闭时其余字段只是暂存、不发任何邮件；启用时必须填好发信服务器、至少
    一个收件邮箱与发件人地址。smtp_password 只保存在本机配置文件里（面板回掩码）。
    """

    enabled: bool = False
    emails: list[str] = field(default_factory=list)  # 收件人：管理员邮箱
    smtp_host: str = ""
    smtp_port: int = 465
    security: str = "ssl"  # ssl（465 直连）/ starttls（587 等）/ none（明文）
    smtp_user: str = ""
    smtp_password: str = ""
    from_addr: str = ""  # 发件人地址；留空则用 smtp_user
    timeout: float = 15.0
    grace_seconds: float = 60.0  # 掉线持续这么久才发，防止网络抖动时刷屏

    def validate(self) -> None:
        for email in self.emails:
            _require_email(email, "alerts.emails")
        _require_int(self.smtp_port, "alerts.smtp_port", 1, 65535)
        if self.security not in ALERT_SECURITY_MODES:
            raise ValueError(
                f"alerts.security 必须是 {' / '.join(ALERT_SECURITY_MODES)} 之一，"
                f"实际 {self.security!r}"
            )
        _require_number(self.timeout, "alerts.timeout", 1.0, 120.0)
        _require_number(self.grace_seconds, "alerts.grace_seconds", 0.0, 3600.0)
        if self.smtp_host and not _is_valid_host(self.smtp_host):
            raise ValueError(f"alerts.smtp_host 不是合法的主机名或 IP: {self.smtp_host!r}")
        if self.from_addr:
            _require_email(self.from_addr, "alerts.from_addr")
        if not self.enabled:
            return
        if not self.smtp_host:
            raise ValueError("启用下线提醒必须填写 alerts.smtp_host（发信服务器）")
        if not self.emails:
            raise ValueError("启用下线提醒必须填写至少一个管理员邮箱（alerts.emails）")
        sender = self.from_addr or self.smtp_user
        if not sender:
            raise ValueError("启用下线提醒必须填写发件人地址（alerts.from_addr）")
        _require_email(sender, "alerts.from_addr")


SEARCH_BACKENDS = ("off", "bocha", "tavily", "deepseek", "custom")


def _valid_hhmm(text: str) -> bool:
    raw = str(text or "").strip()
    if raw == "":
        return True
    match = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", raw)
    return match is not None


@dataclass
class OpsConfig:
    """运维配置：定时重启与运行控制。

    restart_interval_hours:
        每隔多少小时自动重启一次服务；<= 0 表示关闭固定间隔重启。
    restart_at:
        每天固定时刻重启，格式 ``HH:MM``（24 小时制）；留空表示关闭。
        两条规则同时配置时任一先到就触发。
    """

    restart_interval_hours: float = 0.0
    restart_at: str = ""

    def validate(self) -> None:
        _require_number(self.restart_interval_hours, "ops.restart_interval_hours", 0.0, 24.0 * 365)
        if not _valid_hhmm(self.restart_at):
            raise ValueError("ops.restart_at 必须是 HH:MM（24 小时制）或留空")

    @property
    def restart_enabled(self) -> bool:
        return self.restart_interval_hours > 0 or bool(self.restart_at.strip())



@dataclass
class SearchConfig:
    """联网搜索配置（内置 web_search / web_fetch 工具）。

    backend:
        - ``off``      : 不注册 web_search（web_fetch 仍可按 fetch_enabled 使用）
        - ``bocha``    : 博查 Web Search API
        - ``tavily``   : Tavily Search API
        - ``deepseek`` : DeepSeek 网页搜索接口（复用当前 DeepSeek 模型服务的密钥）
        - ``custom``   : 用户自填的任意搜索端点（地址、路径、字段名可配）
    """

    backend: str = "off"
    api_key: str = ""
    base_url: str = ""
    max_results: int = 5
    timeout: float = 20.0
    # 自定义后端（backend=custom）：请求方式、路径、鉴权头、结果数组与字段映射
    method: str = "POST"
    path: str = ""
    auth_header: str = "Authorization"
    auth_prefix: str = "Bearer "
    query_field: str = "query"
    count_field: str = "count"
    results_path: str = ""
    title_field: str = "title"
    url_field: str = "url"
    snippet_field: str = "snippet"
    # 额外请求头：每行一条 "Key: Value"
    extra_headers: str = ""
    # web_fetch：抓取公开网页正文
    fetch_enabled: bool = True
    fetch_timeout: float = 15.0
    max_fetch_chars: int = 6000

    def validate(self) -> None:
        if self.backend not in SEARCH_BACKENDS:
            raise ValueError(
                f"search.backend 必须是 {' / '.join(SEARCH_BACKENDS)} 之一，实际 {self.backend!r}"
            )
        _require_int(self.max_results, "search.max_results", 1, 50)
        _require_number(self.timeout, "search.timeout", 1.0, 120.0)
        _require_number(self.fetch_timeout, "search.fetch_timeout", 1.0, 120.0)
        _require_int(self.max_fetch_chars, "search.max_fetch_chars", 500, 50000)
        if self.method.upper() not in ("GET", "POST"):
            raise ValueError("search.method 只能是 GET 或 POST")
        if self.base_url and any(ch.isspace() for ch in self.base_url):
            raise ValueError("search.base_url 不能含空白")
        if self.backend != "custom":
            return
        if not self.base_url.lower().startswith(("http://", "https://")):
            raise ValueError("search.backend=custom 时必须填写 search.base_url（http/https 地址）")
        for label, value in (
            ("search.results_path", self.results_path),
            ("search.title_field", self.title_field),
            ("search.url_field", self.url_field),
        ):
            if not value.strip():
                raise ValueError(f"使用自定义搜索后端时必须填写 {label}")
        if not self.query_field.strip():
            raise ValueError("使用自定义搜索后端时必须填写 search.query_field")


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
class TtsConfig:
    """语音播报（TTS）：把忆梦的回复转成语音发出去。

    mode:
        - ``off``         : 始终只发文本
        - ``always``      : 每次回复都合成语音
        - ``probability`` : 按 probability 的概率合成
    api_style:
        - ``auto``         : 按接口地址识别（小米 MiMo 走 chat/completions 音频模式，其它走 /audio/speech）
        - ``openai_speech``: OpenAI 兼容 POST {base_url}/audio/speech
        - ``mimo_chat``    : 小米 MiMo 的 chat/completions + audio 参数（返回 base64 音频）
    """

    mode: str = "off"
    probability: float = 0.3
    api_style: str = "auto"
    base_url: str = "https://api.xiaomimimo.com/v1"
    api_key: str = ""
    model: str = "mimo-v2.5-tts"
    voice: str = "mimo_default"
    format: str = "wav"
    style_prompt: str = ""
    max_chars: int = 200
    timeout: float = 30.0

    def validate(self) -> None:
        if self.mode not in TTS_MODES:
            raise ValueError(f"tts.mode 必须是 {' / '.join(TTS_MODES)} 之一，实际 {self.mode!r}")
        _require_number(self.probability, "tts.probability", 0.0, 1.0)
        if self.api_style not in TTS_API_STYLES:
            raise ValueError(
                f"tts.api_style 必须是 {' / '.join(TTS_API_STYLES)} 之一，实际 {self.api_style!r}"
            )
        _require_http_url(self.base_url, "tts.base_url", ("http://", "https://"))
        if self.format not in TTS_FORMATS:
            raise ValueError(f"tts.format 必须是 {' / '.join(TTS_FORMATS)} 之一，实际 {self.format!r}")
        _require_int(self.max_chars, "tts.max_chars", 1, 4000)
        _require_number(self.timeout, "tts.timeout", 1.0, 300.0)

    @property
    def enabled(self) -> bool:
        return self.mode != "off"


TTS_MODES = ("off", "always", "probability")
TTS_API_STYLES = ("auto", "openai_speech", "mimo_chat")
TTS_FORMATS = ("wav", "mp3", "opus")


@dataclass
class StickersConfig:
    """表情包系统：本地表情包库 + 回复附带。

    dir: 表情包目录（png / jpg / jpeg / gif / webp）；文件名（不含后缀）就是表情名，
        文件名里用 _ - , 空格分隔的关键词会被当作触发词。
    auto_probability: 模型没有点名表情时，按该概率随机附一张；0 表示只按模型点名附带。
    """

    enabled: bool = False
    dir: str = "~/.edream/stickers"
    auto_probability: float = 0.0
    max_size_kb: int = 1024

    def validate(self) -> None:
        _require_bool(self.enabled, "stickers.enabled")
        _require_number(self.auto_probability, "stickers.auto_probability", 0.0, 1.0)
        _require_int(self.max_size_kb, "stickers.max_size_kb", 16, 8192)


@dataclass
class EventsConfig:
    """事件记录：入站事件落盘、去重与保留期（0.7.1）。

    persist: 是否把入站事件写入事件的 SQLite 表（关闭后恢复纯内存行为）。
    retention_days: 事件保留天数，超过后清理；0 表示不清理。
    """

    persist: bool = True
    retention_days: int = 30

    def validate(self) -> None:
        _require_bool(self.persist, "events.persist")
        _require_int(self.retention_days, "events.retention_days", 0)


@dataclass
class AdapterInstanceConfig:
    """一个平台接入实例（「添加式」：同一种平台可以添加多个）。

    id 是这个实例的路由键（出站通道、事件里的 platform 字段都用它）；
    config 是该平台类型的专有参数，结构由适配器类型自己定义。
    """

    id: str
    type: str
    name: str = ""
    enabled: bool = True
    config: dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        _require_id(self.id, "adapters.instances.id")
        if self.id in RESERVED_ADAPTER_IDS:
            raise ValueError(f"adapters.instances.id 不能用保留名 {self.id!r}（面板对话在用）")
        _require_id(self.type, "adapters.instances.type")
        if not isinstance(self.config, dict):
            raise ValueError("adapters.instances.config 必须是表（dict）")


@dataclass
class AdaptersConfig:
    """平台接入配置：一组实例（默认没有任何接入）。"""

    instances: list[AdapterInstanceConfig] = field(default_factory=list)

    def validate(self) -> None:
        ids = [item.id for item in self.instances]
        if len(set(ids)) != len(ids):
            raise ValueError("adapters.instances 的 id 不能重复")
        for item in self.instances:
            item.validate()

    def find(self, instance_id: str) -> AdapterInstanceConfig | None:
        for item in self.instances:
            if item.id == instance_id:
                return item
        return None


# 0.4.5 及更早只有这两个配置段；升级时转成同 id 的实例，出站键保持不变
_LEGACY_ADAPTER_LABELS = {"qq_official": "QQ 官方机器人", "qq_onebot": "OneBot v11"}


def _legacy_adapter_instances(raw: dict[str, Any], build: Any) -> list[dict[str, Any]]:
    """旧配置段 → 实例列表；旧段本身也走一遍严格校验（挡住拼错的键）。

    没启用但填过参数的旧段也迁成「停用的实例」：否则面板第一次保存配置时，
    整份运行时配置覆盖写盘，这些凭据会被悄悄抹掉。全默认的旧段（启动器生成的）
    没有任何可丢的东西，不迁移，面板保持干净。
    """
    sections = {
        "qq_official": QQOfficialConfig,
        "qq_onebot": QQOneBotConfig,
    }
    instances: list[dict[str, Any]] = []
    for legacy_type, klass in sections.items():
        raw_section = raw.get(legacy_type)
        if not isinstance(raw_section, dict):
            continue
        section = dict(raw_section)  # 不改调用方传进来的配置
        enabled = bool(section.pop("enabled", False))
        typed = build(klass, section, f"adapters.{legacy_type}")
        typed.validate()  # 旧段也过一遍取值校验（端口范围、路径、主机名），非法值不能迁进运行时
        if not enabled and dataclasses.asdict(typed) == dataclasses.asdict(klass()):
            continue
        instances.append(
            {
                "id": legacy_type,
                "type": legacy_type,
                "name": _LEGACY_ADAPTER_LABELS[legacy_type],
                "enabled": enabled,
                "config": dataclasses.asdict(typed),
            }
        )
    return instances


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
    alerts: AlertsConfig = field(default_factory=AlertsConfig)
    search: SearchConfig = field(default_factory=SearchConfig)
    ops: OpsConfig = field(default_factory=OpsConfig)
    tts: TtsConfig = field(default_factory=TtsConfig)
    stickers: StickersConfig = field(default_factory=StickersConfig)
    events: EventsConfig = field(default_factory=EventsConfig)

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

        def build_list(klass: type, raw_items: Any, label: str) -> list[Any]:
            if not isinstance(raw_items, (list, tuple)):
                raise ValueError(f"{label} 必须是数组，实际 {type(raw_items).__name__}")
            return [build(klass, item, f"{label}[{index}]") for index, item in enumerate(raw_items)]

        cfg = cls()
        if strict:
            # 未知段不能静默丢掉：否则面板整份保存一次，它们就被悄悄抹掉了
            unknown = set(data) - {spec.name for spec in dataclasses.fields(cls)}
            if unknown:
                raise TypeError(f"配置含未知段: {sorted(unknown)}")
        if "llm" in data:
            raw = data["llm"]
            if not isinstance(raw, dict):
                raise ValueError(f"llm 必须是表（dict），实际 {type(raw).__name__}")
            providers = build_list(ProviderConfig, raw.get("providers") or [], "llm.providers")
            cfg.llm = build(LLMConfig, {k: v for k, v in raw.items() if k != "providers"}, "llm")
            cfg.llm.providers = providers
            if providers:
                # 服务列表说了算：active 缺省取第一个，再把当前服务同步到四个旧字段
                if not cfg.llm.active:
                    cfg.llm.active = providers[0].id
                cfg.llm.sync_legacy()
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
            raw_instances = adapters.get("instances")
            legacy = sorted(set(adapters) & set(_LEGACY_ADAPTER_LABELS))
            if raw_instances is not None and legacy and strict:
                raise TypeError(
                    f"adapters 同时含旧配置段 {legacy} 与 instances："
                    "旧段是 0.4.5 的写法，0.4.6 起只保留 instances"
                )
            if raw_instances is None:
                raw_instances = _legacy_adapter_instances(adapters, build)
            unknown = set(adapters) - {"instances", *_LEGACY_ADAPTER_LABELS}
            if unknown and strict:
                raise TypeError(f"adapters 含未知配置段: {sorted(unknown)}")
            cfg.adapters = AdaptersConfig(
                instances=build_list(AdapterInstanceConfig, raw_instances, "adapters.instances")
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
            servers = []
            for index, item in enumerate(raw_servers):
                if not isinstance(item, dict):
                    if strict:
                        raise ValueError(
                            f"mcp.servers[{index}] 必须是表（dict），实际 {type(item).__name__}"
                        )
                    continue
                servers.append(build(MCPServerConfig, item, f"mcp.servers[{index}]"))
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
        if "alerts" in data:
            cfg.alerts = build(AlertsConfig, data["alerts"], "alerts")
        if "search" in data:
            cfg.search = build(SearchConfig, data["search"], "search")
        if "ops" in data:
            cfg.ops = build(OpsConfig, data["ops"], "ops")
        if "tts" in data:
            cfg.tts = build(TtsConfig, data["tts"], "tts")
        if "stickers" in data:
            cfg.stickers = build(StickersConfig, data["stickers"], "stickers")
        if "events" in data:
            cfg.events = build(EventsConfig, data["events"], "events")
        if "plugins" in data:
            raw = data["plugins"]
            if not isinstance(raw, dict):
                raise ValueError(f"plugins 必须是表（dict），实际 {type(raw).__name__}")
            if strict:
                unknown = set(raw) - {"astrbot"}
                if unknown:
                    raise TypeError(f"plugins 含未知配置段: {sorted(unknown)}")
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
        self.persona.validate()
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
        self.alerts.validate()
        self.search.validate()
        self.ops.validate()
        self.tts.validate()
        self.stickers.validate()
        self.events.validate()
        if self.proactive.min_score_to_activate < self.relation.tier_boundaries["familiar"]:
            raise ValueError(
                "proactive.min_score_to_activate 必须 >= relation.tier_boundaries.familiar，"
                f"实际 {self.proactive.min_score_to_activate}"
            )

    def apply_runtime_patch(self, patch: dict[str, Any]) -> RuntimeApplyResult:
        """校验并应用运行时配置补丁；实现见 config.hot_reload。"""
        return apply_runtime_patch(self, patch)
