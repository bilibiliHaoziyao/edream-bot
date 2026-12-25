"""运行控制：优雅关闭 / 重启的唯一信号面。

`/restart`、`/shutdown` 指令与定时重启都只在这里设事件，由 `edream start` 的主循环
统一收口（先回完指令回复，再走完整的清理流程），不直接杀进程。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

# 重启专用退出码：启动器看到这个退出码会自动把服务重新拉起来
RESTART_EXIT_CODE = 75
# 普通关闭退出码
SHUTDOWN_EXIT_CODE = 0


@dataclass
class RuntimeControl:
    """服务运行期收到的控制请求（关闭 / 重启）。"""

    shutdown_event: asyncio.Event = field(default_factory=asyncio.Event)
    restart_event: asyncio.Event = field(default_factory=asyncio.Event)

    def request_shutdown(self) -> None:
        self.shutdown_event.set()

    def request_restart(self) -> None:
        self.restart_event.set()

    @property
    def shutdown_requested(self) -> bool:
        return self.shutdown_event.is_set()

    @property
    def restart_requested(self) -> bool:
        return self.restart_event.is_set()
