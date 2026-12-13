"""WebUI API：FastAPI 路由 + 静态目录挂载（契约锁定，逐字实现）。

- 所有响应 JSON；错误统一 {"detail": "..."}；CORS 不开（同源）。
- 默认绑定 127.0.0.1；token 非空时启用 Bearer 鉴权。
- edream/webui/ 目录不存在时优雅跳过静态挂载。
"""

from __future__ import annotations

import base64
import dataclasses
import logging
import time
from collections import deque
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from edream import __version__
from edream.config import DEFAULT_CONFIG_FILENAME, AppConfig, dump_config_toml
from edream.core.agent import AgentCore
from edream.core.relation import ScoreDelta
from edream.emotion.engine import EmotionState
from edream.plugins.base import Plugin
from edream.plugins.manifest import PluginError

WEBUI_DIR = Path(__file__).resolve().parent / "webui"
_LOG_BUFFER_SIZE = 1000
_EMOTION_HISTORY_SIZE = 50


def resolve_config_path(config_path: str | Path | None) -> Path:
    """落盘目标：显式路径优先；否则与 AppConfig.load 同序探测（cwd -> ~/.edream）。"""
    if config_path:
        return Path(config_path)
    cwd_candidate = Path.cwd() / DEFAULT_CONFIG_FILENAME
    if cwd_candidate.is_file():
        return cwd_candidate
    return Path.home() / ".edream" / DEFAULT_CONFIG_FILENAME


def save_config_file(saved_config: dict[str, Any], path: Path) -> bool:
    """把合并补丁后的完整配置落盘为 TOML；IO 失败只记日志不中断请求。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dump_config_toml(saved_config), encoding="utf-8")
        return True
    except OSError:
        logging.getLogger("edream.webui").warning("配置落盘失败: %s", path, exc_info=True)
        return False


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


class PluginUploadIn(BaseModel):
    """插件安装入参：二选一（上传 base64 / 直链 URL），confirm 表示已看过权限声明。"""

    filename: str = ""
    content_b64: str = ""
    url: str = ""
    confirm: bool = False


def _decode_upload(body: PluginUploadIn) -> tuple[str, bytes]:
    if not body.filename.strip() or not body.content_b64.strip():
        raise HTTPException(status_code=400, detail="缺少 filename 或 content_b64")
    try:
        data = base64.b64decode(body.content_b64, validate=True)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail="content_b64 不是合法 base64") from exc
    return Path(body.filename).name, data


def _token_dependency(token: str):
    """构造鉴权依赖；token 为空时放行。"""

    async def check(request: Request) -> None:
        if not token:
            return
        supplied = request.headers.get("authorization", "")
        if supplied == f"Bearer {token}" or request.headers.get("x-api-token") == token:
            return
        raise HTTPException(status_code=401, detail="未授权：缺少或错误的访问 token")

    return check


def _emotion_record(state: EmotionState) -> dict[str, Any]:
    return {"label": state.label, "intensity": state.intensity, "ts": time.time()}


def create_webui_app(
    agent: AgentCore,
    config: AppConfig,
    plugins: list[Plugin] | None = None,
    adapters: list[Any] | None = None,
    config_path: str | Path | None = None,
    plugin_manager: Any | None = None,
) -> FastAPI:
    """构建 WebUI API 应用。adapters 为已实例化的 adapter（读 running 状态）。"""
    plugins = list(plugins or [])
    adapters = list(adapters or [])
    started = time.monotonic()
    app = FastAPI(title="EDream WebUI API", docs_url=None, redoc_url=None, openapi_url=None)
    auth = _token_dependency(config.webui.token)
    log_handler = RingLogHandler()
    logging.getLogger("edream").addHandler(log_handler)
    if not logging.getLogger("edream").level or logging.getLogger("edream").level > logging.INFO:
        logging.getLogger("edream").setLevel(logging.INFO)
    emotion_history: deque[dict[str, Any]] = deque(maxlen=_EMOTION_HISTORY_SIZE)
    agent.decision_engine.emotion_sink = lambda state: emotion_history.append(_emotion_record(state))

    # console 平台投递通道（/api/chat 的回复经 run_once 决策返回，此处理器保证不丢）
    # console 平台投递通道：捕获指令/钩子的直接回复，供 /api/chat 返回（否则会被丢弃）
    console_replies: deque[str] = deque(maxlen=64)

    async def _console_capture(event, reply: str) -> None:
        console_replies.append(reply)

    if "console" not in getattr(agent, "_reply_handlers", {}):
        agent.register_reply_handler("console", _console_capture)

    def adapter_states() -> list[dict[str, Any]]:
        live = {type(a).__name__: a for a in adapters}
        states: list[dict[str, Any]] = []
        for name, adapter_cfg, obj in (
            ("qq_official", config.adapters.qq_official, live.get("QQOfficialAdapter")),
            ("qq_onebot", config.adapters.qq_onebot, live.get("QQOneBotAdapter")),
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
        return dataclasses.asdict(config)

    @app.put("/api/config", dependencies=[Depends(auth)])
    async def put_config(request: Request) -> dict[str, Any]:
        """配置写入：校验 -> 热更运行时对象 -> 落盘 -> 同步 agent 组件。

        契约（M4）：{"saved": bool, "reloaded": [热更字段], "restart_required": [需重启字段]}。
        GET 响应保持全量配置原样，仅 PUT 响应扩展为此结构。
        """
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="请求体不是合法 JSON")
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="配置必须是 JSON 对象")
        try:
            result = config.apply_runtime_patch(body)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=f"配置校验失败: {exc}")
        if result.reloaded:
            agent.sync_runtime_config(result.reloaded)
        saved = save_config_file(result.saved_config, resolve_config_path(config_path))
        return {
            "saved": saved,
            "reloaded": result.reloaded,
            "restart_required": result.restart_required,
        }

    @app.get("/api/logs", dependencies=[Depends(auth)])
    async def logs(tail: int = Query(200, ge=1, le=_LOG_BUFFER_SIZE)) -> list[dict[str, Any]]:
        return log_handler.tail(tail)

    @app.get("/api/conversations", dependencies=[Depends(auth)])
    async def conversations(
        user_id: str = Query("", description="长期记忆按用户过滤；留空返回全部"),
        limit: int = Query(20, ge=1, le=200),
    ) -> dict[str, Any]:
        short_term = [
            {"role": m["role"], "content": m["content"]} for m in agent.history[-limit:]
        ]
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
        for user_id in agent.profiles.all_user_ids()[:limit]:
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
        if not body.user_id.strip():
            raise HTTPException(status_code=400, detail="user_id 不能为空")
        if not body.message.strip():
            raise HTTPException(status_code=400, detail="message 不能为空")
        from edream.core.events import MessageEvent

        before = len(console_replies)
        agent.submit(
            MessageEvent(platform="console", user_id=body.user_id, content=body.message)
        )
        decision = await agent.run_once()
        replied = decision is not None and decision.action == "reply"
        reply = decision.reply if replied and decision.reply else ""
        messages = list(decision.messages()) if replied else []
        if not reply:
            captured = list(console_replies)[before:]
            reply = captured[-1] if captured else ""
            messages = captured or ([reply] if reply else [])
        return {"reply": reply, "messages": messages}

    @app.get("/api/plugins", dependencies=[Depends(auth)])
    async def plugins_list() -> list[dict[str, Any]]:
        return [
            {"name": p.name, "enabled": bool(p.enabled), "description": p.description}
            for p in plugins
        ]

    @app.post("/api/plugins/feed_video/trigger", dependencies=[Depends(auth)])
    async def feed_trigger(body: FeedTriggerIn) -> dict[str, Any]:
        if not body.user_id.strip():
            raise HTTPException(status_code=400, detail="user_id 不能为空")
        plugin = next((p for p in plugins if p.name == "feed_video"), None)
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
                manifest, _data, filename = await manager.inspect_url(body.url.strip())
                return {"manifest": manifest, "filename": filename}
            filename, data = _decode_upload(body)
            return {"manifest": manager.inspect_bytes(filename, data), "filename": filename}
        except PluginError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/plugins/install", dependencies=[Depends(auth)])
    async def plugins_install(body: PluginUploadIn) -> dict[str, Any]:
        """安装插件；未确认权限时只回预览，不落盘。"""
        manager = _manager()
        try:
            if body.url.strip():
                url = body.url.strip()
                if not body.confirm:
                    manifest, _data, _name = await manager.inspect_url(url)
                    return {"status": "confirm_required", "manifest": manifest}
                return {"status": "installed", "plugin": await manager.install_url(url)}
            filename, data = _decode_upload(body)
            if not body.confirm:
                return {
                    "status": "confirm_required",
                    "manifest": manager.inspect_bytes(filename, data),
                }
            return {"status": "installed", "plugin": await manager.install_bytes(filename, data)}
        except PluginError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/plugins/{name}/{action}", dependencies=[Depends(auth)])
    async def plugins_action(name: str, action: str) -> dict[str, Any]:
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
