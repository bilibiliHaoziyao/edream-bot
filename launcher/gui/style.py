"""启动器视觉令牌与 QSS：AstrBot 风格，色值集中在此处定义。

其余 GUI 模块只允许引用本文件的常量或样式函数，不写裸色值。
"""

from __future__ import annotations

APP_NAME = "慕寒忆梦 · 启动器"
APP_VERSION = "0.3.1"

# 窗口与布局刻度
WINDOW_WIDTH = 1100
WINDOW_HEIGHT = 720
MIN_WINDOW_WIDTH = 900
MIN_WINDOW_HEIGHT = 600
SIDEBAR_WIDTH = 180
NAV_BUTTON_HEIGHT = 40
ACTION_BUTTON_HEIGHT = 52
CONTENT_MARGIN_X = 28
CONTENT_MARGIN_Y = 24
TOAST_MARGIN = 20
TOAST_DURATION_MS = 2600

RADIUS_SM = 8
RADIUS_MD = 12
RADIUS_DOT = 5

# 色板：深色侧栏 + 浅色内容区 + 蓝主色
BG = "#f5f7fa"
SURFACE = "#ffffff"
SURFACE_MUTED = "#eef2f7"
SIDEBAR_BG = "#1b2735"
SIDEBAR_HOVER = "#24364a"
SIDEBAR_ACTIVE = "#2d4a68"
SIDEBAR_DIVIDER = "#32445a"

TEXT = "#1f2937"
TEXT_MUTED = "#64748b"
TEXT_ON_DARK = "#e8eef5"
TEXT_ON_DARK_MUTED = "#9fb0c3"

PRIMARY = "#0084ff"
PRIMARY_HOVER = "#0072db"
PRIMARY_PRESSED = "#005fbe"
PRIMARY_FG = "#ffffff"

BORDER = "#dce3eb"
BORDER_STRONG = "#cbd5e1"
SUCCESS = "#20a778"
DANGER = "#d92d20"
DOT_IDLE = "#94a3b8"
LOG_BG = "#111c27"
LOG_TEXT = "#d6e2ee"

# 字体栈：中文桌面应用优先使用系统自带字体
FONT_STACK = (
    '"Microsoft YaHei UI", "PingFang SC", "Noto Sans SC", "Segoe UI", sans-serif'
)
MONO_STACK = '"Cascadia Mono", Consolas, "Microsoft YaHei UI", monospace'


def application_qss() -> str:
    """全局静态样式：侧栏、页面、卡片、表单、日志、工具条、菜单、滚动条。"""
    return f"""
* {{
    font-family: {FONT_STACK};
    font-size: 13px;
    color: {TEXT};
}}

QMainWindow {{
    background: {BG};
}}

QWidget#contentRoot, QWidget#page {{
    background: {BG};
}}

QFrame#contentArea {{
    background: {BG};
    border: 0;
}}

QLabel#pageTitle {{
    font-size: 22px;
    font-weight: 600;
    color: {TEXT};
}}

QLabel#pageSubtitle {{
    font-size: 13px;
    color: {TEXT_MUTED};
}}

/* 侧栏 */
QFrame#sidebar {{
    background: {SIDEBAR_BG};
    border: 0;
}}

QLabel#brandTitle {{
    font-size: 16px;
    font-weight: 600;
    color: {TEXT_ON_DARK};
    letter-spacing: 0.5px;
}}

QLabel#brandSubtitle {{
    font-size: 11px;
    color: {TEXT_ON_DARK_MUTED};
}}

QLabel#sideHint {{
    font-size: 11px;
    color: {TEXT_ON_DARK_MUTED};
    padding-top: 10px;
}}

QPushButton[nav="true"] {{
    background: transparent;
    color: {TEXT_ON_DARK_MUTED};
    border: 1px solid transparent;
    border-radius: {RADIUS_SM}px;
    padding: 8px 12px;
    text-align: left;
    font-size: 14px;
}}

QPushButton[nav="true"]:hover {{
    background: {SIDEBAR_HOVER};
    color: {TEXT_ON_DARK};
}}

QPushButton[nav="true"]:checked {{
    background: {SIDEBAR_ACTIVE};
    color: {PRIMARY_FG};
    border-color: {SIDEBAR_ACTIVE};
}}

QFrame#statusDivider {{
    background: {SIDEBAR_DIVIDER};
    border: 0;
}}

QLabel#sideStatusText {{
    font-size: 12px;
    color: {TEXT_ON_DARK_MUTED};
}}

/* 按钮 */
QPushButton[variant="primary"] {{
    background: {PRIMARY};
    color: {PRIMARY_FG};
    border: 1px solid {PRIMARY};
    border-radius: {RADIUS_SM}px;
    padding: 8px 18px;
    font-size: 14px;
    font-weight: 600;
}}

QPushButton[variant="primary"]:hover {{
    background: {PRIMARY_HOVER};
    border-color: {PRIMARY_HOVER};
}}

QPushButton[variant="primary"]:pressed {{
    background: {PRIMARY_PRESSED};
    border-color: {PRIMARY_PRESSED};
}}

QPushButton[variant="secondary"] {{
    background: {SURFACE};
    color: {TEXT};
    border: 1px solid {BORDER_STRONG};
    border-radius: {RADIUS_SM}px;
    padding: 8px 18px;
    font-size: 14px;
}}

QPushButton[variant="secondary"]:hover {{
    background: {SURFACE_MUTED};
}}

QPushButton[variant="danger"] {{
    background: {SURFACE};
    color: {DANGER};
    border: 1px solid {BORDER_STRONG};
    border-radius: {RADIUS_SM}px;
    padding: 8px 18px;
    font-size: 14px;
    font-weight: 600;
}}

QPushButton[variant="danger"]:hover {{
    background: {DANGER};
    color: {PRIMARY_FG};
    border-color: {DANGER};
}}

QPushButton[variant="danger"]:pressed {{
    background: {DANGER};
    color: {PRIMARY_FG};
    border-color: {DANGER};
}}

QPushButton:disabled {{
    background: {SURFACE_MUTED};
    color: {TEXT_MUTED};
    border-color: {BORDER};
}}

QPushButton:focus {{
    outline: 1px solid {PRIMARY};
}}

/* 状态卡 */
QFrame#statusCard {{
    background: {SURFACE};
    border: 1px solid {BORDER};
    border-radius: {RADIUS_MD}px;
}}

QLabel#cardLabel {{
    font-size: 12px;
    color: {TEXT_MUTED};
}}

QLabel#cardValue {{
    font-size: 15px;
    font-weight: 600;
    color: {TEXT};
}}

/* 日志 */
QFrame#logFrame {{
    background: {SURFACE};
    border: 1px solid {BORDER};
    border-radius: {RADIUS_MD}px;
}}

QLabel#logTitle {{
    font-size: 14px;
    font-weight: 600;
    color: {TEXT};
}}

QPlainTextEdit#logView {{
    background: {LOG_BG};
    color: {LOG_TEXT};
    border: 1px solid {LOG_BG};
    border-radius: {RADIUS_SM}px;
    padding: 8px;
    font-family: {MONO_STACK};
    font-size: 12px;
    selection-background-color: {PRIMARY};
    selection-color: {PRIMARY_FG};
}}

QCheckBox {{
    spacing: 8px;
    color: {TEXT_MUTED};
}}

QCheckBox::indicator {{
    width: 14px;
    height: 14px;
    border: 1px solid {BORDER_STRONG};
    border-radius: 3px;
    background: {SURFACE};
}}

QCheckBox::indicator:checked {{
    background: {PRIMARY};
    border-color: {PRIMARY};
}}

QCheckBox::indicator:hover {{
    border-color: {PRIMARY};
}}

/* 配置 */
QScrollArea#configScroll {{
    background: transparent;
    border: 0;
}}

QWidget#configHost {{
    background: {SURFACE};
    border: 1px solid {BORDER};
    border-radius: {RADIUS_MD}px;
}}

QLabel#groupTitle {{
    font-size: 14px;
    font-weight: 600;
    color: {TEXT};
    padding-bottom: 6px;
    border-bottom: 1px solid {BORDER};
}}

QLabel#fieldHint {{
    font-size: 12px;
    color: {TEXT_MUTED};
}}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {SURFACE};
    color: {TEXT};
    border: 1px solid {BORDER_STRONG};
    border-radius: {RADIUS_SM}px;
    padding: 6px 10px;
    min-height: 18px;
}}

QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border-color: {PRIMARY};
}}

QComboBox::drop-down {{
    border: 0;
    width: 22px;
}}

QPlainTextEdit#configText {{
    background: {SURFACE};
    color: {TEXT};
    border: 1px solid {BORDER_STRONG};
    border-radius: {RADIUS_SM}px;
    padding: 6px 10px;
}}

QPlainTextEdit#configText:focus {{
    border-color: {PRIMARY};
}}

QFrame#serverCard {{
    background: {SURFACE_MUTED};
    border: 1px solid {BORDER};
    border-radius: {RADIUS_SM}px;
}}

QLabel#serverTitle {{
    font-size: 13px;
    font-weight: 600;
    color: {TEXT};
}}

/* WebView 面板 */
QFrame#panelToolbar {{
    background: {SURFACE};
    border: 0;
    border-bottom: 1px solid {BORDER};
}}

QToolButton {{
    background: transparent;
    color: {TEXT};
    border: 1px solid transparent;
    border-radius: {RADIUS_SM}px;
    padding: 6px 10px;
}}

QToolButton:hover {{
    background: {SURFACE_MUTED};
}}

QToolButton:pressed {{
    background: {BORDER};
}}

QToolButton:focus {{
    border-color: {PRIMARY};
}}

QStackedWidget#panelStack {{
    background: {SURFACE};
    border: 0;
}}

QWidget#panelOverlay {{
    background: {SURFACE};
}}

QLabel#overlayTitle {{
    font-size: 18px;
    font-weight: 600;
    color: {TEXT};
}}

QLabel#overlayDetail {{
    font-size: 13px;
    color: {TEXT_MUTED};
}}

/* 菜单与滚动条 */
QMenu {{
    background: {SURFACE};
    color: {TEXT};
    border: 1px solid {BORDER};
}}

QMenu::item:selected {{
    background: {PRIMARY};
    color: {PRIMARY_FG};
}}

QScrollBar:vertical {{
    background: transparent;
    width: 10px;
}}

QScrollBar::handle:vertical {{
    background: {BORDER_STRONG};
    border-radius: {RADIUS_DOT}px;
    min-height: 24px;
}}

QScrollBar::handle:vertical:hover {{
    background: {TEXT_MUTED};
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}

QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
}}

QScrollBar::handle:horizontal {{
    background: {BORDER_STRONG};
    border-radius: {RADIUS_DOT}px;
    min-width: 24px;
}}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0;
}}
"""


def status_dot_qss(color: str) -> str:
    """侧栏状态圆点：颜色由调用方按运行状态从本模块常量中选择。"""
    return f"""
QFrame#statusDot {{
    background: {color};
    border: 0;
    border-radius: {RADIUS_DOT}px;
}}
"""


def statusbar_qss(*, error: bool) -> str:
    """状态栏文字色：错误提示用危险色，其余用次要文字色。"""
    color = DANGER if error else TEXT_MUTED
    return f"""
QStatusBar {{
    background: {SURFACE};
    border-top: 1px solid {BORDER};
    color: {color};
    font-size: 12px;
}}
"""


def toast_qss(*, error: bool) -> str:
    """浮动提示：错误用危险色底，其余用侧栏深色底。"""
    background = DANGER if error else SIDEBAR_BG
    return f"""
QLabel#toastLabel {{
    background: {background};
    color: {PRIMARY_FG};
    border-radius: {RADIUS_SM}px;
    padding: 10px 14px;
    font-size: 13px;
}}
"""
