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

import queue
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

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

# 看门狗：某一步超过 BLOCK_WARN 秒就认为「卡住了」，把主线程栈写进启动日志；
# 同一步每 BLOCK_REPEAT 秒再补一份（栈可能停在不同的深层调用上）。
WATCHDOG_INTERVAL = 1.0
BLOCK_WARN_SECONDS = 3.0
BLOCK_REPEAT_SECONDS = 15.0
LOG_FILE_NAME = "edream-startup.log"


def startup_log_path() -> Path:
    """启动日志位置：系统临时目录。

    特意**不用**应用目录：``paths.app_dir()`` 会建临时文件探测可写性，而这条
    探测本身可能被 Defender / 云端同步盘拖住——诊断日志不能依赖它。
    """
    return Path(tempfile.gettempdir()) / LOG_FILE_NAME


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
        self._step_name = "正在启动…"
        # 诊断状态：日志落盘与看门狗都在后台线程，GUI 线程只往队列里塞字符串
        # （GUI 线程做磁盘 IO 正是「未响应」的来源之一，诊断手段不能自己再加一个）
        self._log_queue: queue.SimpleQueue[str] = queue.SimpleQueue()
        self._pending: list[str] = []  # 看门狗要回显到窗口的行，由 GUI 线程消费
        self._pending_lock = threading.Lock()
        self._log_path: Path | None = None
        self._log_failed = False
        self._watchdog_stop = threading.Event()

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

        # 看门狗最后启动：它只读上面这些只读状态，不碰任何控件
        threading.Thread(
            target=self._watch_loop, name="startup-watchdog", daemon=True
        ).start()

    # ---------- 显示 ----------

    def step(self, text: str) -> None:
        """当前进行到哪一步；上一步明显耗时就在日志里标出来（定位慢在哪一步）。"""
        now = time.monotonic()
        cost = now - self._last_step_at
        self._last_step_at = now
        self._step_name = text
        if cost >= 0.5:
            self.log(f"    ↑ 上一步耗时 {cost:.1f} 秒")
        self._step.setText(text)
        self.log(text)
        self.pump()

    def log(self, text: str) -> None:
        """往日志区追加一行（带时间戳），同时排进落盘队列。

        还没进事件循环时手动刷一次（否则用户什么都看不到）；进了事件循环之后
        由 pump() 负责刷新——这里再无条件调 processEvents 会造成嵌套事件循环。
        落盘由看门狗线程做：窗口卡住时窗口不会重绘，只有文件日志还留得下证据。
        """
        self._log.appendPlainText(f"[{time.strftime('%H:%M:%S')}] {text}")
        self._log_queue.put(f"[{time.strftime('%H:%M:%S')}] {text}")
        self._flush_pending()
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
        self._flush_pending()

    # ---------- 诊断：落盘日志 + 看门狗 ----------

    def _watch_loop(self) -> None:
        """后台线程：把日志写进文件；某一步卡住超过阈值就 dump 主线程栈。

        为什么必须落盘：主线程一旦卡在阻塞调用里，窗口根本不重绘——屏幕上看
        到的「最后一行」只是最后一次成功绘制的内容，不一定是真正卡住的那步。
        """
        handle = None
        last_report_at = 0.0
        reported_step = ""
        while True:
            stopped = self._watchdog_stop.wait(WATCHDOG_INTERVAL)
            # 每轮都先把队列里积压的日志落盘：正常启动也能留下完整时间线
            handle = self._open_log_once(handle)
            self._drain_queue(handle)
            if stopped:
                self._write(handle, f"[{time.strftime('%H:%M:%S')}] 启动阶段结束")
                return
            blocked = time.monotonic() - self._last_step_at
            now = time.monotonic()
            if blocked < BLOCK_WARN_SECONDS:
                reported_step = ""
                continue
            if self._step_name == reported_step and now - last_report_at < BLOCK_REPEAT_SECONDS:
                continue
            reported_step = self._step_name
            last_report_at = now
            self._write(handle, self._hang_report(blocked))
            self._notify(
                f"[watchdog] 步骤「{self._step_name}」已阻塞 {blocked:.0f} 秒，主线程栈已写入启动日志"
            )

    def _open_log_once(self, handle):
        if handle is not None or self._log_path is not None or self._log_failed:
            return handle
        path = startup_log_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(path, "w", encoding="utf-8", buffering=1)
            handle.write(
                "# 慕寒忆梦启动器 · 启动日志\n"
                f"# 时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
                f"# 启动器: v{style.APP_VERSION}\n"
                f"# 平台: {sys.platform} / Python {sys.version.split()[0]}\n"
                f"# exe: {sys.executable}\n"
            )
            self._log_path = path
            self._notify(f"启动日志文件：{path}")
        except Exception:  # noqa: BLE001 — 日志写不出来也不能影响启动
            self._log_failed = True
            return None
        return handle

    def _drain_queue(self, handle) -> None:
        while True:
            try:
                line = self._log_queue.get_nowait()
            except queue.Empty:
                return
            self._write(handle, line)

    @staticmethod
    def _write(handle, text: str) -> None:
        if handle is None:
            return
        try:
            handle.write(text.rstrip("\n") + "\n")
        except Exception:  # noqa: BLE001
            pass

    def _hang_report(self, blocked: float) -> str:
        """卡住时的现场：当前步骤 + 主线程（与其它线程）的 Python 栈。"""
        frames = sys._current_frames()
        main_ident = threading.main_thread().ident
        parts = [
            "",
            f"===== [watchdog] 步骤「{self._step_name}」已阻塞 {blocked:.1f} 秒 =====",
            "主线程栈（最内层在最后一行）：",
        ]
        frame = frames.get(main_ident)
        parts.append(
            "".join(traceback.format_stack(frame)) if frame is not None else "（拿不到主线程栈）"
        )
        names = {thread.ident: thread.name for thread in threading.enumerate()}
        others = []
        for ident, stack_frame in frames.items():
            if ident == main_ident:
                continue
            others.append(
                f"--- 线程 {names.get(ident, '?')} ({ident}) ---\n"
                + "".join(traceback.format_stack(stack_frame))
            )
            if len(others) >= 4:
                break
        if others:
            parts.append("其它线程：")
            parts.extend(others)
        return "\n".join(parts) + "\n"

    def _notify(self, text: str) -> None:
        """从后台线程交给 GUI 线程回显（只入队，不碰控件）。"""
        with self._pending_lock:
            if len(self._pending) < 50:
                self._pending.append(f"[{time.strftime('%H:%M:%S')}] {text}")

    def _flush_pending(self) -> None:
        with self._pending_lock:
            lines = self._pending
            self._pending = []
        for line in lines:
            self._log.appendPlainText(line)

    def fail(self, summary: str, exc: BaseException | None = None) -> None:
        """启动失败：展示原因与日志路径，亮出「重试」。"""
        self._step.setText("启动失败")
        self._error.setText(summary)
        self._error.show()
        path = crashlog.write(summary, exc)
        if path is not None:
            self.log(f"崩溃日志已写入：{path}")
        if self._log_path is not None:
            self._error.setText(f"{summary}\n\n启动日志：{self._log_path}")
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
        self._watchdog_stop.set()  # 启动阶段结束：不再需要卡顿检测（否则会误报）
        self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        """主窗口还没出来就关掉启动窗口：必须让进程退出。

        否则进程带着单实例锁留在后台（无窗口、无托盘），之后每次双击都被判
        「已在运行」并在几秒后自行退出——用户看到的就是「启动器再也打不开」，
        只能去任务管理器杀进程。
        """
        if not self._handed_over:
            self._watchdog_stop.set()  # 进程要退出了：看门狗不用再盯
            app = QApplication.instance()
            if app is not None:
                app.quit()
                # 事件循环还没起来时 quit() 是空操作（启动窗口 show 之后的首次
                # processEvents 期间就可能收到关闭请求）：补一个 0 毫秒定时器，
                # 等 exec 起来立刻退出，不把进程留在后台。
                QTimer.singleShot(0, app.quit)
        event.accept()

    def _quit(self) -> None:
        self._watchdog_stop.set()
        app = QApplication.instance()
        if app is not None:
            app.quit()
