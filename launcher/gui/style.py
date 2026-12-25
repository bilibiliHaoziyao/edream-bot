"""启动器视觉令牌与 QSS：Microsoft Fluent 2 设计系统，色值集中在此处定义。

其余 GUI 模块只允许引用本文件的常量或样式函数，不写裸色值。
令牌取自微软官方 Fluent 2 设计系统与 Fluent UI 仓库：
- 颜色：@fluentui/tokens 的 webLightTheme（brandWeb 品牌色阶 + 中性色 alias 令牌）
- 字体：Segoe UI Variable（Windows 官方推荐），简体中文按官方「Typography」回落
  Microsoft YaHei UI
- 圆角：控件 4px（ControlCornerRadius）、浮层 8px（OverlayCornerRadius）——
  https://learn.microsoft.com/en-us/windows/apps/design/style/rounded-corner
- 控件高度：Fluent Standard 的 40px 网格（按钮 32px 是 Fluent UI Web 的 Medium）
- 投影：Windows 用描边表达边缘，卡片用 1px stroke + shadow4（Fluent elevation 文档）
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
TOPBAR_HEIGHT = 64
NAV_HEIGHT = 52
NAV_ITEM_HEIGHT = 40
CONTROL_HEIGHT = 32
BUTTON_HEIGHT = 32
BUTTON_HEIGHT_COMPACT = 28
BUTTON_MIN_WIDTH = 96
ACTION_BUTTON_HEIGHT = 40
CONTENT_MARGIN_X = 24
CONTENT_MARGIN_Y = 20
SPACING_XS = 4
SPACING_S = 8
SPACING_M = 12
SPACING_L = 16
TOAST_MARGIN = 20
TOAST_DURATION_MS = 2600

# 圆角
RADIUS_CONTROL = 4.0
RADIUS_OVERLAY = 8.0

BRAND_MARK_SIZE = 32

# 色板（Fluent 2 webLightTheme）
BRAND = "#0f6cbd"
BRAND_HOVER = "#115ea3"
BRAND_PRESSED = "#0c3b5e"
BRAND_SELECTED = "#0f548c"
BRAND_BACKGROUND_2 = "#ebf3fc"
BRAND_BACKGROUND_2_HOVER = "#cfe4fa"
BRAND_FOREGROUND_1 = "#0f6cbd"
BRAND_FOREGROUND_2 = "#115ea3"
ON_BRAND = "#ffffff"

FOREGROUND_1 = "#242424"
FOREGROUND_2 = "#424242"
FOREGROUND_3 = "#616161"
FOREGROUND_DISABLED = "#bdbdbd"
STROKE_ACCESSIBLE = "#616161"
STROKE_ACCESSIBLE_HOVER = "#575757"
STROKE_1 = "#d1d1d1"
STROKE_1_HOVER = "#c7c7c7"
STROKE_2 = "#e0e0e0"
STROKE_3 = "#f0f0f0"
STROKE_DISABLED = "#e0e0e0"
STROKE_FOCUS = "#000000"

BACKGROUND_1 = "#ffffff"
BACKGROUND_2 = "#fafafa"
BACKGROUND_3 = "#f5f5f5"
BACKGROUND_4 = "#f0f0f0"
BACKGROUND_5 = "#ebebeb"
BACKGROUND_6 = "#e6e6e6"
BACKGROUND_DISABLED = "#f0f0f0"
BACKGROUND_1_HOVER = "#f5f5f5"
BACKGROUND_1_PRESSED = "#e0e0e0"
BACKGROUND_1_SELECTED = "#ebebeb"

STATUS_DANGER = "#c50f1f"
STATUS_DANGER_HOVER = "#b10e1c"
STATUS_DANGER_FG = "#b10e1c"
STATUS_DANGER_BG = "#fdf3f4"
STATUS_DANGER_BORDER = "#eeacb2"
STATUS_SUCCESS = "#107c10"
STATUS_SUCCESS_BG = "#f1faf1"
STATUS_SUCCESS_BORDER = "#9fd89f"
STATUS_WARNING = "#f7630c"
STATUS_WARNING_FG = "#bc4b09"
STATUS_WARNING_BG = "#fff9f5"
STATUS_WARNING_BORDER = "#fdcfb4"

OVERLAY_BACKDROP = "#66000000"

# 兼容旧调用点：错误 / 提示颜色
ERROR = STATUS_DANGER_FG
ERROR_LINE = STATUS_DANGER_BORDER
ERROR_STRONG = STATUS_DANGER
MUTED = FOREGROUND_3
BADGE_BAD = STATUS_DANGER
WARN_BG = STATUS_WARNING_BG
WARN_FG = STATUS_WARNING_FG
DISABLED_FILL = BACKGROUND_DISABLED
DISABLED_FG = FOREGROUND_DISABLED

DOT_IDLE = FOREGROUND_DISABLED
DOT_RUNNING = STATUS_SUCCESS

# 投影（Fluent elevation：shadow4 / shadow8）
SHADOW = QColor(0, 0, 0, 32)

# 字体栈：Windows 官方推荐 Segoe UI Variable；简体中文回落 Microsoft YaHei UI
FONT_FAMILIES = (
    "Segoe UI Variable Text",
    "Segoe UI Variable",
    "Segoe UI",
    "Microsoft YaHei UI",
    "PingFang SC",
    "Noto Sans SC",
    "Noto Sans CJK SC",
)
FONT_STACK = ", ".join(f'"{name}"' for name in FONT_FAMILIES) + ", sans-serif"
MONO_STACK = '"Cascadia Mono", Consolas, "Courier New", monospace'

BASE_FONT_PX = 14


def ui_font(pixel_size: int = BASE_FONT_PX, *, bold: bool = False) -> QFont:
    """界面字体：按 FONT_FAMILIES 顺序回退；自绘控件直接用它，不依赖 QSS。"""
    font = QFont()
    font.setFamilies(list(FONT_FAMILIES))
    font.setPixelSize(pixel_size)
    font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    return font


def application_palette() -> QPalette:
    """应用调色板：未写 QSS 的控件（提示、占位符、禁用态）也落在主题色上。"""
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(BACKGROUND_3))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(FOREGROUND_1))
    palette.setColor(QPalette.ColorRole.Base, QColor(BACKGROUND_1))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(BACKGROUND_2))
    palette.setColor(QPalette.ColorRole.Text, QColor(FOREGROUND_1))
    palette.setColor(QPalette.ColorRole.Button, QColor(BACKGROUND_1))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(FOREGROUND_1))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(BRAND))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(ON_BRAND))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(BACKGROUND_1))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(FOREGROUND_1))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(FOREGROUND_3))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor(FOREGROUND_DISABLED))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(FOREGROUND_DISABLED))
    return palette


def button_qss(variant: str, *, danger: bool, compact: bool) -> str:
    """Fluent 按钮的外观（按 variant / danger / compact 生成）。

    Fluent 的 secondary 与 base 一致；primary 为品牌色实心；subtle 为透明底。
    禁用态统一为中性灰底 + 禁用前景色（colorNeutralBackgroundDisabled）。
    """
    height = BUTTON_HEIGHT_COMPACT if compact else BUTTON_HEIGHT
    padding = "3px 10px" if compact else "5px 12px"
    font_size = 12 if compact else 14
    font_weight = 400 if compact else 600

    if variant == "primary":
        base, hover, pressed, border, text = BRAND, BRAND_HOVER, BRAND_PRESSED, "transparent", ON_BRAND
    elif variant == "subtle":
        base, hover, pressed, border, text = "transparent", BACKGROUND_1_HOVER, BACKGROUND_1_PRESSED, "transparent", FOREGROUND_2
    else:
        base, hover, pressed, border, text = BACKGROUND_1, BACKGROUND_1_HOVER, BACKGROUND_1_PRESSED, STROKE_1, FOREGROUND_1

    if danger:
        text = STATUS_DANGER_FG

    return f"""
QPushButton#fxButton {{
    background: {base};
    color: {text};
    border: 1px solid {border};
    border-radius: {int(RADIUS_CONTROL)}px;
    min-height: {height - 2}px;
    min-width: 64px;
    padding: {padding};
    font-size: {font_size}px;
    font-weight: {font_weight};
    text-align: center;
}}
QPushButton#fxButton:hover {{
    background: {hover};
    color: {STATUS_DANGER_FG if danger else (ON_BRAND if variant == "primary" else FOREGROUND_1)};
    border-color: {"transparent" if variant != "secondary" else STROKE_1_HOVER};
}}
QPushButton#fxButton:pressed {{
    background: {pressed};
    border-color: {"transparent" if variant != "secondary" else "#b3b3b3"};
}}
QPushButton#fxButton:disabled {{
    background: {BACKGROUND_DISABLED};
    color: {FOREGROUND_DISABLED};
    border-color: {STROKE_DISABLED};
}}
QPushButton#fxButton:focus {{
    border: 1px solid {STROKE_FOCUS};
    outline: none;
}}
"""


def application_qss() -> str:
    """全局静态样式：顶栏、页面、面板、表单、日志、设置外壳、菜单、滚动条。

    按钮（FluentButton）按变体各自 setStyleSheet(button_qss(...))，
    勾选框与导航指示条由 fluent.py 自绘。
    """
    return f"""
QMainWindow {{
    background: {BACKGROUND_3};
}}

QWidget#startupWindow {{
    background: {BACKGROUND_1};
}}

QLabel#startupTitle {{
    font-size: 20px;
    font-weight: 600;
    color: {FOREGROUND_1};
}}
QLabel#startupStep {{
    font-size: 14px;
    color: {FOREGROUND_2};
}}
QLabel#startupError {{
    font-size: 14px;
    color: {STATUS_DANGER_FG};
}}

QWidget#contentRoot, QWidget#page, QFrame#contentArea {{
    background: transparent;
}}

/* 顶栏：Fluent 浅色表面 + 底部 1px 分隔线 */
QFrame#topbar {{
    background: {BACKGROUND_1};
    border: 0;
    border-bottom: 1px solid {STROKE_2};
}}

QFrame#statusPill {{
    background: {BACKGROUND_3};
    border: 0;
    border-radius: 12px;
}}

QLabel#statusText {{
    font-size: 12px;
    font-weight: 600;
    color: {FOREGROUND_2};
    background: transparent;
}}

/* 页面 */
QLabel#pageTitle {{
    font-size: 20px;
    font-weight: 600;
    color: {FOREGROUND_1};
    background: transparent;
}}

QLabel#pageSubtitle {{
    font-size: 14px;
    color: {FOREGROUND_3};
    background: transparent;
}}

/* 卡片 / 面板：4px 圆角 + 1px 描边（Fluent Card outline 形态） */
QFrame#panel, QFrame#logFrame {{
    background: {BACKGROUND_1};
    border: 1px solid {STROKE_2};
    border-radius: {int(RADIUS_CONTROL)}px;
}}

QLabel#panelTitle, QLabel#logTitle {{
    font-size: 16px;
    font-weight: 600;
    color: {FOREGROUND_1};
}}

QLabel#cardLabel {{
    font-size: 12px;
    font-weight: 600;
    color: {FOREGROUND_3};
}}

QLabel#cardValue {{
    font-size: 14px;
    font-weight: 600;
    color: {FOREGROUND_1};
}}

QLabel#fieldHint {{
    font-size: 12px;
    color: {FOREGROUND_3};
}}

/* 日志与多行文本 */
QPlainTextEdit#logView {{
    background: {BACKGROUND_2};
    color: {FOREGROUND_1};
    border: 1px solid {STROKE_2};
    border-radius: {int(RADIUS_CONTROL)}px;
    padding: 8px;
    font-family: {MONO_STACK};
    font-size: 12px;
    selection-background-color: {BRAND};
    selection-color: {ON_BRAND};
}}

QPlainTextEdit#configText {{
    background: {BACKGROUND_1};
    color: {FOREGROUND_1};
    border: 1px solid {STROKE_1};
    border-bottom-color: {STROKE_ACCESSIBLE};
    border-radius: {int(RADIUS_CONTROL)}px;
    padding: 6px 10px;
}}

QPlainTextEdit#configText:focus {{
    border-bottom: 2px solid {BRAND};
}}

/* 输入：Fluent Input（1px 描边 + 底部可及描边，聚焦 2px 品牌底线） */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {BACKGROUND_1};
    color: {FOREGROUND_1};
    border: 1px solid {STROKE_1};
    border-bottom-color: {STROKE_ACCESSIBLE};
    border-radius: {int(RADIUS_CONTROL)}px;
    padding: 5px 10px;
    min-height: 20px;
}}

QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover {{
    border-color: {STROKE_1_HOVER};
    border-bottom-color: {STROKE_ACCESSIBLE_HOVER};
}}

QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border-bottom: 2px solid {BRAND};
}}

QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{
    background: {BACKGROUND_DISABLED};
    color: {FOREGROUND_DISABLED};
    border-color: {STROKE_DISABLED};
}}

QComboBox::drop-down {{
    border: 0;
    width: 24px;
}}

QComboBox QAbstractItemView {{
    background: {BACKGROUND_1};
    color: {FOREGROUND_1};
    border: 1px solid {STROKE_2};
    selection-background-color: {BACKGROUND_1_SELECTED};
    selection-color: {FOREGROUND_1};
}}

/* 配置页：Fluent 垂直 Pivot 侧栏 + 内容区 */
QScrollArea#configScroll {{
    background: transparent;
    border: 0;
}}

QWidget#configHost {{
    background: transparent;
}}

QFrame#optionsShell {{
    background: {BACKGROUND_1};
    border: 1px solid {STROKE_2};
    border-radius: {int(RADIUS_OVERLAY)}px;
}}

QScrollArea#optionsNav {{
    background: {BACKGROUND_2};
    border: 0;
    border-right: 1px solid {STROKE_2};
}}

QPushButton#optionsTab {{
    background: transparent;
    color: {FOREGROUND_2};
    border: 0;
    border-radius: {int(RADIUS_CONTROL)}px;
    min-height: 36px;
    padding: 6px 12px;
    font-size: 14px;
    font-weight: 400;
    text-align: left;
}}

QPushButton#optionsTab:hover {{
    background: {BACKGROUND_1_HOVER};
    color: {FOREGROUND_1};
}}

QPushButton#optionsTab:checked {{
    background: {BACKGROUND_1_SELECTED};
    color: {FOREGROUND_1};
    font-weight: 600;
}}

QPushButton#optionsTab:focus {{
    outline: none;
    border: 1px solid {STROKE_FOCUS};
}}

QWidget#optionsPane {{
    background: {BACKGROUND_1};
}}

QFrame#optionsPanel {{
    background: transparent;
    border: 0;
}}

QFrame#optionGroup {{
    background: {BACKGROUND_1};
    border: 0;
}}

QFrame#optionBar {{
    background: {BRAND};
    border: 0;
}}

QLabel#groupTitle {{
    font-size: 16px;
    font-weight: 600;
    color: {FOREGROUND_1};
}}

QFrame#serverCard {{
    background: {BACKGROUND_2};
    border: 1px solid {STROKE_2};
    border-radius: {int(RADIUS_CONTROL)}px;
}}

QLabel#serverTitle {{
    font-size: 14px;
    font-weight: 600;
    color: {FOREGROUND_1};
}}

/* 导航：Fluent NavigationView Top 模式 */
QFrame#bottomNav {{
    background: {BACKGROUND_1};
    border: 0;
    border-top: 1px solid {STROKE_2};
}}

QPushButton#navItem {{
    background: transparent;
    color: {FOREGROUND_2};
    border: 0;
    border-radius: {int(RADIUS_CONTROL)}px;
    padding: 8px 12px;
    font-size: 14px;
    font-weight: 400;
    text-align: center;
}}

QPushButton#navItem:hover {{
    background: {BACKGROUND_1_HOVER};
    color: {FOREGROUND_1};
}}

QPushButton#navItem:pressed {{
    background: {BACKGROUND_1_PRESSED};
}}

QPushButton#navItem:checked {{
    background: {BACKGROUND_1_SELECTED};
    color: {FOREGROUND_1};
    font-weight: 600;
}}

QPushButton#navItem:focus {{
    outline: none;
    border: 1px solid {STROKE_FOCUS};
}}

/* 管理面板页 */
QFrame#panelToolbar {{
    background: {BACKGROUND_1};
    border: 0;
    border-bottom: 1px solid {STROKE_2};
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
    font-weight: 600;
    color: {FOREGROUND_1};
}}

QLabel#overlayDetail {{
    font-size: 14px;
    color: {FOREGROUND_3};
}}

/* 进度：Fluent ProgressBar（6px、4px 圆角、品牌色） */
QProgressBar {{
    background: {BACKGROUND_5};
    border: 0;
    border-radius: 3px;
    height: 6px;
    text-align: center;
}}

QProgressBar::chunk {{
    background: {BRAND};
    border-radius: 3px;
}}

/* 菜单与滚动条 */
QMenu {{
    background: {BACKGROUND_1};
    color: {FOREGROUND_1};
    border: 1px solid {STROKE_2};
    border-radius: {int(RADIUS_OVERLAY)}px;
    padding: 4px;
}}

QMenu::item {{
    min-height: 32px;
    padding: 4px 12px;
    border-radius: {int(RADIUS_CONTROL)}px;
}}

QMenu::item:selected {{
    background: {BACKGROUND_1_SELECTED};
    color: {FOREGROUND_1};
}}

QScrollBar:vertical {{
    background: transparent;
    width: 10px;
}}

QScrollBar::handle:vertical {{
    background: #c7c7c7;
    border-radius: 5px;
    min-height: 24px;
}}

QScrollBar::handle:vertical:hover {{
    background: {FOREGROUND_3};
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}

QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
}}

QScrollBar::handle:horizontal {{
    background: #c7c7c7;
    border-radius: 5px;
    min-width: 24px;
}}

QScrollBar::handle:horizontal:hover {{
    background: {FOREGROUND_3};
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
    border-radius: 4px;
}}
"""


def toast_qss(*, error: bool) -> str:
    """浮动提示：Fluent 通知条（浅色表面 + 品牌/错误左边线 + shadow8）。"""
    accent = STATUS_DANGER if error else BRAND
    return f"""
QLabel#toastLabel {{
    background: {BACKGROUND_1};
    color: {FOREGROUND_1};
    border: 1px solid {STROKE_2};
    border-left: 4px solid {accent};
    border-radius: {int(RADIUS_CONTROL)}px;
    padding: 10px 16px;
    font-size: 14px;
}}
"""
