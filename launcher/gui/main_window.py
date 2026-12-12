"""启动器主窗口：原生控制台 + WebView 管理面板套壳。

只消费 launcher.core 的公开契约；GUI 状态通过 QTimer 与 Qt 信号刷新。
"""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import (
    QObject,
    QRectF,
    QThread,
    QTimer,
    QUrl,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QDesktopServices,
    QIcon,
    QPainter,
    QPixmap,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QSystemTrayIcon,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from launcher.core import readiness
from launcher.core.config_editor import (
    ConfigView,
    ensure_webui_enabled,
    load_config,
    save_config,
    webui_url,
)
from launcher.core.log_buffer import LogBuffer
from launcher.core.paths import config_path
from launcher.core.process import ServiceProcess
from launcher.gui import style
from launcher.gui.widgets import ConfigForm, LogView, StatusCard

PAGE_CONSOLE = 0
PAGE_PANEL = 1
PAGE_CONFIG = 2
PAGE_LOG = 3

POLL_INTERVAL_MS = 500
LOG_PREVIEW_LINES = 30
LOG_FULL_LINES = 2000
READY_TIMEOUT = 30.0
READY_POLL = 0.5


class _ReadyWorker(QThread):
    """在后台轮询就绪状态，避免 wait_ready 阻塞 GUI 线程。"""

    ready = Signal(bool)

    def __init__(self, port: int, token: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._port = port
        self._token = token

    def run(self) -> None:
        deadline = time.monotonic() + READY_TIMEOUT
        while not self.isInterruptionRequested():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.ready.emit(False)
                return
            slice_timeout = min(READY_POLL, remaining)
            if slice_timeout < 0.01:
                self.ready.emit(False)
                return
            if readiness.wait_ready(
                self._port,
                self._token,
                timeout=slice_timeout,
                poll=slice_timeout,
            ):
                self.ready.emit(True)
                return
        self.ready.emit(False)


class _LogBridge(QObject):
    """把日志线程回调转成 Qt 信号，由 QueuedConnection 投递到 GUI 线程。"""

    line_received = Signal(str)


def _standard_icon(*names: str) -> QIcon:
    """取当前样式提供的标准图标；名称缺失时返回空图标，由文字承担语义。"""
    app = QApplication.instance()
    if app is None:
        return QIcon()
    for name in names:
        pixmap = getattr(QStyle.StandardPixmap, name, None)
        if pixmap is None:
            continue
        icon = app.style().standardIcon(pixmap)
        if not icon.isNull():
            return icon
    return QIcon()


class MainWindow(QMainWindow):
    """启动器窗口：侧栏导航 + 堆叠页面 + 系统托盘。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(style.APP_NAME)
        self.resize(style.WINDOW_WIDTH, style.WINDOW_HEIGHT)
        self.setMinimumSize(style.MIN_WINDOW_WIDTH, style.MIN_WINDOW_HEIGHT)

        self._closing = False
        self._busy = False
        self._stop_intentional = False
        self._was_crashed = False
        self._init_error: str | None = None
        self._panel_url: str | None = None
        self._panel_reason = "stopped"
        self._ready_worker: _ReadyWorker | None = None
        self._tray: QSystemTrayIcon | None = None
        self._tray_tip_shown = False
        # 无系统托盘环境（远程桌面/服务会话）下 _build_tray 会提前返回，
        # 这三个 action 不会创建；_refresh_state 无条件访问，必须预置 None。
        self._tray_service_action: QAction | None = None
        self._tray_panel_action: QAction | None = None
        self._tray_toggle_action: QAction | None = None

        self._config_path: Path = config_path()
        self._service = ServiceProcess()
        self._logs = LogBuffer()
        self._view = self._load_view()

        self._build_ui()
        self._build_tray()
        self._wire_logs()

        self._config_form.load(self._view)
        self._preview.set_lines(self._logs.lines(LOG_PREVIEW_LINES))
        self._full_log.set_lines(self._logs.lines(LOG_FULL_LINES))

        self._timer = QTimer(self)
        self._timer.setInterval(POLL_INTERVAL_MS)
        self._timer.timeout.connect(self._refresh_state)
        self._timer.start()
        self._refresh_state()

        if self._init_error:
            self._set_status(self._init_error, error=True)
        else:
            self._set_status("就绪")

    # ---------- 构建 ----------
    def _load_view(self) -> ConfigView:
        try:
            return load_config(self._config_path)
        except Exception as exc:  # 配置文件异常时仍允许打开 GUI 修改配置
            self._init_error = f"读取配置失败：{exc}"
            return ConfigView(
                provider="mock",
                base_url="https://api.openai.com/v1",
                api_key="",
                model="gpt-4o-mini",
                persona_name="忆梦",
                webui_host="127.0.0.1",
                webui_port=6185,
                webui_token="",
                qq_official_enabled=False,
                qq_onebot_enabled=False,
            )

    def _build_ui(self) -> None:
        central = QWidget(self)
        central.setObjectName("contentRoot")
        self.setCentralWidget(central)

        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        sidebar = QFrame(central)
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(style.SIDEBAR_WIDTH)
        sidebar.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(16, 18, 16, 16)
        side.setSpacing(6)

        brand = QLabel(style.APP_NAME)
        brand.setObjectName("brandTitle")
        brand.setWordWrap(True)
        side.addWidget(brand)

        brand_sub = QLabel(f"v{style.APP_VERSION} · 本地服务管理")
        brand_sub.setObjectName("brandSubtitle")
        side.addWidget(brand_sub)

        hint = QLabel("导航")
        hint.setObjectName("sideHint")
        side.addWidget(hint)

        self._nav_buttons: list[tuple[QPushButton, int]] = []
        nav_group = QButtonGroup(self)
        nav_group.setExclusive(True)
        for text, page in (
            ("控制台", PAGE_CONSOLE),
            ("配置", PAGE_CONFIG),
            ("日志", PAGE_LOG),
        ):
            button = QPushButton(text, sidebar)
            button.setProperty("nav", "true")
            button.setCheckable(True)
            button.setMinimumHeight(style.NAV_BUTTON_HEIGHT)
            button.clicked.connect(
                lambda _checked=False, target=page: self._show_page(target)
            )
            nav_group.addButton(button)
            side.addWidget(button)
            self._nav_buttons.append((button, page))

        side.addStretch(1)

        divider = QFrame(sidebar)
        divider.setObjectName("statusDivider")
        divider.setFixedHeight(1)
        side.addWidget(divider)

        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 8, 0, 0)
        status_row.setSpacing(8)
        self._status_dot = QFrame(sidebar)
        self._status_dot.setObjectName("statusDot")
        self._status_dot.setFixedSize(10, 10)
        status_row.addWidget(self._status_dot)
        self._side_status_label = QLabel("服务：已停止")
        self._side_status_label.setObjectName("sideStatusText")
        status_row.addWidget(self._side_status_label, 1)
        side.addLayout(status_row)

        content = QFrame(central)
        content.setObjectName("contentArea")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        self._stack = QStackedWidget(content)
        self._stack.setObjectName("pageStack")
        content_layout.addWidget(self._stack, 1)

        self._build_console_page()
        self._build_panel_page()
        self._build_config_page()
        self._build_log_page()

        root.addWidget(sidebar)
        root.addWidget(content, 1)

        self._toast_label = QLabel(central)
        self._toast_label.setObjectName("toastLabel")
        self._toast_label.setStyleSheet(style.toast_qss(error=False))
        self._toast_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self._toast_label.hide()
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._toast_label.hide)

        self.show_page(PAGE_CONSOLE)

    def _page_header(self, page: QWidget, title: str, subtitle: str) -> None:
        title_label = QLabel(title, page)
        title_label.setObjectName("pageTitle")
        subtitle_label = QLabel(subtitle, page)
        subtitle_label.setObjectName("pageSubtitle")
        page.layout().addWidget(title_label)
        page.layout().addWidget(subtitle_label)

    def _build_console_page(self) -> None:
        page = QWidget()
        page.setObjectName("page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(
            style.CONTENT_MARGIN_X,
            style.CONTENT_MARGIN_Y,
            style.CONTENT_MARGIN_X,
            style.CONTENT_MARGIN_Y,
        )
        layout.setSpacing(14)
        self._page_header(page, "控制台", "管理 edream 服务，并打开内置管理面板。")

        action_row = QHBoxLayout()
        action_row.setSpacing(12)
        self._start_button = QPushButton("启动服务", page)
        self._start_button.setProperty("variant", "primary")
        self._start_button.setMinimumHeight(style.ACTION_BUTTON_HEIGHT)
        self._start_button.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._start_button.clicked.connect(self._start_service)

        self._stop_button = QPushButton("停止服务", page)
        self._stop_button.setProperty("variant", "danger")
        self._stop_button.setMinimumHeight(style.ACTION_BUTTON_HEIGHT)
        self._stop_button.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._stop_button.clicked.connect(self._stop_service)

        action_row.addWidget(self._start_button, 1)
        action_row.addWidget(self._stop_button, 1)
        layout.addLayout(action_row)

        self._panel_button = QPushButton("打开管理面板", page)
        self._panel_button.setProperty("variant", "secondary")
        self._panel_button.setMinimumHeight(44)
        self._panel_button.clicked.connect(self._open_panel)
        layout.addWidget(self._panel_button)

        self._status_card = StatusCard(page)
        layout.addWidget(self._status_card)

        self._preview = LogView(
            compact=True,
            tail_limit=LOG_PREVIEW_LINES,
            with_controls=False,
            parent=page,
        )
        layout.addWidget(self._preview, 1)
        self._stack.addWidget(page)

    def _build_panel_page(self) -> None:
        page = QWidget()
        page.setObjectName("page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        toolbar = QFrame(page)
        toolbar.setObjectName("panelToolbar")
        bar = QHBoxLayout(toolbar)
        bar.setContentsMargins(12, 8, 12, 8)
        bar.setSpacing(8)

        back = QToolButton(toolbar)
        back.setText("返回控制台")
        back.setIcon(_standard_icon("SP_ArrowBack"))
        back.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        back.clicked.connect(lambda _checked=False: self._show_page(PAGE_CONSOLE))

        refresh = QToolButton(toolbar)
        refresh.setText("刷新")
        refresh.setIcon(_standard_icon("SP_BrowserReload"))
        refresh.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        refresh.clicked.connect(lambda _checked=False: self._refresh_panel())

        open_external = QToolButton(toolbar)
        open_external.setText("在浏览器打开")
        open_external.setIcon(_standard_icon("SP_ArrowUp"))
        open_external.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        open_external.clicked.connect(
            lambda _checked=False: self._open_panel_external()
        )

        bar.addWidget(back)
        bar.addWidget(refresh)
        bar.addWidget(open_external)
        bar.addStretch(1)

        self._panel_stack = QStackedWidget(page)
        self._panel_stack.setObjectName("panelStack")
        self._web_view = QWebEngineView(self._panel_stack)
        self._web_view.setObjectName("panelWebView")
        self._web_view.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._web_view.loadFinished.connect(self._on_panel_load_finished)

        overlay = QWidget(self._panel_stack)
        overlay.setObjectName("panelOverlay")
        overlay_layout = QVBoxLayout(overlay)
        overlay_layout.setContentsMargins(24, 24, 24, 24)
        overlay_layout.setSpacing(10)
        overlay_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._overlay_title = QLabel("服务未运行", overlay)
        self._overlay_title.setObjectName("overlayTitle")
        self._overlay_title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._overlay_detail = QLabel("启动服务后即可在此窗口打开管理面板。", overlay)
        self._overlay_detail.setObjectName("overlayDetail")
        self._overlay_detail.setWordWrap(True)
        self._overlay_detail.setMaximumWidth(420)
        self._overlay_detail.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        overlay_back = QPushButton("返回控制台", overlay)
        overlay_back.setProperty("variant", "secondary")
        overlay_back.clicked.connect(lambda _checked=False: self._show_page(PAGE_CONSOLE))
        overlay_back.setMaximumWidth(160)

        overlay_layout.addWidget(self._overlay_title)
        overlay_layout.addWidget(self._overlay_detail)
        overlay_layout.addWidget(overlay_back, 0, Qt.AlignmentFlag.AlignHCenter)

        self._panel_overlay = overlay
        self._panel_stack.addWidget(self._web_view)
        self._panel_stack.addWidget(self._panel_overlay)
        self._panel_stack.setCurrentWidget(self._panel_overlay)

        layout.addWidget(toolbar)
        layout.addWidget(self._panel_stack, 1)
        self._stack.addWidget(page)

    def _build_config_page(self) -> None:
        page = QWidget()
        page.setObjectName("page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(
            style.CONTENT_MARGIN_X,
            style.CONTENT_MARGIN_Y,
            style.CONTENT_MARGIN_X,
            style.CONTENT_MARGIN_Y,
        )
        layout.setSpacing(14)
        self._page_header(page, "配置", "修改服务参数后保存；运行中的服务需要重启。")

        self._config_form = ConfigForm(page)
        layout.addWidget(self._config_form, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(12)
        hint = QLabel("配置仅保存在本地，密钥输入框不回显内容。", page)
        hint.setObjectName("fieldHint")
        hint.setWordWrap(True)
        footer.addWidget(hint, 1)

        self._save_button = QPushButton("保存配置", page)
        self._save_button.setProperty("variant", "primary")
        self._save_button.setMinimumHeight(36)
        self._save_button.clicked.connect(self._save_config)
        footer.addWidget(self._save_button)
        layout.addLayout(footer)
        self._stack.addWidget(page)

    def _build_log_page(self) -> None:
        page = QWidget()
        page.setObjectName("page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(
            style.CONTENT_MARGIN_X,
            style.CONTENT_MARGIN_Y,
            style.CONTENT_MARGIN_X,
            style.CONTENT_MARGIN_Y,
        )
        layout.setSpacing(14)
        self._page_header(page, "日志", "最近 2000 行服务输出；清空视图不会删除缓冲区内容。")
        self._full_log = LogView(
            tail_limit=LOG_FULL_LINES, with_controls=True, parent=page
        )
        layout.addWidget(self._full_log, 1)
        self._stack.addWidget(page)

    def _build_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self._tray = None
            return

        menu = QMenu(self)
        self._tray_toggle_action: QAction | None = menu.addAction("隐藏窗口")
        self._tray_toggle_action.triggered.connect(self._toggle_window_visibility)
        self._tray_service_action: QAction | None = menu.addAction("启动服务")
        self._tray_service_action.triggered.connect(
            lambda _checked=False: self._start_service()
            if not self._service.running
            else self._stop_service()
        )
        self._tray_panel_action: QAction | None = menu.addAction("打开管理面板")
        self._tray_panel_action.triggered.connect(
            lambda _checked=False: self._open_panel()
        )
        menu.addSeparator()
        quit_action = menu.addAction("退出")
        quit_action.triggered.connect(self._quit_app)

        self._tray = QSystemTrayIcon(self._make_tray_icon(), self)
        self._tray.setContextMenu(menu)
        self._tray.setToolTip(style.APP_NAME)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    @staticmethod
    def _make_tray_icon() -> QIcon:
        """Qt 绘制的托盘图标：蓝底 + 三根白色信号条，不使用 emoji。"""
        pixmap = QPixmap(64, 64)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)

        painter.setBrush(QColor(style.PRIMARY))
        painter.drawRoundedRect(
            QRectF(4, 4, 56, 56), style.RADIUS_MD, style.RADIUS_MD
        )

        painter.setBrush(QColor(style.PRIMARY_FG))
        painter.drawRoundedRect(QRectF(18, 32, 7, 14), 3.5, 3.5)
        painter.drawRoundedRect(QRectF(28.5, 22, 7, 24), 3.5, 3.5)
        painter.drawRoundedRect(QRectF(39, 28, 7, 18), 3.5, 3.5)
        painter.end()
        return QIcon(pixmap)

    def _wire_logs(self) -> None:
        self._log_bridge = _LogBridge(self)
        self._log_bridge.line_received.connect(
            self._append_log_line, Qt.ConnectionType.QueuedConnection
        )
        self._logs.subscribe(self._log_bridge.line_received.emit)

    # ---------- 导航与面板 ----------
    def _show_page(self, index: int) -> None:
        self._stack.setCurrentIndex(index)
        active_nav = PAGE_CONSOLE if index == PAGE_PANEL else index
        for button, page in self._nav_buttons:
            button.setChecked(page == active_nav)

        if index == PAGE_LOG:
            self._full_log.set_lines(self._logs.lines(LOG_FULL_LINES))
        elif index == PAGE_CONSOLE:
            self._preview.set_lines(self._logs.lines(LOG_PREVIEW_LINES))
        elif index == PAGE_PANEL:
            self._sync_panel_overlay()

    def show_page(self, index: int) -> None:
        """公开入口，便于托盘或后续扩展复用。"""
        self._show_page(index)

    def _show_panel_message(self, title: str, detail: str) -> None:
        self._overlay_title.setText(title)
        self._overlay_detail.setText(detail)
        self._panel_stack.setCurrentWidget(self._panel_overlay)

    def _sync_panel_overlay(self) -> None:
        """服务停止时强制显示原生提示，避免 WebView 白屏。"""
        if not self._service.running:
            if self._panel_reason != "stopped":
                self._panel_reason = "stopped"
                self._show_panel_message(
                    "服务未运行", "启动服务后即可在此窗口打开管理面板。"
                )
            return

        if self._panel_reason == "stopped":
            if self._panel_url:
                self._panel_reason = "ready"
                self._panel_stack.setCurrentWidget(self._web_view)
            else:
                self._panel_reason = "idle"
                self._show_panel_message(
                    "尚未打开管理面板",
                    "返回控制台，点击「打开管理面板」加载 WebUI。",
                )

    def _load_panel(self, url: str) -> None:
        self._panel_url = url
        self._panel_reason = "loading"
        self._show_panel_message("正在加载管理面板…", f"正在连接 {url}")
        self._web_view.load(QUrl(url))

    def _on_panel_load_finished(self, ok: bool) -> None:
        if not ok:
            self._panel_reason = "failed"
            self._show_panel_message(
                "管理面板加载失败",
                "请确认服务正在运行，或查看日志获取详细信息。",
            )
            return
        if not self._service.running:
            self._panel_reason = "stopped"
            self._show_panel_message(
                "服务未运行", "启动服务后即可在此窗口打开管理面板。"
            )
            return
        self._panel_reason = "ready"
        self._panel_stack.setCurrentWidget(self._web_view)

    def _refresh_panel(self) -> None:
        if not self._service.running:
            self._set_status("服务未运行，无法刷新管理面板", error=True)
            return
        url = self._panel_url or webui_url(self._view)
        self._load_panel(url)

    def _open_panel_external(self) -> None:
        url = self._panel_url or webui_url(self._view)
        if not QDesktopServices.openUrl(QUrl(url)):
            self._set_status("无法打开系统浏览器，请检查默认浏览器设置", error=True)

    # ---------- 服务操作 ----------
    def _start_service(self) -> None:
        if self._busy or self._service.running:
            return
        self._busy = True
        self._set_status("正在启动服务…")
        self._refresh_state()
        try:
            # 面板是启动器的核心功能：启动前确保配置存在且 WebUI 已启用，
            # 否则服务照跑但端口不监听，「打开管理面板」永远连不上。
            rewritten = ensure_webui_enabled(self._config_path)
        except Exception as exc:
            self._set_status(f"配置文件无法读取或写入：{exc}", error=True)
            self._busy = False
            self._refresh_state()
            return

        if rewritten:
            self._view = self._load_view()
            self._config_form.load(self._view)

        try:
            self._service.start(self._config_path)
        except Exception as exc:
            self._set_status(f"服务启动失败：{exc}", error=True)
        else:
            self._stop_intentional = False
            self._was_crashed = False
            self._panel_reason = "idle"
            self._attach_log_stream()
            self._set_status(
                "服务已启动（已自动启用 WebUI）" if rewritten else "服务已启动"
            )
        finally:
            self._busy = False
            self._refresh_state()

    def _attach_log_stream(self) -> None:
        """通过 ServiceProcess.process 公开属性拿到 Popen，供日志线程消费合并流。"""
        proc = self._service.process
        if proc is None or getattr(proc, "stdout", None) is None:
            self._set_status("服务已启动，但无法连接日志流", error=True)
            return
        self._logs.attach(proc)

    def _stop_service(self) -> None:
        if self._busy:
            return
        self._busy = True
        self._stop_intentional = True
        self._set_status("正在停止服务…")
        self._refresh_state()
        try:
            self._service.stop()
            self._set_status("服务已停止")
        except Exception as exc:
            self._set_status(f"停止服务失败：{exc}", error=True)
        finally:
            self._busy = False
            self._refresh_state()

    def _open_panel(self) -> None:
        if self._busy:
            return
        if not self._service.running:
            self._panel_reason = "stopped"
            self._show_panel_message(
                "服务未运行", "请先启动服务，再打开管理面板。"
            )
            self._show_page(PAGE_PANEL)
            self._set_status("服务未运行，请先启动服务", error=True)
            return

        self._busy = True
        self._set_status("正在检查服务是否就绪…")
        self._refresh_state()

        port = int(self._view.webui_port)
        token = self._view.webui_token
        worker = _ReadyWorker(port, token, self)
        worker.ready.connect(self._on_ready)
        worker.finished.connect(self._on_ready_worker_finished)
        self._ready_worker = worker
        worker.start()

    def _on_ready(self, ok: bool) -> None:
        if not ok:
            self._panel_reason = "failed"
            self._show_panel_message(
                "服务尚未就绪",
                "请检查服务日志，确认 WebUI 启动后再打开管理面板。",
            )
            self._show_page(PAGE_PANEL)
            self._set_status("服务未就绪，请检查日志", error=True)
            return

        self._load_panel(webui_url(self._view))
        self._show_page(PAGE_PANEL)
        self._set_status("管理面板已就绪")

    def _on_ready_worker_finished(self) -> None:
        worker = self._ready_worker
        self._ready_worker = None
        self._busy = False
        if worker is not None:
            worker.deleteLater()
        self._refresh_state()

    # ---------- 配置与日志 ----------
    def _save_config(self) -> None:
        try:
            updated = load_config(self._config_path)
        except Exception as exc:
            self._set_status(f"读取配置失败：{exc}", error=True)
            return
        self._config_form.apply_to(updated)
        if not updated.webui_host:
            self._set_status("监听地址不能为空", error=True)
            return
        try:
            save_config(self._config_path, updated)
        except Exception as exc:
            self._set_status(f"保存配置失败：{exc}", error=True)
            return

        self._view = updated
        self._refresh_state()
        message = (
            "配置已保存，重启服务后生效"
            if self._service.running
            else "配置已保存"
        )
        self._set_status(message)
        self._toast(message)

    def _append_log_line(self, line: str) -> None:
        self._preview.append_line(line)
        self._full_log.append_line(line)

    # ---------- 刷新与提示 ----------
    def _refresh_state(self) -> None:
        running = self._service.running
        returncode = self._service.returncode
        crashed = (
            not running
            and returncode not in (None, 0)
            and not self._stop_intentional
        )
        if crashed and not self._was_crashed:
            self._set_status(f"服务异常退出（代码 {returncode}），请查看日志", error=True)
        self._was_crashed = crashed

        if running:
            state = "运行中"
        elif crashed:
            state = f"异常退出（代码 {returncode}）"
        else:
            state = "已停止"
        dot_color = (
            style.SUCCESS if running else style.DANGER if crashed else style.DOT_IDLE
        )
        self._status_dot.setStyleSheet(style.status_dot_qss(dot_color))
        self._status_dot.setToolTip(f"服务：{state}")
        self._side_status_label.setText(f"服务：{state}")
        self._status_card.set_data(
            status=state,
            port=int(self._view.webui_port),
            webui_address=webui_url(self._view),
        )

        can_start = not running and not self._busy
        can_stop = running and not self._busy
        can_panel = running and not self._busy
        self._start_button.setEnabled(can_start)
        self._stop_button.setEnabled(can_stop)
        self._panel_button.setEnabled(can_panel)
        self._save_button.setEnabled(not self._busy)

        if self._tray_service_action is not None:
            self._tray_service_action.setEnabled(not self._busy)
            self._tray_service_action.setText("停止服务" if running else "启动服务")
        if self._tray_panel_action is not None:
            self._tray_panel_action.setEnabled(can_panel)
        if self._tray_toggle_action is not None:
            self._tray_toggle_action.setText("隐藏窗口" if self.isVisible() else "显示窗口")

        self._sync_panel_overlay()

    def _set_status(self, text: str, *, error: bool = False, timeout: int = 8000) -> None:
        self.statusBar().setStyleSheet(style.statusbar_qss(error=error))
        self.statusBar().showMessage(text, timeout)

    def _toast(self, text: str, *, error: bool = False) -> None:
        self._toast_label.setText(text)
        self._toast_label.setStyleSheet(style.toast_qss(error=error))
        self._toast_label.adjustSize()
        parent = self.centralWidget()
        x = max(
            12, parent.width() - self._toast_label.width() - style.TOAST_MARGIN
        )
        y = max(
            12, parent.height() - self._toast_label.height() - style.TOAST_MARGIN
        )
        self._toast_label.move(x, y)
        self._toast_label.raise_()
        self._toast_label.show()
        self._toast_timer.start(style.TOAST_DURATION_MS)

    # ---------- 托盘与退出 ----------
    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._toggle_window_visibility()

    def _toggle_window_visibility(self, *_: object) -> None:
        if self.isVisible():
            self.hide()
        else:
            self.show()
            self.raise_()
            self.activateWindow()
        self._refresh_state()

    def _quit_app(self, *_: object) -> None:
        self._shutdown()

    def _shutdown(self) -> None:
        if self._closing:
            return
        self._closing = True
        worker = self._ready_worker
        if worker is not None and worker.isRunning():
            worker.requestInterruption()
            worker.wait(1500)
        try:
            self._service.stop()
        except Exception as exc:  # 退出路径不阻断；错误仍写入状态栏供排查
            self._set_status(f"退出时停止服务失败：{exc}", error=True)
        finally:
            if self._tray is not None:
                self._tray.hide()
            app = QApplication.instance()
            if app is not None:
                app.quit()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._tray is not None and not self._closing:
            if not self._tray_tip_shown:
                detail = (
                    "启动器已最小化到系统托盘，服务仍会继续运行。"
                    if self._service.running
                    else "启动器已最小化到系统托盘。"
                )
                QMessageBox.information(
                    self, "已最小化到托盘", f"{detail}\n右键托盘图标可显示窗口或退出。"
                )
                self._tray_tip_shown = True
            self.hide()
            event.ignore()
            return
        self._shutdown()
        event.accept()


def run_gui() -> int:
    """GUI 入口：构造 QApplication 与 MainWindow，返回事件循环退出码。"""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    app.setApplicationName(style.APP_NAME)
    app.setApplicationVersion(style.APP_VERSION)
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(style.application_qss())

    window = MainWindow()
    window.show()
    return int(app.exec())
