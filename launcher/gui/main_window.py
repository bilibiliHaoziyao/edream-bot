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
    QPalette,
    QPixmap,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from launcher.core import paths, readiness
from launcher.core.bootstrap import CoreManager
from launcher.core.config_editor import (
    ConfigView,
    default_view,
    ensure_webui_enabled,
    load_config,
    save_config,
    webui_url,
)
from launcher.core.log_buffer import LogBuffer
from launcher.core.paths import config_path
from launcher.core.process import ServiceProcess
from launcher.core.settings import LauncherSettings
from launcher.gui import ba, style
from launcher.gui.ba import BaCheckBox, ElidedLabel, SectionTitle, SkewButton
from launcher.gui.widgets import TOOLBAR_BUTTON_HEIGHT, ConfigForm, LogView, StatusCard

PAGE_CONSOLE = 0
PAGE_PANEL = 1
PAGE_CONFIG = 2
PAGE_LOG = 3
PAGE_CORE = 4
PAGE_ABOUT = 5

BILIBILI_URL = "https://b23.tv/6UtmCB0"
GITHUB_URL = "https://github.com/bilibiliHaoziyao/edream-bot"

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


class _CoreWorker(QThread):
    """在后台执行核心包的检查 / 下载 / 更新，避免阻塞 GUI 线程。"""

    progress = Signal(int, int)  # 已下载字节, 总字节（未知为 0）
    message = Signal(str)
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, manager: CoreManager, mode: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._manager = manager
        self._mode = mode

    def run(self) -> None:
        try:
            if self._mode == "check":
                status = self._manager.status(check_remote=True)
                self.done.emit(
                    {
                        "installed": status.installed,
                        "version": status.version,
                        "latest": status.latest,
                        "tag": status.tag,
                        "needs_update": status.needs_update,
                        "error": status.error,
                    }
                )
                return
            result = self._manager.install(
                progress=lambda done, total: self.progress.emit(done, total),
                report=self.message.emit,
            )
            self.done.emit(result)
        except Exception as exc:  # noqa: BLE001 — 失败原因原样回传给状态栏
            self.failed.emit(str(exc) or type(exc).__name__)


class MainWindow(QMainWindow):
    """启动器窗口：顶栏 + 堆叠页面 + 底部图标栏 + 系统托盘。"""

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
        self._core = CoreManager()
        self._core_worker: _CoreWorker | None = None
        self._core_latest = ""
        self._core_error = ""
        self._core_version = ""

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

        # 空壳启动器：首次进入先引导下载核心；之后按设置自动检查更新
        if paths.is_bundled():
            if not paths.core_ready():
                self._show_page(PAGE_CORE)
                self._set_status("首次运行需要下载核心组件")
            elif self._core.settings.auto_update:
                self._start_core_worker("check")

    # ---------- 构建 ----------
    def _load_view(self) -> ConfigView:
        try:
            return load_config(self._config_path)
        except Exception as exc:  # 配置文件异常时仍允许打开 GUI 修改配置
            self._init_error = f"读取配置失败：{exc}"
            return default_view()

    def _build_ui(self) -> None:
        central = ba.BaBackground(self)
        central.setObjectName("contentRoot")
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 顶栏：全程序唯一的主标题标志（现场绘制），右侧是服务状态与最近一条消息
        self._topbar = ba.TopBar(central)
        top = QHBoxLayout(self._topbar)
        top.setContentsMargins(36, 10, 36, 10)
        top.setSpacing(18)
        top.addWidget(
            ba.brand_logo_label("慕寒", "忆梦", 72, self._topbar),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        top.addStretch(1)

        # 最近一条消息右对齐贴在状态胶囊左侧，过长时省略并放进 tooltip
        self._status_message = ElidedLabel("", self._topbar)
        self._status_message.setObjectName("statusMessage")
        top.addWidget(self._status_message, 1, Qt.AlignmentFlag.AlignVCenter)

        pill = QFrame(self._topbar)
        pill.setObjectName("statusPill")
        pill_layout = QHBoxLayout(pill)
        pill_layout.setContentsMargins(12, 5, 14, 5)
        pill_layout.setSpacing(8)
        self._status_dot = QFrame(pill)
        self._status_dot.setObjectName("statusDot")
        self._status_dot.setFixedSize(10, 10)
        pill_layout.addWidget(self._status_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self._side_status_label = QLabel("服务：已停止", pill)
        self._side_status_label.setObjectName("statusText")
        pill_layout.addWidget(self._side_status_label)
        top.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(self._clear_status_message)
        root.addWidget(self._topbar)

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
        self._build_core_page()
        self._build_about_page()

        root.addWidget(content, 1)

        # 主功能导航：底部图标栏；管理面板页自带 WebUI 外壳，隐藏启动器的顶栏与底栏
        self._nav = ba.BottomNav(central)
        for text, icon_name, page in (
            ("控制台", "console", PAGE_CONSOLE),
            ("配置", "config", PAGE_CONFIG),
            ("日志", "logs", PAGE_LOG),
            ("核心", "core", PAGE_CORE),
            ("关于", "about", PAGE_ABOUT),
        ):
            item = self._nav.add_item(text, icon_name, page)
            item.clicked.connect(
                lambda _checked=False, target=page: self._show_page(target)
            )
        self._nav.finish()
        root.addWidget(self._nav)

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
        page.layout().addWidget(SectionTitle(title, page))
        subtitle_label = QLabel(subtitle, page)
        subtitle_label.setObjectName("pageSubtitle")
        subtitle_label.setWordWrap(True)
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

        # 入口卡：左侧服务概览，右侧两排 30° 主按钮
        self._status_card = StatusCard(page)
        actions = QVBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(10)
        action_row = QHBoxLayout()
        action_row.setSpacing(10)

        self._start_button = SkewButton(
            "启动服务", fill=style.BTN_CYAN, angle=style.ANGLE_CARD
        )
        self._start_button.setMinimumHeight(style.ACTION_BUTTON_HEIGHT)
        self._start_button.setMinimumWidth(150)
        self._start_button.clicked.connect(self._start_service)

        self._stop_button = SkewButton(
            "停止服务", fill=style.BTN_WHITE, angle=style.ANGLE_CARD, danger=True
        )
        self._stop_button.setMinimumHeight(style.ACTION_BUTTON_HEIGHT)
        self._stop_button.setMinimumWidth(150)
        self._stop_button.clicked.connect(self._stop_service)

        action_row.addWidget(self._start_button)
        action_row.addWidget(self._stop_button)
        actions.addLayout(action_row)

        self._panel_button = SkewButton(
            "打开管理面板", fill=style.BTN_PALE, angle=style.ANGLE_CARD
        )
        self._panel_button.setMinimumHeight(style.ACTION_BUTTON_HEIGHT)
        self._panel_button.clicked.connect(self._open_panel)
        actions.addWidget(self._panel_button)

        card_layout = self._status_card.content_layout()
        card_layout.addLayout(actions)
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

        # 密集工具条用 0° 平直按钮
        for text, slot in (
            ("返回控制台", lambda: self._show_page(PAGE_CONSOLE)),
            ("刷新", self._refresh_panel),
            ("在浏览器打开", self._open_panel_external),
        ):
            button = SkewButton(
                text, fill=style.BTN_PALE, angle=0, min_height=TOOLBAR_BUTTON_HEIGHT
            )
            button.clicked.connect(slot)
            bar.addWidget(button)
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

        overlay_back = SkewButton("返回控制台", fill=style.BTN_PALE)
        overlay_back.clicked.connect(lambda _checked=False: self._show_page(PAGE_CONSOLE))
        overlay_back.setFixedWidth(170)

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
        self._page_header(
            page,
            "配置",
            "常用设置都在这里，保存后需重启服务；关系、主动回复、会话隔离等进阶项在管理面板的配置页调整。",
        )

        self._config_form = ConfigForm(page)
        layout.addWidget(self._config_form, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(12)
        hint = QLabel("配置仅保存在本地，密钥输入框不回显内容。", page)
        hint.setObjectName("fieldHint")
        hint.setWordWrap(True)
        footer.addWidget(hint, 1)

        self._save_button = SkewButton("保存配置", fill=style.BTN_CYAN)
        self._save_button.setMinimumHeight(style.ACTION_BUTTON_HEIGHT)
        self._save_button.setMinimumWidth(150)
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

    def _build_core_page(self) -> None:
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
        self._page_header(
            page,
            "核心",
            "启动器本体是空壳：服务由这里下载的核心包提供，更新也走同一条路。",
        )

        card = QFrame(page)
        card.setObjectName("panel")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(20, 16, 20, 16)
        card_layout.setSpacing(10)

        self._core_status_label = QLabel("核心状态：检查中…", card)
        self._core_status_label.setObjectName("cardValue")
        self._core_status_label.setWordWrap(True)
        card_layout.addWidget(self._core_status_label)

        self._core_progress = QProgressBar(card)
        self._core_progress.setRange(0, 0)  # 总量未知时显示忙碌动画
        self._core_progress.setTextVisible(False)
        self._core_progress.setFixedHeight(8)
        self._core_progress.hide()
        card_layout.addWidget(self._core_progress)

        self._core_message = QLabel("", card)
        self._core_message.setObjectName("fieldHint")
        self._core_message.setWordWrap(True)
        card_layout.addWidget(self._core_message)

        action_row = QHBoxLayout()
        action_row.setSpacing(12)
        self._core_install_button = SkewButton("下载核心", fill=style.BTN_CYAN)
        self._core_install_button.clicked.connect(self._install_core)

        self._core_check_button = SkewButton("检查更新", fill=style.BTN_PALE)
        self._core_check_button.clicked.connect(self._check_core_update)

        action_row.addWidget(self._core_install_button, 1)
        action_row.addWidget(self._core_check_button, 1)
        card_layout.addLayout(action_row)
        layout.addWidget(card)

        mirror_title = QLabel("下载源（每行一个 GitHub 加速前缀）", page)
        mirror_title.setObjectName("groupTitle")
        layout.addWidget(mirror_title)

        self._mirror_editor = QPlainTextEdit(page)
        self._mirror_editor.setObjectName("logView")
        self._mirror_editor.setPlaceholderText(
            "https://gh-proxy.com/\nhttps://ghfast.top/"
        )
        self._mirror_editor.setFixedHeight(120)
        layout.addWidget(self._mirror_editor)

        options = QHBoxLayout()
        options.setSpacing(16)
        self._direct_first_check = BaCheckBox("优先直连 GitHub", page)
        self._auto_update_check = BaCheckBox("启动时自动检查核心更新", page)
        options.addWidget(self._direct_first_check)
        options.addWidget(self._auto_update_check)
        options.addStretch(1)
        self._save_settings_button = SkewButton("保存下载源设置", fill=style.BTN_PALE)
        self._save_settings_button.clicked.connect(self._save_core_settings)
        options.addWidget(self._save_settings_button)
        layout.addLayout(options)

        hint = QLabel(
            "下载源会在下载前并发测速，自动选最快的；失败时自动换下一个。",
            page,
        )
        hint.setObjectName("fieldHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch(1)
        self._stack.addWidget(page)

        self._load_core_settings()
        self._refresh_core_page()

    def _build_about_page(self) -> None:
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
        self._page_header(
            page, "关于", "慕寒忆梦启动器：下载核心、托管服务、打开管理面板。"
        )

        card = QFrame(page)
        card.setObjectName("panel")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(22, 18, 22, 18)
        card_layout.setSpacing(10)
        name = QLabel(style.APP_NAME, card)
        name.setObjectName("panelTitle")
        version = QLabel(f"版本 {style.APP_VERSION}", card)
        version.setObjectName("cardLabel")
        detail = QLabel(
            "24 小时在线的 AI 陪伴伙伴。启动器是空壳：服务由「核心」页下载的核心包提供；"
            "关系、主动回复、插件等进阶设置在管理面板里调整。",
            card,
        )
        detail.setObjectName("fieldHint")
        detail.setWordWrap(True)
        card_layout.addWidget(name)
        card_layout.addWidget(version)
        card_layout.addWidget(detail)

        links = QHBoxLayout()
        links.setContentsMargins(0, 6, 0, 0)
        links.setSpacing(12)
        bilibili = SkewButton("打开 B站主页", fill=style.BTN_CYAN)
        bilibili.setMinimumWidth(170)
        bilibili.clicked.connect(lambda _checked=False: self._open_url(BILIBILI_URL))
        github = SkewButton("打开 GitHub 仓库", fill=style.BTN_PALE)
        github.setMinimumWidth(170)
        github.clicked.connect(lambda _checked=False: self._open_url(GITHUB_URL))
        links.addWidget(bilibili)
        links.addWidget(github)
        links.addStretch(1)
        card_layout.addLayout(links)
        layout.addWidget(card)

        info = QFrame(page)
        info.setObjectName("panel")
        info_layout = QVBoxLayout(info)
        info_layout.setContentsMargins(22, 18, 22, 18)
        info_layout.setSpacing(10)
        for caption_text, value_text in (
            ("作者", "B站 UP 主 慕寒_Official"),
            ("许可证", "GPL-3.0-or-later"),
            ("界面", "蔚蓝档案（Blue Archive）风格 · 素材与图标来自 ba-frontend-style（MIT）"),
        ):
            row = QHBoxLayout()
            row.setSpacing(16)
            caption = QLabel(caption_text, info)
            caption.setObjectName("cardLabel")
            caption.setFixedWidth(56)
            value = QLabel(value_text, info)
            value.setObjectName("cardValue")
            value.setWordWrap(True)
            row.addWidget(caption, 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(value, 1)
            info_layout.addLayout(row)
        layout.addWidget(info)
        layout.addStretch(1)
        self._stack.addWidget(page)

    def _open_url(self, url: str) -> None:
        if not QDesktopServices.openUrl(QUrl(url)):
            self._set_status("无法打开链接，请检查系统默认浏览器设置", error=True)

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
        """Qt 绘制的托盘图标：藏青圆角底 + 三根青色信号条，不使用 emoji。"""
        pixmap = QPixmap(64, 64)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)

        painter.setBrush(QColor(style.NAVY))
        painter.drawRoundedRect(QRectF(4, 4, 56, 56), 12, 12)

        painter.setBrush(QColor(style.CYAN))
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
        # 管理面板页铺满窗口：WebUI 自带顶栏与底部图标栏，启动器不再叠一层
        chrome = index != PAGE_PANEL
        self._topbar.setVisible(chrome)
        self._nav.setVisible(chrome)
        self._nav.set_current(PAGE_CONSOLE if index == PAGE_PANEL else index)

        if index == PAGE_LOG:
            self._full_log.set_lines(self._logs.lines(LOG_FULL_LINES))
        elif index == PAGE_CONSOLE:
            self._preview.set_lines(self._logs.lines(LOG_PREVIEW_LINES))
        elif index == PAGE_PANEL:
            self._sync_panel_overlay()
        elif index == PAGE_CORE:
            self._refresh_core_page()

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
        if not paths.core_ready():
            self._show_page(PAGE_CORE)
            self._set_status("核心尚未下载，请先在「核心」页下载", error=True)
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
        try:
            self._config_form.apply_to(updated)
        except ValueError as exc:
            self._set_status(str(exc), error=True)
            return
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

    # ---------- 核心包 ----------

    def _load_core_settings(self) -> None:
        settings = self._core.settings
        self._mirror_editor.setPlainText("\n".join(settings.mirrors))
        self._direct_first_check.setChecked(settings.direct_first)
        self._auto_update_check.setChecked(settings.auto_update)

    def _save_core_settings(self) -> None:
        mirrors = [line.strip() for line in self._mirror_editor.toPlainText().splitlines()]
        settings = LauncherSettings(
            mirrors=mirrors,
            direct_first=self._direct_first_check.isChecked(),
            auto_update=self._auto_update_check.isChecked(),
        )
        settings.normalize()
        try:
            self._core.update_settings(settings)
        except Exception as exc:
            self._set_status(f"保存下载源设置失败：{exc}", error=True)
            return
        self._load_core_settings()
        message = f"下载源设置已保存（{len(settings.mirrors)} 个镜像）"
        self._set_status(message)
        self._toast(message)

    def _refresh_core_page(self) -> None:
        ready = paths.core_ready()
        version = self._core.installed_version()
        self._core_version = version
        if not paths.is_bundled():
            text = "核心状态：源码模式（直接用本机 Python 运行，无需下载）"
        elif ready:
            text = f"核心状态：已安装 v{version or '未知'}"
            if self._core_latest and self._core_latest != version:
                text += f"，发现新版本 v{self._core_latest}"
            elif self._core_error:
                text += "；暂时查不到最新版本，可稍后点「检查更新」"
        else:
            text = "核心状态：尚未下载。点击「下载核心」获取运行所需的全部组件。"
        self._core_status_label.setText(text)

        busy = self._core_worker is not None
        self._core_install_button.setEnabled(not busy)
        self._core_check_button.setEnabled(not busy)
        self._save_settings_button.setEnabled(not busy)
        if not paths.is_bundled():
            self._core_install_button.setText("下载核心")
        elif ready:
            self._core_install_button.setText("更新到最新版")
        else:
            self._core_install_button.setText("下载核心")

    def _start_core_worker(self, mode: str) -> None:
        if self._core_worker is not None:
            return
        worker = _CoreWorker(self._core, mode, self)
        worker.progress.connect(self._on_core_progress)
        worker.message.connect(self._on_core_message)
        worker.done.connect(lambda payload, mode=mode: self._on_core_done(mode, payload))
        worker.failed.connect(self._on_core_failed)
        worker.finished.connect(self._on_core_worker_finished)
        self._core_worker = worker
        self._core_progress.show()
        self._core_message.setText("正在检查更新…" if mode == "check" else "正在准备下载…")
        self._refresh_core_page()
        worker.start()

    def _install_core(self) -> None:
        if not paths.is_bundled():
            self._set_status("源码模式直接用本机 Python 运行，无需下载核心")
            return
        if self._service.running:
            self._set_status("请先停止服务，再更新核心", error=True)
            return
        self._start_core_worker("install")

    def _check_core_update(self) -> None:
        if not paths.is_bundled():
            self._set_status("源码模式没有可更新的核心包")
            return
        self._start_core_worker("check")

    def _on_core_progress(self, done: int, total: int) -> None:
        if total > 0:
            self._core_progress.setRange(0, total)
            self._core_progress.setValue(done)
            self._core_message.setText(
                f"正在下载：{done / 1024 / 1024:.1f} / {total / 1024 / 1024:.1f} MB"
            )
        else:
            self._core_progress.setRange(0, 0)
            self._core_message.setText(f"正在下载：{done / 1024 / 1024:.1f} MB")

    def _on_core_message(self, message: str) -> None:
        self._core_message.setText(message)
        self._set_status(message)

    def _on_core_done(self, mode: str, payload: dict) -> None:
        if mode == "check":
            self._core_latest = str(payload.get("latest") or "")
            self._core_error = str(payload.get("error") or "")
            if payload.get("needs_update"):
                self._set_status(
                    f"发现新核心 v{self._core_latest}（当前 v{payload.get('version')}）"
                )
            elif self._core_error:
                # 查不到最新版本时不能显示「已是最新」，否则用户会一直停在旧核心
                self._set_status(f"无法查询最新核心版本：{self._core_error}", error=True)
            elif payload.get("installed"):
                self._set_status("核心已是最新")
            else:
                self._set_status("尚未下载核心，请点击「下载核心」", error=True)
            return
        self._core_latest = ""
        self._core_error = ""
        self._core_message.setText(
            f"核心 v{payload.get('version')} 已就绪（来源 {payload.get('url')}）"
        )
        self._set_status(f"核心 v{payload.get('version')} 已就绪")
        self._toast("核心已就绪，可以启动服务")

    def _on_core_failed(self, reason: str) -> None:
        self._core_message.setText(f"失败：{reason}")
        self._set_status(f"核心操作失败：{reason}", error=True)

    def _on_core_worker_finished(self) -> None:
        worker = self._core_worker
        self._core_worker = None
        self._core_progress.hide()
        if worker is not None:
            worker.deleteLater()
        self._refresh_core_page()
        self._refresh_state()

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
            style.DOT_RUNNING
            if running
            else style.BADGE_BAD
            if crashed
            else style.DOT_IDLE
        )
        self._status_dot.setStyleSheet(style.status_dot_qss(dot_color))
        self._status_dot.setToolTip(f"服务：{state}")
        self._side_status_label.setText(f"服务：{state}")
        self._status_card.set_data(
            status=state,
            port=int(self._view.webui_port),
            webui_address=webui_url(self._view),
        )

        can_start = not running and not self._busy and paths.core_ready()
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
        """把最近一条消息写进顶栏：错误用红色文字，到时自动清空。"""
        self._status_message.setText(text)
        palette = self._status_message.palette()
        palette.setColor(
            QPalette.ColorRole.WindowText,
            QColor(style.ERROR if error else style.MUTED),
        )
        self._status_message.setPalette(palette)
        self._status_timer.start(timeout)

    def _clear_status_message(self) -> None:
        self._status_message.setText("")

    def _toast(self, text: str, *, error: bool = False) -> None:
        self._toast_label.setText(text)
        self._toast_label.setStyleSheet(style.toast_qss(error=error))
        self._toast_label.adjustSize()
        parent = self.centralWidget()
        x = max(12, (parent.width() - self._toast_label.width()) // 2)
        y = max(
            12,
            parent.height()
            - style.NAV_HEIGHT
            - self._toast_label.height()
            - style.TOAST_MARGIN,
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
        core_worker = self._core_worker
        if core_worker is not None and core_worker.isRunning():
            core_worker.requestInterruption()
            core_worker.wait(3000)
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
    app.setFont(style.ui_font())
    app.setPalette(style.application_palette())
    app.setStyleSheet(style.application_qss())

    window = MainWindow()
    window.show()
    return int(app.exec())
