"""GUI 冒烟：真实实例化 MainWindow，覆盖打包后运行会走的全部构造路径。

在 CI 用 QT_QPA_PLATFORM=offscreen 运行（无显示器）。WebEngine 的 GPU/Vulkan
警告在该平台属正常现象，不影响窗口构造。任一控件 API 误用（如 QTextEdit 调用
QPlainTextEdit 专属方法）或初始化顺序错误会在此暴露，早于用户下载到 exe。

用法：
    QT_QPA_PLATFORM=offscreen python launcher/gui_smoke.py
"""

from __future__ import annotations

import os
import sys


def main() -> int:
    # 强制 offscreen，避免 CI/无显示器环境弹窗或依赖 GPU。
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtWidgets import QApplication

    from launcher.gui.main_window import MainWindow
    from launcher.gui.widgets import ConfigForm, LogView, StatusCard

    app = QApplication.instance() or QApplication(sys.argv)

    # 逐个构造可复用组件（覆盖 compact / 完整两种日志视图）。
    StatusCard()
    ConfigForm()
    for kwargs in ({"tail_limit": 5}, {"compact": True, "with_controls": False, "tail_limit": 5}):
        view = LogView(**kwargs)
        view.set_lines(["line-1", "line-2"])
        view.append_line("line-3")
        view.set_auto_scroll(False)
        view.append_line("line-4")
        view.clear_view()

    # 复现崩溃路径：run_gui -> MainWindow.__init__ -> _build_ui -> _build_console_page。
    window = MainWindow()

    # 核心页：刷新状态与读回设置（不触发联网下载）
    window._load_core_settings()
    window._refresh_core_page()
    window._refresh_state()
    window.show_page(4)  # PAGE_CORE
    window._on_core_progress(512 * 1024, 4 * 1024 * 1024)
    window._on_core_message("smoke")
    window._on_core_done("check", {"installed": False, "version": "", "latest": "0.0.0"})
    window._on_core_failed("smoke")
    window.close()

    # 用 ASCII 输出：Windows PowerShell 默认 GBK，print 中文会 UnicodeEncodeError。
    print("GUI smoke OK: MainWindow and all widgets constructed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
