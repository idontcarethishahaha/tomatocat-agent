"""番茄猫的可爱系 UI 小工具：动森风配色、贴纸卡片、手绘小装饰。

配色参考 animal-island-ui-vue（MIT）的设计变量，再往番茄猫的暖色系偏了一点。
这里只放两个窗口（日历 / 备忘录）共用的一点点东西，不引入新依赖。
"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import QFrame, QLabel

CARD_BG = "#FDF8EC"
CARD_INNER = "#FDFDF5"
BORDER = "#E7D9BE"
INK = "#725D42"
INK_SOFT = "#8B7558"
MUTED = "#B3A188"
TEAL = "#19C8B9"
TEAL_DARK = "#11A89B"
MINT = "#E6F9F6"
MINT_LINE = "#BFE9E3"
BUTTER = "#FFF3C9"
PEACH = "#E18C6F"
PINK = "#F8A6B2"

# 便签纸的四种奶油色，按备忘 id 固定取色，重排也不会变色
PAPER_COLORS = ("#FFF7DC", "#E6F9F6", "#FDE9DE", "#FDEBF1")


def ui_font(px: int, bold: bool = False) -> QFont:
    font = QFont("Microsoft YaHei")
    font.setPixelSize(px)
    font.setBold(bold)
    return font


# 小图标直接搬自 animal-island-ui-vue 的 demo/img/nook-phone（MIT）
_ICON_DIR = Path(__file__).with_name("ui_icons")
_icon_cache: dict[tuple[str, int], QPixmap] = {}


def icon_pixmap(name: str, size: int) -> QPixmap | None:
    """把 ui_icons 里的 SVG 等比缩放成指定边长的 QPixmap。"""
    key = (name, size)
    cached = _icon_cache.get(key)
    if cached is not None:
        return cached
    renderer = QSvgRenderer(str(_ICON_DIR / f"{name}.svg"))
    if not renderer.isValid():
        return None
    view = QRectF(renderer.viewBoxF())
    if not view.width() or not view.height():
        return None
    scale = min(size / view.width(), size / view.height())
    width, height = view.width() * scale, view.height() * scale
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(
        painter, QRectF((size - width) / 2, (size - height) / 2, width, height)
    )
    painter.end()
    _icon_cache[key] = pixmap
    return pixmap


def icon_label(name: str, size: int, parent=None) -> QLabel:
    label = QLabel(parent)
    pixmap = icon_pixmap(name, size)
    if pixmap is not None:
        label.setPixmap(pixmap)
    label.setFixedSize(size, size)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return label


def draw_sparkle(painter: QPainter, center: QPointF, size: float, color: str) -> None:
    """四角小星，代替普通圆点做标记，更有手账感。"""
    half = size / 2.0
    x, y = center.x(), center.y()
    path = QPainterPath()
    path.moveTo(x, y - half)
    path.quadTo(x + half * 0.24, y - half * 0.24, x + half, y)
    path.quadTo(x + half * 0.24, y + half * 0.24, x, y + half)
    path.quadTo(x - half * 0.24, y + half * 0.24, x - half, y)
    path.quadTo(x - half * 0.24, y - half * 0.24, x, y - half)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawPath(path)


class CuteCard(QFrame):
    """奶油色贴纸卡片：粗圆角 + 深色描边 + 内侧虚线 + 角上的小星星。"""

    def __init__(self, parent=None, radius: int = 24):
        super().__init__(parent)
        self._radius = radius
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        painter.setPen(QPen(QColor(BORDER), 2))
        painter.setBrush(QColor(CARD_BG))
        painter.drawRoundedRect(rect, self._radius, self._radius)

        # 内侧虚线，像贴纸压在纸上的那一圈
        inner = rect.adjusted(6, 6, -6, -6)
        painter.setPen(QPen(QColor(198, 176, 142, 80), 1, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(inner, self._radius - 7, self._radius - 7)

        draw_sparkle(painter, QPointF(rect.right() - 20, rect.top() + 11), 9, "#F7C9D2")
        draw_sparkle(painter, QPointF(rect.left() + 15, rect.bottom() - 11), 7, MINT_LINE)
