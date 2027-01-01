"""会话层：会话键生成 + 内存短期窗口分片。

短期窗口不落盘；进程重启即空。history 属性是兼容视图，决策链路只用 get_history(key)。
"""

from __future__ import annotations

import itertools
from collections import deque

from edream.config import ConversationConfig
from edream.core.events import MessageEvent
from edream.llm.base import Message

SessionKey = str

SHARED_PRIVATE_UID = "__shared__"
LEGACY_KEY = "legacy:global"
# 同时保留的会话数上限：群 / 用户来来去去，分片只增不减会慢慢吃内存
_MAX_SESSIONS = 2000

_seq = itertools.count(1)


def _platform_namespace(event: MessageEvent) -> str:
    """事件的平台命名空间 ``{平台类型}:{实例 id}``；两者都缺失时返回空串（退化为旧格式）。"""
    kind = (event.platform_type or "").strip() or (event.platform or "").strip()
    instance = (event.platform or "").strip() or kind
    if not kind or not instance:
        return ""
    return f"{kind}:{instance}"


def build_session_key(
    chat_type: str,
    user_id: str,
    group_id: str = "",
    *,
    isolated: bool | None = None,
    private_isolated: bool = True,
    compat_mode: bool = False,
    platform_ns: str = "",
) -> SessionKey:
    """逐级短路生成会话键；无法判定时在边界抛 ValueError。

    ``platform_ns`` 非空时生成带平台命名空间的 v2 格式（``p:`` / ``g:``），
    默认空串仍输出旧格式（``private:`` / ``group:``）。
    """
    if compat_mode:
        return LEGACY_KEY
    ns = (platform_ns or "").strip().strip(":")
    if chat_type == "private":
        uid = user_id if private_isolated else SHARED_PRIVATE_UID
        return f"p:{ns}:{uid}" if ns else f"private:{uid}"
    if chat_type == "group" and group_id:
        # None 表示调用方尚未解析群配置；此处不做隐式兜底
        if isolated is True:
            return f"g:{ns}:{group_id}:{user_id}" if ns else f"group:{group_id}:{user_id}"
        if isolated is False:
            return f"g:{ns}:{group_id}" if ns else f"group:{group_id}"
    raise ValueError(f"无法生成会话键: chat_type={chat_type!r}, group_id={group_id!r}")


def session_key_of(
    event: MessageEvent,
    config: ConversationConfig,
    *,
    platform_namespace: bool = False,
) -> SessionKey:
    """从事件解析会话键；chat_type 缺省时按有无 group_id 推断（兼容 M0-M2 构造点）。"""
    chat_type = event.chat_type or ("group" if event.group_id else "private")
    group_cfg = config.groups.get(event.group_id) if event.group_id else None
    return build_session_key(
        chat_type,
        event.user_id,
        event.group_id,
        isolated=(
            group_cfg.isolated
            if group_cfg is not None and group_cfg.isolated is not None
            else config.default_group_isolated
        ),
        private_isolated=config.private_isolated,
        compat_mode=not config.enabled,
        platform_ns=_platform_namespace(event) if platform_namespace else "",
    )


def session_key_v2(
    event: MessageEvent,
    config: ConversationConfig | None = None,
) -> SessionKey:
    """命名空间会话键：``g:{平台类型}:{实例}:{群号}`` / ``p:{平台类型}:{实例}:{用户}``。

    0.7.0 由配置 ``core.session_key_namespace`` 开关控制；事件缺平台信息时退化为旧格式。
    """
    cfg = config if config is not None else ConversationConfig()
    ns = _platform_namespace(event)
    return session_key_of(event, cfg, platform_namespace=bool(ns))


def parse_session_key(key: SessionKey) -> tuple[str, str, str]:
    """反解会话键为 (chat_type, chat_id, user_id)；供主动层在没有事件对象时注册会话。

    兼容旧格式（``private:`` / ``group:`` / ``legacy:global``）与命名空间格式（``p:`` / ``g:``）；
    未知前缀保守降级为 ``("private", "", "")``，不抛错、不与已知会话串线。
    """
    if key == LEGACY_KEY:
        return "private", "", ""
    parts = key.split(":")
    prefix = parts[0]
    if prefix == "private" and len(parts) == 2:
        return "private", parts[1], parts[1]
    if prefix == "group" and len(parts) == 3:
        return "group", parts[1], parts[2]
    if prefix == "group" and len(parts) == 2:
        return "group", parts[1], ""
    if prefix == "p" and len(parts) >= 4:
        uid = ":".join(parts[3:])
        return "private", uid, uid
    if prefix == "g" and len(parts) >= 5:
        return "group", parts[3], ":".join(parts[4:])
    if prefix == "g" and len(parts) == 4:
        return "group", parts[3], ""
    return "private", "", ""


def session_group_id(key: SessionKey) -> str:
    """会话键所属群号；私聊 / 无法解析时返回空串（新旧格式统一入口）。"""
    chat_type, chat_id, _ = parse_session_key(key)
    return chat_id if chat_type == "group" else ""


def is_shared_group_key(key: SessionKey) -> bool:
    """是否共享群会话键（整群共用，不含个人隔离段）：``group:<群号>`` / ``g:<平台>:<实例>:<群号>``。"""
    chat_type, chat_id, user_id = parse_session_key(key)
    return chat_type == "group" and bool(chat_id) and not user_id


def resolve_session_window(
    config: ConversationConfig,
    core_window: int,
    key: SessionKey,
) -> int:
    """显式解析窗口；默认不藏在 append 里。"""
    if key == LEGACY_KEY or key.startswith(("private:", "p:")):
        window = core_window
    elif key.startswith(("group:", "g:")):
        group_id = session_group_id(key)
        group_cfg = config.groups.get(group_id) if group_id else None
        window = (
            group_cfg.context_window
            if group_cfg is not None
            else config.default_group_context_window
        )
    else:
        # 未知前缀保守降级为核心窗口，避免异常键把写入路径打崩
        window = core_window
    if window <= 0:
        raise ValueError("会话窗口必须大于 0")
    return int(window)


class ConversationStore:
    """按 SessionKey 分片的短期记忆；每条会话的 maxlen 在首次写入时固定。"""

    def __init__(self, default_window: int) -> None:
        if default_window <= 0:
            raise ValueError("会话窗口必须大于 0")
        self._default_window = default_window
        self._config = ConversationConfig()
        self._sessions: dict[SessionKey, deque[Message]] = {}
        self._write_seq: dict[SessionKey, int] = {}

    def bind_config(self, config: ConversationConfig) -> None:
        self._config = config

    def rebind(self, config: ConversationConfig) -> None:
        """热更会话配置：按新窗口重建已有会话的 deque，保留最近的消息。"""
        self._config = config
        for key, session in list(self._sessions.items()):
            window = self.window_for(key)
            if session.maxlen == window:
                continue
            kept = list(session)[-window:]
            self._sessions[key] = deque(kept, maxlen=window)

    def window_for(self, key: SessionKey) -> int:
        return resolve_session_window(self._config, self._default_window, key)

    def _ensure(self, key: SessionKey) -> deque[Message]:
        session = self._sessions.get(key)
        if session is None:
            if len(self._sessions) >= _MAX_SESSIONS:
                # 会话表只增不减：到上限时淘汰最久没写入的那条
                oldest = min(self._write_seq, key=self._write_seq.get)
                self.reset(oldest)
            # 窗口在首次写入时解析并固定，配置变更需重启
            session = deque(maxlen=self.window_for(key))
            self._sessions[key] = session
        return session

    def get_history(self, key: SessionKey) -> list[Message]:
        session = self._sessions.get(key)
        return [dict(msg) for msg in session] if session is not None else []

    def append(self, key: SessionKey, msg: Message) -> None:
        role = msg.get("role")
        if role not in ("user", "assistant", "system"):
            raise ValueError(f"非法的消息角色: {role!r}")
        self._ensure(key).append({"role": role, "content": msg.get("content", "")})
        self._write_seq[key] = next(_seq)

    def append_pair(self, key: SessionKey, user_text: str, reply: str) -> None:
        self.append(key, {"role": "user", "content": user_text})
        self.append(key, {"role": "assistant", "content": reply})

    def reset(self, key: SessionKey) -> None:
        self._sessions.pop(key, None)
        self._write_seq.pop(key, None)

    def reset_all(self) -> None:
        self._sessions.clear()
        self._write_seq.clear()

    def keys(self) -> list[SessionKey]:
        return list(self._sessions)

    def active_history(self) -> list[Message]:
        """最近写入会话的快照；用单调写入序判定，不靠字典顺序。"""
        if not self._write_seq:
            return []
        active = max(self._write_seq, key=self._write_seq.get)
        return self.get_history(active)

    def size(self) -> int:
        return len(self._sessions)
