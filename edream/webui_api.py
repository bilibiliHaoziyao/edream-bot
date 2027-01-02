"""WebUI API：FastAPI 路由 + 静态目录挂载（契约锁定，逐字实现）。

- 所有响应 JSON；错误统一 {"detail": "..."}；CORS 不开（同源）。
- 默认绑定 127.0.0.1；token 非空时启用 Bearer 鉴权（每次请求读当前值，改了立即生效）。
- 请求守卫：Host 头白名单（挡 DNS rebinding）、写操作同源校验（挡 CSRF）、请求体上限。
- 密钥字段在 GET 里回掩码，PUT 里原样回传掩码即保留原值，清空表示清除。
- edream/webui/ 目录不存在时优雅跳过静态挂载。
"""

from __future__ import annotations

import asyncio
import base64
import copy
import dataclasses
import json
import logging
import os
import re
import secrets
import time
import tomllib
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from edream import __version__
from edream.adapters.builtin import default_registry
from edream.config import (
    DEFAULT_CONFIG_FILENAME,
    AdapterInstanceConfig,
    AppConfig,
    ProviderConfig,
    dump_config_toml,
)
from edream.config.loader import LEGACY_PROVIDER_ID
from edream.config.persona_default import DEFAULT_PERSONA_PROMPT
from edream.config.presets import PRESET_KEYS, apply_preset, preset_status
from edream.core.agent import AgentCore
from edream.core.alerts import MailError, build_test_email, send_mail_async
from edream.core.events import MessageEvent
from edream.core.relation import ScoreDelta
from edream.emotion.engine import EmotionState
from edream.llm import (
    PROVIDER_PRESETS,
    ProbeError,
    build_provider,
    fetch_models,
    preset_by_key,
    test_chat,
)
from edream.plugins.base import Plugin
from edream.plugins.manifest import PluginError

WEBUI_DIR = Path(__file__).resolve().parent / "webui"
_LOG_BUFFER_SIZE = 1000
_EMOTION_HISTORY_SIZE = 50
# 请求体上限：插件上传走 base64，64MB 足够装下体积上限内的插件包
MAX_BODY_BYTES = 64 * 1024 * 1024
# GET /api/config 里密钥字段的掩码；PUT 原样回传即保留原值
SECRET_MASK = "********"
# 插件预览结果的缓存：确认安装时凭令牌复用同一份字节，避免「预览的包 ≠ 装上的包」
_PREVIEW_TTL_SECONDS = 600
_PREVIEW_CACHE_SIZE = 8
_PLUGIN_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# 单条对话消息的字符上限
_MAX_CHAT_CHARS = 4000

_SCHEMA_PATH = WEBUI_DIR / "config_schema.json"
_FALLBACK_SECRET_FIELDS = frozenset(
    {
        "llm.api_key",
        "feed.cookie",
        "webui.token",
        "alerts.smtp_password",
    }
)


def _load_secret_fields() -> frozenset[str]:
    """密钥字段清单以配置页说明表为准（type == secret），说明表缺失时退回内置清单。"""
    try:
        schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _FALLBACK_SECRET_FIELDS
    fields = schema.get("fields")
    if not isinstance(fields, dict):
        return _FALLBACK_SECRET_FIELDS
    found = {
        path
        for path, spec in fields.items()
        if isinstance(spec, dict) and spec.get("type") == "secret"
    }
    return frozenset(found) or _FALLBACK_SECRET_FIELDS


_SECRET_FIELDS = _load_secret_fields()


def resolve_config_path(config_path: str | Path | None) -> Path:
    """落盘目标：显式路径优先；否则与 AppConfig.load 同序探测（cwd -> ~/.edream）。"""
    if config_path:
        return Path(config_path)
    cwd_candidate = Path.cwd() / DEFAULT_CONFIG_FILENAME
    if cwd_candidate.is_file():
        return cwd_candidate
    return Path.home() / ".edream" / DEFAULT_CONFIG_FILENAME


def save_config_file(saved_config: dict[str, Any], path: Path) -> bool:
    """把合并补丁后的完整配置落盘为 TOML；失败只记日志不中断请求。

    临时文件 → 回读校验（必须能被 tomllib 解析）→ 权限收紧到 0600 → 原子替换：
    写到一半崩溃或磁盘满时不能留下半截配置（服务下次启动会直接拒绝加载）。
    配置文件里有 API Key / Cookie / 令牌，写完收紧到 0600（本机其它用户读不到）。
    """
    temp = path.with_name(f"{path.name}.{os.getpid()}-{secrets.token_hex(4)}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(dump_config_toml(saved_config), encoding="utf-8")
        tomllib.loads(temp.read_text(encoding="utf-8"))
        try:
            os.chmod(temp, 0o600)
        except OSError:
            logging.getLogger("edream.webui").warning("配置权限收紧失败: %s", path)
        os.replace(temp, path)
        return True
    except Exception:
        temp.unlink(missing_ok=True)
        logging.getLogger("edream.webui").warning(
            "配置落盘失败: %s", path, exc_info=True
        )
        return False


_SECRET_NAME_RE = re.compile(
    r"secret|token|password|cookie|api[-_]?key|credential|authorization", re.IGNORECASE
)


def _instance_secrets(
    registry: Any, type_name: str, config: dict[str, Any] | None = None
) -> tuple[str, ...]:
    """某种平台实例的密钥字段名（按该平台类型的字段表）。

    类型不可用（插件没加载）时不知道哪些是密钥，按字段名兜底：宁可多掩码也不能明文回显。
    """
    spec = registry.get(type_name) if registry is not None else None
    if spec is not None:
        return spec.secret_fields()
    return tuple(key for key in (config or {}) if _SECRET_NAME_RE.search(key))


def _secret_header_keys(headers: Any) -> tuple[str, ...]:
    """自定义请求头里可能放密钥的键名（按名字判断：api-key / Authorization 这类）。"""
    if not isinstance(headers, dict):
        return ()
    return tuple(key for key in headers if _SECRET_NAME_RE.search(str(key)))


def _items(section: Any, key: str) -> list[Any]:
    """取 ``section[key]`` 里是 dict 的元素；结构不对（不是表 / 不是数组）一律当空。"""
    if not isinstance(section, dict):
        return []
    value = section.get(key)
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _mask_dynamic(data: dict[str, Any], registry: Any) -> None:
    """平台实例与模型服务列表里的密钥就地换成掩码（就地：调用方给的是副本）。"""
    for instance in _items(data.get("adapters"), "instances"):
        config = instance.get("config")
        if not isinstance(config, dict):
            continue
        for name in _instance_secrets(registry, str(instance.get("type", "")), config):
            value = config.get(name)
            if isinstance(value, str) and value:
                config[name] = SECRET_MASK
    for provider in _items(data.get("llm"), "providers"):
        if isinstance(provider.get("api_key"), str) and provider["api_key"]:
            provider["api_key"] = SECRET_MASK
        headers = provider.get("headers")
        for key in _secret_header_keys(headers):
            if isinstance(headers[key], str) and headers[key]:
                headers[key] = SECRET_MASK


def _restore_dynamic(
    patch: dict[str, Any], current: dict[str, Any], registry: Any
) -> None:
    """把补丁里仍是掩码的平台实例 / 模型服务密钥换回当前值（按 id 对应）。"""
    old_instances = {
        item.get("id"): item for item in _items(current.get("adapters"), "instances")
    }
    for instance in _items(patch.get("adapters"), "instances"):
        config = instance.get("config")
        if not isinstance(config, dict):
            continue
        old = old_instances.get(instance.get("id"))
        old_config = (
            old.get("config")
            if isinstance(old, dict) and isinstance(old.get("config"), dict)
            else {}
        )
        for name in _instance_secrets(registry, str(instance.get("type", "")), config):
            if config.get(name) == SECRET_MASK:
                config[name] = old_config.get(name, "")
    old_providers = {
        item.get("id"): item for item in _items(current.get("llm"), "providers")
    }
    for provider in _items(patch.get("llm"), "providers"):
        old = old_providers.get(provider.get("id"))
        old = old if isinstance(old, dict) else {}
        if provider.get("api_key") == SECRET_MASK:
            provider["api_key"] = old.get("api_key", "")
        old_headers = old.get("headers") if isinstance(old.get("headers"), dict) else {}
        headers = provider.get("headers")
        for key in _secret_header_keys(headers):
            if headers[key] == SECRET_MASK:
                headers[key] = old_headers.get(key, "")


def _validate_instances(adapters: Any, registry: Any) -> None:
    """整份配置写入时，平台实例的专有参数按平台类型的字段表过一遍。

    类型不可用（插件没装）时跳过：那种实例本来就只会显示「类型不可用」。
    """
    if not isinstance(adapters, dict):
        return
    for instance in _items(adapters, "instances"):
        spec = registry.get(str(instance.get("type", "")))
        if spec is None:
            continue
        try:
            spec.validate_config(instance.get("config"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"配置校验失败: {exc}")


def _mask_secrets(data: dict[str, Any], registry: Any | None = None) -> dict[str, Any]:
    """返回一份把密钥字段换成掩码的副本；原值为空时保持空串。"""
    masked = copy.deepcopy(data)
    for path in _SECRET_FIELDS:
        parts = path.split(".")
        node: Any = masked
        for part in parts[:-1]:
            node = node.get(part) if isinstance(node, dict) else None
            if not isinstance(node, dict):
                break
        if isinstance(node, dict):
            value = node.get(parts[-1])
            if isinstance(value, str) and value:
                node[parts[-1]] = SECRET_MASK
    servers = (
        masked.get("mcp", {}).get("servers")
        if isinstance(masked.get("mcp"), dict)
        else None
    )
    if isinstance(servers, list):
        for server in servers:
            env = server.get("env") if isinstance(server, dict) else None
            if isinstance(env, dict):
                for key, value in list(env.items()):
                    if isinstance(value, str) and value:
                        env[key] = SECRET_MASK
    _mask_dynamic(masked, registry if registry is not None else default_registry())
    return masked


def _restore_masked(
    patch: dict[str, Any], current: dict[str, Any], registry: Any | None = None
) -> dict[str, Any]:
    """把补丁里仍是掩码的密钥换回当前值（用户没改）；其它值原样保留。"""
    restored = copy.deepcopy(patch)
    for path in _SECRET_FIELDS:
        parts = path.split(".")
        node: Any = restored
        base: Any = current
        for part in parts[:-1]:
            node = node.get(part) if isinstance(node, dict) else None
            base = base.get(part) if isinstance(base, dict) else None
            if not isinstance(node, dict) or not isinstance(base, dict):
                break
        if (
            isinstance(node, dict)
            and node.get(parts[-1]) == SECRET_MASK
            and isinstance(base, dict)
        ):
            node[parts[-1]] = base.get(parts[-1], "")
    patch_servers = (
        restored.get("mcp", {}).get("servers")
        if isinstance(restored.get("mcp"), dict)
        else None
    )
    current_servers = (
        current.get("mcp", {}).get("servers")
        if isinstance(current.get("mcp"), dict)
        else None
    )
    if isinstance(patch_servers, list):
        originals = {
            server.get("name"): server.get("env")
            for server in (current_servers if isinstance(current_servers, list) else [])
            if isinstance(server, dict)
        }
        for server in patch_servers:
            if not isinstance(server, dict) or not isinstance(server.get("env"), dict):
                continue
            original_env = originals.get(server.get("name"))
            original_env = original_env if isinstance(original_env, dict) else {}
            for key, value in list(server["env"].items()):
                if value != SECRET_MASK:
                    continue
                if key in original_env:
                    server["env"][key] = original_env[key]
                else:
                    # 新服务器里的掩码值没有原值可保留，当作用户没填
                    server["env"].pop(key, None)
    _restore_dynamic(
        restored, current, registry if registry is not None else default_registry()
    )
    return restored


def _host_allowed(host_header: str, configured_host: str) -> bool:
    """Host 头白名单：只接受 IP 字面量、localhost 与配置的监听地址。

    DNS rebinding 的特征是 Host 是个域名（解析到 127.0.0.1），这里直接拒绝域名，
    局域网用 IP 访问不受影响。
    """
    host = (host_header or "").strip().lower()
    if not host:
        return False
    if host.startswith("["):  # IPv6 字面量：[::1]:6185
        closing = host.find("]")
        if closing == -1:
            return False
        literal, rest = host[1:closing], host[closing + 1 :]
        if rest and not rest.startswith(":"):
            return False
    else:
        literal = host.split(":", 1)[0]
    if literal in ("localhost", "localhost.localdomain"):
        return True
    try:
        import ipaddress

        ipaddress.ip_address(literal)
        return True
    except ValueError:
        pass
    return literal == configured_host.strip().lower()


def _same_origin(source: str, host_header: str) -> bool:
    """Origin / Referer 的主机端口必须与 Host 头一致（大小写不敏感）。"""
    if not source:
        return False
    try:
        parsed = urlparse(source)
    except ValueError:
        return False
    return (
        bool(parsed.netloc)
        and parsed.netloc.lower() == (host_header or "").strip().lower()
    )


class RingLogHandler(logging.Handler):
    """内存 ring buffer 日志处理器，供 /api/logs 读取。"""

    def __init__(self, maxlen: int = _LOG_BUFFER_SIZE) -> None:
        super().__init__()
        self._buf: deque[dict[str, Any]] = deque(maxlen=maxlen)

    def emit(self, record: logging.LogRecord) -> None:
        self._buf.append(
            {
                "ts": record.created,
                "level": record.levelname,
                "msg": record.getMessage(),
            }
        )

    def tail(self, n: int) -> list[dict[str, Any]]:
        if n <= 0:
            return []
        return list(self._buf)[-n:]


class ChatIn(BaseModel):
    user_id: str
    message: str


class FeedTriggerIn(BaseModel):
    user_id: str


class RelationAdjustIn(BaseModel):
    user_id: str
    affinity_delta: float
    trust_delta: float
    reason: str


class IdentityBindIn(BaseModel):
    """人工确认身份：把某个平台账号的 binding 绑到指定 principal。"""

    binding_id: str
    principal_id: str


class IdentityRevokeIn(BaseModel):
    """撤销一个 binding（之后同一账号重新入站会新建 binding 与 principal）。"""

    binding_id: str


class PresetIn(BaseModel):
    mode: str


class PersonaTuneIn(BaseModel):
    """人设微调入参：5–10 条他人消息 + 期望输出。"""

    messages: list[str] = Field(default_factory=list)
    expected: str = ""


class MemoryIn(BaseModel):
    """新增一条长期记忆。"""

    text: str
    user_id: str
    sender_name: str = ""
    chat_type: str = "private"
    group_id: str = ""


class MemoryUpdateIn(BaseModel):
    text: str


class InsightDeleteIn(BaseModel):
    text: str


class PluginConfigIn(BaseModel):
    """插件配置表单的提交：键值对（按插件 schema 校验）。"""

    values: dict[str, Any] = Field(default_factory=dict)


class StickerIn(BaseModel):
    """上传表情包：文件名 + base64 内容。"""

    filename: str = ""
    content_b64: str = ""


class StickerDeleteIn(BaseModel):
    file: str


class AdminsIn(BaseModel):
    """管理员名单入参：每项一个用户 id（OneBot 填 QQ 号，官方机器人填 openid）。"""

    users: list[str] = Field(default_factory=list)


def _normalize_admin_ids(users: list[str]) -> list[str]:
    """去空白、去空项、去重（保持原顺序）；其余合法性由配置校验负责。"""
    cleaned: list[str] = []
    for item in users:
        text = str(item).strip()
        if text and text not in cleaned:
            cleaned.append(text)
    return cleaned


class AlertsIn(BaseModel):
    """下线提醒配置（整体替换）；密码原样回传掩码即保留原值，清空表示清除。"""

    enabled: bool = False
    emails: list[str] = Field(default_factory=list)
    smtp_host: str = ""
    smtp_port: int = 465
    security: str = "ssl"
    smtp_user: str = ""
    smtp_password: str = ""
    from_addr: str = ""
    timeout: float = 15.0
    grace_seconds: float = 60.0


class AdapterIn(BaseModel):
    """添加 / 编辑一个平台接入实例（config 按该平台类型的字段表校验）。"""

    id: str = ""
    type: str = ""
    name: str = ""
    enabled: bool = True
    config: dict[str, Any] = Field(default_factory=dict)


class ProviderIn(BaseModel):
    """添加 / 编辑一个模型服务。"""

    id: str = ""
    preset: str = ""
    type: str = ""
    name: str = ""
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    models: list[str] = Field(default_factory=list)
    headers: dict[str, str] = Field(default_factory=dict)
    native_search: bool = False
    thinking_effort: str = ""
    activate: bool = False


class ProviderProbeIn(BaseModel):
    """拉取模型列表（表单里填了就能拉，不必先保存）。"""

    base_url: str
    api_key: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    id: str = ""  # 编辑已保存的服务时带上：表单里的密钥是掩码，用保存的密钥探测


class ProviderTestIn(ProviderProbeIn):
    model: str


class ProviderActiveIn(BaseModel):
    id: str


def _unique_id(base: str, taken: set[str]) -> str:
    """给新实例 / 新服务起一个不重复的 id：base、base-2、base-3 …"""
    if base not in taken:
        return base
    index = 2
    while f"{base}-{index}" in taken:
        index += 1
    return f"{base}-{index}"


class PluginUploadIn(BaseModel):
    """插件安装入参：二选一（上传 base64 / 直链 URL），confirm 表示已看过权限声明。

    install_token 是预览时拿到的缓存令牌：带上它就复用预览那份字节，不再重新下载。
    """

    filename: str = ""
    content_b64: str = ""
    url: str = ""
    confirm: bool = False
    install_token: str = ""


def _decode_upload(body: PluginUploadIn) -> tuple[str, bytes]:
    if not body.filename.strip() or not body.content_b64.strip():
        raise HTTPException(status_code=400, detail="缺少 filename 或 content_b64")
    try:
        data = base64.b64decode(body.content_b64, validate=True)
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=400, detail="content_b64 不是合法 base64"
        ) from exc
    return Path(body.filename).name, data


def _token_dependency(config: AppConfig):
    """构造鉴权依赖；token 为空时放行。每次请求读当前值，改了立即生效。"""

    async def check(request: Request) -> None:
        token = config.webui.token
        if not token:
            return
        supplied = request.headers.get("authorization", "")
        bearer = supplied[7:] if supplied.startswith("Bearer ") else ""
        # 按字节比：非 ASCII 的请求头会让 str 版的 compare_digest 抛 TypeError（500）
        expected = token.encode("utf-8")
        if secrets.compare_digest(
            bearer.encode("utf-8"), expected
        ) or secrets.compare_digest(
            request.headers.get("x-api-token", "").encode("utf-8"), expected
        ):
            return
        raise HTTPException(status_code=401, detail="未授权：缺少或错误的访问 token")

    return check


def _emotion_record(state: EmotionState) -> dict[str, Any]:
    return {"label": state.label, "intensity": state.intensity, "ts": time.time()}


def _reject_constant(name: str) -> Any:
    raise ValueError(f"配置里不允许 {name}")


def create_webui_app(
    agent: AgentCore,
    config: AppConfig,
    plugins: list[Plugin] | None = None,
    adapters: list[Any] | None = None,
    config_path: str | Path | None = None,
    plugin_manager: Any | None = None,
    adapter_supervisor: Any | None = None,
) -> FastAPI:
    """构建 WebUI API 应用。

    adapters 为活列表（配置热更后原地增删，状态读它）；adapter_supervisor 用来对
    「平台接入」页的增删改做即时对账（只在服务模式有）。
    """
    plugins = list(plugins or [])
    # 保留调用方给的列表引用：平台接入热更后原地增删，拷贝会让状态页永远显示未连接
    live_adapters = adapters if adapters is not None else []
    registry = (
        adapter_supervisor.registry
        if adapter_supervisor is not None
        else default_registry()
    )
    # 所有写配置的端点共用一把锁：读列表 → 校验 → 落盘之间有 await，并发请求会互相覆盖
    config_lock = asyncio.Lock()
    started = time.monotonic()
    app = FastAPI(
        title="EDream WebUI API", docs_url=None, redoc_url=None, openapi_url=None
    )
    auth = _token_dependency(config)
    log_handler = RingLogHandler()
    edream_logger = logging.getLogger("edream")
    edream_logger.addHandler(log_handler)
    if not edream_logger.level or edream_logger.level > logging.INFO:
        edream_logger.setLevel(logging.INFO)
    emotion_history: deque[dict[str, Any]] = deque(maxlen=_EMOTION_HISTORY_SIZE)
    agent.decision_engine.emotion_sink = lambda state: emotion_history.append(
        _emotion_record(state)
    )

    # console 平台投递通道：按事件 id 收集本次 /api/chat 实际送达的回复
    console_waiters: dict[str, list[str]] = {}

    async def _console_capture(event: Any, reply: str) -> None:
        buffer = console_waiters.get(event.event_id)
        if buffer is not None:
            buffer.append(reply)

    if "console" not in getattr(agent, "_reply_handlers", {}):
        agent.register_reply_handler("console", _console_capture)

    # 插件预览缓存：token -> (data, filename, 过期时间)
    preview_cache: OrderedDict[str, tuple[bytes, str, float]] = OrderedDict()

    def _cache_preview(data: bytes, filename: str) -> str:
        token = secrets.token_urlsafe(16)
        now = time.monotonic()
        for key, (_d, _f, expires) in list(preview_cache.items()):
            if expires <= now:
                preview_cache.pop(key, None)
        preview_cache[token] = (data, filename, now + _PREVIEW_TTL_SECONDS)
        while len(preview_cache) > _PREVIEW_CACHE_SIZE:
            preview_cache.popitem(last=False)
        return token

    def _take_preview(token: str) -> tuple[bytes, str] | None:
        entry = preview_cache.pop(token, None)
        if entry is None:
            return None
        data, filename, expires = entry
        return (data, filename) if expires > time.monotonic() else None

    @app.middleware("http")
    async def guard_request(request: Request, call_next: Any) -> Any:
        """请求守卫：Host 白名单 → 写操作同源 → 请求体上限。

        配了 token 时不限制 Host：反向代理 / 域名访问靠鉴权把关（跨站页面拿不到
        token，所有接口都是 401）；没配 token 时必须是回环 / IP / 配置的监听地址。
        """
        host = request.headers.get("host", "")
        if not config.webui.token and not _host_allowed(host, config.webui.host):
            return JSONResponse({"detail": "非法 Host 头"}, status_code=400)
        if request.method not in _SAFE_METHODS:
            origin = (
                request.headers.get("origin") or request.headers.get("referer") or ""
            )
            if origin and not _same_origin(origin, host):
                return JSONResponse({"detail": "跨站请求被拒绝"}, status_code=403)
            length = request.headers.get("content-length")
            if length:
                try:
                    if int(length) > MAX_BODY_BYTES:
                        return JSONResponse(
                            {
                                "detail": f"请求体超过 {MAX_BODY_BYTES // 1024 // 1024}MB 上限"
                            },
                            status_code=413,
                        )
                except ValueError:
                    return JSONResponse(
                        {"detail": "Content-Length 非法"}, status_code=400
                    )
        return await call_next(request)

    def adapter_states() -> list[dict[str, Any]]:
        if adapter_supervisor is None:
            return [
                {
                    "id": type(a).__name__,
                    "type": "",
                    "name": type(a).__name__,
                    "enabled": True,
                    "connected": bool(getattr(a, "running", False)),
                }
                for a in live_adapters
            ]
        return [
            {
                "id": state.id,
                "type": state.type,
                "name": state.name,
                "enabled": state.enabled,
                # 可连接 ≠ 在跑：断线重连中的接入 running 为真但没连上平台
                "connected": state.connected,
                "error": state.error,
            }
            for state in adapter_supervisor.states()
        ]

    @app.get("/api/status", dependencies=[Depends(auth)])
    async def status() -> dict[str, Any]:
        return {
            # 启动器就绪探测靠这个字段确认「6185 上跑的是自己」
            "service": "edream",
            "version": __version__,
            "uptime_s": int(time.monotonic() - started),
            "heartbeat_interval": config.core.heartbeat_interval,
            "queue_len": len(agent.queue),
            "persona_name": agent.persona_name,
            "adapters": adapter_states(),
        }

    @app.get("/api/dashboard", dependencies=[Depends(auth)])
    async def dashboard() -> dict[str, Any]:
        memory = agent.memory
        return {
            "attention_queue": [event.describe() for event in agent.queue.snapshot()],
            "recent_emotions": list(emotion_history),
            "memory": {
                "total_count": memory.count() if memory is not None else 0,
                "recent_count": memory.recent_count(seconds=86400)
                if memory is not None
                else 0,
            },
            "persona_prompt": agent.persona_prompt,
        }

    @app.get("/api/config", dependencies=[Depends(auth)])
    async def get_config() -> dict[str, Any]:
        """全量配置；密钥字段回掩码（前端原样提交掩码即保留原值）。"""
        return _mask_secrets(dataclasses.asdict(config), registry)

    @app.put("/api/config", dependencies=[Depends(auth)])
    async def put_config(request: Request) -> dict[str, Any]:
        """配置写入：校验 -> 热更运行时对象 -> 落盘 -> 同步 agent 组件。

        契约（M4）：{"saved": bool, "reloaded": [热更字段], "restart_required": [需重启字段]}。
        GET 响应保持全量配置原样，仅 PUT 响应扩展为此结构。
        """
        raw = await request.body()
        if len(raw) > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="请求体过大")
        try:
            # parse_constant：拒绝 NaN / Infinity（Python 的 json 默认会接受，
            # 写进配置后心跳会 sleep(inf) 永久挂起）
            body = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"请求体不是合法 JSON: {exc}")
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="配置必须是 JSON 对象")
        async with config_lock:
            patch = _restore_masked(body, dataclasses.asdict(config), registry)
            _validate_instances(patch.get("adapters"), registry)
            current_mode = config.preset.mode
            requested_mode: str | None = None
            preset_section = patch.get("preset")
            if isinstance(preset_section, dict):
                candidate = preset_section.get("mode")
                if isinstance(candidate, str) and candidate != current_mode:
                    if candidate not in PRESET_KEYS:
                        raise HTTPException(
                            status_code=400, detail=f"未知预设 {candidate!r}"
                        )
                    requested_mode = candidate
            try:
                result = config.apply_runtime_patch(patch)
                preset_changed: list[str] = []
                if requested_mode is not None:
                    # 改预设等于切换预设：该模式的共管字段一并覆盖，优先于本次请求里的手改值
                    result, preset_changed = apply_preset(config, requested_mode)
            except (ValueError, TypeError, AttributeError) as exc:
                raise HTTPException(status_code=400, detail=f"配置校验失败: {exc}")
            if result.reloaded:
                agent.sync_runtime_config(result.reloaded)
            saved = save_config_file(
                result.saved_config, resolve_config_path(config_path)
            )
        response: dict[str, Any] = {
            "saved": saved,
            "reloaded": result.reloaded,
            "restart_required": result.restart_required,
        }
        if requested_mode is not None:
            response["preset"] = {"mode": requested_mode, "changed": preset_changed}
        return response

    @app.post("/api/tts/preview", dependencies=[Depends(auth)])
    async def tts_preview() -> dict[str, Any]:
        """用当前 tts 配置合成一句测试语音（面板「试听语音」用，返回 base64）。"""
        import base64

        from edream.tts import TtsClient, TtsError, mime_for

        client = TtsClient(config.tts)
        try:
            try:
                audio, fmt = await client.synthesize(
                    "你好，我是忆梦，这是一段试听语音。"
                )
            except TtsError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            except Exception as exc:  # noqa: BLE001 — 合成失败返回 400 给面板提示
                raise HTTPException(
                    status_code=400, detail=f"语音合成失败（{type(exc).__name__}）"
                )
        finally:
            await client.close()
        return {
            "format": fmt,
            "mime": mime_for(fmt),
            "audio_b64": base64.b64encode(audio).decode("ascii"),
            "bytes": len(audio),
        }

    @app.post("/api/persona/reset", dependencies=[Depends(auth)])
    async def persona_reset() -> dict[str, Any]:
        """恢复出厂默认人设：热更 + 落盘 + 同步人格库（否则重启会被旧进化记录覆盖）。"""
        async with config_lock:
            try:
                result = config.apply_runtime_patch(
                    {"persona": {"prompt": DEFAULT_PERSONA_PROMPT}}
                )
            except (ValueError, TypeError, AttributeError) as exc:
                raise HTTPException(status_code=400, detail=f"恢复默认人设失败: {exc}")
            if result.reloaded:
                agent.sync_runtime_config(result.reloaded)
            saved = save_config_file(
                result.saved_config, resolve_config_path(config_path)
            )
        return {
            "saved": saved,
            "reloaded": result.reloaded,
            "restart_required": result.restart_required,
            "persona": {"name": config.persona.name, "prompt": config.persona.prompt},
        }

    @app.post("/api/persona/tune", dependencies=[Depends(auth)])
    async def persona_tune(body: PersonaTuneIn) -> dict[str, Any]:
        """人设微调：5–10 条他人消息 + 期望输出 → 生成人设补充建议，可选直接应用。"""
        from edream.memory.persona_tune import tune_persona

        llm = agent._llm
        try:
            result = await tune_persona(
                llm, config.persona.prompt, list(body.messages), body.expected
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        response: dict[str, Any] = {
            "suggestion": result.suggestion,
            "persona_prompt": result.persona_prompt,
            "applied": False,
            "saved": False,
        }
        if result.persona_prompt:
            async with config_lock:
                try:
                    patch = config.apply_runtime_patch(
                        {"persona": {"prompt": result.persona_prompt}}
                    )
                except (ValueError, TypeError, AttributeError) as exc:
                    raise HTTPException(
                        status_code=400, detail=f"应用人设微调失败: {exc}"
                    )
                if patch.reloaded:
                    agent.sync_runtime_config(patch.reloaded)
                response["saved"] = save_config_file(
                    patch.saved_config, resolve_config_path(config_path)
                )
                response["applied"] = True
        return response

    @app.get("/api/presets", dependencies=[Depends(auth)])
    async def presets_get() -> dict[str, Any]:
        """三种预设的说明 + 当前模式 + 每个共管字段是否与预设一致。"""
        return preset_status(config)

    @app.post("/api/presets", dependencies=[Depends(auth)])
    async def presets_apply(body: PresetIn) -> dict[str, Any]:
        """切换预设：覆盖该模式的全部共管字段并落盘。"""
        async with config_lock:
            try:
                result, changed = apply_preset(config, body.mode)
            except (ValueError, TypeError) as exc:
                raise HTTPException(status_code=400, detail=f"预设切换失败: {exc}")
            if result.reloaded:
                agent.sync_runtime_config(result.reloaded)
            saved = save_config_file(
                result.saved_config, resolve_config_path(config_path)
            )
        return {
            "mode": body.mode,
            "saved": saved,
            "changed": changed,
            "reloaded": result.reloaded,
            "restart_required": result.restart_required,
        }

    @app.get("/api/admins", dependencies=[Depends(auth)])
    async def admins_get() -> dict[str, Any]:
        """当前管理员名单；控制台（面板对话 / CLI）始终是管理员，不用配置。"""
        return {
            "users": list(config.admin.users),
            "console_is_admin": True,
            "commands": ["admin", "reload", "preset", "reset"],
        }

    @app.put("/api/admins", dependencies=[Depends(auth)])
    async def admins_put(body: AdminsIn) -> dict[str, Any]:
        """整体替换管理员名单：校验 -> 热更 -> 落盘。"""
        users = _normalize_admin_ids(body.users)
        async with config_lock:
            try:
                result = config.apply_runtime_patch({"admin": {"users": users}})
            except (ValueError, TypeError, AttributeError) as exc:
                raise HTTPException(
                    status_code=400, detail=f"管理员名单校验失败: {exc}"
                )
            saved = save_config_file(
                result.saved_config, resolve_config_path(config_path)
            )
        return {"users": list(config.admin.users), "saved": saved}

    # ---------- 下线提醒（0.5.0）：平台掉线时给管理员发邮件 ----------

    def _alerts_view() -> dict[str, Any]:
        data = dataclasses.asdict(config.alerts)
        if data["smtp_password"]:
            data["smtp_password"] = SECRET_MASK
        return data

    @app.get("/api/alerts", dependencies=[Depends(auth)])
    async def alerts_get() -> dict[str, Any]:
        """当前下线提醒配置（发信密码回掩码）。"""
        return _alerts_view()

    @app.put("/api/alerts", dependencies=[Depends(auth)])
    async def alerts_put(body: AlertsIn) -> dict[str, Any]:
        """整体替换下线提醒配置：校验 -> 热更 -> 落盘（保存后立即生效，不用重启）。"""
        patch = body.model_dump()
        patch["emails"] = _normalize_admin_ids(body.emails)
        if patch["smtp_password"] == SECRET_MASK:
            patch["smtp_password"] = config.alerts.smtp_password
        async with config_lock:
            try:
                result = config.apply_runtime_patch({"alerts": patch})
            except (ValueError, TypeError, AttributeError) as exc:
                raise HTTPException(
                    status_code=400, detail=f"下线提醒配置校验失败: {exc}"
                )
            saved = save_config_file(
                result.saved_config, resolve_config_path(config_path)
            )
        return {"saved": saved, "alerts": _alerts_view()}

    @app.post("/api/alerts/test", dependencies=[Depends(auth)])
    async def alerts_test() -> dict[str, Any]:
        """按已保存的配置发一封测试邮件；连通与否都返回 200，看 ok 字段。"""
        if not config.alerts.enabled:
            raise HTTPException(
                status_code=400, detail="请先启用下线提醒并保存发信配置"
            )
        try:
            await send_mail_async(config.alerts, build_test_email(config.alerts))
        except MailError as exc:
            return {"ok": False, "detail": str(exc)}
        return {
            "ok": True,
            "detail": f"测试邮件已发送到 {len(config.alerts.emails)} 个邮箱",
        }

    # ---------- 平台接入（0.4.6）：添加式实例，增删改即时生效 ----------

    def _supervisor() -> Any:
        if adapter_supervisor is None:
            raise HTTPException(
                status_code=404, detail="平台接入未托管（仅 edream start 服务模式可用）"
            )
        return adapter_supervisor

    def _adapter_view(state: Any) -> dict[str, Any]:
        spec = registry.get(state.type)
        masked = dict(state.config)
        for name in _instance_secrets(registry, state.type, masked):
            if masked.get(name):
                masked[name] = SECRET_MASK
        return {
            **dataclasses.asdict(state),
            "config": masked,
            "type_label": spec.label if spec is not None else state.type,
            "risk": spec.risk if spec is not None else "",
        }

    def _instance_view(supervisor: Any, instance_id: str) -> dict[str, Any]:
        for state in supervisor.states():
            if state.id == instance_id:
                return _adapter_view(state)
        raise HTTPException(status_code=404, detail=f"平台实例 {instance_id} 不存在")

    def _save_instances(instances: list[AdapterInstanceConfig]) -> bool:
        patch = {
            "adapters": {"instances": [dataclasses.asdict(item) for item in instances]}
        }
        try:
            result = config.apply_runtime_patch(patch)
        except (ValueError, TypeError, AttributeError) as exc:
            raise HTTPException(status_code=400, detail=f"平台实例校验失败: {exc}")
        return save_config_file(result.saved_config, resolve_config_path(config_path))

    @app.get("/api/adapters", dependencies=[Depends(auth)])
    async def adapters_get() -> dict[str, Any]:
        """可添加的平台类型 + 全部实例的运行状态（密钥回掩码）。"""
        instances = (
            adapter_supervisor.states() if adapter_supervisor is not None else []
        )
        return {
            "types": [spec.to_dict() for spec in registry.types()],
            "instances": [_adapter_view(state) for state in instances],
        }

    @app.post("/api/adapters", dependencies=[Depends(auth)])
    async def adapters_add(body: AdapterIn) -> dict[str, Any]:
        """添加一个平台实例：按类型字段表校验 -> 落盘 -> 立即启动。"""
        supervisor = _supervisor()
        spec = registry.get(body.type)
        if spec is None:
            raise HTTPException(status_code=400, detail=f"未知的平台类型: {body.type}")
        try:
            cleaned = spec.validate_config(body.config)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        taken = {item.id for item in config.adapters.instances}
        instance_id = body.id.strip() or _unique_id(body.type, taken)
        if instance_id in taken:
            raise HTTPException(
                status_code=400, detail=f"平台实例 id {instance_id} 已存在"
            )
        instance = AdapterInstanceConfig(
            id=instance_id,
            type=body.type,
            name=body.name.strip() or spec.label,
            enabled=body.enabled,
            config=cleaned,
        )
        async with config_lock:
            saved = _save_instances([*config.adapters.instances, instance])
            await supervisor.apply()
        return {"saved": saved, "instance": _instance_view(supervisor, instance_id)}

    @app.put("/api/adapters/{instance_id}", dependencies=[Depends(auth)])
    async def adapters_update(instance_id: str, body: AdapterIn) -> dict[str, Any]:
        """编辑平台实例（参数变了会重建；停用即停掉）。"""
        supervisor = _supervisor()
        existing = config.adapters.find(instance_id)
        if existing is None:
            raise HTTPException(
                status_code=404, detail=f"平台实例 {instance_id} 不存在"
            )
        spec = registry.get(existing.type)
        if spec is None:
            raise HTTPException(
                status_code=400, detail=f"平台类型 {existing.type} 不可用，无法编辑"
            )
        raw = dict(body.config)
        for name in spec.secret_fields():
            if raw.get(name) == SECRET_MASK:
                raw[name] = existing.config.get(name, "")
        try:
            cleaned = spec.validate_config(raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        updated = AdapterInstanceConfig(
            id=instance_id,
            type=existing.type,
            name=body.name.strip() or existing.name,
            enabled=body.enabled,
            config=cleaned,
        )
        async with config_lock:
            saved = _save_instances(
                [
                    updated if item.id == instance_id else item
                    for item in config.adapters.instances
                ]
            )
            await supervisor.apply()
        return {"saved": saved, "instance": _instance_view(supervisor, instance_id)}

    @app.delete("/api/adapters/{instance_id}", dependencies=[Depends(auth)])
    async def adapters_delete(instance_id: str) -> dict[str, Any]:
        supervisor = _supervisor()
        if config.adapters.find(instance_id) is None:
            raise HTTPException(
                status_code=404, detail=f"平台实例 {instance_id} 不存在"
            )
        async with config_lock:
            saved = _save_instances(
                [item for item in config.adapters.instances if item.id != instance_id]
            )
            await supervisor.apply()
        return {"status": "ok", "saved": saved}

    @app.post("/api/adapters/{instance_id}/restart", dependencies=[Depends(auth)])
    async def adapters_restart(instance_id: str) -> dict[str, Any]:
        """手动重试 / 重启：即使配置没变也重建一次。"""
        supervisor = _supervisor()
        if config.adapters.find(instance_id) is None:
            raise HTTPException(
                status_code=404, detail=f"平台实例 {instance_id} 不存在"
            )
        await supervisor.apply(force={instance_id})
        return {"instance": _instance_view(supervisor, instance_id)}

    # ---------- 模型服务（0.4.6）：添加式，填完即可拉模型、测试、切换 ----------

    def _provider_view(provider: ProviderConfig, active_id: str) -> dict[str, Any]:
        headers = dict(provider.headers)
        for key in _secret_header_keys(headers):
            if headers[key]:
                headers[key] = SECRET_MASK  # 自定义头里的密钥同样不能明文回显
        return {
            "id": provider.id,
            "type": provider.type,
            "name": provider.name or provider.id,
            "base_url": provider.base_url,
            "api_key": SECRET_MASK if provider.api_key else "",
            "model": provider.model,
            "models": list(provider.models),
            "headers": headers,
            "native_search": bool(getattr(provider, "native_search", False)),
            "thinking_effort": str(getattr(provider, "thinking_effort", "") or ""),
            "active": provider.id == active_id,
        }

    def _providers_payload() -> dict[str, Any]:
        current = config.llm.active_provider()
        return {
            "presets": [preset.to_dict() for preset in PROVIDER_PRESETS],
            "types": ["openai_compat", "mock"],
            "active": current.id,
            "legacy": not config.llm.providers,
            "providers": [
                _provider_view(item, current.id) for item in config.llm.providers
            ],
            "params": {
                "temperature": config.llm.temperature,
                "max_tokens": config.llm.max_tokens,
                "timeout": config.llm.timeout,
                "thinking_effort": config.llm.thinking_effort,
                "thinking_effort_custom": config.llm.thinking_effort_custom,
            },
        }

    async def _check_provider(provider: ProviderConfig) -> None:
        """校验服务配置并试构建一次；只为校验而建的连接立刻关掉。"""
        if provider.type == "openai_compat" and not provider.model.strip():
            raise HTTPException(
                status_code=400,
                detail="模型服务配置不合法: OpenAI 兼容服务必须填写模型名称",
            )
        try:
            provider.validate()
            built = build_provider(config.llm, provider)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=f"模型服务配置不合法: {exc}")
        try:
            await built.close()
        except Exception:
            logging.getLogger("edream.webui").warning(
                "关闭校验用的模型服务连接失败", exc_info=True
            )

    async def _reload_llm() -> str:
        """热切换到当前服务；失败时配置已落盘，返回一句警告给界面（路由器保持原服务不动）。"""
        try:
            await agent.reload_llm()
        except Exception as exc:
            logging.getLogger("edream.webui").warning(
                "模型服务热切换失败", exc_info=True
            )
            return f"模型服务已保存，但切换失败：{exc}"
        return ""

    @staticmethod
    def _probe_base_url(raw: str) -> str:
        url = raw.strip()
        if not url.lower().startswith(("http://", "https://")):
            raise HTTPException(
                status_code=400, detail="接口地址必须以 http:// 或 https:// 开头"
            )
        return url

    def _resolve_form(
        body: ProviderIn, existing: ProviderConfig | None = None
    ) -> tuple[str, str, dict[str, str]]:
        """表单 → (type, base_url, headers)：选了预设就以预设为准，没填的用预设补齐。"""
        preset = preset_by_key(body.preset.strip())
        if preset is not None:
            return (
                preset.type,
                body.base_url.strip() or preset.base_url,
                {**preset.headers, **body.headers},
            )
        fallback = existing.type if existing is not None else "openai_compat"
        return body.type or fallback, body.base_url.strip(), dict(body.headers)

    def _save_providers(providers: list[ProviderConfig], active: str) -> bool:
        ids = {item.id for item in providers}
        if (
            not config.llm.providers
            and providers
            and config.llm.provider != "mock"
            and LEGACY_PROVIDER_ID not in ids
        ):
            # 第一次写服务列表：旧 [llm] 里的接口地址与密钥先迁成一个条目。
            # 不迁的话，新服务一成为当前服务，旧字段就被它覆盖，整份写盘后旧密钥找不回来。
            providers = [
                ProviderConfig(
                    id=LEGACY_PROVIDER_ID,
                    type=config.llm.provider,
                    name="旧配置",
                    base_url=config.llm.base_url,
                    api_key=config.llm.api_key,
                    model=config.llm.model,
                ),
                *providers,
            ]
            ids.add(LEGACY_PROVIDER_ID)
        if not active or active not in ids:
            active = (
                LEGACY_PROVIDER_ID if LEGACY_PROVIDER_ID in ids else providers[0].id
            )
        patch = {
            "llm": {
                "providers": [dataclasses.asdict(item) for item in providers],
                "active": active,
            }
        }
        try:
            result = config.apply_runtime_patch(patch)
        except (ValueError, TypeError, AttributeError) as exc:
            raise HTTPException(status_code=400, detail=f"模型服务校验失败: {exc}")
        return save_config_file(result.saved_config, resolve_config_path(config_path))

    def _probe_key(body: ProviderProbeIn) -> str:
        """表单里的密钥还是掩码（编辑已保存的服务）时，用保存的密钥。"""
        if body.api_key != SECRET_MASK:
            return body.api_key
        provider = next(
            (item for item in config.llm.providers if item.id == body.id), None
        )
        return provider.api_key if provider is not None else ""

    @app.get("/api/providers/deepseek-status", dependencies=[Depends(auth)])
    async def providers_deepseek_status() -> dict[str, Any]:
        """DeepSeek 当前时段（高峰 / 空闲）与账户余额；其它服务只返回 is_deepseek=False。"""
        from edream.llm.deepseek_status import (
            fetch_balance,
            is_deepseek_base,
            peak_state,
        )

        current = config.llm.active_provider()
        state = peak_state()
        result: dict[str, Any] = {
            "is_deepseek": is_deepseek_base(current.base_url),
            "peak": state.peak,
            "label": state.label,
            "window": state.window,
            "balance": None,
            "error": "",
        }
        if result["is_deepseek"] and current.api_key:
            try:
                result["balance"] = await fetch_balance(
                    current.base_url, current.api_key
                )
            except ValueError as exc:
                result["error"] = str(exc)
            except Exception as exc:  # noqa: BLE001 — 查询失败不让接口 500
                logging.getLogger("edream.webui").warning(
                    "DeepSeek 余额查询失败: %s", type(exc).__name__
                )
                result["error"] = (
                    str(exc) if str(exc).startswith("余额查询失败") else "余额查询失败"
                )
        return result

    @app.get("/api/providers", dependencies=[Depends(auth)])
    async def providers_get() -> dict[str, Any]:
        """内置预设 + 已添加的模型服务 + 当前服务（密钥回掩码）。"""
        return _providers_payload()

    @app.post("/api/providers/probe", dependencies=[Depends(auth)])
    async def providers_probe(body: ProviderProbeIn) -> dict[str, Any]:
        """按表单里填的地址与密钥拉取模型列表（不必先保存）。"""
        base_url = _probe_base_url(body.base_url)
        try:
            models = await fetch_models(
                base_url, _probe_key(body), headers=body.headers
            )
        except ProbeError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"models": models}

    @app.post("/api/providers/test", dependencies=[Depends(auth)])
    async def providers_test(body: ProviderTestIn) -> dict[str, Any]:
        """发一条最小聊天请求验证「真的能用」；连通与否都返回 200，看 ok 字段。"""
        base_url = _probe_base_url(body.base_url)
        if not body.model.strip():
            raise HTTPException(status_code=400, detail="接口地址与模型名都要填")
        result = await test_chat(
            base_url, _probe_key(body), body.model.strip(), headers=body.headers
        )
        return dataclasses.asdict(result)

    @app.post("/api/providers", dependencies=[Depends(auth)])
    async def providers_add(body: ProviderIn) -> dict[str, Any]:
        provider_type, base_url, headers = _resolve_form(body)
        for key in _secret_header_keys(headers):
            if headers[key] == SECRET_MASK:
                headers.pop(key)  # 新服务没有原值可保留：掩码当作用户没填
        async with config_lock:
            taken = {item.id for item in config.llm.providers}
            base_id = (
                body.id.strip()
                or body.preset.strip()
                or ("mock" if provider_type == "mock" else "llm")
            )
            provider_id = base_id if base_id not in taken else ""
            if not provider_id:
                raise HTTPException(
                    status_code=400, detail=f"模型服务 id {base_id} 已存在"
                )
            provider = ProviderConfig(
                id=provider_id,
                type=provider_type,
                name=body.name.strip() or provider_id,
                base_url=base_url,
                # 新服务没有原值可保留：掩码当作用户没填，不能把 "********" 当密钥存下
                api_key="" if body.api_key == SECRET_MASK else body.api_key,
                model=body.model.strip(),
                models=[item.strip() for item in body.models if item.strip()],
                headers=headers,
                native_search=body.native_search,
                thinking_effort=body.thinking_effort.strip(),
            )
            await _check_provider(provider)
            providers = [*config.llm.providers, provider]
            # 不勾「立即使用」时保持原当前服务；还没有服务列表时由 _save_providers 决定
            # （旧配置有凭据就先把旧配置留作当前服务）
            saved = _save_providers(
                providers, provider.id if body.activate else config.llm.active
            )
            warning = await _reload_llm() if config.llm.active == provider.id else ""
        return {
            "saved": saved,
            **({"warning": warning} if warning else {}),
            **_providers_payload(),
        }

    @app.put("/api/providers/{provider_id}", dependencies=[Depends(auth)])
    async def providers_update(provider_id: str, body: ProviderIn) -> dict[str, Any]:
        existing = next(
            (item for item in config.llm.providers if item.id == provider_id), None
        )
        if existing is None:
            raise HTTPException(
                status_code=404, detail=f"模型服务 {provider_id} 不存在"
            )
        api_key = existing.api_key if body.api_key == SECRET_MASK else body.api_key
        provider_type, base_url, headers = _resolve_form(body, existing)
        for key in _secret_header_keys(headers):
            if headers[key] == SECRET_MASK:
                headers[key] = existing.headers.get(key, "")  # 掩码原样提交 = 保留
        updated = ProviderConfig(
            id=provider_id,
            type=provider_type,
            name=body.name.strip() or existing.name,
            base_url=base_url,
            api_key=api_key,
            model=body.model.strip(),
            models=[item.strip() for item in body.models if item.strip()]
            or list(existing.models),
            headers=headers,
            native_search=body.native_search,
            thinking_effort=body.thinking_effort.strip(),
        )
        async with config_lock:
            await _check_provider(updated)
            providers = [
                updated if item.id == provider_id else item
                for item in config.llm.providers
            ]
            active = provider_id if body.activate else config.llm.active
            saved = _save_providers(providers, active)
            warning = await _reload_llm() if config.llm.active == provider_id else ""
        return {
            "saved": saved,
            **({"warning": warning} if warning else {}),
            **_providers_payload(),
        }

    @app.delete("/api/providers/{provider_id}", dependencies=[Depends(auth)])
    async def providers_delete(provider_id: str) -> dict[str, Any]:
        if not any(item.id == provider_id for item in config.llm.providers):
            raise HTTPException(
                status_code=404, detail=f"模型服务 {provider_id} 不存在"
            )
        if config.llm.active == provider_id:
            raise HTTPException(
                status_code=400,
                detail="当前正在使用的模型服务不能删除，请先切换到其它服务",
            )
        async with config_lock:
            saved = _save_providers(
                [item for item in config.llm.providers if item.id != provider_id],
                config.llm.active,
            )
        return {"saved": saved, **_providers_payload()}

    @app.post("/api/providers/active", dependencies=[Depends(auth)])
    async def providers_activate(body: ProviderActiveIn) -> dict[str, Any]:
        """切换当前模型服务：即时生效，不用重启。"""
        provider = next(
            (item for item in config.llm.providers if item.id == body.id), None
        )
        if provider is None:
            raise HTTPException(status_code=404, detail=f"模型服务 {body.id} 不存在")
        async with config_lock:
            await _check_provider(provider)
            saved = _save_providers(list(config.llm.providers), provider.id)
            warning = await _reload_llm()
        return {
            "saved": saved,
            **({"warning": warning} if warning else {}),
            **_providers_payload(),
        }

    @app.get("/api/logs", dependencies=[Depends(auth)])
    async def logs(
        tail: int = Query(200, ge=1, le=_LOG_BUFFER_SIZE),
    ) -> list[dict[str, Any]]:
        return log_handler.tail(tail)

    def _owner_key(user_id: str) -> str:
        """管理侧外部 user_id → 内部 principal（有 console 绑定时）；没有则原样返回。"""
        raw = str(user_id or "").strip()
        if not raw or agent.identity is None:
            return raw
        try:
            binding = agent.identity.find_active_binding("console", "", raw)
        except Exception:  # noqa: BLE001 — 身份查询失败按原值过滤
            return raw
        return binding.principal_id if binding is not None else raw

    def _group_key(group_id: str) -> str:
        """管理侧外部群号 → 内部空间键（有 console 群空间时）；没有则原样返回。"""
        raw = str(group_id or "").strip()
        if not raw or agent.identity is None:
            return raw
        try:
            space = agent.identity.get_or_create_space("console", "", raw)
        except Exception:  # noqa: BLE001 — 空间解析失败按原值
            return raw
        return str(space.space_id or "") or raw

    @app.get("/api/conversations", dependencies=[Depends(auth)])
    async def conversations(
        user_id: str = Query(
            "",
            description="按用户过滤（短期会话与长期记忆都只给这个用户）；留空返回全部",
        ),
        limit: int = Query(20, ge=1, le=200),
    ) -> dict[str, Any]:
        store = agent.conversation_store
        if user_id:
            key = agent._key_for(
                MessageEvent(platform="console", user_id=user_id, content="")
            )
            recent = store.get_history(key)[-limit:]
        else:
            recent = agent.history[-limit:]
        short_term = [{"role": m["role"], "content": m["content"]} for m in recent]
        long_term: list[dict[str, Any]] = []
        if agent.memory is not None:
            hits = agent.memory.recent(limit=limit, user_id=_owner_key(user_id) or None)
            long_term = [
                {
                    "text": hit.text,
                    "type": hit.metadata.get("type", ""),
                    "ts": hit.created_at,
                }
                for hit in reversed(hits)
            ]
        return {"short_term": short_term, "long_term": long_term}

    @app.get("/api/conversations/session", dependencies=[Depends(auth)])
    async def conversation_session(key: str = "", limit: int = 50) -> dict[str, Any]:
        if not key or not 1 <= limit <= 100:
            raise HTTPException(status_code=400, detail="会话键不存在或 limit 越界")
        store = agent.conversation_store
        if key not in store.keys():  # noqa: SIM118 — ConversationStore 不是可迭代字典
            raise HTTPException(status_code=400, detail="会话键不存在或 limit 越界")
        history = store.get_history(key)[-limit:]
        return {
            "key": key,
            "window": store.window_for(key),
            "short_term": [
                {"role": m["role"], "content": m["content"]} for m in history
            ],
        }

    # ---------- 长期记忆管理（阶段五） ----------

    def _memory_item(hit: Any) -> dict[str, Any]:
        metadata = hit.metadata or {}
        return {
            "id": hit.id,
            "text": hit.text,
            "user_id": hit.user_id,
            "sender_name": hit.sender_name or str(metadata.get("sender_name", "")),
            "chat_type": str(metadata.get("chat_type", "private")),
            "group_id": str(metadata.get("group_id", "")),
            "type": str(metadata.get("type", "")),
            "ts": hit.created_at,
            "score": round(float(hit.score), 4),
        }

    def _require_memory() -> Any:
        if not config.memory.enabled or agent.memory is None:
            raise HTTPException(status_code=400, detail="长期记忆未启用")
        return agent.memory

    @app.get("/api/memories", dependencies=[Depends(auth)])
    async def memories_list(
        limit: int = 50,
        offset: int = 0,
        user_id: str = "",
        q: str = "",
        search: bool = False,
    ) -> dict[str, Any]:
        """列出 / 搜索长期记忆：q 非空走向量搜索（全库），否则按时间倒序列表。"""
        if not 1 <= limit <= 200 or offset < 0:
            raise HTTPException(status_code=400, detail="limit 或 offset 越界")
        memory = agent.memory
        if memory is None:
            return {"items": [], "total": 0, "version": 0, "insights": []}
        query = q.strip()
        user_key = _owner_key(user_id) or None
        if query:
            if search:
                hits = await memory.search_admin(query, top_k=limit)
            else:
                hits = [
                    hit
                    for hit in memory.list(limit=200, offset=0, user_id=user_key)
                    if query in hit.text
                ][:limit]
        else:
            hits = memory.list(limit=limit, offset=offset, user_id=user_key)
        return {
            "items": [_memory_item(hit) for hit in hits],
            "total": memory.count(user_key),
            "version": memory.version(),
            "insights": memory.list_insights(),
        }

    @app.post("/api/memories", dependencies=[Depends(auth)])
    async def memories_add(body: MemoryIn) -> dict[str, Any]:
        """手动新增一条记忆（写库 + 嵌入 + 版本号 +1）。"""
        memory = _require_memory()
        text = body.text.strip()
        user_id = body.user_id.strip()
        if not text:
            raise HTTPException(status_code=400, detail="记忆文本不能为空")
        if not user_id:
            raise HTTPException(status_code=400, detail="user_id 不能为空")
        if len(text) > _MAX_CHAT_CHARS * 2:
            raise HTTPException(status_code=400, detail="记忆文本过长")
        chat_type = (
            body.chat_type if body.chat_type in ("private", "group") else "private"
        )
        group_id = body.group_id.strip() if chat_type == "group" else ""
        owner = _owner_key(user_id)
        if chat_type == "group" and group_id:
            group_id = _group_key(group_id)
        metadata = {
            "user_id": owner,
            "sender_name": body.sender_name.strip(),
            "chat_type": chat_type,
            "group_id": group_id,
            "type": "user_message",
        }
        from edream.memory.store import MemoryDimensionError

        try:
            memory_id = await memory.add(text, user_id=owner, metadata=metadata)
        except (ValueError, MemoryDimensionError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        hit = memory.get(memory_id)
        return {"item": _memory_item(hit) if hit else None, "version": memory.version()}

    @app.post("/api/memories/reflect", dependencies=[Depends(auth)])
    async def memories_reflect() -> dict[str, Any]:
        """立即执行一次反思（蒸馏画像 / 人格建议 / 沉淀要点）。"""
        try:
            result = await agent.reflect_now()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {
            "insights": list(result.insights),
            "profile_updates": result.profile_updates,
            "persona_prompt": result.persona_prompt,
            "version": agent.memory.version() if agent.memory is not None else 0,
        }

    @app.delete("/api/memories/insights", dependencies=[Depends(auth)])
    async def insights_delete(body: InsightDeleteIn) -> dict[str, Any]:
        memory = _require_memory()
        text = body.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="要点文本不能为空")
        removed = memory.delete_insight(text)
        return {"deleted": removed, "version": memory.version()}

    @app.put("/api/memories/{memory_id}", dependencies=[Depends(auth)])
    async def memories_update(memory_id: str, body: MemoryUpdateIn) -> dict[str, Any]:
        """编辑记忆正文并重新嵌入。"""
        memory = _require_memory()
        text = body.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="记忆文本不能为空")
        from edream.memory.store import MemoryDimensionError

        try:
            hit = await memory.update(memory_id, text)
        except (ValueError, MemoryDimensionError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if hit is None:
            raise HTTPException(status_code=404, detail="记忆不存在")
        return {"item": _memory_item(hit), "version": memory.version()}

    @app.delete("/api/memories/{memory_id}", dependencies=[Depends(auth)])
    async def memories_delete(memory_id: str) -> dict[str, Any]:
        memory = _require_memory()
        removed = memory.delete(memory_id)
        if not removed:
            raise HTTPException(status_code=404, detail="记忆不存在")
        return {"deleted": True, "version": memory.version()}

    def social_store():
        from edream.memory.social import SocialStore

        if not config.webui.token:
            raise HTTPException(
                status_code=403, detail="查看和撤销记录需要配置 webui.token"
            )
        if agent.memory is None:
            raise HTTPException(status_code=400, detail="长期记忆未启用")
        return SocialStore(config.memory.db_path)

    @app.get("/api/social", dependencies=[Depends(auth)])
    async def social(space_id: str = "") -> dict[str, Any]:
        store = social_store()
        try:
            if not space_id:
                rows = store.db.execute(
                    "SELECT space_id, adapter_instance_id, external_space_id FROM chat_spaces "
                    "WHERE space_id IN (SELECT space_id FROM relations UNION "
                    "SELECT space_id FROM shared_experiences) ORDER BY adapter_instance_id"
                )
                return {"spaces": [dict(row) for row in rows]}
            return {
                "relations": store.list(space_id),
                "experiences": store.list_experiences(space_id),
            }
        finally:
            store.close()

    @app.delete("/api/social/{space_id}/{record_id}", dependencies=[Depends(auth)])
    async def revoke_social(space_id: str, record_id: str) -> dict[str, bool]:
        store = social_store()
        try:
            revoke = (
                store.revoke_experience
                if record_id.startswith("exp_")
                else store.revoke
            )
            if not revoke(space_id, record_id):
                raise HTTPException(status_code=404, detail="记录不存在或已撤销")
            return {"revoked": True}
        finally:
            store.close()

    @app.get("/api/sharing", dependencies=[Depends(auth)])
    async def sharing_list() -> dict[str, Any]:
        raise HTTPException(
            status_code=403,
            detail="分享授权请在私聊中使用 /share 指令管理；管理员令牌不能代表用户本人",
        )

    @app.post("/api/sharing", dependencies=[Depends(auth)])
    async def sharing_create() -> dict[str, Any]:
        raise HTTPException(
            status_code=403,
            detail="分享授权请在私聊中使用 /share 指令管理；管理员令牌不能代表用户本人",
        )

    @app.delete("/api/sharing/{grant_id}", dependencies=[Depends(auth)])
    async def sharing_revoke(grant_id: str) -> dict[str, bool]:
        raise HTTPException(
            status_code=403,
            detail="分享授权请在私聊中使用 /share 指令管理；管理员令牌不能代表用户本人",
        )

    @app.get("/api/relations", dependencies=[Depends(auth)])
    async def relations(limit: int = 20) -> dict[str, Any]:
        if not 1 <= limit <= 100:
            raise HTTPException(status_code=400, detail="limit 越界")
        engine = agent.relation_engine
        if engine is None or agent.profiles is None:
            return {"items": []}
        items: list[dict[str, Any]] = []
        for user_id in agent.profiles.all_user_ids(limit):
            state = engine.get(user_id)
            items.append(
                {
                    "user_id": user_id,
                    "affinity": state.affinity,
                    "trust": state.trust,
                    "score": state.score,
                    "tier": state.tier,
                    "tier_label": engine.tier_spec(user_id).label,
                    "last_scored_at": state.last_scored_at,
                }
            )
        return {"items": items}

    @app.get("/api/proactive", dependencies=[Depends(auth)])
    async def proactive_state(limit: int = 100) -> dict[str, Any]:
        if not 1 <= limit <= 100:
            raise HTTPException(status_code=400, detail="limit 越界")
        states = (
            agent.proactive.all_states(limit) if agent.proactive is not None else []
        )
        sessions: list[dict[str, Any]] = []
        for state in states:
            item = dataclasses.asdict(state)
            item.pop("last_proactive_attempt_at", None)
            sessions.append(item)
        return {
            "enabled": config.proactive.enabled,
            "check_interval_seconds": config.proactive.check_interval_seconds,
            "sessions": sessions,
        }

    @app.post("/api/relations/adjust", dependencies=[Depends(auth)])
    async def relations_adjust(body: RelationAdjustIn) -> dict[str, Any]:
        if not config.webui.token:
            raise HTTPException(status_code=403, detail="调试写入需要配置 webui.token")
        user_id = body.user_id.strip()
        if not user_id:
            raise HTTPException(status_code=400, detail="user_id 不能为空")
        key = _owner_key(user_id)
        if not body.reason.strip():
            raise HTTPException(status_code=400, detail="reason 不能为空")
        limit = config.relation.delta_limit
        if abs(body.affinity_delta) > limit or abs(body.trust_delta) > limit:
            raise HTTPException(status_code=400, detail=f"delta 不能超过 {limit}")
        engine = agent.relation_engine
        if engine is None:
            raise HTTPException(status_code=400, detail="关系系统未启用")
        state = engine.apply(
            key,
            ScoreDelta(
                body.affinity_delta, body.trust_delta, body.reason.strip(), "rule"
            ),
            time.time(),
        )
        return {
            "user_id": key,
            "affinity": state.affinity,
            "trust": state.trust,
            "score": state.score,
            "tier": state.tier,
        }

    def _require_identity() -> Any:
        """身份查看/绑定用：身份存储未构建时按需打开（与记忆库共用同一文件）。"""
        if agent.identity is None:
            raise HTTPException(
                status_code=400,
                detail="身份系统未启用（需开启 core.session_key_namespace）",
            )
        return agent.identity

    def _binding_item(binding: Any) -> dict[str, Any]:
        return {
            "binding_id": binding.binding_id,
            "principal_id": binding.principal_id,
            "platform": binding.platform,
            "adapter_instance_id": binding.adapter_instance_id,
            "platform_account_id": binding.platform_account_id,
            "status": binding.status,
            "verified": binding.verified_at is not None,
            "created_at": binding.created_at,
            "revoked_at": binding.revoked_at,
        }

    @app.get("/api/observations/status", dependencies=[Depends(auth)])
    async def observations_status() -> dict[str, Any]:
        """群被动观察只读状态：没开观察或未构建时返回全零快照，不改任何配置。"""
        observer = getattr(agent, "_observer", None)
        if observer is None:
            return {
                "enabled": False,
                "enabled_groups": [],
                "group_off": [],
                "observations": 0,
                "candidates_pending": 0,
                "candidates_accepted": 0,
                "candidates_rejected": 0,
            }
        snapshot = observer.status()
        snapshot["enabled"] = True
        return snapshot

    @app.get("/api/identities", dependencies=[Depends(auth)])
    async def identities_list(limit: int = 100, offset: int = 0) -> dict[str, Any]:
        """身份总览：principal 列表 + 每个 principal 名下的 binding（跨平台同账号不合并）。"""
        if not 1 <= limit <= 500:
            raise HTTPException(status_code=400, detail="limit 越界")
        if offset < 0:
            raise HTTPException(status_code=400, detail="offset 越界")
        identity = _require_identity()
        items: list[dict[str, Any]] = []
        for principal in identity.list_principals(limit, offset):
            items.append(
                {
                    "principal_id": principal.principal_id,
                    "principal_type": principal.principal_type,
                    "display_name": principal.display_name,
                    "status": principal.status,
                    "created_at": principal.created_at,
                    "bindings": [
                        _binding_item(binding)
                        for binding in identity.list_bindings(principal.principal_id)
                    ],
                }
            )
        return {"items": items}

    @app.post("/api/identities/bind", dependencies=[Depends(auth)])
    async def identities_bind(body: IdentityBindIn) -> dict[str, Any]:
        """人工确认：把一个 binding 绑到指定 principal（写操作，需 webui.token）。"""
        if not config.webui.token:
            raise HTTPException(status_code=403, detail="调试写入需要配置 webui.token")
        identity = _require_identity()
        binding_id = body.binding_id.strip()
        principal_id = body.principal_id.strip()
        if not binding_id:
            raise HTTPException(status_code=400, detail="binding_id 不能为空")
        if not principal_id:
            raise HTTPException(status_code=400, detail="principal_id 不能为空")
        try:
            binding = identity.bind(binding_id, principal_id, verified_by="webui")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"item": _binding_item(binding)}

    @app.post("/api/identities/revoke", dependencies=[Depends(auth)])
    async def identities_revoke(body: IdentityRevokeIn) -> dict[str, Any]:
        """撤销一个 binding（写操作，需 webui.token）。"""
        if not config.webui.token:
            raise HTTPException(status_code=403, detail="调试写入需要配置 webui.token")
        identity = _require_identity()
        binding_id = body.binding_id.strip()
        if not binding_id:
            raise HTTPException(status_code=400, detail="binding_id 不能为空")
        binding = identity.revoke(binding_id)
        if binding is None:
            raise HTTPException(status_code=404, detail="binding 不存在")
        return {"item": _binding_item(binding)}

    @app.post("/api/chat", dependencies=[Depends(auth)])
    async def chat(body: ChatIn) -> dict[str, Any]:
        """WebUI 对话：只处理这一条消息，不与心跳抢队列、不返回别的会话的回复。"""
        user_id = body.user_id.strip()
        message = body.message.strip()
        if not user_id:
            raise HTTPException(status_code=400, detail="user_id 不能为空")
        if len(user_id) > 128:
            raise HTTPException(status_code=400, detail="user_id 过长")
        if not message:
            raise HTTPException(status_code=400, detail="message 不能为空")
        if len(message) > _MAX_CHAT_CHARS:
            raise HTTPException(
                status_code=400, detail=f"消息超过 {_MAX_CHAT_CHARS} 字上限"
            )
        event = MessageEvent(platform="console", user_id=user_id, content=message)
        delivered: list[str] = []
        console_waiters[event.event_id] = delivered
        try:
            decision = await agent.run_for_event(event)
        finally:
            console_waiters.pop(event.event_id, None)
        messages = [
            text for text in delivered if isinstance(text, str) and text.strip()
        ]
        if not messages and decision.action == "reply" and decision.reply:
            # 出站通道被别的处理器接走时，至少把本轮决策的回复回显出来
            messages = [text for text in decision.messages() if text and text.strip()]
        return {"reply": "\n".join(messages), "messages": messages}

    def _live_plugins() -> list[Any]:
        """当前在跑的插件实例。

        启动时传进来的列表只是快照：插件被重载 / 禁用后记录里的实例已经换掉，
        继续用快照会调到一个已经关掉的旧实例（feed_video 的 httpx 客户端都已关闭）。
        """
        if plugin_manager is not None:
            return list(plugin_manager.legacy_plugins())
        return list(plugins)

    @app.get("/api/plugins", dependencies=[Depends(auth)])
    async def plugins_list() -> list[dict[str, Any]]:
        return [
            {
                "name": str(getattr(p, "name", "")),
                "enabled": bool(getattr(p, "enabled", True)),
                "description": str(getattr(p, "description", "")),
            }
            for p in _live_plugins()
        ]

    @app.post("/api/plugins/feed_video/trigger", dependencies=[Depends(auth)])
    async def feed_trigger(body: FeedTriggerIn) -> dict[str, Any]:
        if not body.user_id.strip():
            raise HTTPException(status_code=400, detail="user_id 不能为空")
        plugin = next(
            (p for p in _live_plugins() if getattr(p, "name", "") == "feed_video"), None
        )
        if plugin is None:
            raise HTTPException(status_code=404, detail="插件 feed_video 未启用")
        pushed = await plugin.feed(body.user_id, force=True)  # type: ignore[attr-defined]
        return {
            "pushed": [
                {"title": v.title, "bvid": v.bvid, "author": v.author, "desc": v.desc}
                for v in pushed
            ]
        }

    # ---------- 插件管理（0.2.0）：列表 / 预览权限 / 安装 / 启停 / 重载 / 卸载 ----------

    def _manager() -> Any:
        if plugin_manager is None:
            raise HTTPException(status_code=404, detail="插件系统未启用")
        return plugin_manager

    @app.get("/api/plugins/manage", dependencies=[Depends(auth)])
    async def plugins_manage() -> list[dict[str, Any]]:
        if plugin_manager is None:
            return []
        return plugin_manager.list_plugins()

    @app.post("/api/plugins/inspect", dependencies=[Depends(auth)])
    async def plugins_inspect(body: PluginUploadIn) -> dict[str, Any]:
        """安装前预览：只读清单与权限声明，不落盘。"""
        manager = _manager()
        try:
            if body.url.strip():
                manifest, data, filename = await manager.inspect_url(body.url.strip())
                return {
                    "manifest": manifest,
                    "filename": filename,
                    "install_token": _cache_preview(data, filename),
                }
            filename, data = _decode_upload(body)
            return {
                "manifest": manager.inspect_bytes(filename, data),
                "filename": filename,
                "install_token": _cache_preview(data, filename),
            }
        except PluginError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/plugins/install", dependencies=[Depends(auth)])
    async def plugins_install(body: PluginUploadIn) -> dict[str, Any]:
        """安装插件；未确认权限时只回预览，不落盘。"""
        manager = _manager()
        try:
            if body.url.strip():
                url = body.url.strip()
                cached = (
                    _take_preview(body.install_token) if body.install_token else None
                )
                if cached is None:
                    # 没有有效预览令牌（过期 / 被挤出缓存 / 根本没预览过）：一律重新预览。
                    # 「确认安装」必须针对用户看到的那份权限声明，不能拿远端现在给的东西直接装。
                    manifest, data, filename = await manager.inspect_url(url)
                    return {
                        "status": "confirm_required",
                        "manifest": manifest,
                        "install_token": _cache_preview(data, filename),
                    }
                data, filename = cached
                if not body.confirm:
                    return {
                        "status": "confirm_required",
                        "manifest": manager.inspect_bytes(filename, data),
                        "install_token": _cache_preview(data, filename),
                    }
                return {
                    "status": "installed",
                    "plugin": await manager.install_bytes(
                        filename, data, source_url=url
                    ),
                }
            filename, data = _decode_upload(body)
            if not body.confirm:
                return {
                    "status": "confirm_required",
                    "manifest": manager.inspect_bytes(filename, data),
                    "install_token": _cache_preview(data, filename),
                }
            return {
                "status": "installed",
                "plugin": await manager.install_bytes(filename, data),
            }
        except PluginError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/stickers", dependencies=[Depends(auth)])
    async def stickers_list() -> dict[str, Any]:
        """表情包库列表（表情文件名、关键词、大小）。"""
        from edream.stickers import StickerStore

        store = StickerStore(config.stickers)
        return {
            "enabled": config.stickers.enabled,
            "dir": str(store.directory),
            "items": store.list(),
        }

    @app.post("/api/stickers", dependencies=[Depends(auth)])
    async def stickers_upload(body: StickerIn) -> dict[str, Any]:
        """上传一张表情图片（文件名即表情名，关键词写在文件名里）。"""
        from edream.stickers import StickerStore

        filename = Path(body.filename or "").name
        if not filename or Path(filename).suffix.lower() not in (
            ".png",
            ".jpg",
            ".jpeg",
            ".gif",
            ".webp",
        ):
            raise HTTPException(
                status_code=400, detail="表情图片只支持 png / jpg / jpeg / gif / webp"
            )
        try:
            data = base64.b64decode(body.content_b64, validate=True)
        except (ValueError, TypeError) as exc:
            raise HTTPException(
                status_code=400, detail="content_b64 不是合法 base64"
            ) from exc
        limit = max(1, int(config.stickers.max_size_kb)) * 1024
        if not data or len(data) > limit:
            raise HTTPException(
                status_code=400,
                detail=f"表情图片大小必须在 1 字节到 {config.stickers.max_size_kb}KB 之间",
            )
        store = StickerStore(config.stickers)
        store.directory.mkdir(parents=True, exist_ok=True)
        target = store.directory / filename
        target.write_bytes(data)
        return {"saved": True, "file": filename, "items": store.list()}

    @app.delete("/api/stickers", dependencies=[Depends(auth)])
    async def stickers_delete(body: StickerDeleteIn) -> dict[str, Any]:
        from edream.stickers import StickerStore

        filename = Path(body.file or "").name
        store = StickerStore(config.stickers)
        target = store.directory / filename
        if not filename or not target.is_file():
            raise HTTPException(status_code=404, detail="表情不存在")
        target.unlink()
        return {"deleted": True, "items": store.list()}

    @app.get("/api/plugins/{name}/config", dependencies=[Depends(auth)])
    async def plugin_config_get(name: str) -> dict[str, Any]:
        """插件配置 schema 与当前值（面板「配置」弹窗用）。"""
        if not _PLUGIN_NAME_RE.match(name):
            raise HTTPException(status_code=404, detail=f"插件 {name} 不存在")
        manager = _manager()
        if not manager.has_plugin(name):
            raise HTTPException(status_code=404, detail=f"插件 {name} 不存在")
        return manager.config_schema(name)

    @app.put("/api/plugins/{name}/config", dependencies=[Depends(auth)])
    async def plugin_config_put(name: str, body: PluginConfigIn) -> dict[str, Any]:
        """保存插件配置（落盘并写进运行时；重载插件后生效）。"""
        if not _PLUGIN_NAME_RE.match(name):
            raise HTTPException(status_code=404, detail=f"插件 {name} 不存在")
        manager = _manager()
        try:
            manager.set_plugin_config(name, dict(body.values))
        except PluginError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        # 配置改了要让插件读到新值：重载插件（失败只记日志，配置仍保留）
        try:
            await manager.reload(name)
        except Exception:
            logging.getLogger("edream.webui").warning(
                "插件 %s 配置已保存但重载失败", name, exc_info=True
            )
        return {"saved": True, "config": manager.config_schema(name)}

    @app.post("/api/plugins/{name}/{action}", dependencies=[Depends(auth)])
    async def plugins_action(name: str, action: str) -> dict[str, Any]:
        if not _PLUGIN_NAME_RE.match(name):
            raise HTTPException(status_code=404, detail=f"插件 {name} 不存在")
        manager = _manager()
        try:
            if action == "enable":
                await manager.enable(name)
            elif action == "disable":
                await manager.disable(name)
            elif action == "reload":
                await manager.reload(name)
            elif action == "uninstall":
                await manager.uninstall(name)
                return {"status": "ok", "name": name}
            elif action == "check-update":
                return {"status": "ok", "update": await manager.check_update(name)}
            elif action == "update":
                result = await manager.update(name)
                return {"status": "updated", **result}
            elif action == "rollback":
                result = await manager.rollback(name)
                return {"status": "rolled_back", **result}
            else:
                raise HTTPException(status_code=404, detail=f"未知操作 {action}")
        except PluginError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "ok", "plugin": manager.describe(name)}

    # 静态目录：前端同事的 edream/webui/，目录不存在时优雅跳过
    if WEBUI_DIR.is_dir():
        app.mount(
            "/webui", StaticFiles(directory=str(WEBUI_DIR), html=True), name="webui"
        )

    return app
