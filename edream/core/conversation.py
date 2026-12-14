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


def build_session_key(
    chat_type: str,
    user_id: str,
    group_id: str = "",
    *,
    isolated: bool | None = None,
    private_isolated: bool = True,
    compat_mode: bool = False,
) -> SessionKey:
    """逐级短路生成会话键；无法判定时在边界抛 ValueError。"""
    if compat_mode:
        return LEGACY_KEY
    if chat_type == "private":
        return f"private:{user_id}" if private_isolated else f"private:{SHARED_PRIVATE_UID}"
    if chat_type == "group" and group_id:
        # None 表示调用方尚未解析群配置；此处不做隐式兜底
        if isolated is True:
            return f"group:{group_id}:{user_id}"
        if isolated is False:
            return f"group:{group_id}"
    raise ValueError(f"无法生成会话键: chat_type={chat_type!r}, group_id={group_id!r}")


def session_key_of(event: MessageEvent, config: ConversationConfig) -> SessionKey:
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
    )


def parse_session_key(key: SessionKey) -> tuple[str, str, str]:
    """反解会话键为 (chat_type, chat_id, user_id)；供主动层在没有事件对象时注册会话。"""
    if key == LEGACY_KEY:
        return "private", "", ""
    parts = key.split(":")
    if len(parts) == 2 and parts[0] == "private":
        return "private", parts[1], parts[1]
    if len(parts) == 3 and parts[0] == "group":
        return "group", parts[1], parts[2]
    if len(parts) == 2 and parts[0] == "group":
        return "group", parts[1], ""
    raise ValueError(f"无法解析会话键: {key!r}")


def resolve_session_window(
    config: ConversationConfig,
    core_window: int,
    key: SessionKey,
) -> int:
    """显式解析窗口；默认不藏在 append 里。"""
    if key == LEGACY_KEY or key.startswith("private:"):
        window = core_window
    elif key.startswith("group:"):
        group_id = key.split(":")[1]
        group_cfg = config.groups.get(group_id)
        window = (
            group_cfg.context_window
            if group_cfg is not None
            else config.default_group_context_window
        )
    else:
        raise ValueError(f"无法解析会话窗口: {key!r}")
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
