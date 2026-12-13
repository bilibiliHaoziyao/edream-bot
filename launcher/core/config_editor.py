"""GUI 配置视图读写：按 FIELD_SPECS 暴露常用配置，其余配置深合并保留。

FIELD_SPECS 是启动器配置页的唯一字段表：ConfigView 字段、配置点路径、中文标签、
控件类型与取值范围都在这里声明，配置页控件与读写逻辑都从它生成，避免两处各写一份。
"""

from __future__ import annotations

import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from edream.config import AppConfig, dump_config_toml
from edream.config.loader import MCPServerConfig


@dataclass(frozen=True)
class FieldSpec:
    """启动器配置页的一个可编辑项：ConfigView 字段 <-> 配置点路径。"""

    view_key: str
    path: tuple[str, ...]
    label: str
    kind: str  # text / secret / int / float / bool / select / multiline
    group: str
    hint: str = ""
    options: tuple[tuple[str, str], ...] = ()
    minimum: float | int | None = None
    maximum: float | int | None = None


MCP_TRANSPORTS: tuple[tuple[str, str], ...] = (
    ("stdio", "stdio（本地子进程）"),
    ("sse", "sse（HTTP-SSE 端点）"),
    ("http", "http（Streamable HTTP 端点）"),
)
MCP_GROUP = "MCP 客户端"


FIELD_SPECS: tuple[FieldSpec, ...] = (
    # ---- 语言模型 ----
    FieldSpec(
        "provider", ("llm", "provider"), "接口协议", "select", "语言模型",
        "mock 不联网；openai_compat 适配 OpenAI、Ollama 等兼容接口",
        options=(("mock", "离线测试（mock）"), ("openai_compat", "OpenAI 兼容接口")),
    ),
    FieldSpec(
        "base_url", ("llm", "base_url"), "接口地址", "text", "语言模型",
        "需带 /v1；Ollama 示例：http://127.0.0.1:11434/v1",
    ),
    FieldSpec("api_key", ("llm", "api_key"), "API 密钥", "secret", "语言模型", "仅保存在本地配置文件"),
    FieldSpec("model", ("llm", "model"), "模型名称", "text", "语言模型", "例如 gpt-4o-mini、qwen3"),
    FieldSpec(
        "temperature", ("llm", "temperature"), "采样温度", "float", "语言模型",
        "0 ~ 2，越高回复越发散", minimum=0.0, maximum=2.0,
    ),
    FieldSpec(
        "max_tokens", ("llm", "max_tokens"), "单次最大生成长度", "int", "语言模型",
        "单位：Token", minimum=1,
    ),
    FieldSpec("timeout", ("llm", "timeout"), "请求超时", "float", "语言模型", "单位：秒", minimum=0.0),
    # ---- 人格 ----
    FieldSpec("persona_name", ("persona", "name"), "人格名称", "text", "人格"),
    FieldSpec(
        "persona_prompt", ("persona", "prompt"), "人格设定", "multiline", "人格",
        "忆梦的自我设定，会作为系统提示词参与每次回复",
    ),
    # ---- 长期记忆 ----
    FieldSpec("memory_enabled", ("memory", "enabled"), "启用长期记忆", "bool", "长期记忆"),
    FieldSpec(
        "memory_top_k", ("memory", "top_k"), "每次检索条数", "int", "长期记忆",
        "每次召回取最相关的几条记忆", minimum=1,
    ),
    FieldSpec(
        "memory_db_path", ("memory", "db_path"), "记忆库路径", "text", "长期记忆",
        "SQLite 文件路径，支持 ~",
    ),
    FieldSpec(
        "memory_embedder", ("memory", "embedder"), "向量方案", "select", "长期记忆",
        "本地哈希向量离线可用；OpenAI 方案需要可用的接口地址与密钥",
        options=(("hashing", "本地哈希向量（离线可用）"), ("openai", "OpenAI 兼容向量接口")),
    ),
    FieldSpec(
        "memory_embedding_model", ("memory", "embedding_model"), "向量模型", "text", "长期记忆",
        "向量方案选 OpenAI 时生效",
    ),
    FieldSpec(
        "memory_reflect_interval_hours", ("memory", "reflect_interval_hours"), "反思间隔",
        "float", "长期记忆", "单位：小时，0 表示关闭反思任务", minimum=0.0,
    ),
    FieldSpec(
        "memory_reflect_recent_count", ("memory", "reflect_recent_count"), "每轮反思取用条数",
        "int", "长期记忆", minimum=1,
    ),
    FieldSpec(
        "memory_max_recall_rows", ("memory", "max_recall_rows"), "全局检索行数上限", "int",
        "长期记忆", "记忆总量超过该值后按时间窗预筛", minimum=1,
    ),
    FieldSpec(
        "memory_recall_window_days", ("memory", "recall_window_days"), "全局检索时间窗", "int",
        "长期记忆", "单位：天", minimum=1,
    ),
    # ---- 情绪 ----
    FieldSpec("emotion_enabled", ("emotion", "enabled"), "启用情绪引擎", "bool", "情绪"),
    FieldSpec(
        "emotion_llm_fallback", ("emotion", "llm_fallback"), "模型兜底精判", "bool", "情绪",
        "开启后强情绪消息会再交给模型判断一次",
    ),
    FieldSpec(
        "emotion_threshold", ("emotion", "threshold"), "兜底触发阈值", "float", "情绪",
        "0 ~ 1，规则命中强度超过该值才触发兜底", minimum=0.0, maximum=1.0,
    ),
    # ---- 平台接入 ----
    FieldSpec(
        "qq_official_enabled", ("adapters", "qq_official", "enabled"), "启用", "bool",
        "平台接入 · QQ 官方机器人",
    ),
    FieldSpec(
        "qq_official_app_id", ("adapters", "qq_official", "app_id"), "App ID", "text",
        "平台接入 · QQ 官方机器人",
    ),
    FieldSpec(
        "qq_official_secret", ("adapters", "qq_official", "secret"), "App Secret", "secret",
        "平台接入 · QQ 官方机器人",
    ),
    FieldSpec(
        "qq_official_token", ("adapters", "qq_official", "token"), "Access Token", "secret",
        "平台接入 · QQ 官方机器人", "留空则用 App ID + Secret 自动获取并刷新",
    ),
    FieldSpec(
        "qq_official_webhook_port", ("adapters", "qq_official", "webhook_port"), "Webhook 端口",
        "int", "平台接入 · QQ 官方机器人", minimum=1, maximum=65535,
    ),
    FieldSpec(
        "qq_official_webhook_path", ("adapters", "qq_official", "webhook_path"), "Webhook 路径",
        "text", "平台接入 · QQ 官方机器人",
    ),
    FieldSpec(
        "qq_onebot_enabled", ("adapters", "qq_onebot", "enabled"), "启用", "bool",
        "平台接入 · OneBot v11",
    ),
    FieldSpec(
        "qq_onebot_ws_url", ("adapters", "qq_onebot", "ws_url"), "WS 地址", "text",
        "平台接入 · OneBot v11", "OneBot v11 反向 WebSocket 地址",
    ),
    FieldSpec(
        "qq_onebot_access_token", ("adapters", "qq_onebot", "access_token"), "Access Token",
        "secret", "平台接入 · OneBot v11",
    ),
    FieldSpec(
        "qq_onebot_reconnect_interval", ("adapters", "qq_onebot", "reconnect_interval"),
        "重连间隔", "float", "平台接入 · OneBot v11", "单位：秒", minimum=0.0,
    ),
    # ---- 文档助手 ----
    FieldSpec(
        "agent_enabled", ("agent", "enabled"), "启用文档助手", "bool", "文档助手",
        "开启后模型可读写沙箱工作区并生成文档",
    ),
    FieldSpec(
        "agent_workspace", ("agent", "workspace"), "沙箱工作区", "text", "文档助手",
        "所有文件操作都限制在该目录内",
    ),
    FieldSpec(
        "agent_allow_write", ("agent", "allow_write"), "允许写入", "bool", "文档助手",
        "关闭后只能读取，不能创建或修改文件",
    ),
    FieldSpec(
        "agent_max_tool_rounds", ("agent", "max_tool_rounds"), "单轮工具调用上限", "int",
        "文档助手", minimum=1,
    ),
    FieldSpec(
        "agent_max_read_chars", ("agent", "max_read_chars"), "单次读取字符上限", "int",
        "文档助手", minimum=1,
    ),
    FieldSpec(
        "agent_max_file_bytes", ("agent", "max_file_bytes"), "单个文件大小上限", "int",
        "文档助手", "单位：字节", minimum=1,
    ),
    FieldSpec(
        "agent_max_list_entries", ("agent", "max_list_entries"), "列目录条数上限", "int",
        "文档助手", minimum=1,
    ),
    # ---- MCP 客户端 ----
    FieldSpec("mcp_enabled", ("mcp", "enabled"), "启用 MCP 客户端", "bool", MCP_GROUP),
    FieldSpec(
        "mcp_tool_timeout", ("mcp", "tool_timeout"), "工具调用超时", "float", MCP_GROUP,
        "单位：秒", minimum=0.0,
    ),
    # ---- 管理面板 ----
    FieldSpec(
        "webui_host", ("webui", "host"), "监听地址", "text", "管理面板",
        "127.0.0.1 仅本机可访问；0.0.0.0 允许局域网访问",
    ),
    FieldSpec("webui_port", ("webui", "port"), "端口", "int", "管理面板", minimum=1, maximum=65535),
    FieldSpec("webui_token", ("webui", "token"), "访问令牌", "secret", "管理面板", "留空则不鉴权"),
)


@dataclass
class ConfigView:
    """启动器配置表单对应的视图；字段与 FIELD_SPECS 的 view_key 一一对应。"""

    provider: str
    base_url: str
    api_key: str
    model: str
    temperature: float
    max_tokens: int
    timeout: float

    persona_name: str
    persona_prompt: str

    memory_enabled: bool
    memory_top_k: int
    memory_db_path: str
    memory_embedder: str
    memory_embedding_model: str
    memory_reflect_interval_hours: float
    memory_reflect_recent_count: int
    memory_max_recall_rows: int
    memory_recall_window_days: int

    emotion_enabled: bool
    emotion_llm_fallback: bool
    emotion_threshold: float

    qq_official_enabled: bool
    qq_official_app_id: str
    qq_official_secret: str
    qq_official_token: str
    qq_official_webhook_port: int
    qq_official_webhook_path: str

    qq_onebot_enabled: bool
    qq_onebot_ws_url: str
    qq_onebot_access_token: str
    qq_onebot_reconnect_interval: float

    agent_enabled: bool
    agent_workspace: str
    agent_allow_write: bool
    agent_max_tool_rounds: int
    agent_max_read_chars: int
    agent_max_file_bytes: int
    agent_max_list_entries: int

    mcp_enabled: bool
    mcp_tool_timeout: float

    webui_host: str
    webui_port: int
    webui_token: str

    mcp_servers: list[MCPServerConfig] = field(default_factory=list)


def _read(config: AppConfig, path: tuple[str, ...]) -> Any:
    node: Any = config
    for part in path:
        node = getattr(node, part)
    return node


def _write(data: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    node = data
    for part in path[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[path[-1]] = value


def view_from_config(config: AppConfig) -> ConfigView:
    """把完整配置投影成启动器表单视图（未展示字段不进入视图）。"""
    values = {spec.view_key: _read(config, spec.path) for spec in FIELD_SPECS}
    values["mcp_servers"] = [MCPServerConfig(**asdict(s)) for s in config.mcp.servers]
    return ConfigView(**values)


def default_view() -> ConfigView:
    """全默认配置对应的视图；读盘失败时用它兜底。"""
    return view_from_config(AppConfig())


def load_config(path: Path) -> ConfigView:
    """用 AppConfig.load 读盘；缺失字段由 dataclass 默认值补齐。"""
    return view_from_config(AppConfig.load(path))


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """递归合并；嵌套表逐层合并，标量以 override 为准。"""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def apply_view(data: dict[str, Any], view: ConfigView) -> dict[str, Any]:
    """把视图字段写回配置字典；webui.enabled 由启动器托管恒为 true。

    管理面板是启动器的核心功能，关掉它只会让「打开管理面板」永远连不上
    （服务照跑、端口不监听）。
    """
    merged = dict(data)
    for spec in FIELD_SPECS:
        _write(merged, spec.path, getattr(view, spec.view_key))
    _write(merged, ("mcp", "servers"), [asdict(server) for server in view.mcp_servers])
    _write(merged, ("webui", "enabled"), True)
    return merged


def save_config(path: Path, view: ConfigView) -> None:
    """序列化配置：全量默认打底 → 叠加磁盘现有内容（含未知字段）→ 覆盖展示字段。

    写盘前跑一遍模型校验：不合法直接抛错、不写盘，避免写出服务启动时拒绝加载的配置。
    """
    data: dict[str, Any] = asdict(AppConfig())
    if path.is_file():
        with open(path, "rb") as fh:
            data = _deep_merge(data, tomllib.load(fh))
    data = apply_view(data, view)
    AppConfig.from_dict(data).validate()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_config_toml(data), encoding="utf-8")


def ensure_webui_enabled(path: Path) -> bool:
    """启动器托管配置：确保 webui.enabled 为 true，返回是否发生写盘。

    配置缺失时按全量默认自举生成；已存在时只翻这一个开关，其余字段（含未知
    字段）原样保留。已为 true 时不写盘，避免无谓改动用户文件。
    """
    data: dict[str, Any] = asdict(AppConfig())
    if path.is_file():
        with open(path, "rb") as fh:
            data = _deep_merge(data, tomllib.load(fh))

    webui = data.get("webui")
    if not isinstance(webui, dict):
        webui = {}
        data["webui"] = webui
    if webui.get("enabled") is True:
        return False

    webui["enabled"] = True
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_config_toml(data), encoding="utf-8")
    return True


def webui_url(view: ConfigView) -> str:
    """管理面板地址；监听 0.0.0.0 时用回环地址供浏览器访问。"""
    host = "127.0.0.1" if view.webui_host == "0.0.0.0" else view.webui_host
    return f"http://{host}:{view.webui_port}/webui/"
