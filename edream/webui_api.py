"""WebUI API：FastAPI 路由 + 静态目录挂载（契约锁定，逐字实现）。

- 所有响应 JSON；错误统一 {"detail": "..."}；CORS 不开（同源）。
- 默认绑定 127.0.0.1；token 非空时启用 Bearer 鉴权（每次请求读当前值，改了立即生效）。
- 请求守卫：Host 头白名单（挡 DNS rebinding）、写操作同源校验（挡 CSRF）、请求体上限。
- 密钥字段在 GET 里回掩码，PUT 里原样回传掩码即保留原值，清空表示清除。
- edream/webui/ 目录不存在时优雅跳过静态挂载。
"""

from __future__ import annotations

import base64
import copy
import dataclasses
import json
import logging
import os
import re
import secrets
import time
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from edream import __version__
from edream.config import DEFAULT_CONFIG_FILENAME, AppConfig, dump_config_toml
from edream.config.presets import apply_preset, preset_status
from edream.core.agent import AgentCore
from edream.core.conversation import build_session_key
from edream.core.relation import ScoreDelta
from edream.emotion.engine import EmotionState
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
        "adapters.qq_official.secret",
        "adapters.qq_official.token",
        "adapters.qq_onebot.access_token",
        "webui.token",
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
    found = {path for path, spec in fields.items() if isinstance(spec, dict) and spec.get("type") == "secret"}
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

    配置文件里有 API Key / Cookie / 令牌，写完收紧到 0600（本机其它用户读不到）。
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dump_config_toml(saved_config), encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            logging.getLogger("edream.webui").warning("配置权限收紧失败: %s", path)
        return True
    except Exception:  # noqa: BLE001 — 落盘失败（含 TOML 渲染失败）不能把请求打成 500
        logging.getLogger("edream.webui").warning("配置落盘失败: %s", path, exc_info=True)
        return False


def _mask_secrets(data: dict[str, Any]) -> dict[str, Any]:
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
    servers = masked.get("mcp", {}).get("servers") if isinstance(masked.get("mcp"), dict) else None
    if isinstance(servers, list):
        for server in servers:
            env = server.get("env") if isinstance(server, dict) else None
            if isinstance(env, dict):
                for key, value in list(env.items()):
                    if isinstance(value, str) and value:
                        env[key] = SECRET_MASK
    return masked


def _restore_masked(patch: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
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
        if isinstance(node, dict) and node.get(parts[-1]) == SECRET_MASK and isinstance(base, dict):
            node[parts[-1]] = base.get(parts[-1], "")
    patch_servers = (
        restored.get("mcp", {}).get("servers") if isinstance(restored.get("mcp"), dict) else None
    )
    current_servers = (
        current.get("mcp", {}).get("servers") if isinstance(current.get("mcp"), dict) else None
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
    return bool(parsed.netloc) and parsed.netloc.lower() == (host_header or "").strip().lower()


class RingLogHandler(logging.Handler):
    """内存 ring buffer 日志处理器，供 /api/logs 读取。"""

    def __init__(self, maxlen: int = _LOG_BUFFER_SIZE) -> None:
        super().__init__()
        self._buf: deque[dict[str, Any]] = deque(maxlen=maxlen)

    def emit(self, record: logging.LogRecord) -> None:
        self._buf.append(
            {"ts": record.created, "level": record.levelname, "msg": record.getMessage()}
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


class PresetIn(BaseModel):
    mode: str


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
        raise HTTPException(status_code=400, detail="content_b64 不是合法 base64") from exc
    return Path(body.filename).name, data


def _token_dependency(config: AppConfig):
    """构造鉴权依赖；token 为空时放行。每次请求读当前值，改了立即生效。"""

    async def check(request: Request) -> None:
        token = config.webui.token
        if not token:
            return
        supplied = request.headers.get("authorization", "")
        bearer = supplied[7:] if supplied.startswith("Bearer ") else ""
        if secrets.compare_digest(bearer, token) or secrets.compare_digest(
            request.headers.get("x-api-token", ""), token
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
) -> FastAPI:
    """构建 WebUI API 应用。adapters 为活列表（配置热更后原地增删，状态读它）。"""
    plugins = list(plugins or [])
    # 保留调用方给的列表引用：平台接入热更后原地增删，拷贝会让状态页永远显示未连接
    live_adapters = adapters if adapters is not None else []
    started = time.monotonic()
    app = FastAPI(title="EDream WebUI API", docs_url=None, redoc_url=None, openapi_url=None)
    auth = _token_dependency(config)
    log_handler = RingLogHandler()
    edream_logger = logging.getLogger("edream")
    edream_logger.addHandler(log_handler)
    if not edream_logger.level or edream_logger.level > logging.INFO:
        edream_logger.setLevel(logging.INFO)
    emotion_history: deque[dict[str, Any]] = deque(maxlen=_EMOTION_HISTORY_SIZE)
    agent.decision_engine.emotion_sink = lambda state: emotion_history.append(_emotion_record(state))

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
            origin = request.headers.get("origin") or request.headers.get("referer") or ""
            if origin and not _same_origin(origin, host):
                return JSONResponse({"detail": "跨站请求被拒绝"}, status_code=403)
            length = request.headers.get("content-length")
            if length:
                try:
                    if int(length) > MAX_BODY_BYTES:
                        return JSONResponse(
                            {"detail": f"请求体超过 {MAX_BODY_BYTES // 1024 // 1024}MB 上限"},
                            status_code=413,
                        )
                except ValueError:
                    return JSONResponse({"detail": "Content-Length 非法"}, status_code=400)
        return await call_next(request)

    def adapter_states() -> list[dict[str, Any]]:
        live = {type(a).__name__: a for a in live_adapters}
        states: list[dict[str, Any]] = []
        for name, adapter_cfg, obj in (
            ("qq_official", config.adapters.qq_official, live.get("QQOfficialAdapter")),
            ("qq_onebot", config.adapters.qq_onebot, live.get("OneBotAdapter")),
        ):
            connected = False
            if obj is not None:
                connected = bool(getattr(obj, "running", False))
            states.append(
                {"name": name, "enabled": adapter_cfg.enabled, "connected": connected}
            )
        return states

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
                "recent_count": memory.recent_count(seconds=86400) if memory is not None else 0,
            },
            "persona_prompt": agent.persona_prompt,
        }

    @app.get("/api/config", dependencies=[Depends(auth)])
    async def get_config() -> dict[str, Any]:
        """全量配置；密钥字段回掩码（前端原样提交掩码即保留原值）。"""
        return _mask_secrets(dataclasses.asdict(config))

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
        patch = _restore_masked(body, dataclasses.asdict(config))
        current_mode = config.preset.mode
        requested_mode: str | None = None
        preset_section = patch.get("preset")
        if isinstance(preset_section, dict):
            candidate = preset_section.get("mode")
            if isinstance(candidate, str) and candidate != current_mode:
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
        saved = save_config_file(result.saved_config, resolve_config_path(config_path))
        response: dict[str, Any] = {
            "saved": saved,
            "reloaded": result.reloaded,
            "restart_required": result.restart_required,
        }
        if requested_mode is not None:
            response["preset"] = {"mode": requested_mode, "changed": preset_changed}
        return response

    @app.get("/api/presets", dependencies=[Depends(auth)])
    async def presets_get() -> dict[str, Any]:
        """三种预设的说明 + 当前模式 + 每个共管字段是否与预设一致。"""
        return preset_status(config)

    @app.post("/api/presets", dependencies=[Depends(auth)])
    async def presets_apply(body: PresetIn) -> dict[str, Any]:
        """切换预设：覆盖该模式的全部共管字段并落盘。"""
        try:
            result, changed = apply_preset(config, body.mode)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=f"预设切换失败: {exc}")
        if result.reloaded:
            agent.sync_runtime_config(result.reloaded)
        saved = save_config_file(result.saved_config, resolve_config_path(config_path))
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
        try:
            result = config.apply_runtime_patch({"admin": {"users": users}})
        except (ValueError, TypeError, AttributeError) as exc:
            raise HTTPException(status_code=400, detail=f"管理员名单校验失败: {exc}")
        saved = save_config_file(result.saved_config, resolve_config_path(config_path))
        return {"users": list(config.admin.users), "saved": saved}

    @app.get("/api/logs", dependencies=[Depends(auth)])
    async def logs(tail: int = Query(200, ge=1, le=_LOG_BUFFER_SIZE)) -> list[dict[str, Any]]:
        return log_handler.tail(tail)

    @app.get("/api/conversations", dependencies=[Depends(auth)])
    async def conversations(
        user_id: str = Query("", description="按用户过滤（短期会话与长期记忆都只给这个用户）；留空返回全部"),
        limit: int = Query(20, ge=1, le=200),
    ) -> dict[str, Any]:
        store = agent.conversation_store
        if user_id:
            key = build_session_key(
                "private",
                user_id,
                "",
                private_isolated=config.conversation.private_isolated,
                compat_mode=not config.conversation.enabled,
            )
            recent = store.get_history(key)[-limit:]
        else:
            recent = agent.history[-limit:]
        short_term = [{"role": m["role"], "content": m["content"]} for m in recent]
        long_term: list[dict[str, Any]] = []
        if agent.memory is not None:
            hits = agent.memory.recent(limit=limit, user_id=user_id or None)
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
        if key not in store.keys():
            raise HTTPException(status_code=400, detail="会话键不存在或 limit 越界")
        history = store.get_history(key)[-limit:]
        return {
            "key": key,
            "window": store.window_for(key),
            "short_term": [{"role": m["role"], "content": m["content"]} for m in history],
        }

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
        states = agent.proactive.all_states(limit) if agent.proactive is not None else []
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
        if not body.reason.strip():
            raise HTTPException(status_code=400, detail="reason 不能为空")
        limit = config.relation.delta_limit
        if abs(body.affinity_delta) > limit or abs(body.trust_delta) > limit:
            raise HTTPException(status_code=400, detail=f"delta 不能超过 {limit}")
        engine = agent.relation_engine
        if engine is None:
            raise HTTPException(status_code=400, detail="关系系统未启用")
        state = engine.apply(
            user_id,
            ScoreDelta(
                body.affinity_delta, body.trust_delta, body.reason.strip(), "rule"
            ),
            time.time(),
        )
        return {
            "user_id": user_id,
            "affinity": state.affinity,
            "trust": state.trust,
            "score": state.score,
            "tier": state.tier,
        }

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
            raise HTTPException(status_code=400, detail=f"消息超过 {_MAX_CHAT_CHARS} 字上限")
        from edream.core.events import MessageEvent

        event = MessageEvent(platform="console", user_id=user_id, content=message)
        delivered: list[str] = []
        console_waiters[event.event_id] = delivered
        try:
            decision = await agent.run_for_event(event)
        finally:
            console_waiters.pop(event.event_id, None)
        messages = [text for text in delivered if isinstance(text, str) and text.strip()]
        if not messages and decision.action == "reply" and decision.reply:
            # 出站通道被别的处理器接走时，至少把本轮决策的回复回显出来
            messages = [text for text in decision.messages() if text and text.strip()]
        return {"reply": "\n".join(messages), "messages": messages}

    @app.get("/api/plugins", dependencies=[Depends(auth)])
    async def plugins_list() -> list[dict[str, Any]]:
        return [
            {
                "name": str(getattr(p, "name", "")),
                "enabled": bool(getattr(p, "enabled", True)),
                "description": str(getattr(p, "description", "")),
            }
            for p in plugins
        ]

    @app.post("/api/plugins/feed_video/trigger", dependencies=[Depends(auth)])
    async def feed_trigger(body: FeedTriggerIn) -> dict[str, Any]:
        if not body.user_id.strip():
            raise HTTPException(status_code=400, detail="user_id 不能为空")
        plugin = next((p for p in plugins if getattr(p, "name", "") == "feed_video"), None)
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
                cached = _take_preview(body.install_token) if body.install_token else None
                if not body.confirm:
                    if cached is not None:
                        data, filename = cached
                        manifest = manager.inspect_bytes(filename, data)
                    else:
                        manifest, data, filename = await manager.inspect_url(url)
                    return {
                        "status": "confirm_required",
                        "manifest": manifest,
                        "install_token": _cache_preview(data, filename),
                    }
                if cached is not None:
                    data, filename = cached
                    plugin = await manager.install_bytes(
                        filename, data, source_url=url
                    )
                else:
                    plugin = await manager.install_url(url)
                return {"status": "installed", "plugin": plugin}
            filename, data = _decode_upload(body)
            if not body.confirm:
                return {
                    "status": "confirm_required",
                    "manifest": manager.inspect_bytes(filename, data),
                    "install_token": _cache_preview(data, filename),
                }
            return {"status": "installed", "plugin": await manager.install_bytes(filename, data)}
        except PluginError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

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
        app.mount("/webui", StaticFiles(directory=str(WEBUI_DIR), html=True), name="webui")

    return app
