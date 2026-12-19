"""启动器视觉令牌与 QSS：蔚蓝档案风格，色值集中在此处定义。

其余 GUI 模块只允许引用本文件的常量或样式函数，不写裸色值。
配色与组件规则对齐 edream/webui/ba/ba.css：按钮只用青蓝 / 浅蓝 / 白 / 黄四种底色，
藏青与深蓝只做文字、描边、结构；错误与警告只用文字、图标、描边表达；UI 不用紫色。
QSS 表达不了 CSS 的 skew，斜面部件在 launcher/gui/ba.py 里用 QPainter 自绘。
"""

from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QPalette

from launcher import __version__ as APP_VERSION

APP_NAME = "慕寒忆梦 · 启动器"

# 窗口与布局刻度
WINDOW_WIDTH = 1100
WINDOW_HEIGHT = 720
MIN_WINDOW_WIDTH = 900
MIN_WINDOW_HEIGHT = 600
TOPBAR_HEIGHT = 96
NAV_HEIGHT = 78
ACTION_BUTTON_HEIGHT = 52
BUTTON_MIN_HEIGHT = 44
CONTENT_MARGIN_X = 28
CONTENT_MARGIN_Y = 22
TOAST_MARGIN = 20
TOAST_DURATION_MS = 2600

# 斜角：通用按钮 10°，入口卡及其主按钮 30°
ANGLE_GENERAL = 10
ANGLE_CARD = 30

# 色板
NAVY = "#2d4c72"
INK = "#2d4664"
ICON = "#466397"
CYAN = "#72daff"
YELLOW = "#ffee00"
PAPER = "#ffffff"
MUTED = "#4c5866"
LINE = "#d4e2eb"

BTN_CYAN = "#72daff"
BTN_PALE = "#eaf4ff"
BTN_WHITE = "#ffffff"
BTN_YELLOW = "#ffd340"

BG = "#eaf4fb"
PANEL_BORDER = "#dce9f2"
PANEL_HEAD = "#f8fcfe"
FIELD_BG = "#f3f8fc"
FIELD_BORDER = "#a6bfd1"
RAIL_BG = "#c5eafb"
RAIL_TEXT = "#24576d"
INSET_BG = "#eeeeee"
SUBTLE_BG = "#f6fbfe"
SUBTLE_BORDER = "#d7e8f2"

ERROR = "#913333"
ERROR_LINE = "#d9a7a7"
ERROR_STRONG = "#c0504f"
BADGE_BAD = "#f26b7d"
WARN_BG = "#fff4c2"
WARN_FG = "#7a5c00"
DISABLED_FILL = "#dce3e9"
DISABLED_FG = "#617386"

DOT_IDLE = "#b8c4cf"
DOT_RUNNING = "#35b8ee"

# 入口卡 / 按钮的投影（#2d4c72，alpha≈.15）
SHADOW = QColor(45, 76, 114, 38)

# 字体栈：中文桌面应用优先使用系统自带字体
FONT_FAMILIES = (
    "Microsoft YaHei UI",
    "PingFang SC",
    "Noto Sans SC",
    "Noto Sans CJK SC",
    "Segoe UI",
)
FONT_STACK = ", ".join(f'"{name}"' for name in FONT_FAMILIES) + ", sans-serif"
MONO_STACK = '"Cascadia Mono", Consolas, "Microsoft YaHei UI", monospace'

BASE_FONT_PX = 13


def ui_font(pixel_size: int = BASE_FONT_PX, *, bold: bool = False) -> QFont:
    """界面字体：按 FONT_FAMILIES 顺序回退；自绘控件直接用它，不依赖 QSS。"""
    font = QFont()
    font.setFamilies(list(FONT_FAMILIES))
    font.setPixelSize(pixel_size)
    font.setWeight(QFont.Weight.Bold if bold else QFont.Weight.Normal)
    return font


def application_palette() -> QPalette:
    """应用调色板：未写 QSS 的控件（提示、占位符、禁用态）也落在主题色上。"""
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(BG))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(INK))
    palette.setColor(QPalette.ColorRole.Base, QColor(PAPER))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(SUBTLE_BG))
    palette.setColor(QPalette.ColorRole.Text, QColor(INK))
    palette.setColor(QPalette.ColorRole.Button, QColor(BTN_PALE))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(INK))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(CYAN))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(NAVY))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(PAPER))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(INK))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(MUTED))
    return palette


def application_qss() -> str:
    """全局静态样式：顶栏、页面、面板、表单、日志、设置外壳、菜单、滚动条。

    斜面按钮、斜面标题、入口卡、底部图标栏与背景由 ba.py 自绘，这里不写它们的规则。
    """
    return f"""
QMainWindow {{
    background: {BG};
}}

/* 启动流程窗口（startup_window）：标题、步骤、失败原因 */
QWidget#startupWindow, QWidget {{
    background: {PAPER};
}}
QLabel#startupTitle {{
    font-size: 17px;
    font-weight: 600;
    color: {NAVY};
}}
QLabel#startupStep {{
    font-size: 13px;
    color: {NAVY};
}}
QLabel#startupError {{
    font-size: 13px;
    color: #c0392b;
}}

QWidget#contentRoot, QWidget#page, QFrame#contentArea {{
    background: transparent;
}}

/* 顶栏：白底 + 左侧渐淡三角拼片（ba.py 绘制） */
QFrame#topbar {{
    background: {PAPER};
    border: 0;
    border-bottom: 1px solid {LINE};
}}

QFrame#statusPill {{
    background: {BTN_PALE};
    border: 0;
    border-radius: 13px;
}}

QLabel#statusText {{
    font-size: 12px;
    font-weight: 700;
    color: {NAVY};
    background: transparent;
}}

/* 页面 */
QLabel#pageSubtitle {{
    font-size: 13px;
    color: {MUTED};
}}

/* 面板 */
QFrame#panel, QFrame#logFrame {{
    background: {PAPER};
    border: 1px solid {PANEL_BORDER};
    border-radius: 7px;
}}

QLabel#panelTitle, QLabel#logTitle {{
    font-size: 15px;
    font-weight: 700;
    color: {INK};
}}

QLabel#cardLabel {{
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 1px;
    color: {ICON};
}}

QLabel#cardValue {{
    font-size: 15px;
    font-weight: 700;
    color: {NAVY};
}}

QLabel#fieldHint {{
    font-size: 12px;
    color: {MUTED};
}}

/* 日志与多行文本 */
QPlainTextEdit#logView {{
    background: {FIELD_BG};
    color: {INK};
    border: 1px solid {FIELD_BORDER};
    border-radius: 4px;
    padding: 8px;
    font-family: {MONO_STACK};
    font-size: 12px;
    selection-background-color: {CYAN};
    selection-color: {NAVY};
}}

QPlainTextEdit#configText {{
    background: {FIELD_BG};
    color: {INK};
    border: 1px solid {FIELD_BORDER};
    border-radius: 4px;
    padding: 6px 10px;
}}

QPlainTextEdit#configText:focus {{
    border-color: {ICON};
}}

/* 输入 */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {FIELD_BG};
    color: {INK};
    border: 1px solid {FIELD_BORDER};
    border-radius: 4px;
    padding: 6px 10px;
    min-height: 22px;
}}

QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border-color: {ICON};
}}

QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{
    background: {DISABLED_FILL};
    color: {DISABLED_FG};
}}

QComboBox::drop-down {{
    border: 0;
    width: 22px;
}}

QComboBox QAbstractItemView {{
    background: {PAPER};
    color: {INK};
    border: 1px solid {FIELD_BORDER};
    selection-background-color: {CYAN};
    selection-color: {NAVY};
}}

/* 配置页：浅青分类侧栏 + 白色选中 + 浅灰内框 */
QScrollArea#configScroll {{
    background: transparent;
    border: 0;
}}

QWidget#configHost {{
    background: transparent;
}}

QFrame#optionsShell {{
    background: {PAPER};
    border: 1px solid #a9c3d2;
    border-radius: 3px;
}}

QScrollArea#optionsNav {{
    background: {RAIL_BG};
    border: 0;
    border-right: 1px solid {PANEL_BORDER};
}}

QPushButton#optionsTab {{
    background: transparent;
    color: {RAIL_TEXT};
    border: 0;
    border-bottom: 1px solid rgba(140, 189, 205, 0.4);
    min-height: 44px;
    padding: 6px 14px;
    font-size: 13px;
    font-weight: 700;
    text-align: left;
}}

QPushButton#optionsTab:hover {{
    background: rgba(255, 255, 255, 0.45);
}}

QPushButton#optionsTab:checked {{
    background: {PAPER};
    color: {INK};
}}

QPushButton#optionsTab:focus {{
    outline: none;
    border-bottom: 2px solid {NAVY};
}}

QWidget#optionsPane {{
    background: {PAPER};
}}

QFrame#optionsPanel {{
    background: {INSET_BG};
    border: 0;
}}

QFrame#optionGroup {{
    background: {PAPER};
    border: 0;
}}

QFrame#optionBar {{
    background: #75d1e6;
    border: 0;
}}

QLabel#groupTitle {{
    font-size: 16px;
    font-weight: 500;
    color: {INK};
}}

QFrame#serverCard {{
    background: {SUBTLE_BG};
    border: 1px solid {SUBTLE_BORDER};
    border-radius: 6px;
}}

QLabel#serverTitle {{
    font-size: 13px;
    font-weight: 700;
    color: {NAVY};
}}

/* WebView 面板页 */
QFrame#panelToolbar {{
    background: {PAPER};
    border: 0;
    border-bottom: 1px solid {LINE};
}}

QStackedWidget#pageStack, QStackedWidget#panelStack {{
    background: transparent;
    border: 0;
}}

QWidget#panelOverlay {{
    background: transparent;
}}

QLabel#overlayTitle {{
    font-size: 20px;
    font-weight: 700;
    color: {NAVY};
}}

QLabel#overlayDetail {{
    font-size: 13px;
    color: {MUTED};
}}

/* 进度 */
QProgressBar {{
    background: #e2eaf0;
    border: 0;
    border-radius: 0;
    height: 6px;
    text-align: center;
}}

QProgressBar::chunk {{
    background: {CYAN};
}}

/* 菜单与滚动条 */
QMenu {{
    background: #f3f6f7;
    color: {INK};
    border: 1px solid #bdd4e1;
    border-radius: 6px;
    padding: 6px;
}}

QMenu::item {{
    min-height: 30px;
    padding: 4px 14px;
    border-radius: 3px;
}}

QMenu::item:selected {{
    background: #cff0fc;
    color: {INK};
}}

QScrollBar:vertical {{
    background: transparent;
    width: 10px;
}}

QScrollBar::handle:vertical {{
    background: #a9cfe2;
    border-radius: 5px;
    min-height: 24px;
}}

QScrollBar::handle:vertical:hover {{
    background: {CYAN};
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}

QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
}}

QScrollBar::handle:horizontal {{
    background: #a9cfe2;
    border-radius: 5px;
    min-width: 24px;
}}

QScrollBar::handle:horizontal:hover {{
    background: {CYAN};
}}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0;
}}
"""


def status_dot_qss(color: str) -> str:
    """顶栏状态圆点：颜色由调用方按运行状态从本模块常量中选择。"""
    return f"""
QFrame#statusDot {{
    background: {color};
    border: 0;
    border-radius: 5px;
}}
"""


def toast_qss(*, error: bool) -> str:
    """浮动提示：藏青底 + 青色左边线；错误只把左边线换成红色。"""
    accent = BADGE_BAD if error else CYAN
    return f"""
QLabel#toastLabel {{
    background: {NAVY};
    color: {PAPER};
    border-left: 5px solid {accent};
    border-radius: 3px;
    padding: 10px 18px;
    font-size: 13px;
}}
"""
