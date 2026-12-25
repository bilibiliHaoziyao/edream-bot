"""启动器主窗口：原生控制台 + WebView 管理面板套壳。

只消费 launcher.core 的公开契约；GUI 状态通过 QTimer 与 Qt 信号刷新。
"""

from __future__ import annotations

import dataclasses
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QObject,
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
    QPalette,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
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

if TYPE_CHECKING:  # 只用于类型标注：真导入会加载 Chromium，必须留到首次打开面板时
    from PySide6.QtWebEngineWidgets import QWebEngineView

from launcher import PINNED_CORE_VERSION
from launcher.core import paths, readiness, selfupdate
from launcher.core.autostart import Autostart, AutostartError
from launcher.core.bootstrap import CoreManager
from launcher.core.config_editor import (
    ConfigView,
    check_webui_exposure,
    default_view,
    ensure_webui_enabled,
    load_config,
    merge_dirty,
    save_config,
    webui_url,
)
from launcher.core.log_buffer import LogBuffer
from launcher.core.paths import config_path
from launcher.core.process import RESTART_EXIT_CODE, ServiceProcess
from launcher.core.settings import LauncherSettings
from launcher.gui import fluent, style
from launcher.gui.fluent import ElidedLabel, FluentCheckBox, FluentButton
from launcher.gui.widgets import TOOLBAR_BUTTON_HEIGHT, ConfigForm, LogView, StatusCard

PAGE_CONSOLE = 0
PAGE_PANEL = 1
PAGE_CONFIG = 2
PAGE_LOG = 3
PAGE_CORE = 4
PAGE_ABOUT = 5

BILIBILI_URL = "https://b23.tv/6UtmCB0"
GITHUB_URL = "https://github.com/bilibiliHaoziyao/edream-bot"
SINGLE_INSTANCE_KEY = "edream-launcher-single-instance"

POLL_INTERVAL_MS = 500
LOG_PREVIEW_LINES = 30
LOG_FULL_LINES = 2000
READY_TIMEOUT = 30.0
READY_POLL = 0.5
WORKER_SHUTDOWN_TIMEOUT = 15.0
# 数据目录探测（问文件系统「exe 目录能不能写」）最多等这么久：某些机器上这个
# 调用会长时间不返回（实测 >80 秒），主线程不能等它
DATA_DIR_TIMEOUT = 5.0


def _icon_resource_path() -> Path:
    """忆梦图标（app.png）在源码模式 / PyInstaller 打包模式下的位置。

    打包后 datas 把 app.png 复制到 ``_MEIPASS/launcher/assets/app.png``
    （onedir 即 ``_internal/launcher/assets/app.png``）；源码模式直接在
    ``launcher/assets/app.png``。两条路径都按「launcher/assets/app.png」拼。
    """
    bundled = getattr(sys, "_MEIPASS", None)
    if bundled:
        candidate = Path(bundled) / "launcher" / "assets" / "app.png"
        if candidate.is_file():
            return candidate
    return Path(__file__).resolve().parents[1] / "assets" / "app.png"


def app_icon() -> QIcon:
    """全程序统一图标：exe / 安装程序 / 快捷方式 / 任务栏 / 托盘 / 启动窗口共用。

    唯一来源是 launcher/assets/app.png（即用户给的图 2）。任务栏图标必须显式
    ``setWindowIcon``：Windows 上任务栏取的是窗口图标而非 exe 资源。
    """
    path = _icon_resource_path()
    if not path.is_file():
        return QIcon()
    return QIcon(str(path))


class _ReadyWorker(QThread):
    """在后台轮询就绪状态，避免 wait_ready 阻塞 GUI 线程。"""

    ready = Signal(bool, str)

    def __init__(self, port: int, token: str, host: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._port = port
        self._token = token
        self._host = host

    def run(self) -> None:
        deadline = time.monotonic() + READY_TIMEOUT
        reason = ""
        while not self.isInterruptionRequested():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            slice_timeout = min(READY_POLL, remaining)
            if slice_timeout < 0.01:
                break
            result = readiness.wait_ready(
                self._port,
                self._token,
                timeout=slice_timeout,
                poll=slice_timeout,
                host=self._host,
            )
            if result.ready:
                self.ready.emit(True, "")
                return
            reason = result.reason or reason
        self.ready.emit(False, reason)


class _StopWorker(QThread):
    """在后台停服务：优雅停机最多等 16 秒，放在 GUI 线程里窗口会直接假死。"""

    done = Signal(str)  # 失败原因；成功为空串

    def __init__(self, service: ServiceProcess, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._service = service

    def run(self) -> None:
        try:
            self._service.stop()
        except Exception as exc:  # noqa: BLE001 — 失败原因原样回给状态栏
            self.done.emit(str(exc) or type(exc).__name__)
            return
        self.done.emit("")


class _LogBridge(QObject):
    """把日志线程回调转成 Qt 信号，由 QueuedConnection 投递到 GUI 线程。"""

    line_received = Signal(str)


class _CoreWorker(QThread):
    """在后台执行核心包的检查 / 下载 / 更新 / 本地安装，避免阻塞 GUI 线程。"""

    progress = Signal(int, int)  # 已下载字节, 总字节（未知为 0）
    message = Signal(str)
    done = Signal(dict)
    failed = Signal(str)

    def __init__(
        self,
        manager: CoreManager,
        mode: str,
        parent: QObject | None = None,
        *,
        local_path: str = "",
    ) -> None:
        super().__init__(parent)
        self._manager = manager
        self._mode = mode
        self._local_path = local_path

    def run(self) -> None:
        try:
            if self._mode == "check":
                status = self._manager.status(
                    check_remote=True, cancel=self.isInterruptionRequested
                )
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
            if self._mode == "local":
                from pathlib import Path as _Path

                result = self._manager.install_local(
                    _Path(self._local_path), report=self.message.emit
                )
                self.done.emit(result)
                return
            result = self._manager.install(
                progress=lambda done, total: self.progress.emit(done, total),
                report=self.message.emit,
                cancel=self.isInterruptionRequested,
            )
            self.done.emit(result)
        except Exception as exc:  # noqa: BLE001 — 失败原因原样回传给状态栏
            self.failed.emit(str(exc) or type(exc).__name__)


class _ExitWorker(QThread):
    """退出前在后台停服务：优雅停机最多等 16 秒，放 GUI 线程里窗口会假死。"""

    def __init__(self, service: ServiceProcess, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._service = service

    def run(self) -> None:
        try:
            self._service.stop()
        except Exception:  # noqa: BLE001 — 退出路径：停不掉也要让进程走
            pass


class _LauncherUpdateWorker(QThread):
    """在后台查启动器自己的新版本，避免联网探测阻塞 GUI 线程。"""

    done = Signal(dict)

    def run(self) -> None:
        try:
            status = selfupdate.check(cancel=self.isInterruptionRequested)
        except Exception as exc:  # noqa: BLE001 — 失败原因原样回给状态栏
            self.done.emit({"error": str(exc) or type(exc).__name__})
            return
        self.done.emit(
            {
                "version": status.version,
                "latest": status.latest,
                "tag": status.tag,
                "url": status.url,
                "size": status.size,
                "needs_update": status.needs_update,
                "error": status.error,
            }
        )


class MainWindow(QMainWindow):
    """启动器窗口：顶栏 + 堆叠页面 + 底部图标栏 + 系统托盘。"""

    def __init__(self, parent: QWidget | None = None, *, startup=None) -> None:
        # 第一步打点必须在 super().__init__ 之前：窗口构造本身若因
        # 显卡驱动 / QtWebEngine 残留状态阻塞，用户至少能看到卡在这里
        self._startup = startup
        if self._startup is not None:
            self._startup.step("正在创建主窗口…")
        super().__init__(parent)
        if self._startup is not None:
            self._startup.step("正在设置窗口…")
        self.setWindowTitle(style.APP_NAME)
        self.resize(style.WINDOW_WIDTH, style.WINDOW_HEIGHT)
        self.setMinimumSize(style.MIN_WINDOW_WIDTH, style.MIN_WINDOW_HEIGHT)

        self._closing = False
        self._busy = False
        self._stop_intentional = False
        self._was_crashed = False
        self._restarting = False
        self._init_error: str | None = None
        self._panel_url: str | None = None
        self._panel_reason = "stopped"
        self._ready_worker: _ReadyWorker | None = None
        self._stop_worker: _StopWorker | None = None
        self._exit_worker: _ExitWorker | None = None
        self._tray: QSystemTrayIcon | None = None
        self._tray_tip_shown = False
        # 无系统托盘环境（远程桌面/服务会话）下 _build_tray 会提前返回，
        # 这几个 action 不会创建；_refresh_state 无条件访问，必须预置 None。
        self._tray_service_action: QAction | None = None
        self._tray_panel_action: QAction | None = None
        self._tray_toggle_action: QAction | None = None
        self._tray_autostart_action: QAction | None = None

        # 数据目录解析会做一次「建临时文件探测可写性」，在某些机器上（杀软、
        # 云端同步盘）可能明显耗时；单独打点，卡住时能直接指认这一步
        if self._startup is not None:
            self._startup.step("正在解析数据目录…")
        self._config_path: Path = config_path()
        if self._startup is not None:
            self._startup.step("正在读取配置…")
        self._service = ServiceProcess()
        self._logs = LogBuffer()
        self._view = self._load_view()
        self._form_initial = self._view
        if self._startup is not None:
            self._startup.step("正在读取核心设置…")
        self._core = CoreManager()
        self._core_worker: _CoreWorker | None = None
        self._launcher_worker: _LauncherUpdateWorker | None = None
        self._launcher_url = ""
        self._launcher_silent = False
        self._core_latest = ""
        self._core_error = ""
        self._core_version = ""
        self._core_updating = False
        self._core_unverified = False
        self._auto_update_pending = False
        self._autostart = Autostart()
        self._state_cache: dict[str, object] = {}

        if self._startup is not None:
            self._startup.step("正在构建界面…")
        self._build_ui()
        if self._startup is not None:
            self._startup.step("正在初始化系统托盘…")
        self._build_tray()
        self._wire_logs()

        self._load_form(self._view)
        self._preview.set_lines(self._logs.lines(LOG_PREVIEW_LINES))
        self._full_log.set_lines(self._logs.lines(LOG_FULL_LINES))

        self._timer = QTimer(self)
        self._timer.setInterval(POLL_INTERVAL_MS)
        self._timer.timeout.connect(self._refresh_state)
        self._timer.start()
        if self._startup is not None:
            self._startup.step("正在同步服务状态…")
        self._refresh_state()

        if self._init_error:
            self._set_status(self._init_error, error=True)
        elif paths.using_fallback():
            self._set_status(f"程序所在目录不可写，配置与核心已改用 {paths.app_dir()}")
        else:
            self._set_status("就绪")

        # 空壳启动器：首次进入先引导下载核心；之后按设置自动检查更新
        if paths.is_bundled():
            if not paths.core_ready():
                self._show_page(PAGE_CORE)
                self._set_status("首次运行需要下载核心组件")
            elif self._core.settings.auto_update:
                self._start_core_worker("check")
                self._start_launcher_worker(silent=True)

    # ---------- 构建 ----------
    @staticmethod
    def _config_error_text(exc: Exception) -> str:
        """读配置失败的可读提示；未知字段说明核心比启动器新，提示升级启动器。"""
        if isinstance(exc, TypeError):
            return f"读取配置失败：{exc}（配置可能来自更新的核心，请升级启动器）"
        return f"读取配置失败：{exc}"

    def _load_view(self) -> ConfigView:
        try:
            return load_config(self._config_path)
        except Exception as exc:  # 配置文件异常时仍允许打开 GUI 修改配置
            self._init_error = self._config_error_text(exc)
            return default_view()

    def _load_form(self, view: ConfigView) -> None:
        """把磁盘视图填进表单，并记下「表单初值」供保存时做脏检查。"""
        self._view = view
        self._form_initial = view
        self._config_form.load(view)

    def _build_ui(self) -> None:
        central = fluent.FluentBackground(self)
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 顶栏：全程序唯一的主标题标志（现场绘制），右侧是服务状态与最近一条消息
        self._topbar = fluent.FluentTopBar(central)
        top = QHBoxLayout(self._topbar)
        top.setContentsMargins(24, 10, 24, 10)
        top.setSpacing(12)
        top.addWidget(
            fluent.brand_mark_label("忆", self._topbar),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        brand_text = QVBoxLayout()
        brand_text.setContentsMargins(0, 0, 0, 0)
        brand_text.setSpacing(0)
        brand_name = QLabel("慕寒忆梦", self._topbar)
        brand_name.setObjectName("panelTitle")
        brand_caption = QLabel("EDREAM · LAUNCHER", self._topbar)
        brand_caption.setObjectName("cardLabel")
        brand_text.addWidget(brand_name)
        brand_text.addWidget(brand_caption)
        top.addLayout(brand_text)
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

        # 六个页面逐个构建；每页前打点并强制刷新——某一页若被系统放大到数秒
        # （首次加载 SVG、字体枚举），用户能看出是「构建哪个页面」慢，而不是「卡死」
        for label, builder in (
            ("控制台", self._build_console_page),
            ("管理面板", self._build_panel_page),
            ("配置", self._build_config_page),
            ("日志", self._build_log_page),
            ("核心", self._build_core_page),
            ("关于", self._build_about_page),
        ):
            if self._startup is not None:
                self._startup.step(f"正在构建「{label}」页…")
            builder()

        root.addWidget(content, 1)

        # 主功能导航：底部图标栏；管理面板页自带 WebUI 外壳，隐藏启动器的顶栏与底栏
        self._nav = fluent.NavigationBar(central)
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
        page.layout().addWidget(fluent.TitleLabel(title, page))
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

        self._start_button = FluentButton("启动服务", variant="primary")
        self._start_button.setMinimumHeight(style.ACTION_BUTTON_HEIGHT)
        self._start_button.setMinimumWidth(150)
        self._start_button.clicked.connect(self._start_service)

        self._stop_button = FluentButton("停止服务", variant="secondary", danger=True)
        self._stop_button.setMinimumHeight(style.ACTION_BUTTON_HEIGHT)
        self._stop_button.setMinimumWidth(150)
        self._stop_button.clicked.connect(self._stop_service)

        action_row.addWidget(self._start_button)
        action_row.addWidget(self._stop_button)
        actions.addLayout(action_row)

        self._panel_button = FluentButton("打开管理面板", variant="secondary")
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
            button = FluentButton(text, variant="secondary", compact=True)
            button.clicked.connect(slot)
            bar.addWidget(button)
        bar.addStretch(1)

        self._panel_stack = QStackedWidget(page)
        self._panel_stack.setObjectName("panelStack")
        # QtWebEngine 懒加载：QWebEngineView 首次实例化会初始化整个 Chromium
        # （GPU 探测、字体扫描，部分机器上十几秒），是启动「未响应」的主要元凶。
        # 这里先放占位页，首次真正要显示网页时（_ensure_web_view）才创建。
        self._web_view: QWebEngineView | None = None
        self._web_placeholder = QLabel("管理面板尚未加载", self._panel_stack)
        self._web_placeholder.setObjectName("overlayDetail")
        self._web_placeholder.setAlignment(Qt.AlignmentFlag.AlignHCenter)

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

        overlay_back = FluentButton("返回控制台", variant="secondary")
        overlay_back.clicked.connect(lambda _checked=False: self._show_page(PAGE_CONSOLE))
        overlay_back.setFixedWidth(170)

        overlay_layout.addWidget(self._overlay_title)
        overlay_layout.addWidget(self._overlay_detail)
        overlay_layout.addWidget(overlay_back, 0, Qt.AlignmentFlag.AlignHCenter)

        self._panel_overlay = overlay
        self._panel_stack.addWidget(self._web_placeholder)
        self._panel_stack.addWidget(self._panel_overlay)
        self._panel_stack.setCurrentWidget(self._panel_overlay)

        layout.addWidget(toolbar)
        layout.addWidget(self._panel_stack, 1)
        self._stack.addWidget(page)

    def _ensure_web_view(self) -> QWebEngineView:
        """首次真正需要显示网页时才创建 QWebEngineView（懒加载）。

        创建必然发生在这里（事件循环运行中）：Chromium 初始化再慢，界面也只是
        这一页在等，启动路径与其它页面不受影响。
        """
        if self._web_view is None:
            # 局部导入：QtWebEngineWidgets 一导入就会加载整个 Chromium（DLL + 初始化），
            # 放在模块顶部等于每次启动都付这笔账，是启动卡死的主要来源
            from PySide6.QtWebEngineWidgets import QWebEngineView as _QWebEngineView

            self._web_view = _QWebEngineView(self._panel_stack)
            self._web_view.setObjectName("panelWebView")
            self._web_view.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
            )
            self._web_view.loadFinished.connect(self._on_panel_load_finished)
            # 插到占位页之前，保持 overlay 始终是最后一页
            self._panel_stack.insertWidget(self._panel_stack.indexOf(self._web_placeholder), self._web_view)
        return self._web_view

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

        self._save_button = FluentButton("保存配置", variant="primary")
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
        self._core_install_button = FluentButton("下载核心", variant="primary")
        self._core_install_button.clicked.connect(self._install_core)

        self._core_check_button = FluentButton("检查更新", variant="secondary")
        self._core_check_button.clicked.connect(self._check_core_update)

        action_row.addWidget(self._core_install_button, 1)
        action_row.addWidget(self._core_check_button, 1)
        card_layout.addLayout(action_row)
        layout.addWidget(card)

        local_row = QHBoxLayout()
        local_row.setSpacing(12)
        self._core_local_button = FluentButton("本地安装核心…", variant="secondary")
        self._core_local_button.clicked.connect(self._install_core_local)
        local_row.addWidget(self._core_local_button)
        local_hint = QLabel("离线或手动下载了核心包？选本地 .zip 或已解压目录安装。", page)
        local_hint.setObjectName("fieldHint")
        local_hint.setWordWrap(True)
        local_row.addWidget(local_hint, 1)
        layout.addLayout(local_row)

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
        self._direct_first_check = FluentCheckBox("优先直连 GitHub", page)
        self._auto_update_check = FluentCheckBox("启动时自动检查更新（核心与启动器）", page)
        options.addWidget(self._direct_first_check)
        options.addWidget(self._auto_update_check)
        options.addStretch(1)
        self._save_settings_button = FluentButton("保存下载源设置", variant="secondary")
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
        version = QLabel(f"启动器版本 {style.APP_VERSION}", card)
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

        self._launcher_status_label = QLabel("启动器更新：点「检查启动器更新」查看", card)
        self._launcher_status_label.setObjectName("fieldHint")
        self._launcher_status_label.setWordWrap(True)
        card_layout.addWidget(self._launcher_status_label)

        update_row = QHBoxLayout()
        update_row.setContentsMargins(0, 4, 0, 0)
        update_row.setSpacing(12)
        self._launcher_check_button = FluentButton("检查启动器更新", variant="secondary")
        self._launcher_check_button.setMinimumWidth(170)
        self._launcher_check_button.clicked.connect(self._check_launcher_update)
        self._launcher_download_button = FluentButton("下载新版本", variant="primary")
        self._launcher_download_button.setMinimumWidth(170)
        self._launcher_download_button.clicked.connect(self._open_launcher_download)
        self._launcher_download_button.hide()  # 有新版本时才出现
        update_row.addWidget(self._launcher_check_button)
        update_row.addWidget(self._launcher_download_button)
        update_row.addStretch(1)
        card_layout.addLayout(update_row)

        links = QHBoxLayout()
        links.setContentsMargins(0, 6, 0, 0)
        links.setSpacing(12)
        bilibili = FluentButton("打开 B站主页", variant="primary")
        bilibili.setMinimumWidth(170)
        bilibili.clicked.connect(lambda _checked=False: self._open_url(BILIBILI_URL))
        github = FluentButton("打开 GitHub 仓库", variant="secondary")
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
            ("界面", "Microsoft Fluent 2 设计 · 图标来自 Fluent System Icons（MIT）"),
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

    # ---------- 启动器自更新 ----------

    def _start_launcher_worker(self, *, silent: bool = False) -> None:
        """后台查启动器新版本。``silent``：自动检查，查不到时不在状态栏报错。"""
        if self._launcher_worker is not None:
            return
        self._launcher_silent = silent
        worker = _LauncherUpdateWorker(self)
        worker.done.connect(self._on_launcher_checked)
        worker.finished.connect(self._on_launcher_worker_finished)
        self._launcher_worker = worker
        self._launcher_check_button.setEnabled(False)
        self._launcher_status_label.setText("启动器更新：正在检查…")
        worker.start()

    def _check_launcher_update(self) -> None:
        self._launcher_silent = False  # 手动点的：结果要明确回报
        self._start_launcher_worker()

    def _on_launcher_checked(self, payload: dict) -> None:
        self._launcher_url = str(payload.get("url") or "")
        version = str(payload.get("version") or style.APP_VERSION)
        if payload.get("needs_update"):
            latest = str(payload.get("latest") or "")
            self._launcher_status_label.setText(
                f"发现新启动器 v{latest}（当前 v{version}）。"
                "下载安装程序后运行即可升级，安装到当前目录会直接覆盖旧版本。"
            )
            self._launcher_download_button.show()
            self._set_status(f"发现新启动器 v{latest}")
        elif payload.get("error"):
            reason = str(payload.get("error") or "")
            self._launcher_status_label.setText(f"无法查询最新启动器版本：{reason}")
            self._launcher_download_button.hide()
            if not self._launcher_silent:
                self._set_status(f"无法查询最新启动器版本：{reason}", error=True)
        else:
            self._launcher_status_label.setText(f"启动器已是最新（v{version}）")
            self._launcher_download_button.hide()
            if not self._launcher_silent:
                self._set_status("启动器已是最新")

    def _open_launcher_download(self) -> None:
        if not self._launcher_url:
            self._set_status("没有可用的下载地址", error=True)
            return
        self._open_url(self._launcher_url)

    def _on_launcher_worker_finished(self) -> None:
        worker, self._launcher_worker = self._launcher_worker, None
        self._launcher_check_button.setEnabled(True)
        if worker is not None:
            worker.deleteLater()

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
        self._tray_autostart_action: QAction | None = menu.addAction("开机自动启动")
        self._tray_autostart_action.setCheckable(True)
        self._tray_autostart_action.setChecked(self._autostart.is_enabled())
        self._tray_autostart_action.triggered.connect(self._toggle_autostart)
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
        """托盘图标：与 exe / 安装程序 / 快捷方式同一套忆梦图标（app.png 取自图 2）。

        不再 QPainter 手绘：旧图标（藏青底三根信号条）与新图标不一致，用户一眼看出
        「托盘是旧的、桌面是新的」。打包后 app.png 随 datas 落在 _internal 下，
        源码模式在 launcher/assets/。
        """
        icon = app_icon()
        if icon.isNull():  # 极端情况（资源缺失）：退回 Qt 默认图标，至少不崩
            return QIcon()
        return icon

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
                self._panel_stack.setCurrentWidget(self._ensure_web_view())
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
        self._ensure_web_view().load(QUrl(url))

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
        self._panel_stack.setCurrentWidget(self._ensure_web_view())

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
        if self._core_updating:
            self._set_status("核心正在下载或更新，请等它完成后再启动服务", error=True)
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

        # 端口 / 令牌以磁盘最新值为准（表单里可能有未保存的修改，这里不动表单）
        try:
            self._view = load_config(self._config_path)
        except Exception as exc:
            self._set_status(self._config_error_text(exc), error=True)
            self._busy = False
            self._refresh_state()
            return

        # 端口被占用时服务起不来（或起来的是别人的服务），先给可读提示。
        # 这一段（取值 / 探测 / 暴露检查）必须整体兜住：端口值异常或主机名解析
        # 失败会让 _busy 永久停在 True，之后启动 / 停止 / 保存 / 打开面板全部失效，
        # 界面看起来就像「死了」。
        try:
            port = int(self._view.webui_port)
            occupied = readiness.port_in_use(port, self._view.webui_host)
            check_webui_exposure(self._view.webui_host, self._view.webui_token)
        except ValueError as exc:
            self._set_status(str(exc), error=True)
            self._busy = False
            self._refresh_state()
            return
        except OSError as exc:  # socket.gaierror 等端口探测失败
            self._set_status(f"无法检测端口 {self._view.webui_port}：{exc}", error=True)
            self._busy = False
            self._refresh_state()
            return
        if occupied:
            self._set_status(
                f"端口 {port} 已被占用，请先关闭占用它的程序，或在配置页修改端口",
                error=True,
            )
            self._busy = False
            self._refresh_state()
            return

        try:
            self._service.start(self._config_path)
        except Exception as exc:
            self._set_status(f"服务启动失败：{exc}", error=True)
        else:
            self._stop_intentional = False
            self._was_crashed = False
            self._panel_reason = "idle"
            self._attach_log_stream()
            # 服务起来后无条件重载视图与表单，否则探测与面板地址还是启动时的旧值
            try:
                self._load_form(load_config(self._config_path))
            except Exception as exc:
                self._set_status(self._config_error_text(exc), error=True)
            else:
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
        worker = _StopWorker(self._service, self)
        worker.done.connect(self._on_service_stopped)
        worker.finished.connect(self._on_stop_worker_finished)
        self._stop_worker = worker
        worker.start()

    def _on_service_stopped(self, error: str) -> None:
        if error:
            self._set_status(f"停止服务失败：{error}", error=True)
        else:
            self._set_status("服务已停止")

    def _on_stop_worker_finished(self) -> None:
        worker = self._stop_worker
        self._stop_worker = None
        self._busy = False
        if worker is not None:
            worker.deleteLater()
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

        try:
            port = int(self._view.webui_port)
            token = self._view.webui_token
            worker = _ReadyWorker(port, token, self._view.webui_host, self)
            worker.ready.connect(self._on_ready)
            worker.finished.connect(self._on_ready_worker_finished)
            self._ready_worker = worker
            worker.start()
        except Exception as exc:  # noqa: BLE001 — 任何异常都要复位，否则按钮永久禁用
            self._busy = False
            self._set_status(f"无法检查服务状态：{exc}", error=True)
            self._refresh_state()

    def _on_ready(self, ok: bool, reason: str = "") -> None:
        if not ok:
            self._panel_reason = "failed"
            self._show_panel_message(
                "服务尚未就绪",
                reason or "请检查服务日志，确认 WebUI 启动后再打开管理面板。",
            )
            self._show_page(PAGE_PANEL)
            self._set_status(
                f"服务未就绪：{reason}" if reason else "服务未就绪，请检查日志", error=True
            )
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
            disk = load_config(self._config_path)
        except Exception as exc:
            self._set_status(self._config_error_text(exc), error=True)
            return
        edited = dataclasses.replace(self._form_initial)
        try:
            self._config_form.apply_to(edited)
        except ValueError as exc:
            self._set_status(str(exc), error=True)
            return
        # 只写表单里真正改过的字段：保存期间 WebUI / 手工改过的同名字段不能被旧值覆盖
        merged = merge_dirty(disk, self._form_initial, edited)
        try:
            save_config(self._config_path, merged)
        except Exception as exc:
            self._set_status(f"保存配置失败：{exc}", error=True)
            return

        clamped = self._config_form.clamped_fields()
        self._load_form(merged)
        self._refresh_state()
        message = (
            "配置已保存，重启服务后生效"
            if self._service.running
            else "配置已保存"
        )
        if clamped:
            message += f"；以下字段超出可编辑范围，已保留原值：{'、'.join(clamped)}"
        self._set_status(message, error=bool(clamped))
        self._toast(message, error=bool(clamped))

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
        dropped = list(settings.dropped)  # update_settings 会再清洗一次，先把被丢弃的行记下来
        try:
            self._core.update_settings(settings)
        except Exception as exc:
            self._set_status(f"保存下载源设置失败：{exc}", error=True)
            return
        self._load_core_settings()
        message = f"下载源设置已保存（{len(settings.mirrors)} 个镜像）"
        problems: list[str] = []
        if dropped:
            problems.append(f"已忽略 {len(dropped)} 行（只接受 https 镜像）：{'、'.join(dropped)}")
        if not settings.mirrors:
            problems.append("镜像列表为空：只会从 GitHub 直连下载，被墙时可能很慢")
        if problems:
            message += "；" + "；".join(problems)
        self._set_status(message, error=bool(problems))
        self._toast(message, error=bool(problems))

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
            if self._core_unverified:
                text += "；上次安装未通过 sha256 校验（取不到官方校验值）"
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

    def _can_auto_update_core(self) -> bool:
        """自动更新前提：核心已装、服务没在跑、当前没有别的核心操作在跑。"""
        return (
            paths.is_bundled()
            and self._core.settings.auto_update
            and paths.core_ready()
            and not self._service.running
            and not self._busy
            and self._core_worker is None
        )

    def _start_core_worker(self, mode: str, *, local_path: str = "") -> None:
        if self._core_worker is not None:
            return
        worker = _CoreWorker(self._core, mode, self, local_path=local_path)
        worker.progress.connect(self._on_core_progress)
        worker.message.connect(self._on_core_message)
        worker.done.connect(lambda payload, mode=mode: self._on_core_done(mode, payload))
        worker.failed.connect(self._on_core_failed)
        worker.finished.connect(self._on_core_worker_finished)
        self._core_worker = worker
        self._core_updating = mode in ("install", "local")
        self._core_progress.show()
        label = {"check": "正在检查更新…", "local": "正在安装本地核心…"}.get(
            mode, "正在准备下载…"
        )
        self._core_message.setText(label)
        self._refresh_core_page()
        self._refresh_state()
        worker.start()

    def _install_core(self) -> None:
        if not paths.is_bundled():
            self._set_status("源码模式直接用本机 Python 运行，无需下载核心")
            return
        if self._service.running:
            self._set_status("请先停止服务，再更新核心", error=True)
            return
        self._start_core_worker("install")

    def _install_core_local(self) -> None:
        """本地安装核心：选本地 .zip 或已解压目录，校验后切换到 runtime/core。"""
        if not paths.is_bundled():
            self._set_status("源码模式直接用本机 Python 运行，无需安装核心")
            return
        if self._service.running:
            self._set_status("请先停止服务，再安装核心", error=True)
            return
        from PySide6.QtWidgets import QFileDialog

        selected, _filter = QFileDialog.getOpenFileName(
            self,
            "选择本地核心包",
            str(Path.home()),
            "核心包 (*.zip);;所有文件 (*)",
        )
        if not selected:
            return
        self._start_core_worker("local", local_path=selected)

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
                if self._can_auto_update_core():
                    # 自动更新核心：服务没在跑就后台直接下载安装，不用等用户点「更新」
                    self._auto_update_pending = True
                    self._set_status(f"发现新核心 v{self._core_latest}，正在自动更新…")
                    QTimer.singleShot(0, lambda: self._start_core_worker("install"))
            elif self._core_error:
                # 查不到最新版本时不能显示「已是最新」，否则用户会一直停在旧核心
                self._set_status(f"无法查询最新核心版本：{self._core_error}", error=True)
            elif payload.get("installed"):
                self._set_status("核心已是最新")
            else:
                self._set_status("尚未下载核心，请点击「下载核心」", error=True)
            return
        auto_updated = self._auto_update_pending
        self._auto_update_pending = False
        self._core_latest = ""
        self._core_error = ""
        self._core_unverified = not bool(payload.get("verified"))
        source = payload.get("url")
        message = f"核心 v{payload.get('version')} 已就绪（来源 {source}）"
        if self._core_unverified:
            message += "；未通过 sha256 校验（取不到官方校验值），建议联网后重新下载"
        self._core_message.setText(message)
        if auto_updated:
            self._set_status(f"核心已自动更新到 v{payload.get('version')}")
        else:
            self._set_status(message, error=self._core_unverified)
        self._toast(
            "核心已就绪，但未通过 sha256 校验" if self._core_unverified else "核心已就绪，可以启动服务",
            error=self._core_unverified,
        )

    def _on_core_failed(self, reason: str) -> None:
        self._core_message.setText(f"失败：{reason}")
        self._set_status(f"核心操作失败：{reason}", error=True)
        if "请升级启动器" in reason:
            # 核心要更新的启动器：顺手查一下启动器自己的新版本，在关于页给出下载入口
            self._start_launcher_worker(silent=True)

    def _on_core_worker_finished(self) -> None:
        worker = self._core_worker
        self._core_worker = None
        self._core_updating = False
        self._core_progress.hide()
        if worker is not None:
            worker.deleteLater()
        self._refresh_core_page()
        self._refresh_state()

    # ---------- 刷新与提示 ----------
    def _restart_after_exit(self) -> None:
        """服务因重启退出后拉起：先等服务进程收尾，再按正常启动流程重启。"""
        self._restarting = False
        if self._closing or self._service.running or self._busy:
            return
        self._stop_intentional = False
        self._start_service()

    def _refresh_state(self) -> None:
        running = self._service.running
        returncode = self._service.returncode
        restarting = returncode == RESTART_EXIT_CODE and not running
        if restarting and not self._restarting and not self._stop_intentional:
            # 服务通过 /restart 或定时重启退出：自动把服务重新拉起来
            self._restarting = True
            self._set_status("服务正在重启，稍后自动恢复…")
            QTimer.singleShot(600, self._restart_after_exit)
        crashed = (
            not running
            and returncode not in (None, 0, RESTART_EXIT_CODE)
            and not self._stop_intentional
        )
        if crashed and not self._was_crashed:
            self._set_status(f"服务异常退出（代码 {returncode}），请查看日志", error=True)
        self._was_crashed = crashed

        if running:
            state = "运行中"
        elif restarting:
            state = "重启中"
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
        # 每 500ms 刷新一次：只有值真的变了才 setText / setStyleSheet，
        # 否则会清掉用户在状态卡里选中的文本。
        if self._changed("service_state", state):
            self._status_dot.setStyleSheet(style.status_dot_qss(dot_color))
            self._status_dot.setToolTip(f"服务：{state}")
            self._side_status_label.setText(f"服务：{state}")
        self._status_card.set_data(
            status=state,
            port=int(self._view.webui_port),
            webui_address=webui_url(self._view),
            version=self._core_version_text(),
        )

        can_start = (
            not running and not self._busy and not self._core_updating and paths.core_ready()
        )
        can_stop = running and not self._busy
        can_panel = running and not self._busy
        self._start_button.setEnabled(can_start)
        self._stop_button.setEnabled(can_stop)
        self._panel_button.setEnabled(can_panel)
        self._save_button.setEnabled(not self._busy)

        if self._tray_service_action is not None:
            self._tray_service_action.setEnabled(not self._busy and not self._core_updating)
            self._tray_service_action.setText("停止服务" if running else "启动服务")
        if self._tray_panel_action is not None:
            self._tray_panel_action.setEnabled(can_panel)
        if self._tray_toggle_action is not None:
            self._tray_toggle_action.setText("隐藏窗口" if self.isVisible() else "显示窗口")

        self._sync_panel_overlay()

    def _changed(self, key: str, value: object) -> bool:
        """状态脏检查：值没变返回 False，调用方据此跳过 setText。"""
        if self._state_cache.get(key) == value:
            return False
        self._state_cache[key] = value
        return True

    def _core_version_text(self) -> str:
        """状态卡显示核心版本（启动器版本在关于页）；核心包没装时显示「未安装」。"""
        if not paths.is_bundled():
            from edream import __version__ as source_version

            return source_version
        return self._core.installed_version() or "未安装"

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
        # 只响应 Trigger：双击会先发一次 Trigger，再发 DoubleClick，两次都 toggle 会互相抵消
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._toggle_window_visibility()

    def _toggle_autostart(self, checked: bool) -> None:
        try:
            if checked:
                self._autostart.enable()
            else:
                self._autostart.disable()
        except (AutostartError, OSError) as exc:
            if self._tray_autostart_action is not None:
                self._tray_autostart_action.setChecked(self._autostart.is_enabled())
            self._set_status(f"设置开机自启失败：{exc}", error=True)
            return
        self._set_status("已开启开机自启" if checked else "已关闭开机自启")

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

    def _stop_workers(self) -> bool:
        """取消并等待后台线程；全部退出返回 True。

        线程还在跑就 ``app.quit()`` 会让 QThread 被析构，进程直接 abort。
        """
        pending = [
            worker
            for worker in (
                self._ready_worker,
                self._core_worker,
                self._stop_worker,
                self._launcher_worker,
            )
            if worker is not None
        ]
        for worker in pending:
            worker.requestInterruption()
        deadline = time.monotonic() + WORKER_SHUTDOWN_TIMEOUT
        for worker in pending:
            remaining = max(0.0, deadline - time.monotonic())
            if worker.isRunning():
                worker.wait(int(remaining * 1000))
        return all(not worker.isRunning() for worker in pending)

    def _shutdown(self) -> bool:
        """退出流程：先收后台任务，再把停服务放后台线程，立即返回。

        以前在关闭事件里同步 ``service.stop()``（优雅 8s + terminate 8s），窗口会
        冻结十几秒；用户只看到「关不掉」或「未响应」。现在先隐藏窗口并立即返回，
        服务停完再真正 quit。
        """
        if self._closing:
            return True
        if not self._stop_workers():
            self._set_status("后台任务仍在进行，已取消退出；请稍后再试", error=True)
            return False
        self._closing = True
        if self._tray is not None:
            self._tray.hide()
        if self._service.running:
            self.hide()  # 让用户立刻看到窗口关闭，不干等
            worker = _ExitWorker(self._service, self)
            worker.finished.connect(self._quit_now)
            self._exit_worker = worker
            worker.start()
            return True
        self._quit_now()
        return True

    def _quit_now(self) -> None:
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
        if not self._shutdown():
            event.ignore()
            return
        event.accept()


def _acquire_single_instance(app: QApplication) -> QLocalServer | None:
    """抢单实例：拿到本地套接字才允许起窗口，拿到不了返回 None。

    双实例会互踩核心目录（下载、切换、停机信号文件），必须只留一个。
    """
    server = QLocalServer(app)
    if server.listen(SINGLE_INSTANCE_KEY):
        return server
    probe = QLocalSocket()
    probe.connectToServer(SINGLE_INSTANCE_KEY)
    if probe.waitForConnected(500):
        probe.disconnectFromServer()
        return None
    # 连不上：多半是上次崩溃留下的死套接字，清掉重试一次
    QLocalServer.removeServer(SINGLE_INSTANCE_KEY)
    return server if server.listen(SINGLE_INSTANCE_KEY) else None


def _excepthook(exc_type, exc, exc_tb) -> None:
    """事件循环里未被捕获的异常：写崩溃日志并回显到 stderr，不让进程无声消失。"""
    import traceback

    from launcher.core import crashlog

    crashlog.write("运行期未捕获异常", exc)
    # console=False 打包后 stderr 可能仍是 None：直接 print 会二次抛
    # AttributeError，把回溯吞掉。有流才写，没有就只靠 crashlog。
    stream = sys.stderr
    if stream is not None:
        try:
            traceback.print_exception(exc_type, exc, exc_tb, file=stream)
        except Exception:  # noqa: BLE001 — 连回溯写不出去也不能再抛
            pass


def run_gui() -> int:
    """GUI 入口：外层兜底 + 事件循环驱动的分步构造。

    外层兜底覆盖「连启动窗口都还没建起来」的阶段（Qt 平台插件缺失、
    QApplication 构造失败、样式/字体加载异常）：写崩溃日志并返回非 0，
    不让 exe 静默退出。窗口建起来之后的失败由启动窗口负责显示。
    """
    try:
        return _run_gui_impl()
    except BaseException as exc:  # noqa: BLE001 — 兜底：绝不能无声退出
        if isinstance(exc, KeyboardInterrupt):
            return 0
        from launcher.core import crashlog

        crashlog.write("GUI 启动失败（启动窗口未建立）", exc)
        try:
            print(f"启动器无法启动：{type(exc).__name__}: {exc}", file=sys.stderr)
        except Exception:  # noqa: BLE001 — stderr 为 None 时忽略
            pass
        return 1


def _run_gui_impl() -> int:
    """先显示启动窗口并进入事件循环，再把构造主窗口分步排进事件循环。

    1.0.0.3 的教训：主窗口构造与各准备步骤都跑在 ``app.exec()`` 之前，事件循环
    没泵消息——只要任何一步耗时（QtWebEngine 初始化、读目录、杀软扫描），Windows
    就把窗口标成「未响应」，用户以为程序死了。现在：

    1. 启动窗口先显示，**立即进入事件循环**；
    2. 之后每个阶段（单实例锁 → 构造主窗口 → 显示）通过 ``QTimer.singleShot(0, …)``
       排进事件循环依次执行，阶段之间消息得以处理；
    3. 构造期间每一步都经 ``StartupWindow.pump()`` 强制刷新，慢步骤也看得见；
    4. 构造失败落在启动窗口里（原因 + 重试），事件循环不中断。
    """
    from launcher.gui.startup_window import StartupWindow

    # QtWebEngine 硬性要求：必须在 QApplication 创建之前设置，否则 Chromium
    # 初始化会挂起（Windows 上表现为窗口「未响应」）。尽管 WebEngine 现在是懒加载，
    # 只要用户点开管理面板就会用到它，这个属性得先摆好。
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    app.setApplicationName(style.APP_NAME)
    app.setApplicationVersion(style.APP_VERSION)
    # 任务栏/窗口标题栏图标：Windows 取窗口图标而不是 exe 资源，必须显式设置，
    # 否则出现「桌面图标是新的、任务栏还是默认图标」的不一致。
    app.setWindowIcon(app_icon())
    app.setQuitOnLastWindowClosed(False)
    # 全局字体 / 调色板 / 样式表：漏了它们界面会退化成系统默认样式
    app.setFont(style.ui_font())
    app.setPalette(style.application_palette())
    app.setStyleSheet(style.application_qss())
    sys.excepthook = _excepthook  # 运行期未捕获异常写崩溃日志，不让进程无声消失

    startup = StartupWindow()
    startup.show()
    startup.log(f"启动器 v{style.APP_VERSION}（内置核心版本 {PINNED_CORE_VERSION}）")

    state: dict[str, object] = {"failed": False}
    window: MainWindow | None = None

    def finish_failure(exc: BaseException) -> None:
        state["failed"] = True
        summary = f"启动失败：{type(exc).__name__}: {exc}"
        startup.log(summary)
        startup.fail(
            f"{summary}\n"
            "常见原因：显示驱动或 QtWebEngine 初始化失败、配置文件损坏、目录不可写。\n"
            "可点击「重试」再试一次；仍失败请把上方日志或崩溃日志文件反馈给开发者。",
            exc,
        )

    def step_single_instance() -> None:
        startup.step("检查单实例锁…")
        if _acquire_single_instance(app) is None:
            startup.step("启动器已在运行（单实例锁被占用）")
            startup.log("如果确认没有别的启动器实例，可以结束那个进程后重试，或重启电脑。")
            QTimer.singleShot(3000, app.quit)  # 留出读提示的时间
            return
        QTimer.singleShot(0, step_data_dir)

    def step_data_dir() -> None:
        """数据目录探测放后台线程，最多等 DATA_DIR_TIMEOUT 秒。

        这个探测要问文件系统「exe 所在目录能不能写」。实测（1.0.0.7 看门狗栈）：
        装在 ``C:\\Program Files`` 的机器上，这个调用会长时间不返回，主线程一旦
        同步等它就是整窗「未响应」。超时就强制回退到用户数据目录，启动继续。
        """
        startup.step("正在检查数据目录…")
        finished = threading.Event()

        def probe() -> None:
            try:
                paths.app_dir()
            except Exception:  # noqa: BLE001 — 探测失败按「不可写」处理，走回退
                pass
            finally:
                finished.set()

        threading.Thread(target=probe, name="data-dir-probe", daemon=True).start()
        deadline = time.monotonic() + DATA_DIR_TIMEOUT
        while not finished.is_set() and time.monotonic() < deadline:
            startup.pump()
            time.sleep(0.05)
        if not finished.is_set():
            target = paths.force_fallback_dir()
            startup.log(f"数据目录探测超过 {DATA_DIR_TIMEOUT:.0f} 秒未返回，本次改用 {target}")
        QTimer.singleShot(0, step_build)

    def step_build() -> None:
        startup.begin_retry()
        try:
            startup.step("正在加载配置并构建主窗口…")
            built = MainWindow(startup=startup)
        except BaseException as exc:  # noqa: BLE001 — 构造失败也要死得明白
            if isinstance(exc, KeyboardInterrupt):
                raise
            finish_failure(exc)
            return
        nonlocal window
        window = built
        QTimer.singleShot(0, step_show)

    def step_show() -> None:
        if window is None:  # 防御：不应发生
            return
        startup.step("启动完成，正在打开主窗口…")
        from launcher.core import crashlog  # 成功路径才需要

        crashlog.clear()  # 走到这一步说明启动成功：上一份崩溃日志已过期
        window.show()
        startup.hand_over()  # 标记交接再关闭：不能触发进程退出

    def retry() -> None:
        QTimer.singleShot(0, step_build)

    startup.retry_requested.connect(retry)
    QTimer.singleShot(0, step_single_instance)
    exit_code = int(app.exec())
    return 1 if state["failed"] and exit_code == 0 else exit_code
