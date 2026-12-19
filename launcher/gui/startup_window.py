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

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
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

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(style.APP_NAME)
        self.resize(_START_WINDOW_WIDTH, _START_WINDOW_HEIGHT)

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
        """当前进行到哪一步（一行，窗口顶部）。"""
        self._step.setText(text)
        self.log(text)

    def log(self, text: str) -> None:
        """往日志区追加一行（带时间戳）。

        只在**没有运行中的事件循环**时手动 processEvents（启动窗口刚显示、还没进
        exec 的阶段）；一旦事件循环已起，再调 processEvents 会造成嵌套事件循环，
        回调重入、状态错乱——1.0.0.4 卡在第三行就是这个原因。
        """
        self._log.appendPlainText(f"[{time.strftime('%H:%M:%S')}] {text}")
        from PySide6.QtCore import QThread

        if QThread.currentThread().loopLevel() == 0:
            QApplication.processEvents()  # 还没进事件循环：手动刷一次让用户看得到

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

    def _quit(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.quit()
