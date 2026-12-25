"""Microsoft Fluent 2 风格的 Qt 界面层：按钮、勾选框、导航、卡片、背景与主标记。

令牌与组件规范取自微软官方 Fluent 2 设计系统与 Fluent UI 仓库：
- 设计系统文档：https://fluent2.microsoft.design/ （color / typography / elevation / motion / design-tokens）
- Windows 应用设计指南：https://learn.microsoft.com/en-us/windows/apps/design/
  （圆角 4px 控件 / 8px 浮层、48px 网格与 40px 控件高度、NavigationView 显示模式、
  Button / Dialog / ToggleSwitch 规范、阴影用描边代替投射阴影）
- 组件样式参考 Fluent UI React 的 useButtonStyles / useSwitchStyles / useCardStyles

按钮、输入框等矩形控件走 QSS（见 style.py）；需要自绘的只有：
- FluentCheckBox（Fluent 勾选标记要白色对勾）
- NavItem 的选中指示条（3px 品牌色胶囊）
- FluentBackground（中性背景层）
"""
from __future__ import annotations

import math
from typing import Callable

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QIcon,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from launcher.gui import style

_KEYBOARD_FOCUS = (
    Qt.FocusReason.TabFocusReason,
    Qt.FocusReason.BacktabFocusReason,
    Qt.FocusReason.ShortcutFocusReason,
)


class _FocusVisible:
    """近似 CSS 的 :focus-visible：只有键盘（Tab / 快捷键）获得焦点时才画焦点环。"""

    def _init_focus_visible(self) -> None:
        self._focus_visible = False

    def focusInEvent(self, event: object) -> None:
        super().focusInEvent(event)  # type: ignore[misc]
        self._focus_visible = event.reason() in _KEYBOARD_FOCUS  # type: ignore[attr-defined]

    def focusOutEvent(self, event: object) -> None:
        super().focusOutEvent(event)  # type: ignore[misc]
        self._focus_visible = False


class FluentButton(_FocusVisible, QPushButton):
    """Fluent 2 按钮：4px 圆角、1px 描边、semibold 文字；外观状态由 QSS 控制。

    variant:
        - ``primary``   : 品牌色实心（colorBrandBackground #0f6cbd）
        - ``secondary`` : 白底描边（默认 Button / SecondaryButton）
        - ``subtle``    : 无描边透明底（工具栏 / 轻量操作）
    danger 用红色文字与描边表达，不改变底色。
    """

    def __init__(
        self,
        text: str = "",
        *,
        variant: str = "secondary",
        danger: bool = False,
        compact: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self.setObjectName("fxButton")
        self.setProperty("variant", variant)
        self.setProperty("danger", bool(danger))
        self.setProperty("compact", bool(compact))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._init_focus_visible()
        # 按钮外观按变体生成（primary / secondary / subtle / danger / compact）
        self.setStyleSheet(style.button_qss(variant, danger=bool(danger), compact=bool(compact)))

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        height = style.BUTTON_HEIGHT_COMPACT if self.property("compact") else style.BUTTON_HEIGHT
        return QSize(max(hint.width(), style.BUTTON_MIN_WIDTH), max(hint.height(), height))


class FluentCheckBox(_FocusVisible, QCheckBox):
    """Fluent 2 勾选框：20×20、4px 圆角、1px 描边；选中时品牌色底 + 白色对勾。"""

    _SIZE = 20.0
    _SPACING = 8.0

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._font = style.ui_font(style.BASE_FONT_PX)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._init_focus_visible()

    def sizeHint(self) -> QSize:
        text_width = QFontMetricsF(self._font).horizontalAdvance(self.text())
        return QSize(
            math.ceil(self._SIZE + self._SPACING + text_width) + 2,
            style.CONTROL_HEIGHT,
        )

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 — 全部自绘
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled = self.isEnabled()
        if not enabled:
            painter.setOpacity(0.45)
        box = QRectF(0.5, (self.height() - self._SIZE) / 2, self._SIZE, self._SIZE)

        if self.isChecked():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(style.BRAND))
            painter.drawRoundedRect(box, style.RADIUS_CONTROL, style.RADIUS_CONTROL)
            ratio = self._SIZE / 20.0
            path = QPainterPath()
            path.moveTo(box.left() + 4.5 * ratio, box.top() + 10.5 * ratio)
            path.lineTo(box.left() + 8.5 * ratio, box.top() + 14.5 * ratio)
            path.lineTo(box.left() + 15.5 * ratio, box.top() + 6.5 * ratio)
            pen = QPen(QColor(style.ON_BRAND), 1.8 * ratio)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
        else:
            painter.setPen(QPen(QColor(style.STROKE_ACCESSIBLE), 1.0))
            painter.setBrush(QColor(style.BACKGROUND_1))
            painter.drawRoundedRect(box, style.RADIUS_CONTROL, style.RADIUS_CONTROL)

        if self._focus_visible and enabled:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(style.STROKE_FOCUS), 2))
            painter.drawRoundedRect(box.adjusted(-3, -3, 3, 3), style.RADIUS_CONTROL + 2, style.RADIUS_CONTROL + 2)

        painter.setFont(self._font)
        painter.setPen(QColor(style.FOREGROUND_1))
        painter.drawText(
            QRectF(self._SIZE + self._SPACING, 0, self.width() - self._SIZE - self._SPACING, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self.text(),
        )


class TitleLabel(QLabel):
    """页面标题（Fluent subtitle1：20px semibold）。"""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("pageTitle")


class FluentBackground(QWidget):
    """窗口内容根：Fluent 中性背景层（colorNeutralBackground3）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("contentRoot")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 — 纯色背景
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(style.BACKGROUND_3))


class FluentTopBar(QFrame):
    """顶栏：浅色表面 + 底部 1px 分隔线（Fluent 标题栏形态）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("topbar")
        self.setFixedHeight(style.TOPBAR_HEIGHT)


class BrandMark(QWidget):
    """左上角主标记：与托盘 / 窗口 / 安装程序同一套忆梦应用图标（launcher/assets/app.png）。"""

    def __init__(self, icon_path: object | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("brandMark")
        self.setFixedSize(style.BRAND_MARK_SIZE, style.BRAND_MARK_SIZE)
        self._pixmap = QPixmap(str(icon_path)) if icon_path else QPixmap()
        self.setAccessibleName("忆梦")

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 — 自绘图标
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self._pixmap.isNull():
            return
        # 图标是透明底正方形，按控件边长等比缩放后居中绘制，高分屏同样清晰
        side = min(self.width(), self.height())
        x = (self.width() - side) / 2
        y = (self.height() - side) / 2
        painter.drawPixmap(
            QRectF(x, y, side, side),
            self._pixmap,
            QRectF(self._pixmap.rect()),
        )


def brand_mark_label(parent: QWidget | None = None) -> BrandMark:
    """左上角主标记：直接读启动器应用图标。"""
    from launcher.gui.main_window import _icon_resource_path

    return BrandMark(_icon_resource_path(), parent)


class ElidedLabel(QLabel):
    """单行标签：文字过长时右侧省略，完整内容放在 tooltip。"""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setToolTip(text)

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 — 自绘省略号
        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        elided = QFontMetricsF(self.font()).elidedText(
            self.text(), Qt.TextElideMode.ElideRight, self.width()
        )
        painter.drawText(
            QRectF(self.rect()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
            elided,
        )


def _nav_icon_path(name: str) -> "object":
    from pathlib import Path

    return Path(__file__).resolve().parent / "assets" / "nav" / f"{name}.svg"


def tinted_icon(svg_path: object, color: str, size: int = 20) -> QPixmap:
    """把单色 Fluent SVG 图标染成指定颜色（QtSvg 不解析 currentColor）。"""
    renderer = QSvgRenderer(str(svg_path))
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    if not renderer.isValid():
        return pixmap
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(pixmap.rect(), QColor(color))
    painter.end()
    return pixmap


def nav_icon(name: str, size: int = 20, *, active: bool = False) -> QIcon:
    """导航图标：常态中性前景色，选中态以品牌前景色绘制。"""
    path = _nav_icon_path(name)
    icon = QIcon()
    icon.addPixmap(tinted_icon(path, style.FOREGROUND_2, size), QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(tinted_icon(path, style.BRAND, size), QIcon.Mode.Normal, QIcon.State.On)
    icon.addPixmap(tinted_icon(path, style.FOREGROUND_1, size), QIcon.Mode.Active, QIcon.State.Off)
    return icon


class NavItem(_FocusVisible, QPushButton):
    """Fluent NavigationView 的顶部导航项：20px 图标 + 14px 文字 + 3px 选中指示条。"""

    def __init__(self, text: str, icon_name: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("navItem")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._init_focus_visible()
        self.setIcon(nav_icon(icon_name, 20))
        self.setIconSize(QSize(20, 20))
        self.setMinimumHeight(style.NAV_ITEM_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._indicator_rect: QRectF | None = None

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(max(hint.width() + 8, 104), style.NAV_ITEM_HEIGHT)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event: object) -> None:
        super().paintEvent(event)
        if not self.isChecked():
            return
        # NavigationView 选中指示条：3px 高、16px 宽、品牌色、底部居中
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(style.BRAND))
        width = 16.0
        x = (self.width() - width) / 2
        y = self.height() - 4.0
        painter.drawRoundedRect(QRectF(x, y, width, 3.0), 1.5, 1.5)


class NavigationBar(QFrame):
    """主导航：Fluent NavigationView 的 Top 模式（一级目的地全部平铺在顶部）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("bottomNav")
        self.setFixedHeight(style.NAV_HEIGHT)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._items: list[NavItem] = []

        layout = QHBoxLayout(self)
        layout.setContentsMargins(style.CONTENT_MARGIN_X, 0, style.CONTENT_MARGIN_X, 0)
        layout.setSpacing(style.SPACING_XS)
        self._layout = layout

    def add_item(self, text: str, icon_name: str, page: int) -> NavItem:
        item = NavItem(text, icon_name, self)
        self._group.addButton(item)
        self._layout.addWidget(item)
        self._items.append(item)
        item.setProperty("page", page)
        return item

    def finish(self) -> None:
        """所有项加完后补上右侧留白，避免项被拉满整行。"""
        self._layout.addStretch(1)

    def set_current(self, page: int) -> None:
        for item in self._items:
            item.setChecked(int(item.property("page")) == page)
