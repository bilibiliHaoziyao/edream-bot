"""启动流程小窗口：双击 exe 后最先出现，显示启动步骤与日志，失败时说明原因。

用户报告：启动器「在后台运行但没有窗口、没有托盘」——构造主窗口的链路里任何
一环抛异常，进程都会静默退出。这个小窗口负责两件事：

1. **看得见**：它是双击后第一个出现的窗口，之后的每一步（读配置、建主窗口、
   托盘、自动检查更新）都往日志里打，卡在哪一步一眼可见；
2. **死得明白**：主窗口构造抛异常时，把异常与回溯显示在窗口里，并写崩溃日志
   （launcher.core.crashlog），用户可以直接截图反馈。

窗口极简：不依赖 BA 自绘部件与 WebEngine，只 QLabel + QPlainTextEdit，
避免「诊断窗口自己先崩」。主窗口就绪后接管，本窗口立即关闭。
"""

from __future__ import annotations

import time

from PySide6.QtCore import QEventLoop, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QFont
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from launcher.core import crashlog
from launcher.gui import style

_START_WINDOW_WIDTH = 560
_START_WINDOW_HEIGHT = 360


class StartupWindow(QWidget):
    """启动流程窗口：步骤 + 日志 + 失败原因。"""

    retry_requested = Signal()  # 用户点「重试」
    # processEvents 防重入：嵌套刷新会让回调重入、状态错乱
    _pumping = False

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(style.APP_NAME)
        self.resize(_START_WINDOW_WIDTH, _START_WINDOW_HEIGHT)
        self._last_step_at = time.monotonic()
        self._handed_over = False  # 主窗口已接管的标记（区分「用户关窗」与「程序交接」）

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)

        self._title = QLabel(f"{style.APP_NAME} v{style.APP_VERSION}", self)
        self._title.setObjectName("startupTitle")
        self._step = QLabel("正在启动…", self)
        self._step.setObjectName("startupStep")
        self._step.setWordWrap(True)
        layout.addWidget(self._title)
        layout.addWidget(self._step)

        self._log = QPlainTextEdit(self)
        self._log.setObjectName("logView")
        self._log.setReadOnly(True)
        self._log.setMaximumBlockCount(500)
        self._log.setFont(QFont("Consolas", 9))
        self._log.setPlaceholderText("启动日志…")
        layout.addWidget(self._log, 1)

        self._error = QLabel("", self)
        self._error.setObjectName("startupError")
        self._error.setWordWrap(True)
        self._error.hide()
        layout.addWidget(self._error)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self._retry_button = QPushButton("重试", self)
        self._retry_button.hide()
        self._retry_button.clicked.connect(self.retry_requested.emit)
        self._close_button = QPushButton("退出", self)
        self._close_button.clicked.connect(self._quit)
        buttons.addWidget(self._retry_button)
        buttons.addWidget(self._close_button)
        layout.addLayout(buttons)

    # ---------- 显示 ----------

    def step(self, text: str) -> None:
        """当前进行到哪一步；上一步明显耗时就在日志里标出来（定位慢在哪一步）。"""
        now = time.monotonic()
        cost = now - self._last_step_at
        self._last_step_at = now
        if cost >= 0.5:
            self.log(f"    ↑ 上一步耗时 {cost:.1f} 秒")
        self._step.setText(text)
        self.log(text)
        self.pump()

    def log(self, text: str) -> None:
        """往日志区追加一行（带时间戳）。

        还没进事件循环时手动刷一次（否则用户什么都看不到）；进了事件循环之后
        由 pump() 负责刷新——这里再无条件调 processEvents 会造成嵌套事件循环。
        """
        self._log.appendPlainText(f"[{time.strftime('%H:%M:%S')}] {text}")
        if QThread.currentThread().loopLevel() == 0:
            QApplication.processEvents()

    def pump(self) -> None:
        """强制刷一次界面：只处理绘制与定时器，不处理用户输入，并防重入。

        主窗口构造可能被系统放大到数秒（杀软首次扫描、字体枚举、DLL 延迟加载）；
        这期间不刷新，Windows 就把窗口标成「未响应」。用类级标志挡住
        processEvents 触发的回调再次进来。
        """
        if StartupWindow._pumping:
            return
        StartupWindow._pumping = True
        try:
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
        finally:
            StartupWindow._pumping = False

    def fail(self, summary: str, exc: BaseException | None = None) -> None:
        """启动失败：展示原因与日志路径，亮出「重试」。"""
        self._step.setText("启动失败")
        self._error.setText(summary)
        self._error.show()
        path = crashlog.write(summary, exc)
        if path is not None:
            self.log(f"崩溃日志已写入：{path}")
        self._retry_button.show()

    def begin_retry(self) -> None:
        """进入重试：清掉失败态，回到「正在启动…」。"""
        self._error.hide()
        self._error.clear()
        self._retry_button.hide()
        self._step.setText("正在启动…")

    def hand_over(self) -> None:
        """主窗口已就绪：标记交接后再关闭，避免 closeEvent 把进程一起退出。"""
        self._handed_over = True
        self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        """主窗口还没出来就关掉启动窗口：必须让进程退出。

        否则进程带着单实例锁留在后台（无窗口、无托盘），之后每次双击都被判
        「已在运行」并在几秒后自行退出——用户看到的就是「启动器再也打不开」，
        只能去任务管理器杀进程。
        """
        if not self._handed_over:
            app = QApplication.instance()
            if app is not None:
                app.quit()
                # 事件循环还没起来时 quit() 是空操作（启动窗口 show 之后的首次
                # processEvents 期间就可能收到关闭请求）：补一个 0 毫秒定时器，
                # 等 exec 起来立刻退出，不把进程留在后台。
                QTimer.singleShot(0, app.quit)
        event.accept()

    def _quit(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.quit()
