"""启动器崩溃日志：把启动阶段的异常落到文件，供用户反馈与快速定位。

写文件这件事不能依赖 GUI 已起、也不能依赖 logging 已配好——发生在最早的
import / QApplication 阶段的崩溃同样要能留下痕迹。所以只用标准库，单独成模块。

- 位置 ``<应用目录>/runtime/startup-error.log``（与核心包、设置文件同处，卸载不丢）。
- 一次启动最多追加一份；带时间戳与版本号，多次失败可追溯。
- 任何自身的 IO 错误都吞掉：诊断手段不能反过来把进程弄死。
"""

from __future__ import annotations

import sys
import time
import traceback
from pathlib import Path


def log_path() -> Path:
    """崩溃日志文件路径（runtime 目录，与 settings.json 同层）。"""
    from launcher.core import paths

    return paths.runtime_dir() / "startup-error.log"


def write(message: str, exc: BaseException | None = None) -> Path | None:
    """追加一条崩溃记录；返回日志路径（写失败返回 None，调用方拿不到就提示未知）。"""
    path: Path | None = None
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            "-" * 60,
            f"时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"版本: {sys.argv[0] or 'edream-launcher'}",
        ]
        try:
            from launcher import __version__

            lines[1] = f"版本: 启动器 {__version__}"
        except Exception:  # noqa: BLE001 — 连版本号都拿不到时照样写日志
            pass
        lines.append(f"Python: {sys.version.split()[0]}")
        lines.append(f"平台: {sys.platform}")
        lines.append(message)
        if exc is not None:
            lines.append("")
            lines.append("".join(traceback.format_exception(exc)).rstrip())
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        return path
    except Exception:  # noqa: BLE001 — 诊断失败不抛
        return None


def clear() -> None:
    """主窗口成功起来后清掉上一份崩溃日志（成功启动本身说明问题已过去）。"""
    try:
        log_path().unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass
