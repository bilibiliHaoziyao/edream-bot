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
import time


def main() -> int:
    # 强制 offscreen，避免 CI/无显示器环境弹窗或依赖 GPU。
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtWidgets import QApplication

    from edream.config.loader import MCPServerConfig
    from launcher.core.config_editor import default_view
    from launcher.gui import style
    from launcher.gui.fluent import (
        FluentButton,
        FluentCheckBox,
        NavigationBar,
        TitleLabel,
        brand_mark_label,
        nav_icon,
    )
    from launcher.gui.main_window import MainWindow
    from launcher.gui.widgets import ConfigForm, LogView, StatusCard

    app = QApplication.instance() or QApplication(sys.argv)

    # 逐个构造可复用组件（覆盖 compact / 完整两种日志视图）。
    StatusCard()
    form = ConfigForm()

    # Fluent 2 部件：三种按钮变体与危险态、紧凑按钮、页面标题、顶部导航、勾选框、主标记与图标。
    for variant in ("primary", "secondary", "subtle"):
        FluentButton("按钮", variant=variant)
    FluentButton("删除", variant="secondary", danger=True)
    FluentButton("紧凑", variant="secondary", compact=True)
    TitleLabel("控制台")
    nav = NavigationBar()
    for text, icon_name in (
        ("控制台", "console"),
        ("配置", "config"),
        ("日志", "logs"),
        ("核心", "core"),
        ("关于", "about"),
    ):
        nav.add_item(text, icon_name, 0)
        if nav_icon(icon_name, 20).isNull():
            raise AssertionError(f"nav icon {icon_name} should render")
    nav.finish()
    nav.set_current(0)
    FluentCheckBox("勾选")
    if brand_mark_label("忆").width() <= 0:
        raise AssertionError("brand mark should render")
    for kwargs in ({"tail_limit": 5}, {"compact": True, "with_controls": False, "tail_limit": 5}):
        view = LogView(**kwargs)
        view.set_lines(["line-1", "line-2"])
        view.append_line("line-3")
        view.set_auto_scroll(False)
        view.append_line("line-4")
        view.clear_view()

    # 配置表单往返：填入 → 读回，覆盖全部控件类型与 MCP 服务器卡片。
    filled = default_view()
    filled.mcp_servers = [
        MCPServerConfig(name="files", command="npx", args=["-y", "srv"], env={"TOKEN": "abc"}),
        MCPServerConfig(name="remote", transport="sse", url="http://127.0.0.1:9000/sse", timeout=12.0),
    ]
    form.load(filled)
    if form.apply_to(default_view()) != filled:
        raise AssertionError("config form roundtrip mismatch")
    # 新增的空卡片必须被拒绝，而不是写出一个没有名称的服务器。
    form._servers._on_add()
    try:
        form.apply_to(default_view())
    except ValueError:
        pass
    else:
        raise AssertionError("blank MCP server card should be rejected")
    form._servers.load([])
    if form.apply_to(default_view()).mcp_servers:
        raise AssertionError("MCP server cards should be cleared")

    # 复现崩溃路径：run_gui -> MainWindow.__init__ -> _build_ui -> _build_console_page。
    window = MainWindow()

    # 页面栈必须真是 6 页且索引与 PAGE_* 常量对齐：面板页曾因三行掉进死代码而漏加，
    # 结果是 _stack 只有 5 页、点「配置」显示日志页、点「打开管理面板」抛
    # 「Internal C++ object already deleted」。
    if window._stack.count() != 6:
        raise AssertionError(f"页面栈应有 6 页，实际 {window._stack.count()}")
    for page in range(6):
        window._stack.setCurrentIndex(page)
        if window._stack.currentIndex() != page:
            raise AssertionError(f"页面索引 {page} 切换失败")
    # 面板页两页占位（网页占位 + 遮罩），遮罩标题必须已建好
    if window._panel_stack.count() != 2:
        raise AssertionError(f"面板页应有 2 页占位，实际 {window._panel_stack.count()}")
    if window._overlay_title.text() != "服务未运行":
        raise AssertionError("面板遮罩标题未初始化")

    # 逐页切换（含关于页，以及管理面板页隐藏顶栏/底栏），并走一遍状态消息与浮动提示。
    for page in range(6):
        window.show_page(page)
    window.show_page(0)
    window._set_status("smoke", error=True)
    window._toast("smoke")

    # 核心页：刷新状态与读回设置（不触发联网下载）
    window._load_core_settings()
    window._refresh_core_page()
    window._refresh_state()
    window.show_page(4)  # PAGE_CORE
    window._on_core_progress(512 * 1024, 4 * 1024 * 1024)
    window._on_core_message("smoke")
    window._on_core_done("check", {"installed": False, "version": "", "latest": "0.0.0"})
    window._on_core_failed("smoke")

    # 关于页：启动器自更新检查的三种结果（不触发联网）
    window.show_page(5)  # PAGE_ABOUT
    window._on_launcher_checked(
        {"version": "1.0.0.1", "latest": "1.0.0.2", "needs_update": True, "url": "https://github.com/x"}
    )
    window._on_launcher_checked({"version": "1.0.0.1", "latest": "1.0.0.1", "needs_update": False})
    window._on_launcher_checked({"version": "1.0.0.1", "error": "smoke"})
    window._on_launcher_worker_finished()

    # 启动诊断（1.0.0.7）：主线程卡住时，看门狗必须把主线程栈写进启动日志。
    # 这是「窗口卡住时截图只能看到最后一次成功绘制」的唯一破局手段，不能悄悄失效。
    from launcher.gui.startup_window import StartupWindow, startup_log_path

    startup = StartupWindow()
    startup.step("冒烟：故意卡住…")
    time.sleep(5.0)  # 超过 BLOCK_WARN_SECONDS(3s) + 看门狗巡检间隔(1s)
    startup.step("冒烟：恢复")
    log_path = startup_log_path()
    text = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
    if "[watchdog]" not in text or "主线程栈" not in text:
        raise AssertionError(f"看门狗没有把主线程栈写进 {log_path}")
    startup.hand_over()

    window.close()

    # 用 ASCII 输出：Windows PowerShell 默认 GBK，print 中文会 UnicodeEncodeError。
    print("GUI smoke OK: MainWindow and all widgets constructed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
