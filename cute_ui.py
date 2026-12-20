"""番茄猫的可爱系 UI 小工具：动森风配色、贴纸卡片、手绘小装饰。

配色参考 animal-island-ui-vue（MIT）的设计变量，再往番茄猫的暖色系偏了一点。
这里只放两个窗口（日历 / 备忘录）共用的一点点东西，不引入新依赖。
"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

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


class _DragBar(QFrame):
    """无边框窗口的拖动条。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._offset: QPoint | None = None

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        if event.button() == Qt.MouseButton.LeftButton:
            self._offset = event.globalPosition().toPoint() - self.window().frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.window().move(event.globalPosition().toPoint() - self._offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._offset = None
        super().mouseReleaseEvent(event)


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


DIALOG_STYLE = f"""
    QDialog {{ background: transparent; }}
    QLabel {{ background: transparent; color: {INK}; font-size: 12px; }}
    #dlgTitle {{ font-size: 14px; font-weight: 700; color: {INK}; letter-spacing: 1px; }}
    #fieldLabel {{ font-size: 11px; color: {MUTED}; padding-left: 2px; }}
    #dlgText {{ font-size: 12px; color: {INK_SOFT}; }}
    #status {{ font-size: 11px; color: {PEACH}; padding-left: 4px; }}
    QLineEdit {{
        background: #FFFDF6; border: 2px solid {BORDER}; border-radius: 12px;
        padding: 6px 10px; color: {INK}; font-size: 13px;
    }}
    QLineEdit:focus {{ border-color: {TEAL}; background: #FFFFFF; }}
    QLineEdit#amount {{ font-size: 16px; font-weight: 700; }}
    QPushButton#ghostBtn {{
        background: #FDFDF5; border: 2px solid {BORDER}; border-bottom-width: 4px;
        border-radius: 12px; color: {INK_SOFT}; font-size: 12px; padding: 4px 14px;
    }}
    QPushButton#ghostBtn:hover {{ background: {MINT}; border-color: {MINT_LINE}; color: {TEAL_DARK}; }}
    QPushButton#ghostBtn:pressed {{
        background: {MINT_LINE}; border-bottom-width: 2px; padding-top: 6px;
    }}
    QPushButton#primaryBtn {{
        background: {TEAL}; border: 2px solid {TEAL_DARK}; border-bottom-width: 4px;
        border-radius: 13px; color: #FFFFFF; font-size: 12px; font-weight: 700;
        padding: 5px 18px;
    }}
    QPushButton#primaryBtn:hover {{ background: {TEAL_DARK}; }}
    QPushButton#primaryBtn:pressed {{
        background: {TEAL_DARK}; border-bottom-width: 2px; padding-top: 7px;
    }}
"""


# 右键菜单：奶油卡片 + 薄荷选中态，跟贴纸卡片同一套配色
MENU_STYLE = f"""
    QMenu {{
        background: {CARD_BG};
        color: {INK};
        border: 2px solid {BORDER};
        border-radius: 14px;
        padding: 6px;
        font-size: 12px;
    }}
    QMenu::item {{
        padding: 7px 30px 7px 14px;
        margin: 1px 4px;
        border-radius: 9px;
        background: transparent;
    }}
    QMenu::item:selected {{
        background: {MINT};
        color: {TEAL_DARK};
    }}
    QMenu::item:disabled {{ color: {MUTED}; }}
    QMenu::separator {{
        height: 1px;
        background: {BORDER};
        margin: 5px 12px;
    }}
"""


class ThemedDialog(QDialog):
    """奶油色小操作窗：无边框、可拖动、Esc 关闭。"""

    def __init__(self, parent: QWidget | None, title: str, icon: str = "Property-Shopping") -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setModal(True)
        self.setMinimumWidth(380)
        self.setStyleSheet(DIALOG_STYLE)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)

        card = CuteCard(self)
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(120, 90, 60, 80))
        card.setGraphicsEffect(shadow)
        outer.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 12, 18, 14)
        layout.setSpacing(9)

        header = _DragBar(card)
        head = QHBoxLayout(header)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        head.addWidget(icon_label(icon, 18))
        title_label = QLabel(title)
        title_label.setObjectName("dlgTitle")
        head.addWidget(title_label)
        head.addStretch(1)
        close_btn = QPushButton("×")
        close_btn.setObjectName("ghostBtn")
        close_btn.setFixedSize(26, 26)
        close_btn.clicked.connect(self.reject)
        head.addWidget(close_btn)
        layout.addWidget(header)

        self._body = QVBoxLayout()
        self._body.setSpacing(7)
        layout.addLayout(self._body)

        self._hint = QLabel("")
        self._hint.setObjectName("status")
        self._hint.setWordWrap(True)
        self._hint.hide()
        layout.addWidget(self._hint)

        self._footer = QHBoxLayout()
        self._footer.setSpacing(8)
        layout.addLayout(self._footer)

    def add_row(self, caption: str, widget: QWidget) -> None:
        label = QLabel(caption)
        label.setObjectName("fieldLabel")
        self._body.addWidget(label)
        self._body.addWidget(widget)

    def add_text(self, text: str) -> None:
        label = QLabel(text)
        label.setObjectName("dlgText")
        label.setWordWrap(True)
        self._body.addWidget(label)

    def add_buttons(self, ok_text: str = "确定", cancel_text: str = "取消") -> None:
        self._footer.addStretch(1)
        if cancel_text:
            cancel = QPushButton(cancel_text)
            cancel.setObjectName("ghostBtn")
            cancel.setCursor(Qt.CursorShape.PointingHandCursor)
            cancel.clicked.connect(self.reject)
            self._footer.addWidget(cancel)
        ok = QPushButton(ok_text)
        ok.setObjectName("primaryBtn")
        ok.setCursor(Qt.CursorShape.PointingHandCursor)
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        self._footer.addWidget(ok)

    def warn(self, message: str) -> None:
        self._hint.setText(message)
        self._hint.show()

    def exec(self) -> int:  # noqa: A003 (与 Qt 接口一致)
        self.adjustSize()
        parent = self.parentWidget()
        if parent is not None:
            center = parent.window().frameGeometry().center()
            self.move(center.x() - self.width() // 2, center.y() - self.height() // 2)
        return super().exec()


class ConfirmDialog(ThemedDialog):
    """同色系确认/提示窗（cancel_text 为空时只有一个按钮）。"""

    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        text: str,
        ok_text: str = "确定",
        cancel_text: str = "取消",
        icon: str = "Property-Shopping",
    ) -> None:
        super().__init__(parent, title, icon)
        self.add_text(text)
        self.add_buttons(ok_text, cancel_text)


def ask(parent: QWidget, title: str, text: str, ok_text: str = "确定",
        cancel_text: str = "取消") -> bool:
    """同色系询问框，返回是否点了确认。"""
    dialog = ConfirmDialog(parent, title, text, ok_text, cancel_text)
    return dialog.exec() == QDialog.DialogCode.Accepted


def warn(parent: QWidget, title: str, message: str) -> None:
    """同色系提示框，替代原生 QMessageBox。"""
    ConfirmDialog(parent, title, message, ok_text="知道啦", cancel_text="").exec()
