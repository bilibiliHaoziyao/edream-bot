"""离线 mock 提供商：无网络依赖，用于开发、测试与演示。"""

from __future__ import annotations

import re
from typing import Any

from edream.llm.base import LLMProvider, Message

_GREETING_HINTS = ("你好", "hi", "hello", "在吗", "在不在")


class MockProvider(LLMProvider):
    """确定性 mock：按最后一条用户消息生成简短陪伴式回复。"""

    name = "mock"

    async def chat(self, messages: list[Message], **kwargs: Any) -> str:
        user_texts = [
            m.get("content") or "" for m in messages if m.get("role") == "user"
        ]
        if not user_texts:
            return "（我在呢，你想聊点什么？）"
        last = user_texts[-1].strip()
        if not last:
            return "（你好像没有输入内容，我在这里陪着你。）"
        lowered = last.lower()
        if any(hint in lowered for hint in _GREETING_HINTS):
            return "嗨，我一直在。今天过得怎么样？"
        if re.search(r"难过|不开心|累|烦|压力", last):
            return "听起来你今天挺辛苦的。想说说发生了什么吗？我陪你。"
        return f"收到，你刚说的是「{last}」。我记下了，咱们接着聊。"
