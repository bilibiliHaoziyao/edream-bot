"""蔚蓝档案风格的 Qt 绘制层：斜面按钮、斜面标题、入口卡、底部图标栏、背景与主标题标志。

QSS 表达不了 CSS 的 skew / clip-path，所以背景层用 QPainter 自绘；文字与图标始终
正立，控件的命中区、键盘行为与状态（悬停 / 按下 / 禁用 / 焦点）沿用 Qt 原生实现。
素材来自 edream/webui/ba（ba-frontend-style，MIT），打包时由 launcher.spec 带入。
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QElapsedTimer, QEvent, QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QLinearGradient,
    QPainter,
    QPalette,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QTransform,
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

_LOGO_BLUE = "#128afa"
_LOGO_DARK = "#2b2b2b"


def ba_dir() -> Path:
    """BA 素材目录：edream/webui/ba（源码与打包后都跟着 edream 包走）。"""
    import edream

    return Path(edream.__file__).resolve().parent / "webui" / "ba"


def nav_icon_path(name: str) -> Path:
    """底部图标栏的单张 SVG（从 ba/icons/bottom-nav-icons.svg 拆出，QtSvg 不支持外部 symbol）。"""
    return Path(__file__).resolve().parent / "assets" / "nav" / f"{name}.svg"


def _image(path: Path) -> QImage:
    image = QImage(str(path))
    return image if not image.isNull() else QImage()


def _sheared_path(rect: QRectF, tan: float, radius: float = 4.0) -> QPainterPath:
    """以矩形中心为原点做 skewX(-角度) 的圆角矩形路径（等价于 CSS 的 transform: skewX）。"""
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    center = rect.center()
    transform = QTransform()
    transform.translate(center.x(), center.y())
    transform.shear(-tan, 0.0)
    transform.translate(-center.x(), -center.y())
    return transform.map(path)


def _tight_font(pixel_size: int) -> QFont:
    """粗体标题字：字距 -2.5%（BA 标题与按钮的负字距，比例适配）。"""
    font = style.ui_font(pixel_size, bold=True)
    font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 97.5)
    return font


def _edge_band(rect: QRectF, tan: float, width: float) -> QPolygonF:
    """贴着斜切矩形左边缘的等宽斜带（CSS 里是伪元素的 border-left）。"""
    skew = tan * rect.height() / 2
    left = rect.left()
    top = rect.top()
    bottom = rect.bottom()
    return QPolygonF(
        [
            QPointF(left + skew, top),
            QPointF(left + skew + width, top),
            QPointF(left - skew + width, bottom),
            QPointF(left - skew, bottom),
        ]
    )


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


class SkewButton(_FocusVisible, QPushButton):
    """斜面按钮：背景是斜切的圆角四边形，文字正立。

    fill 只取青蓝 / 浅蓝 / 白 / 黄四种底色；danger 用白底 + 红色文字与描边表达。
    """

    def __init__(
        self,
        text: str = "",
        *,
        fill: str = style.BTN_CYAN,
        angle: int = style.ANGLE_GENERAL,
        danger: bool = False,
        min_height: int = style.BUTTON_MIN_HEIGHT,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self._fill = QColor(fill)
        self._tan = math.tan(math.radians(angle))
        self._danger = danger
        self._min_height = min_height
        self._font = _tight_font(14)
        self._init_focus_visible()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        height = max(hint.height(), self._min_height)
        return QSize(hint.width() + int(self._tan * height) + 16, height)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 — 全部自绘，不用基类绘制
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled = self.isEnabled()

        if self.isDown() and enabled:
            painter.translate(self.width() / 2, self.height() / 2)
            painter.scale(0.95, 0.95)
            painter.translate(-self.width() / 2, -self.height() / 2)

        rect = QRectF(self.rect()).adjusted(3, 2, -3, -5)
        skew = self._tan * rect.height() / 2
        rect = rect.adjusted(skew, 0, -skew, 0)
        path = _sheared_path(rect, self._tan)

        if enabled:
            painter.fillPath(path.translated(0, 3), style.SHADOW)
            fill = QColor(self._fill)
            if self.underMouse():
                fill = fill.lighter(104)
        else:
            fill = QColor(style.DISABLED_FILL)
        painter.fillPath(path, fill)

        if enabled:
            # 右侧棱面高光（.ba-button::after）
            painter.save()
            painter.setClipPath(path)
            band = QPolygonF(
                [
                    QPointF(rect.left() + rect.width() * 0.60, rect.top()),
                    QPointF(rect.left() + rect.width() * 0.80, rect.top()),
                    QPointF(rect.left() + rect.width() * 0.68, rect.bottom()),
                    QPointF(rect.left() + rect.width() * 0.48, rect.bottom()),
                ]
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 53))
            painter.drawPolygon(band)
            painter.restore()
            if self._danger:
                painter.strokePath(path, QPen(QColor(style.ERROR_LINE), 1.5))

        if self._focus_visible and enabled:
            painter.strokePath(path, QPen(QColor(style.NAVY), 3))

        if enabled:
            text_color = QColor(style.ERROR if self._danger else style.INK)
        else:
            text_color = QColor(style.DISABLED_FG)
        painter.setFont(self._font)
        painter.setPen(text_color)
        painter.drawText(QRectF(self.rect()), Qt.AlignmentFlag.AlignCenter, self.text())


class SectionTitle(QWidget):
    """斜面标题牌：深蓝斜切底 + 左侧青色斜边 + 白色正立标题（.ba-section-title）。"""

    _TAN = math.tan(math.radians(style.ANGLE_CARD))
    _HEIGHT = 42

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._text = text
        self._font = _tight_font(19)
        self.setFixedHeight(self._HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        width = QFontMetricsF(self._font).horizontalAdvance(self._text)
        return QSize(math.ceil(width + 58 + self._TAN * self._HEIGHT), self._HEIGHT)

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 — 全部自绘
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        skew = self._TAN * (self._HEIGHT - 4) / 2
        rect = QRectF(skew + 1, 2, self.width() - 2 * skew - 2, self._HEIGHT - 4)
        path = _sheared_path(rect, self._TAN)
        painter.fillPath(path, QColor(style.NAVY))
        painter.save()
        painter.setClipPath(path)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(style.CYAN))
        painter.drawPolygon(_edge_band(rect, self._TAN, 5))
        painter.restore()
        painter.setFont(self._font)
        painter.setPen(QColor(style.PAPER))
        painter.drawText(QRectF(self.rect()), Qt.AlignmentFlag.AlignCenter, self._text)


class EntryCard(QFrame):
    """斜面入口卡：白色斜切底板 + 连续青色斜边 + 右侧渐淡拼片 + 左下浅蓝三角（.ba-card）。"""

    _TAN = math.tan(math.radians(style.ANGLE_CARD))

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("entryCard")
        self._deco = _image(ba_dir() / "background" / "Image_AngleBtn_Deco.png")
        self._content = QHBoxLayout(self)
        self._content.setContentsMargins(56, 22, 48, 26)
        self._content.setSpacing(28)

    def content_layout(self) -> QHBoxLayout:
        """卡片内容区：斜面只画在背景层，这里的子控件保持正立。"""
        return self._content

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 — 全部自绘
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect())
        skew = self._TAN * (rect.height() - 7) / 2
        shape = QRectF(
            rect.left() + skew + 2,
            rect.top() + 2,
            rect.width() - 2 * skew - 4,
            rect.height() - 7,
        )
        path = _sheared_path(shape, self._TAN, 6.0)
        painter.fillPath(path.translated(0, 3), style.SHADOW)
        painter.fillPath(path, QColor(style.PAPER))

        painter.save()
        painter.setClipPath(path)
        if not self._deco.isNull():
            height = shape.height()
            width = height * self._deco.width() / self._deco.height()
            painter.drawImage(
                QRectF(shape.right() + skew - width, shape.top(), width, height),
                self._deco,
            )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(style.CYAN))
        painter.drawPolygon(_edge_band(shape, self._TAN, 8))
        # 左下浅蓝三角（card-foot.svg：70×50 的直角三角形）
        left = shape.left() - skew
        painter.setBrush(QColor("#a8e9fc"))
        painter.drawPolygon(
            QPolygonF(
                [
                    QPointF(left, shape.bottom() - 50),
                    QPointF(left, shape.bottom()),
                    QPointF(left + 70, shape.bottom()),
                ]
            )
        )
        painter.restore()


class TopBar(QFrame):
    """白底顶栏：左侧渐淡的半透明三角拼片（Common_Top_Menu_Bg）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("topbar")
        self.setFixedHeight(style.TOPBAR_HEIGHT)
        self._deco = _image(ba_dir() / "sprites" / "Common_Top_Menu_Bg.png")
        self._deco_pixmap = QPixmap()
        self._deco_height = 0

    def _build_deco(self) -> None:
        height = int(self.height() * 1.8)
        if height <= 0 or self._deco.isNull():
            return
        width = int(height * self._deco.width() / self._deco.height())
        pixmap = QPixmap.fromImage(
            self._deco.scaled(
                width,
                height,
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        mask = QPainter(pixmap)
        mask.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        fade = QLinearGradient(0, 0, width, 0)
        fade.setColorAt(0.0, QColor(0, 0, 0, 255))
        fade.setColorAt(0.35, QColor(0, 0, 0, 255))
        fade.setColorAt(1.0, QColor(0, 0, 0, 0))
        mask.fillRect(pixmap.rect(), fade)
        mask.end()
        self._deco_pixmap = pixmap
        self._deco_height = self.height()

    def paintEvent(self, event: object) -> None:
        super().paintEvent(event)
        if self._deco.isNull():
            return
        if self._deco_height != self.height():
            self._build_deco()
        painter = QPainter(self)
        painter.setOpacity(0.72)
        painter.drawPixmap(0, 0, self._deco_pixmap)


class BaBackground(QWidget):
    """场景背景：网格底图 + 两层反相呼吸的几何亮带，只动背景，不影响正文。

    单程 1.25 秒、透明度 0.2 ↔ 0.5（线性往返），与 .ba-shell 的两层伪元素一致。
    Qt 没有「减少动态效果」的系统接口，这里在窗口不可见时暂停绘制。
    """

    _TILE = 1080
    _CYCLE_MS = 2500

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._bg = _image(ba_dir() / "background" / "Scenario_Bg.png")
        self._bg_scaled = QImage()
        self._layers = [
            _image(ba_dir() / "background" / f"UITex_BGPoliLight_{index}.png")
            for index in (1, 4)
        ]
        self._phase = 0.0
        self._clock = QElapsedTimer()
        self._clock.start()
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _tick(self) -> None:
        if not self.isVisible():
            return
        half = self._CYCLE_MS / 2
        elapsed = self._clock.elapsed() % self._CYCLE_MS
        self._phase = elapsed / half if elapsed < half else 2 - elapsed / half
        self.update()

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)
        self._bg_scaled = QImage()

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 — 全部自绘
        painter = QPainter(self)
        rect = self.rect()
        painter.fillRect(rect, QColor("#b7e0f6"))
        if not self._bg.isNull():
            if self._bg_scaled.isNull():
                self._bg_scaled = self._bg.scaled(
                    rect.size(),
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
            painter.drawImage((rect.width() - self._bg_scaled.width()) // 2, 0, self._bg_scaled)

        # 两层几何亮带按 1080×1080 平铺，Screen 混合近似原作的加色材质
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
        alphas = (0.2 + 0.3 * self._phase, 0.5 - 0.3 * self._phase)
        tile = float(self._TILE)
        for index, (image, alpha) in enumerate(zip(self._layers, alphas)):
            if image.isNull():
                continue
            painter.setOpacity(alpha)
            for y in range(0, rect.height(), self._TILE):
                for x in range(0, rect.width(), self._TILE):
                    target = QRectF(x, y, tile, tile)
                    if index == 0:
                        painter.fillRect(target, _band_gradient(tile))
                    painter.drawImage(target, image)


def _band_gradient(tile: float) -> QLinearGradient:
    """第一层亮带上的 120° 斜向白色条（.ba-shell::before 的 linear-gradient）。"""
    direction = (math.sin(math.radians(120)), -math.cos(math.radians(120)))
    length = tile * (abs(direction[0]) + abs(direction[1]))
    center = tile / 2
    gradient = QLinearGradient(
        center - direction[0] * length / 2,
        center - direction[1] * length / 2,
        center + direction[0] * length / 2,
        center + direction[1] * length / 2,
    )
    gradient.setColorAt(0.0, QColor(255, 255, 255, 0))
    gradient.setColorAt(0.20, QColor(255, 255, 255, 0))
    gradient.setColorAt(0.20, QColor(255, 255, 255, 136))
    gradient.setColorAt(0.38, QColor(255, 255, 255, 136))
    gradient.setColorAt(0.38, QColor(255, 255, 255, 0))
    gradient.setColorAt(0.72, QColor(255, 255, 255, 0))
    gradient.setColorAt(0.72, QColor(255, 255, 255, 69))
    gradient.setColorAt(0.83, QColor(255, 255, 255, 69))
    gradient.setColorAt(0.83, QColor(255, 255, 255, 0))
    gradient.setColorAt(1.0, QColor(255, 255, 255, 0))
    return gradient


class NavItem(_FocusVisible, QPushButton):
    """底部图标栏的一项：矢量图标 + 藏青标签 + 黄色选中线。"""

    _ICON = 30

    def __init__(self, text: str, icon_name: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._init_focus_visible()
        self.setMinimumWidth(72)
        self.setMaximumWidth(132)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._renderer = QSvgRenderer(str(nav_icon_path(icon_name)), self)
        self._font = style.ui_font(12, bold=True)

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 — 全部自绘
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        checked = self.isChecked()
        width = self.width()
        height = self.height()

        painter.save()
        if self.isDown():
            painter.translate(width / 2, height / 2)
            painter.scale(0.96, 0.96)
            painter.translate(-width / 2, -height / 2)

        icon = float(self._ICON)
        lift = -2.0 if (checked or self.underMouse()) else 0.0
        scale = 1.06 if checked else 1.0
        center = QPointF(width / 2, 6 + lift + icon / 2)
        if checked:
            # 选中态的青色柔光（drop-shadow 的近似）
            glow = QLinearGradient(center.x() - icon / 2, 0, center.x() + icon / 2, 0)
            glow.setColorAt(0.0, QColor(114, 218, 255, 0))
            glow.setColorAt(0.5, QColor(114, 218, 255, 90))
            glow.setColorAt(1.0, QColor(114, 218, 255, 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glow)
            painter.drawEllipse(center, icon / 2 + 6, icon / 2 + 4)
        if self._renderer.isValid():
            painter.save()
            painter.translate(center)
            painter.scale(scale, scale)
            self._renderer.render(painter, QRectF(-icon / 2, -icon / 2, icon, icon))
            painter.restore()

        painter.setFont(self._font)
        painter.setPen(QColor(style.NAVY if checked else "#4b6c80"))
        painter.drawText(
            QRectF(0, 6 + icon + 2, width, 18),
            Qt.AlignmentFlag.AlignCenter,
            self.text(),
        )
        if checked:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(style.YELLOW))
            painter.drawRoundedRect(QRectF((width - 20) / 2, height - 7, 20, 3), 1.5, 1.5)
        painter.restore()

        if self._focus_visible and self.isEnabled():
            painter.setPen(QPen(QColor(style.NAVY), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(2, 2, -2, -2), 10, 10)


class BottomNav(QFrame):
    """主功能导航：固定在窗口底部的图标栏（.ba-bottom-nav）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("bottomNav")
        self.setFixedHeight(style.NAV_HEIGHT)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._items: list[NavItem] = []

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 5, 10, 7)
        layout.setSpacing(2)
        layout.addStretch(1)
        self._layout = layout

    def add_item(self, text: str, icon_name: str, page: int) -> NavItem:
        item = NavItem(text, icon_name, self)
        self._group.addButton(item)
        self._layout.addWidget(item)
        self._items.append(item)
        item.setProperty("page", page)
        return item

    def finish(self) -> None:
        """所有项加完后补上右侧留白，让整组居中。"""
        self._layout.addStretch(1)

    def set_current(self, page: int) -> None:
        for item in self._items:
            item.setChecked(int(item.property("page")) == page)

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 — 全部自绘
        painter = QPainter(self)
        rect = self.rect()
        painter.fillRect(rect, QColor(255, 255, 255, 242))
        painter.fillRect(0, 0, rect.width(), 1, QColor("#cfe4f0"))
        # 顶沿青色细线：两端渐隐
        line = QLinearGradient(0, 0, rect.width(), 0)
        line.setColorAt(0.0, QColor(114, 218, 255, 0))
        line.setColorAt(0.22, QColor(114, 218, 255, 136))
        line.setColorAt(0.78, QColor(114, 218, 255, 136))
        line.setColorAt(1.0, QColor(114, 218, 255, 0))
        painter.fillRect(0, 0, rect.width(), 3, line)


class ElidedLabel(QLabel):
    """单行标签：文字过长时右侧省略，完整内容放在 tooltip。"""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setToolTip(text)

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 — 全部自绘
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


class Motifs(QWidget):
    """△ × ＋ ○ 四个细线小图案：只放在设置侧栏底部做点缀，不参与交互。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(88, 18)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 — 全部自绘
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(0.6)
        pen = QPen(QColor("#86b4ce"), 1.7)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolygon(QPolygonF([QPointF(2, 15), QPointF(8, 4), QPointF(14, 15)]))
        painter.drawLine(QPointF(25, 5), QPointF(35, 15))
        painter.drawLine(QPointF(35, 5), QPointF(25, 15))
        painter.drawLine(QPointF(46, 10), QPointF(58, 10))
        painter.drawLine(QPointF(52, 4), QPointF(52, 16))
        painter.drawEllipse(QPointF(76, 10), 6, 6)


class BaCheckBox(_FocusVisible, QCheckBox):
    """方形勾选框：白底 + 灰蓝描边，勾选时青色对勾（QSS 画不了对勾，自绘）。"""

    _SIZE = 22.0
    _SPACING = 8.0

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._font = style.ui_font(style.BASE_FONT_PX, bold=True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._init_focus_visible()

    def sizeHint(self) -> QSize:
        text_width = QFontMetricsF(self._font).horizontalAdvance(self.text())
        return QSize(
            math.ceil(self._SIZE + self._SPACING + text_width) + 2,
            max(32, int(self._SIZE) + 6),
        )

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 — 全部自绘
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            painter.setOpacity(0.5)
        box = QRectF(1, (self.height() - self._SIZE) / 2, self._SIZE, self._SIZE)
        painter.setPen(QPen(QColor("#a6b0b5"), 1.5))
        painter.setBrush(QColor(style.PAPER))
        painter.drawRoundedRect(box, 3, 3)
        if self._focus_visible and self.isEnabled():
            # 键盘焦点框：只画在勾选框外圈，禁用态不画
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(style.NAVY), 2))
            painter.drawRoundedRect(box.adjusted(-3, -3, 3, 3), 5, 5)
        if self.isChecked():
            ratio = self._SIZE / 64.0
            points = [
                box.topLeft() + QPointF(12 * ratio, 32 * ratio),
                box.topLeft() + QPointF(26 * ratio, 48 * ratio),
                box.topLeft() + QPointF(52 * ratio, 12 * ratio),
            ]
            path = QPainterPath()
            path.moveTo(points[0])
            path.lineTo(points[1])
            path.lineTo(points[2])
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for color, width in (("#598aa6", 12 * ratio), ("#30c9f5", 8 * ratio)):
                pen = QPen(QColor(color), width)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                painter.drawPath(path)
        painter.setFont(self._font)
        painter.setPen(QColor(style.INK))
        painter.drawText(
            QRectF(self._SIZE + self._SPACING + 1, 0, self.width() - self._SIZE - self._SPACING - 1, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self.text(),
        )


def brand_logo_pixmap(left: str, right: str, scale: float = 1.0) -> QPixmap:
    """绘制全程序唯一的主标题标志（nulla2011/bluearchive-logo 的 Canvas 算法，MIT）。

    几何与合成顺序沿用原作：左段蓝字、光环、右段深字（先挖出描边再填字）、交叉图形；
    字体换成系统圆体黑体（ba.css 的 "BA Rounded" 回退链）。scale 用于高分屏。
    """
    s = max(1.0, float(scale))
    font = style.ui_font(round(84 * s), bold=True)
    font.setWeight(QFont.Weight.ExtraBold)
    metrics = QFontMetricsF(font)
    left_width = metrics.horizontalAdvance(left)
    right_width = metrics.horizontalAdvance(right)
    tilt = -0.4
    base = 170 * s
    wl = left_width - (base + metrics.descent()) * tilt
    wr = right_width + (base - metrics.ascent()) * tilt
    middle = max(450 * s, wl + 10 * s)
    width = math.ceil(middle + max(450 * s, wr + 10 * s))
    height = round(250 * s)

    image = QImage(int(width), height, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    shear = QTransform(1, 0, tilt, 1, 0, 0)

    painter.setFont(font)
    painter.setPen(QColor(_LOGO_BLUE))
    painter.setTransform(shear)
    painter.drawText(QPointF(middle - left_width, base), left)
    painter.resetTransform()

    x = middle - 125 * s - 15 * s
    halo = _image(ba_dir() / "brand-logo" / "halo.png")
    if not halo.isNull():
        painter.drawImage(QRectF(x, 0, 250 * s, 250 * s), halo)

    right_path = QPainterPath()
    right_path.addText(QPointF(middle, base), font, right)
    painter.setTransform(shear)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
    painter.strokePath(right_path, QPen(QColor(style.PAPER), 12 * s))
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
    painter.fillPath(right_path, QColor(_LOGO_DARK))
    painter.resetTransform()

    cut = QPolygonF(
        [
            QPointF(x + (px / 2) * s, (py / 2) * s)
            for px, py in ((284, 136), (321, 153), (159, 410), (148, 403))
        ]
    )
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(style.PAPER))
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
    painter.drawPolygon(cut)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
    cross = _image(ba_dir() / "brand-logo" / "cross.png")
    if not cross.isNull():
        painter.drawImage(QRectF(x, 0, 250 * s, 250 * s), cross)
    painter.end()

    return QPixmap.fromImage(_trim_alpha(image, round(10 * s)))


def _trim_alpha(image: QImage, padding: int) -> QImage:
    """按实际 alpha 边界裁掉透明边距（长标题也不会被截断），四周留 padding。"""
    alpha = image.convertToFormat(QImage.Format.Format_Alpha8)
    line = alpha.bytesPerLine()
    data = bytes(alpha.bits())
    table = bytes(0 if value == 0 else 1 for value in range(256))
    x0, y0 = alpha.width(), alpha.height()
    x1 = y1 = -1
    for y in range(alpha.height()):
        flags = data[y * line : y * line + alpha.width()].translate(table)
        if not any(flags):
            continue
        y0 = min(y0, y)
        y1 = max(y1, y)
        x0 = min(x0, flags.find(1))
        x1 = max(x1, flags.rfind(1))
    if x1 < 0:
        return image
    out = QImage(x1 - x0 + 1 + 2 * padding, y1 - y0 + 1 + 2 * padding, QImage.Format.Format_ARGB32)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.drawImage(QPointF(padding, padding), image, QRectF(x0, y0, x1 - x0 + 1, y1 - y0 + 1))
    painter.end()
    return out


class _LogoLabel(QLabel):
    """主标题标志标签：设备像素比变化（拖到另一块屏幕）时按新比例重绘。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("brandLogo")
        self._render: Callable[[], None] | None = None

    def event(self, event: object) -> bool:
        if (
            self._render is not None
            and event.type() == QEvent.Type.DevicePixelRatioChange  # type: ignore[attr-defined]
        ):
            self._render()
        return super().event(event)  # type: ignore[arg-type]


def brand_logo_label(left: str, right: str, height: int, parent: QWidget | None = None) -> QLabel:
    """主标题标志标签：按逻辑高度缩放，高分屏下按设备像素比重新绘制。"""
    label = _LogoLabel(parent)

    def render() -> None:
        ratio = max(1.0, math.ceil(label.devicePixelRatioF()))
        pixmap = brand_logo_pixmap(left, right, ratio).scaledToHeight(
            round(height * ratio), Qt.TransformationMode.SmoothTransformation
        )
        pixmap.setDevicePixelRatio(ratio)
        label.setPixmap(pixmap)
        label.setFixedSize(math.ceil(pixmap.width() / ratio), height)

    label._render = render  # type: ignore[attr-defined]
    render()
    return label
