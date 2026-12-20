"""电子手账面板：锁屏 → 日历/列表 → 富文本 + 贴纸编辑。

正文来自 tomatocat.journal.JournalStore（加密落盘）。界面只负责编辑体验：
打开时要求主密码，关窗即锁，长时间无操作自动锁；正文不会进入长期记忆，
只有单篇显式打开「允许猫猫看」时才会导出明文摘要到 journal/shared/。
"""

from __future__ import annotations

import math
import random
import time
from pathlib import Path

from PyQt6.QtCore import (
    QDate,
    QEvent,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    pyqtProperty,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontDatabase,
    QIcon,
    QImage,
    QKeySequence,
    QMovie,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QShortcut,
    QTextCharFormat,
    QTextCursor,
)
from PyQt6.QtWidgets import (
    QApplication,
    QCalendarWidget,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsItem,
    QGraphicsPathItem,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsTextItem,
    QGraphicsView,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from config_mgr import load_config, save_config
from cute_doodles import (
    DOODLE_KINDS,
    PAPER,
    STAMP_LABELS,
    doodle_pixmap,
    stamp_pixmap,
    star_path,
)
from cute_gacha import PAPER_LABELS as GACHA_PAPER_LABELS, GachaDialog, GachaState
from cute_ui import (
    BORDER,
    CuteCard,
    INK,
    INK_SOFT,
    MINT,
    MINT_LINE,
    MUTED,
    PEACH,
    TEAL,
    TEAL_DARK,
    ThemedDialog,
    _DragBar,
    ask,
    icon_label,
    warn,
)
from tomatocat.journal import JournalError, JournalStore

_ID_ROLE = Qt.ItemDataRole.UserRole
# 纸张版式：key 会写进配置，size 是纸面像素尺寸
_PAGE_PRESETS = (
    ("portrait", "竖版", (640, 800)),
    ("landscape", "横版", (800, 600)),
    ("square", "方形", (700, 700)),
    ("wide", "宽屏", (900, 540)),
)
_PAGE_SIZES = {key: size for key, _label, size in _PAGE_PRESETS}
_PAGE_MIN, _PAGE_MAX = 400, 1400


def _clamp_page(width: int, height: int) -> tuple[int, int]:
    """把自定义纸张尺寸限制在可绘制范围内。"""
    return (
        max(_PAGE_MIN, min(_PAGE_MAX, int(width))),
        max(_PAGE_MIN, min(_PAGE_MAX, int(height))),
    )
_MOODS = [
    ("", "不记录"),
    ("😊", "开心"),
    ("😌", "平静"),
    ("🥺", "难过"),
    ("😤", "生气"),
    ("🥱", "累了"),
    ("✨", "期待"),
    ("🫧", "放空"),
]
_TEXT_COLORS = [
    ("墨色", "#3B3226"),
    ("朱红", "#E2554A"),
    ("靛蓝", "#3E5FA8"),
    ("苔绿", "#4E9C62"),
]
_FONT_SIZES = (12, 14, 16, 18, 20, 24)
# 纸张样式：key 会写进配置，label 显示在工具栏
_PAPER_STYLES = (
    ("ruled", "横线"),
    ("grid", "方格"),
    ("dot", "点阵"),
    ("blank", "空白"),
    ("kraft", "牛皮纸"),
    ("cornell", "康奈尔"),
    ("hex", "六边形"),
)
_PAPER_KEYS = {key for key, _label in _PAPER_STYLES}
# 字体候选：label 显示在工具栏，candidates 同时兼容中英文家族名与回退链
_FONT_CHOICES = (
    ("楷体", ("KaiTi", "楷体", "STKaiti", "华文楷体", "Microsoft YaHei")),
    ("华文楷体", ("STKaiti", "华文楷体", "KaiTi", "Microsoft YaHei")),
    ("仿宋", ("FangSong", "仿宋", "STFangsong", "华文仿宋", "Microsoft YaHei")),
    ("华文行楷", ("STXingkai", "华文行楷", "KaiTi", "Microsoft YaHei")),
    ("华文隶书", ("STLiti", "华文隶书", "LiSu", "隶书", "Microsoft YaHei")),
    ("隶书", ("LiSu", "隶书", "STLiti", "华文隶书", "Microsoft YaHei")),
    ("华文新魏", ("STXinwei", "华文新魏", "KaiTi", "Microsoft YaHei")),
    ("华文彩云", ("STCaiyun", "华文彩云", "KaiTi", "Microsoft YaHei")),
    ("华文琥珀", ("STHupo", "华文琥珀", "KaiTi", "Microsoft YaHei")),
    ("华文宋体", ("STSong", "华文宋体", "SimSun", "Microsoft YaHei")),
    ("华文中宋", ("STZhongsong", "华文中宋", "SimSun", "Microsoft YaHei")),
    ("华文仿宋", ("STFangsong", "华文仿宋", "FangSong", "Microsoft YaHei")),
    ("华文细黑", ("STXihei", "华文细黑", "Microsoft YaHei")),
    ("幼圆", ("YouYuan", "幼圆", "Microsoft YaHei")),
    ("宋体", ("SimSun", "宋体", "Microsoft YaHei")),
    ("黑体", ("SimHei", "黑体", "Microsoft YaHei")),
    ("等线", ("DengXian", "等线", "Microsoft YaHei")),
    ("微软雅黑", ("Microsoft YaHei", "微软雅黑")),
    ("方正舒体", ("FZShuTi", "方正舒体", "KaiTi", "Microsoft YaHei")),
    ("方正姚体", ("FZYaoTi", "方正姚体", "KaiTi", "Microsoft YaHei")),
    ("英文花体", ("Segoe Script", "KaiTi")),
    ("英文手写", ("Lucida Handwriting", "Segoe Script", "KaiTi")),
    ("英文手写打印", ("Segoe Print", "Segoe Script", "KaiTi")),
    ("英文圆体", ("Comic Sans MS", "Segoe Script", "KaiTi")),
    ("英文笔刷", ("Brush Script MT", "Segoe Script", "KaiTi")),
    ("英文古典花体", ("Edwardian Script ITC", "Segoe Script", "KaiTi")),
    ("英文斜体花饰", ("Monotype Corsiva", "Segoe Script", "KaiTi")),
    ("英文哥特", ("Old English Text MT", "Segoe Script", "KaiTi")),
    ("英文随性", ("Ink Free", "Segoe Script", "KaiTi")),
)
def _available_fonts() -> list[tuple[str, tuple[str, ...]]]:
    """只列出系统里实际装了的字体；离屏环境没有字体时全部保留。"""
    families = {name.casefold().replace(" ", "") for name in QFontDatabase.families()}
    if not families:
        return list(_FONT_CHOICES)
    items = [
        (label, candidates)
        for label, candidates in _FONT_CHOICES
        if any(
            name.casefold().replace(" ", "") in families
            for name in candidates[:-1]  # 末位是回退字体，不算“已安装”
        )
    ]
    return items or list(_FONT_CHOICES)


_ACTIVITY_EVENTS = {
    QEvent.Type.MouseButtonPress,
    QEvent.Type.MouseMove,
    QEvent.Type.KeyPress,
    QEvent.Type.Wheel,
}


class _PinDots(QWidget):
    """4 个圆点的密码指示器，输错时整排左右抖动。"""

    def __init__(self, count: int = 4, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._total = count
        self._filled = 0
        self._error = False
        self._offset = 0.0
        self.setFixedSize(count * 26, 24)

        self._shake = QPropertyAnimation(self, b"offset", self)
        self._shake.setDuration(360)
        self._shake.setKeyValueAt(0.0, 0.0)
        self._shake.setKeyValueAt(0.2, -8.0)
        self._shake.setKeyValueAt(0.4, 8.0)
        self._shake.setKeyValueAt(0.6, -5.0)
        self._shake.setKeyValueAt(0.8, 4.0)
        self._shake.setKeyValueAt(1.0, 0.0)

    def get_offset(self) -> float:
        return self._offset

    def set_offset(self, value: float) -> None:
        self._offset = float(value)
        self.update()

    offset = pyqtProperty(float, fget=get_offset, fset=set_offset)

    def set_state(self, filled: int, error: bool = False) -> None:
        self._filled = max(0, min(self._total, int(filled)))
        self._error = bool(error)
        self.update()

    def play_shake(self) -> None:
        self._shake.stop()
        self._shake.start()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            radius = 7.0
            gap = 26.0
            cy = self.height() / 2.0
            for index in range(self._total):
                cx = 13.0 + index * gap + self._offset
                filled = index < self._filled
                color = QColor("#FF6B6B" if self._error else TEAL)
                if filled:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QBrush(color))
                else:
                    painter.setPen(QPen(QColor(BORDER) if not self._error else color, 2))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(QPointF(cx, cy), radius, radius)
        finally:
            painter.end()


class _PinPad(QWidget):
    """参考 HTML 锁屏做的 4 位数字密码盘：圆点 + 3x4 键盘。"""

    completed = pyqtSignal(str)

    def __init__(self, length: int = 4, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._length = length
        self._buffer = ""
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(14)

        self.dots = _PinDots(length, self)
        grid.addWidget(self.dots, 0, 0, 1, 3, Qt.AlignmentFlag.AlignHCenter)

        keys = ("1", "2", "3", "4", "5", "6", "7", "8", "9", "", "0", "⌫")
        for index, key in enumerate(keys):
            row = index // 3 + 1
            col = index % 3
            if not key:
                spacer = QWidget(self)
                spacer.setFixedSize(64, 64)
                grid.addWidget(spacer, row, col)
                continue
            button = QPushButton(key, self)
            button.setObjectName("pinKey" if key != "⌫" else "pinDel")
            button.setFixedSize(64, 64)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            if key == "⌫":
                button.clicked.connect(self.pop)
            else:
                button.clicked.connect(lambda _=False, k=key: self.push(k))
            grid.addWidget(button, row, col)

    def push(self, digit: str) -> None:
        if len(self._buffer) >= self._length or not digit.isdigit():
            return
        self._buffer += digit
        self.dots.set_state(len(self._buffer), False)
        if len(self._buffer) == self._length:
            code = self._buffer
            QTimer.singleShot(110, lambda: self.completed.emit(code))

    def pop(self) -> None:
        if not self._buffer:
            return
        self._buffer = self._buffer[:-1]
        self.dots.set_state(len(self._buffer), False)

    def reset(self) -> None:
        self._buffer = ""
        self.dots.set_state(0, False)

    def play_error(self) -> None:
        """输错：四点变红并抖动，然后清空输入。"""
        self._buffer = ""
        self.dots.set_state(self._length, True)
        self.dots.play_shake()
        QTimer.singleShot(460, self.reset)


class _ClickCard(QFrame):
    """可以点的奶油小卡片，用于「那年今日」。"""

    clicked = pyqtSignal()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class _StickerItem(QGraphicsPixmapItem):
    """可以拖动/缩放/旋转的贴纸，位置信息会随正文一起加密保存。"""

    def __init__(
        self, pixmap: QPixmap, payload: dict, on_change=None, movie: QMovie | None = None
    ) -> None:
        super().__init__(pixmap)
        self._src = str(payload.get("src") or "")
        self._on_change = on_change
        self._movie = movie
        if movie is not None:
            movie.frameChanged.connect(self._apply_frame)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges, True)
        self.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.setTransformOriginPoint(pixmap.width() / 2.0, pixmap.height() / 2.0)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setPos(float(payload.get("x") or 0), float(payload.get("y") or 0))
        self.setScale(max(0.2, min(5.0, float(payload.get("scale") or 1))))
        self.setRotation(float(payload.get("rotation") or 0))

    def to_data(self) -> dict:
        return {
            "src": self._src,
            "x": round(self.pos().x(), 2),
            "y": round(self.pos().y(), 2),
            "scale": round(self.scale(), 3),
            "rotation": round(self.rotation(), 2),
        }

    def _apply_frame(self, _frame: int) -> None:
        """GIF 每换一帧就把当前的帧贴到贴纸上。"""
        if self._movie is None:
            return
        pixmap = self._movie.currentPixmap()
        if pixmap.isNull():
            return
        self.setPixmap(pixmap)
        self.setTransformOriginPoint(pixmap.width() / 2.0, pixmap.height() / 2.0)

    def stop_animation(self) -> None:
        if self._movie is not None:
            self._movie.stop()
            self._movie.deleteLater()
            self._movie = None

    def _notify(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        super().mouseReleaseEvent(event)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._notify()

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        menu = QMenu()
        bigger = menu.addAction("放大")
        smaller = menu.addAction("缩小")
        rotate_cw = menu.addAction("旋转 +15°")
        rotate_ccw = menu.addAction("旋转 -15°")
        menu.addSeparator()
        remove = menu.addAction(
            "删除印章" if self._src.startswith("stamp:") else "删除贴纸"
        )
        action = menu.exec(event.screenPos())
        if action is None:
            return
        if action == bigger:
            self.setScale(min(5.0, self.scale() * 1.15))
        elif action == smaller:
            self.setScale(max(0.2, self.scale() / 1.15))
        elif action == rotate_cw:
            self.setRotation(self.rotation() + 15)
        elif action == rotate_ccw:
            self.setRotation(self.rotation() - 15)
        elif action == remove:
            self.stop_animation()
            scene = self.scene()
            if scene is not None:
                scene.removeItem(self)
            self._notify()
            return
        self._notify()


class _PaperView(QGraphicsView):
    """纸面视图：点空白处把光标送进正文，涂鸦模式下按住拖动就是画笔。"""

    def __init__(self, scene: QGraphicsScene, owner: "JournalWindow") -> None:
        super().__init__(scene)
        self._owner = owner

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        if event.button() == Qt.MouseButton.LeftButton:
            scene_pos = self.mapToScene(event.position().toPoint())
            if self._owner._handle_canvas_press(scene_pos):
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        if self._owner._draw_mode and self._owner._active_item is not None:
            self._owner._extend_stroke(self.mapToScene(event.position().toPoint()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        if self._owner._draw_mode and self._owner._active_item is not None:
            self._owner._finish_stroke()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._owner._apply_view_scale()


class _ColorWheel(QWidget):
    """圆形取色盘：角度决定色相，半径决定饱和度。"""

    colorPicked = pyqtSignal(QColor)

    def __init__(self, color: QColor, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size = 168
        self.setFixedSize(self._size, self._size)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._image: QImage | None = None
        h, s, _v, _a = color.getHsvF()
        self._hue = h if h >= 0 else 0.0
        self._sat = s if s >= 0 else 1.0

    def set_color(self, color: QColor) -> None:
        h, s, _v, _a = color.getHsvF()
        if h >= 0:
            self._hue = h
        self._sat = s if s >= 0 else 1.0
        self.update()

    def _wheel_image(self) -> QImage:
        if self._image is not None:
            return self._image
        size = self._size
        image = QImage(size, size, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        center = (size - 1) / 2.0
        radius = size / 2.0 - 4.0
        for y in range(size):
            for x in range(size):
                dx = x - center
                dy = y - center
                dist = math.hypot(dx, dy)
                if dist > radius + 1.0:
                    continue
                sat = min(1.0, dist / radius) if radius > 0 else 0.0
                angle = math.degrees(math.atan2(-dy, dx)) % 360.0
                hue = min(0.9999, angle / 360.0)
                color = QColor.fromHsvF(hue, sat, 1.0)
                if dist > radius - 1.0:
                    color.setAlpha(max(0, int(255 * (radius + 1.0 - dist))))
                image.setPixelColor(x, y, color)
        self._image = image
        return image

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.drawImage(0, 0, self._wheel_image())
            center = (self._size - 1) / 2.0
            radius = (self._size / 2.0 - 4.0) * self._sat
            angle = math.radians(self._hue * 360.0)
            px = center + math.cos(angle) * radius
            py = center - math.sin(angle) * radius
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#FFFFFF"), 2.5))
            painter.drawEllipse(QPointF(px, py), 6.0, 6.0)
            painter.setPen(QPen(QColor(60, 50, 40, 170), 1.2))
            painter.drawEllipse(QPointF(px, py), 7.4, 7.4)
        finally:
            painter.end()

    def _pick(self, pos: QPointF) -> None:
        center = (self._size - 1) / 2.0
        radius = self._size / 2.0 - 4.0
        dx = pos.x() - center
        dy = pos.y() - center
        dist = math.hypot(dx, dy)
        self._sat = 0.0 if radius <= 0 else max(0.0, min(1.0, dist / radius))
        self._hue = (math.degrees(math.atan2(-dy, dx)) % 360.0) / 360.0
        self.update()
        self.colorPicked.emit(QColor.fromHsvF(min(0.9999, self._hue), self._sat, 1.0))

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        if event.button() == Qt.MouseButton.LeftButton:
            self._pick(event.position())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._pick(event.position())
            event.accept()
            return
        super().mouseMoveEvent(event)


class _ColorPopup(QFrame):
    """色环取色弹窗：选色相 / 饱和度，顺带调画笔粗细。"""

    colorPicked = pyqtSignal(QColor)
    widthChanged = pyqtSignal(float)

    def __init__(
        self, color: QColor, width: float, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("colorPopup")
        self.setStyleSheet(
            f"#colorPopup {{ background: #FFFDF6; border: 2px solid {BORDER};"
            f" border-radius: 16px; }}"
            f"QLabel {{ background: transparent; color: {INK_SOFT}; font-size: 12px; }}"
            "QSlider::groove:horizontal { height: 6px; background: #EFE3CB;"
            " border-radius: 3px; }"
            f"QSlider::handle:horizontal {{ width: 14px; height: 14px; margin: -5px 0;"
            f" background: {TEAL}; border: 2px solid {TEAL_DARK}; border-radius: 7px; }}"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        self._wheel = _ColorWheel(color, self)
        self._wheel.colorPicked.connect(self._on_color)
        layout.addWidget(self._wheel, alignment=Qt.AlignmentFlag.AlignHCenter)

        self._preview = QLabel()
        self._preview.setFixedHeight(20)
        layout.addWidget(self._preview)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("粗细"))
        self._slider = QSlider(Qt.Orientation.Horizontal)
        self._slider.setRange(1, 12)
        self._slider.setValue(int(round(width)))
        self._slider.valueChanged.connect(self._on_width)
        row.addWidget(self._slider, stretch=1)
        self._width_label = QLabel(str(int(round(width))))
        self._width_label.setFixedWidth(18)
        row.addWidget(self._width_label)
        layout.addLayout(row)

        self._color = QColor(color)
        self._sync_preview()

    def reset(self, color: QColor, width: float) -> None:
        self._color = QColor(color)
        self._wheel.set_color(color)
        self._slider.blockSignals(True)
        self._slider.setValue(int(round(width)))
        self._slider.blockSignals(False)
        self._width_label.setText(str(int(round(width))))
        self._sync_preview()

    def _on_color(self, color: QColor) -> None:
        self._color = QColor(color)
        self._sync_preview()
        self.colorPicked.emit(QColor(color))

    def _on_width(self, value: int) -> None:
        self._width_label.setText(str(value))
        self.widthChanged.emit(float(value))

    def _sync_preview(self) -> None:
        self._preview.setStyleSheet(
            f"background: {self._color.name()}; border: 2px solid {BORDER};"
            " border-radius: 9px;"
        )


class _PageSizeDialog(ThemedDialog):
    """自定义纸张尺寸的小窗。"""

    def __init__(self, parent: QWidget | None, width: int, height: int) -> None:
        super().__init__(parent, "自定义纸张", "Property-Camera")
        self.add_text(f"按像素填写纸张的宽和高，范围 {_PAGE_MIN} ~ {_PAGE_MAX}。")
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self._width = QLineEdit(str(width))
        self._width.setFixedWidth(90)
        self._height = QLineEdit(str(height))
        self._height.setFixedWidth(90)
        row.addWidget(self._width)
        row.addWidget(QLabel("×"))
        row.addWidget(self._height)
        row.addStretch(1)
        self.add_row("宽 × 高（像素）", holder)
        self.add_buttons("好了", "取消")

    def size_value(self) -> tuple[int, int] | None:
        try:
            width = int(self._width.text().strip())
            height = int(self._height.text().strip())
        except ValueError:
            return None
        if not (
            _PAGE_MIN <= width <= _PAGE_MAX and _PAGE_MIN <= height <= _PAGE_MAX
        ):
            return None
        return width, height

    def accept(self) -> None:  # noqa: D401 (Qt 接口)
        if self.size_value() is None:
            self.warn(f"宽和高都要填 {_PAGE_MIN} ~ {_PAGE_MAX} 之间的整数喵~")
            return
        super().accept()


class JournalWindow(QWidget):
    """右键菜单打开的手账浮窗。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        workspace: str = "",
        on_written=None,
    ) -> None:
        super().__init__(parent)
        base = Path(workspace) if workspace else Path.cwd()
        self._store = JournalStore(base / "journal")
        self._gacha = GachaState(base / "journal_gacha.json")
        self._cfg = load_config()
        paper = str(self._cfg.get("journal_paper", "ruled"))
        if paper not in _PAPER_KEYS and paper not in GACHA_PAPER_LABELS:
            paper = "ruled"
        self._paper_style = paper
        self._font_family = str(self._cfg.get("journal_font", "KaiTi"))
        self._page_key, self._page_w, self._page_h = self._saved_page()
        self._page_guard = False
        self._bg_path: Path | None = None
        self._bg_pixmap: QPixmap | None = None
        self._load_background_pixmap()
        self._paper_item = None
        # 涂鸦：模式开关、笔色 / 粗细、已落笔与正在画的笔迹
        self._draw_mode = False
        self._draw_color = QColor("#E2554A")
        saved_pen = str(self._cfg.get("journal_pen_color", "") or "")
        if QColor(saved_pen).isValid():
            self._draw_color = QColor(saved_pen)
        self._draw_width = 3.0
        self._strokes: list[dict] = []
        self._stroke_items: list[QGraphicsPathItem] = []
        self._active_path: QPainterPath | None = None
        self._active_item: QGraphicsPathItem | None = None
        self._active_points: list[QPointF] = []
        self._color_popup: _ColorPopup | None = None
        self._on_written = on_written
        self._current: dict | None = None
        self._editor_date = QDate.currentDate().toString("yyyy-MM-dd")
        self._sticker_items: list[_StickerItem] = []
        self._marked_dates: list[QDate] = []
        self._otd_entries: list[dict] = []
        self._pin_state = "unlock"
        self._pin_first = ""
        self._dirty = False
        self._loading = False
        self._fade: QPropertyAnimation | None = None
        self._last_active = time.monotonic()

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(1020, 720)
        self.setWindowTitle("📔 番茄猫手账")

        self._setup_ui()
        self._refresh_lock_page()

        self._autolock_timer = QTimer(self)
        self._autolock_timer.timeout.connect(self._check_autolock)
        self._autolock_timer.start(30000)

        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        QShortcut(QKeySequence.StandardKey.Save, self).activated.connect(
            self._on_save_clicked
        )
        QShortcut(QKeySequence("Esc"), self).activated.connect(self.close)

    # ── 界面骨架 ─────────────────────────────────────────

    def _setup_ui(self) -> None:
        self.setStyleSheet(self._stylesheet())
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)

        card = CuteCard(self)
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(32)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(120, 90, 60, 80))
        card.setGraphicsEffect(shadow)
        outer.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 14, 20, 14)
        layout.setSpacing(8)

        header = _DragBar(card)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(6)
        header_layout.addWidget(icon_label("Property-Camera", 20))
        title = QLabel("手账")
        title.setObjectName("title")
        header_layout.addWidget(title)
        hint = QLabel("只属于自己的小本子")
        hint.setObjectName("hint")
        header_layout.addWidget(hint)
        header_layout.addStretch(1)
        self._lock_btn = QPushButton("🔒 锁定")
        self._lock_btn.setObjectName("ghostBtn")
        self._lock_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._lock_btn.clicked.connect(self._lock_now)
        header_layout.addWidget(self._lock_btn)
        close_btn = QPushButton("×")
        close_btn.setObjectName("ghostBtn")
        close_btn.setFixedSize(26, 26)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.close)
        header_layout.addWidget(close_btn)
        layout.addWidget(header)

        self._stack = QStackedWidget()
        layout.addWidget(self._stack, stretch=1)
        self._lock_page = self._build_lock_page()
        self._main_page = self._build_main_page()
        self._stack.addWidget(self._lock_page)
        self._stack.addWidget(self._main_page)

    def _build_lock_page(self) -> QWidget:
        page = QWidget()
        outer = QHBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addStretch(1)

        panel = QFrame()
        panel.setObjectName("lockPanel")
        panel.setFixedWidth(400)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(30, 26, 30, 26)
        layout.setSpacing(10)
        layout.addStretch(1)

        icon = QLabel("🔒")
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setStyleSheet("font-size: 42px; background: transparent;")
        layout.addWidget(icon)

        self._lock_title = QLabel("设置密码盘")
        self._lock_title.setObjectName("lockTitle")
        self._lock_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._lock_title)

        self._lock_sub = QLabel("")
        self._lock_sub.setObjectName("lockSub")
        self._lock_sub.setWordWrap(True)
        self._lock_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._lock_sub)

        self._pinpad = _PinPad(4, panel)
        self._pinpad.completed.connect(self._on_pin_complete)
        layout.addWidget(self._pinpad, 0, Qt.AlignmentFlag.AlignHCenter)

        self._lock_hint = QLabel("")
        self._lock_hint.setObjectName("lockHint")
        self._lock_hint.setWordWrap(True)
        self._lock_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._lock_hint)

        self._reset_btn = QPushButton("忘记密码？清空手账")
        self._reset_btn.setObjectName("linkBtn")
        self._reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._reset_btn.clicked.connect(self._reset_journal)
        layout.addWidget(self._reset_btn)

        layout.addStretch(1)
        outer.addWidget(panel)
        outer.addStretch(1)
        return page

    def _build_main_page(self) -> QWidget:
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        row.addWidget(self._build_side_panel())
        row.addWidget(self._build_editor_panel(), stretch=1)
        return page

    def _build_side_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("panel")
        panel.setFixedWidth(262)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        self._calendar = QCalendarWidget()
        self._calendar.setObjectName("journalCalendar")
        self._calendar.setGridVisible(False)
        self._calendar.setVerticalHeaderFormat(
            QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader
        )
        self._calendar.setSelectedDate(QDate.currentDate())
        self._calendar.selectionChanged.connect(self._on_day_changed)
        layout.addWidget(self._calendar)

        layout.addWidget(self._build_stats_card())
        layout.addWidget(self._build_otd_card())

        self._day_label = QLabel("这天的记录")
        self._day_label.setObjectName("sectionTitle")
        layout.addWidget(self._day_label)

        self._entry_list = QListWidget()
        self._entry_list.setObjectName("entryList")
        self._entry_list.setSpacing(3)
        self._entry_list.itemClicked.connect(self._on_entry_clicked)
        layout.addWidget(self._entry_list, stretch=1)

        new_btn = QPushButton("＋ 新的一篇")
        new_btn.setObjectName("primaryBtn")
        new_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        new_btn.clicked.connect(self._on_new_clicked)
        layout.addWidget(new_btn)
        return panel

    def _build_stats_card(self) -> QWidget:
        card = QFrame()
        card.setObjectName("statCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(2)

        self._streak_label = QLabel("还没有开始记录哦")
        self._streak_label.setObjectName("statMain")
        self._streak_label.setWordWrap(True)
        layout.addWidget(self._streak_label)

        self._month_label = QLabel("")
        self._month_label.setObjectName("statSub")
        self._month_label.setWordWrap(True)
        layout.addWidget(self._month_label)

        self._mood_label = QLabel("")
        self._mood_label.setObjectName("statSub")
        self._mood_label.setWordWrap(True)
        self._mood_label.hide()
        layout.addWidget(self._mood_label)
        return card

    def _build_otd_card(self) -> QWidget:
        card = _ClickCard()
        card.setObjectName("otdCard")
        card.setCursor(Qt.CursorShape.PointingHandCursor)
        card.setToolTip("点一下翻出往年这一天的记录")
        card.clicked.connect(self._on_otd_clicked)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(2)

        title = QLabel("那年今日")
        title.setObjectName("otdTitle")
        layout.addWidget(title)

        self._otd_text = QLabel("")
        self._otd_text.setObjectName("otdText")
        self._otd_text.setWordWrap(True)
        layout.addWidget(self._otd_text)

        card.hide()
        self._otd_card = card
        return card

    def _build_editor_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        self._title = QLineEdit()
        self._title.setObjectName("titleEdit")
        self._title.setPlaceholderText("给这一天起个标题…")
        self._title.textChanged.connect(self._mark_dirty)
        top.addWidget(self._title, stretch=1)
        self._date_label = QLabel("")
        self._date_label.setObjectName("dateLabel")
        top.addWidget(self._date_label)
        self._paper_box = QComboBox()
        self._paper_box.setToolTip("换一种纸张背景")
        for key, label in self._paper_options():
            self._paper_box.addItem(f"📄 {label}", key)
        self._paper_box.setCurrentIndex(
            max(0, self._paper_box.findData(self._paper_style))
        )
        self._paper_box.setFixedWidth(84)
        self._paper_box.currentIndexChanged.connect(self._on_paper_changed)
        top.addWidget(self._paper_box)

        self._page_box = QComboBox()
        self._page_box.setToolTip("换一种纸张版式，横版 / 自定义都可以")
        for key, label, _size in _PAGE_PRESETS:
            self._page_box.addItem(f"📐 {label}", key)
        self._page_box.addItem("📐 自定义…", "custom")
        self._page_box.setCurrentIndex(
            max(0, self._page_box.findData(self._page_key))
        )
        self._page_box.setFixedWidth(108)
        self._page_box.currentIndexChanged.connect(self._on_page_changed)
        top.addWidget(self._page_box)

        self._bg_btn = QPushButton("🖼")
        self._bg_btn.setObjectName("ghostBtn")
        self._bg_btn.setToolTip("导入自己的图片当背景")
        self._bg_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._bg_btn.setFixedSize(34, 30)
        self._bg_btn.clicked.connect(self._open_bg_menu)
        top.addWidget(self._bg_btn)
        layout.addLayout(top)

        meta = QHBoxLayout()
        meta.setSpacing(6)
        self._mood = QComboBox()
        for emoji, label in _MOODS:
            self._mood.addItem(f"{emoji} {label}".strip(), emoji)
        self._mood.setFixedWidth(112)
        self._mood.currentIndexChanged.connect(self._mark_dirty)
        meta.addWidget(self._mood)
        self._weather = QLineEdit()
        self._weather.setPlaceholderText("天气")
        self._weather.setFixedWidth(120)
        self._weather.textChanged.connect(self._mark_dirty)
        meta.addWidget(self._weather)
        self._tags = QLineEdit()
        self._tags.setPlaceholderText("标签，用逗号分隔")
        self._tags.textChanged.connect(self._mark_dirty)
        meta.addWidget(self._tags, stretch=1)
        layout.addLayout(meta)

        layout.addLayout(self._build_toolbar())
        layout.addWidget(self._build_canvas(), stretch=1)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self._allow_cat = QCheckBox("允许猫猫看这篇")
        self._allow_cat.setToolTip("打开后会导出一份明文摘要到 journal/shared/，猫猫只能看到这一篇")
        self._allow_cat.toggled.connect(self._mark_dirty)
        bottom.addWidget(self._allow_cat)
        self._status = QLabel("")
        self._status.setObjectName("status")
        bottom.addWidget(self._status, stretch=1)
        export_btn = QPushButton("导出图片")
        export_btn.setObjectName("ghostBtn")
        export_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        export_btn.setToolTip("把这一页保存成 PNG 图片，方便打印或分享")
        export_btn.clicked.connect(self._export_page_image)
        bottom.addWidget(export_btn)
        self._delete_btn = QPushButton("删除")
        self._delete_btn.setObjectName("ghostBtn")
        self._delete_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._delete_btn.clicked.connect(self._on_delete_clicked)
        bottom.addWidget(self._delete_btn)
        save_btn = QPushButton("保存")
        save_btn.setObjectName("primaryBtn")
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.clicked.connect(self._on_save_clicked)
        bottom.addWidget(save_btn)
        layout.addLayout(bottom)
        return panel

    def _build_toolbar(self) -> QVBoxLayout:
        wrap = QVBoxLayout()
        wrap.setSpacing(4)

        bar = QHBoxLayout()
        bar.setSpacing(4)

        self._bold_btn = self._format_button("B", "加粗", True)
        self._bold_btn.setStyleSheet("font-weight: 800;")
        self._bold_btn.toggled.connect(
            lambda checked: self._apply_weight(QFont.Weight.Bold if checked else QFont.Weight.Normal)
        )
        bar.addWidget(self._bold_btn)

        self._italic_btn = self._format_button("I", "斜体", True)
        self._italic_btn.setStyleSheet("font-style: italic;")
        self._italic_btn.toggled.connect(self._apply_italic)
        bar.addWidget(self._italic_btn)

        self._underline_btn = self._format_button("U", "下划线", True)
        self._underline_btn.setStyleSheet("text-decoration: underline;")
        self._underline_btn.toggled.connect(self._apply_underline)
        bar.addWidget(self._underline_btn)

        self._size_box = QComboBox()
        for size in _FONT_SIZES:
            self._size_box.addItem(f"{size}px", size)
        self._size_box.setCurrentIndex(_FONT_SIZES.index(16))
        self._size_box.setFixedWidth(70)
        self._size_box.currentIndexChanged.connect(
            lambda _index: self._apply_size(self._size_box.currentData())
        )
        bar.addWidget(self._size_box)

        self._font_box = QComboBox()
        for label, candidates in _available_fonts():
            self._font_box.addItem(label, candidates)
        current = 0
        for index in range(self._font_box.count()):
            if self._font_box.itemData(index)[0] == self._font_family:
                current = index
                break
        self._font_box.setCurrentIndex(current)
        self._font_family = str(self._font_box.itemData(current)[0])
        self._font_box.setFixedWidth(122)
        self._font_box.currentIndexChanged.connect(self._apply_font_family)
        bar.addWidget(self._font_box)

        for name, color in _TEXT_COLORS:
            button = QPushButton()
            button.setToolTip(name)
            button.setFixedSize(20, 20)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setStyleSheet(
                f"background: {color}; border: 1.5px solid {BORDER}; border-radius: 10px;"
            )
            button.clicked.connect(lambda _checked=False, c=color: self._apply_color(c))
            bar.addWidget(button)

        bar.addSpacing(4)
        self._draw_btn = self._format_button("✏️", "涂鸦模式：在纸上按住拖动就能画", True)
        self._draw_btn.toggled.connect(self._toggle_draw_mode)
        bar.addWidget(self._draw_btn)

        self._pen_btn = QPushButton()
        self._pen_btn.setToolTip("画笔颜色（点开色环取色）")
        self._pen_btn.setFixedSize(22, 22)
        self._pen_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pen_btn.clicked.connect(self._open_color_popup)
        bar.addWidget(self._pen_btn)

        self._erase_btn = QPushButton("🧽")
        self._erase_btn.setObjectName("toolBtn")
        self._erase_btn.setToolTip("清空这张纸上的涂鸦")
        self._erase_btn.setFixedSize(26, 26)
        self._erase_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._erase_btn.clicked.connect(self._clear_drawings)
        bar.addWidget(self._erase_btn)
        self._refresh_pen_button()

        bar.addStretch(1)
        wrap.addLayout(bar)

        # 贴纸单独一行，避免和格式按钮挤在同一行被裁掉
        sticker_row = QHBoxLayout()
        sticker_row.setSpacing(4)
        sticker_row.addStretch(1)

        self._gacha_btn = QPushButton("🎰 扭蛋")
        self._gacha_btn.setObjectName("ghostBtn")
        self._gacha_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._gacha_btn.setToolTip("每天免费抽一次，解锁贴纸 / 印章 / 纸张")
        self._gacha_btn.clicked.connect(self._open_gacha)
        sticker_row.addWidget(self._gacha_btn)

        book = QFrame()
        book.setObjectName("stickerBook")
        shadow = QGraphicsDropShadowEffect(book)
        shadow.setBlurRadius(10)
        shadow.setOffset(0, 2)
        shadow.setColor(QColor(90, 70, 40, 40))
        book.setGraphicsEffect(shadow)
        book_layout = QHBoxLayout(book)
        book_layout.setContentsMargins(6, 2, 6, 2)
        book_layout.setSpacing(3)

        # 已解锁的贴纸按钮单独放一行布局，抽到新素材后可以原地重建
        self._sticker_kinds_row = QHBoxLayout()
        self._sticker_kinds_row.setSpacing(3)
        self._fill_sticker_kinds()
        book_layout.addLayout(self._sticker_kinds_row)

        import_btn = QPushButton("＋图片")
        import_btn.setObjectName("ghostBtn")
        import_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        import_btn.clicked.connect(self._import_sticker)
        book_layout.addWidget(import_btn)

        self._stamp_btn = QPushButton("印章")
        self._stamp_btn.setObjectName("ghostBtn")
        self._stamp_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._stamp_btn.setToolTip("在纸上盖一个橡皮印章")
        self._stamp_btn.clicked.connect(self._open_stamp_menu)
        book_layout.addWidget(self._stamp_btn)
        sticker_row.addWidget(book)
        wrap.addLayout(sticker_row)
        return wrap

    def _format_button(self, text: str, tooltip: str, checkable: bool) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("toolBtn")
        button.setToolTip(tooltip)
        button.setCheckable(checkable)
        button.setFixedSize(26, 26)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def _paper_options(self) -> list[tuple[str, str]]:
        return list(_PAPER_STYLES) + self._gacha.paper_styles()

    def _refresh_paper_options(self) -> None:
        box = getattr(self, "_paper_box", None)
        if box is None:
            return
        current = self._paper_style
        box.blockSignals(True)
        box.clear()
        for key, label in self._paper_options():
            box.addItem(f"📄 {label}", key)
        box.setCurrentIndex(max(0, box.findData(current)))
        box.blockSignals(False)

    def _fill_sticker_kinds(self) -> None:
        row = getattr(self, "_sticker_kinds_row", None)
        if row is None:
            return
        while row.count():
            entry = row.takeAt(0)
            widget = entry.widget()
            if widget is not None:
                widget.deleteLater()
        for kind in self._gacha.unlocked_keys("sticker"):
            button = QPushButton()
            button.setToolTip(f"贴一张 {kind}")
            button.setFixedSize(28, 26)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setIcon(QIcon(doodle_pixmap(kind, 22, 2)))
            button.setIconSize(QSize(20, 20))
            button.clicked.connect(
                lambda _checked=False, k=kind: self._add_builtin_sticker(k)
            )
            row.addWidget(button)

    def _open_gacha(self) -> None:
        dialog = GachaDialog(self._gacha, self)
        dialog.unlocked_changed.connect(self._on_gacha_unlocked)
        dialog.exec()

    def _on_gacha_unlocked(self) -> None:
        self._fill_sticker_kinds()
        self._refresh_paper_options()
        self._status.setText("抽到新素材啦，已经放进贴纸 / 印章 / 纸张里喵~")

    def _build_canvas(self) -> QGraphicsView:
        self._scene = QGraphicsScene(self)
        self._scene.setSceneRect(0, 0, self._page_w, self._page_h)

        paper = self._build_paper(self._paper_style)
        background = self._scene.addPixmap(paper)
        self._paper_item = background
        background.setZValue(-10)
        background.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, False)
        background.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

        self._text = QGraphicsTextItem()
        self._text.setTextInteractionFlags(Qt.TextInteractionFlag.TextEditorInteraction)
        families = self._current_font_families()
        font = QFont()
        font.setFamilies(families)
        font.setPixelSize(17)
        self._text.setFont(font)
        self._text.setDefaultTextColor(QColor(INK))
        self._text.document().setDocumentMargin(0)
        family_css = ",".join(f"'{name}'" for name in families)
        self._text.document().setDefaultStyleSheet(
            "body { color: %s; font-family: %s; line-height: 185%%; }"
            % (INK, family_css)
        )
        self._text.document().contentsChanged.connect(self._mark_dirty)
        self._apply_text_geometry()
        self._scene.addItem(self._text)

        # 日期印章：随当前编辑的日期刷新
        self._date_stamp = QGraphicsTextItem()
        stamp_font = QFont()
        stamp_font.setFamilies(["KaiTi", "STKaiti", "Microsoft YaHei"])
        stamp_font.setPixelSize(21)
        stamp_font.setBold(True)
        self._date_stamp.setFont(stamp_font)
        self._date_stamp.setDefaultTextColor(QColor(201, 112, 104, 190))
        self._date_stamp.setRotation(-6)
        self._date_stamp.setPos(self._page_w - 214, 42)
        self._date_stamp.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self._scene.addItem(self._date_stamp)

        view = _PaperView(self._scene, self)
        view.setObjectName("canvas")
        view.setFrameShape(QFrame.Shape.NoFrame)
        view.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        view.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        view.setBackgroundBrush(QBrush(QColor("#FDFDF5")))
        view.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        view.setDragMode(QGraphicsView.DragMode.NoDrag)
        self._view = view
        return view

    def _apply_text_geometry(self) -> None:
        """康奈尔纸左边留出线索栏，其余纸张正文铺满。"""
        if self._paper_style == "cornell":
            self._text.setPos(238, 132)
            self._text.setTextWidth(self._page_w - 26 - 238)
        else:
            self._text.setPos(60, 104)
            self._text.setTextWidth(self._page_w - 120)

    def _build_paper(self, style: str = "ruled") -> QPixmap:
        width, height = self._page_w, self._page_h
        kraft = style == "kraft"
        if style == "starry":
            base_color = "#EEF2FB"
        elif style == "gingham":
            base_color = "#FBEDF0"
        elif kraft:
            base_color = "#F6E7CC"
        else:
            base_color = PAPER
        pixmap = QPixmap(width, height)
        pixmap.fill(QColor(base_color))
        painter = QPainter(pixmap)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

            # 自选背景图：按比例铺满纸面并盖一层奶油色，保证文字看得清
            if self._bg_pixmap is not None:
                scaled = self._bg_pixmap.scaled(
                    width,
                    height,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                painter.drawPixmap(
                    (width - scaled.width()) // 2,
                    (height - scaled.height()) // 2,
                    scaled,
                )
                painter.fillRect(
                    QRectF(0, 0, width, height), QColor(253, 251, 243, 105)
                )

            # 细纸纹：固定种子的浅色噪点，避免每次打开纹理跳动
            if self._bg_pixmap is None:
                rnd = random.Random(7)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(
                    QColor(150, 118, 74, 16) if kraft else QColor(120, 100, 70, 10)
                )
                for _ in range(260):
                    painter.drawEllipse(
                        QPointF(rnd.uniform(0, width), rnd.uniform(0, height)),
                        0.9,
                        0.9,
                    )

            # 底色偏棕的牛皮纸配深一点、偏暖的线条
            line_color = (
                QColor(198, 174, 138, 150) if kraft else QColor(226, 209, 178, 150)
            )
            body_top, body_bottom = 126, height - 24
            body_left, body_right = 64, width - 26

            painter.setPen(QPen(line_color, 1))
            if style in ("ruled", "grid", "kraft"):
                gap = 28 if style == "grid" else 34
                y = body_top
                while y < body_bottom:
                    painter.drawLine(body_left, y, body_right, y)
                    y += gap
                if style == "grid":
                    x = body_left
                    while x < body_right:
                        painter.drawLine(x, body_top, x, body_bottom)
                        x += 28
            elif style == "dot":
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(line_color)
                y = body_top
                while y < body_bottom:
                    x = body_left
                    while x < body_right:
                        painter.drawEllipse(QPointF(x, y), 1.3, 1.3)
                        x += 28
                    y += 28
            elif style == "gingham":
                painter.save()
                painter.setClipRect(
                    QRectF(
                        body_left,
                        body_top,
                        body_right - body_left,
                        body_bottom - body_top,
                    )
                )
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(232, 163, 180, 78))
                x = body_left
                while x < body_right:
                    painter.drawRect(
                        QRectF(x, body_top, 14, body_bottom - body_top)
                    )
                    x += 28
                y = body_top
                while y < body_bottom:
                    painter.drawRect(
                        QRectF(body_left, y, body_right - body_left, 14)
                    )
                    y += 28
                painter.restore()
            elif style == "starry":
                painter.save()
                painter.setClipRect(
                    QRectF(
                        body_left,
                        body_top,
                        body_right - body_left,
                        body_bottom - body_top,
                    )
                )
                rnd = random.Random(11)
                painter.setPen(Qt.PenStyle.NoPen)
                for _ in range(120):
                    painter.setBrush(
                        QColor(143, 166, 217, rnd.randint(70, 150))
                    )
                    radius = rnd.uniform(0.8, 1.8)
                    painter.drawEllipse(
                        QPointF(
                            rnd.uniform(body_left, body_right),
                            rnd.uniform(body_top, body_bottom),
                        ),
                        radius,
                        radius,
                    )
                painter.setBrush(QColor(212, 161, 46, 150))
                for _ in range(18):
                    painter.drawPath(
                        star_path(
                            rnd.uniform(body_left, body_right),
                            rnd.uniform(body_top, body_bottom),
                            2.4,
                            seed=rnd.randint(0, 9),
                        )
                    )
                painter.restore()
            elif style == "cornell":
                # 康奈尔：左侧线索栏 + 右侧笔记区 + 底部总结栏
                cue_x = body_left + 158
                summary_y = max(body_top + 60, body_bottom - 132)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawLine(body_left, body_top, body_right, body_top)
                painter.drawLine(cue_x, body_top, cue_x, summary_y)
                painter.drawLine(body_left, summary_y, body_right, summary_y)
                y = body_top + 34
                while y < summary_y:
                    painter.drawLine(cue_x + 16, y, body_right, y)
                    y += 34
                y = summary_y + 30
                while y < body_bottom:
                    painter.drawLine(body_left, y, body_right, y)
                    y += 30
            elif style == "hex":
                # 六边形网格（GoodNotes 同款），限制在正文区域内
                painter.setClipRect(
                    QRectF(body_left, body_top, body_right - body_left, body_bottom - body_top)
                )
                painter.setBrush(Qt.BrushStyle.NoBrush)
                radius = 17.0
                dx = radius * 1.5
                dy = radius * math.sqrt(3)
                col = 0
                x = body_left - radius
                while x < body_right + radius:
                    offset = dy / 2 if col % 2 else 0.0
                    y = body_top - dy + offset
                    while y < body_bottom + dy:
                        path = QPainterPath()
                        for index in range(6):
                            angle = math.pi / 3 * index
                            point = QPointF(
                                x + radius * math.cos(angle),
                                y + radius * math.sin(angle),
                            )
                            if index == 0:
                                path.moveTo(point)
                            else:
                                path.lineTo(point)
                        path.closeSubpath()
                        painter.drawPath(path)
                        y += dy
                    x += dx
                    col += 1
                painter.setClipping(False)

            # 左侧红色装订线：方格/横线保留，空白与点阵更清爽
            if style in ("ruled", "grid"):
                painter.setPen(QPen(QColor(226, 150, 142, 160), 1.6))
                painter.drawLine(54, 24, 54, height - 24)

            # 和纸胶带
            painter.save()
            painter.translate(112, 46)
            painter.rotate(-7)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(247, 216, 160, 130))
            painter.drawRect(QRectF(-58, -13, 116, 26))
            painter.setPen(QPen(QColor(255, 255, 255, 110), 1))
            for offset in range(-8, 9, 5):
                painter.drawLine(QPointF(-54, offset), QPointF(54, offset))
            painter.restore()

            # 页角卷边
            fold = QPainterPath()
            fold.moveTo(width - 46, height)
            fold.lineTo(width, height - 46)
            fold.lineTo(width, height)
            fold.closeSubpath()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(238, 226, 202))
            painter.drawPath(fold)
            painter.setPen(QPen(QColor(224, 210, 184), 1))
            painter.drawLine(width - 46, height, width, height - 46)

            # 柔和内边框
            painter.setPen(QPen(QColor(231, 221, 200), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(10, 10, width - 20, height - 20))
        finally:
            painter.end()
        return pixmap

    def _on_paper_changed(self, _index: int) -> None:
        """切换纸张：重建纸面 pixmap 并记住选择。"""
        key = str(self._paper_box.currentData() or "ruled")
        if (
            key not in _PAPER_KEYS
            and key not in GACHA_PAPER_LABELS
        ) or key == self._paper_style:
            return
        self._paper_style = key
        if self._paper_item is not None:
            self._paper_item.setPixmap(self._build_paper(key))
        if hasattr(self, "_text"):
            self._apply_text_geometry()
        try:
            self._cfg["journal_paper"] = key
            save_config(self._cfg)
        except Exception:
            pass
        label = self._paper_box.currentText().lstrip("📄 ")
        if hasattr(self, "_status"):
            self._status.setText(f"换好纸张啦喵~ 现在是「{label}」")

    # ── 版式与背景 ───────────────────────────────────────

    def _saved_page(self) -> tuple[str, int, int]:
        """读出上次保存的版式；自定义尺寸越界时自动夹回范围。"""
        key = str(self._cfg.get("journal_page", "portrait"))
        if key == "custom":
            raw = self._cfg.get("journal_page_size")
            try:
                width, height = _clamp_page(int(raw[0]), int(raw[1]))
            except (TypeError, ValueError, IndexError, KeyError):
                width, height = _PAGE_SIZES["landscape"]
            return "custom", width, height
        if key not in _PAGE_SIZES:
            key = "portrait"
        width, height = _PAGE_SIZES[key]
        return key, width, height

    def _load_background_pixmap(self) -> None:
        saved = str(self._cfg.get("journal_bg_image", "") or "")
        self._bg_path = Path(saved) if saved else None
        if self._bg_path is None or not self._bg_path.is_file():
            self._bg_path = None
            self._bg_pixmap = None
            return
        image = QImage(str(self._bg_path))
        self._bg_pixmap = None if image.isNull() else QPixmap.fromImage(image)

    def _apply_view_scale(self) -> None:
        """横版纸比视图宽时等比缩小整张纸，避免出现横向滚动条。"""
        view = getattr(self, "_view", None)
        if view is None or not hasattr(self, "_page_w"):
            return
        view.resetTransform()
        # 用固定扣减量而不是实时 viewport 宽度，避免滚动条出现/消失时来回抖动
        available = view.width() - 24
        if available > 40 and self._page_w > available:
            ratio = available / self._page_w
            view.scale(ratio, ratio)

    def _apply_page_size(self, key: str, width: int, height: int) -> None:
        """切换纸面尺寸：改场景、重绘纸、挪印章、同步缩放并记住选择。"""
        width, height = _clamp_page(width, height)
        self._page_key = key
        self._page_w, self._page_h = width, height
        if hasattr(self, "_scene"):
            self._scene.setSceneRect(0, 0, width, height)
            if self._paper_item is not None:
                self._paper_item.setPixmap(self._build_paper(self._paper_style))
            if hasattr(self, "_text"):
                self._apply_text_geometry()
            if hasattr(self, "_date_stamp"):
                self._date_stamp.setPos(width - 214, 42)
            self._apply_view_scale()
        try:
            self._cfg["journal_page"] = key
            self._cfg["journal_page_size"] = [width, height]
            save_config(self._cfg)
        except Exception:
            pass

    def _on_page_changed(self, _index: int) -> None:
        if self._page_guard:
            return
        key = str(self._page_box.currentData() or "portrait")
        if key == "custom":
            dialog = _PageSizeDialog(self, self._page_w, self._page_h)
            if dialog.exec() != dialog.DialogCode.Accepted:
                self._sync_page_box()
                return
            size = dialog.size_value()
            if size is None:
                self._sync_page_box()
                return
            self._apply_page_size("custom", *size)
            self._status.setText(f"纸张换成 {size[0]}×{size[1]} 啦喵~")
            return
        if key not in _PAGE_SIZES:
            return
        width, height = _PAGE_SIZES[key]
        self._apply_page_size(key, width, height)
        label = self._page_box.currentText().lstrip("📐 ")
        self._status.setText(f"纸张换成「{label}」啦喵~")

    def _sync_page_box(self) -> None:
        if not hasattr(self, "_page_box"):
            return
        self._page_guard = True
        try:
            index = self._page_box.findData(self._page_key)
            if index >= 0:
                self._page_box.setCurrentIndex(index)
        finally:
            self._page_guard = False

    def _open_bg_menu(self) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu {{ background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 10px;"
            f" padding: 4px; }}"
            f"QMenu::item {{ color: {INK}; padding: 5px 14px; border-radius: 7px; }}"
            f"QMenu::item:selected {{ background: {MINT}; color: {TEAL_DARK}; }}"
            f"QMenu::item:disabled {{ color: {MUTED}; }}"
        )
        pick = menu.addAction("🖼 选一张图片…")
        clear = menu.addAction("🧻 恢复纸纹")
        clear.setEnabled(self._bg_pixmap is not None)
        chosen = menu.exec(
            self._bg_btn.mapToGlobal(QPoint(0, self._bg_btn.height()))
        )
        if chosen is pick:
            self._choose_background()
        elif chosen is clear:
            self._clear_background()

    def _choose_background(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self,
            "选一张背景图",
            str(Path.home()),
            "图片 (*.png *.jpg *.jpeg *.webp *.gif)",
        )
        if not path:
            return
        try:
            name = self._store.import_background(path)
        except (JournalError, OSError) as exc:
            warn(self, "背景图没能导入", str(exc))
            return
        target = self._store.background_path(name)
        image = QImage(str(target))
        if image.isNull():
            warn(self, "背景图没能导入", "这张图片读不出来喵~")
            return
        self._bg_path = target
        self._bg_pixmap = QPixmap.fromImage(image)
        try:
            self._cfg["journal_bg_image"] = str(target)
            save_config(self._cfg)
        except Exception:
            pass
        if self._paper_item is not None:
            self._paper_item.setPixmap(self._build_paper(self._paper_style))
        self._status.setText("背景图换好啦喵~ 文字会盖在半透纸色上，看得清")

    def _clear_background(self) -> None:
        self._bg_path = None
        self._bg_pixmap = None
        try:
            self._cfg["journal_bg_image"] = ""
            save_config(self._cfg)
        except Exception:
            pass
        if self._paper_item is not None:
            self._paper_item.setPixmap(self._build_paper(self._paper_style))
        self._status.setText("背景图收起来啦，回到纸纹")

    # ── 锁定与解锁 ───────────────────────────────────────

    def _refresh_lock_page(self) -> None:
        initialized = self._store.initialized
        self._pin_state = "unlock" if initialized else "setup1"
        self._pin_first = ""
        self._pinpad.reset()
        self._lock_title.setText("解锁手账" if initialized else "设置密码盘")
        self._lock_sub.setText(
            "输入 4 位数字密码打开加密日记"
            if initialized
            else "第一次使用，先设置 4 位数字密码。\n密码只保存在本机，忘记后只能清空手账。"
        )
        self._reset_btn.setVisible(initialized)
        self._lock_hint.setText("")

    def _on_pin_complete(self, pin: str) -> None:
        if self._pin_state == "setup1":
            self._pin_first = pin
            self._pin_state = "setup2"
            self._pinpad.reset()
            self._lock_title.setText("再输一次")
            self._lock_sub.setText("确认刚才的 4 位密码")
            self._lock_hint.setText("")
            return

        if self._pin_state == "setup2":
            if pin != self._pin_first:
                self._pin_state = "setup1"
                self._pin_first = ""
                self._pinpad.play_error()
                self._lock_title.setText("设置密码盘")
                self._lock_sub.setText("第一次使用，先设置 4 位数字密码。")
                self._lock_hint.setText("两次输入不一致，重新设置喵~")
                return
            try:
                self._store.initialize(pin)
            except JournalError as exc:
                self._pinpad.play_error()
                self._lock_hint.setText(str(exc))
                return
            self._enter_main()
            return

        try:
            self._store.unlock(pin)
        except JournalError:
            self._pinpad.play_error()
            self._lock_hint.setText("密码不对，再试一次喵~")
            return
        self._enter_main()

    def _enter_main(self) -> None:
        self._pinpad.reset()
        self._lock_hint.setText("")
        self._stack.setCurrentWidget(self._main_page)
        self._lock_btn.setVisible(True)
        self._last_active = time.monotonic()
        self._refresh_calendar()
        self._refresh_screen()
        # 解开后直接把输入焦点交给纸面，点一下纸就能开始写字
        self._view.setFocus(Qt.FocusReason.OtherFocusReason)
        self._text.setFocus(Qt.FocusReason.OtherFocusReason)

    def _reset_journal(self) -> None:
        if not ask(
            self,
            "清空手账",
            "忘记密码只能清空全部手账数据，正文、贴纸和猫可见摘要都会删除，且无法恢复。\n"
            "确定要清空吗？",
            ok_text="清空",
        ):
            return
        self._store.reset_all()
        self._current = None
        self._dirty = False
        self._clear_editor()
        self._lock_btn.setVisible(False)
        self._stack.setCurrentWidget(self._lock_page)
        self._refresh_lock_page()
        self._lock_hint.setText("已清空，请设置新的 4 位密码")

    def _lock_now(self) -> None:
        """保存未落盘的编辑内容，然后立即上锁并清空界面。"""
        self._autosave()
        self._store.lock()
        self._current = None
        self._editor_date = self._selected_date()
        self._clear_editor()
        self._lock_btn.setVisible(False)
        self._stack.setCurrentWidget(self._lock_page)
        self._refresh_lock_page()

    def _check_autolock(self) -> None:
        if not self._store.unlocked:
            return
        if self._stack.currentWidget() is not self._main_page:
            return
        self._autosave()
        limit = self._store.autolock_minutes * 60
        if time.monotonic() - self._last_active >= limit:
            self._lock_now()
            self._lock_hint.setText("太久没动啦，已经自动锁上喵~")

    def eventFilter(self, obj, event):  # noqa: N802
        if self.isVisible() and event.type() in _ACTIVITY_EVENTS:
            self._last_active = time.monotonic()
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        """锁屏页支持直接用键盘敲数字/退格。"""
        if self._stack.currentWidget() is self._lock_page:
            if event.text().isdigit():
                self._pinpad.push(event.text())
                event.accept()
                return
            if event.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
                self._pinpad.pop()
                event.accept()
                return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._autosave()
        self._store.lock()
        self._current = None
        self._clear_editor()
        self._lock_btn.setVisible(False)
        self._stack.setCurrentWidget(self._lock_page)
        self._refresh_lock_page()
        super().closeEvent(event)

    # ── 日历与列表 ───────────────────────────────────────

    def _selected_date(self) -> str:
        return self._calendar.selectedDate().toString("yyyy-MM-dd")

    def _refresh_calendar(self) -> None:
        empty = QTextCharFormat()
        for day in self._marked_dates:
            self._calendar.setDateTextFormat(day, empty)
        self._marked_dates = []

        highlight = QTextCharFormat()
        highlight.setBackground(QBrush(QColor(MINT)))
        highlight.setForeground(QBrush(QColor(TEAL_DARK)))
        highlight.setFontWeight(QFont.Weight.Bold)
        for text in self._store.dates_with_entries():
            day = QDate.fromString(text, "yyyy-MM-dd")
            if not day.isValid():
                continue
            self._calendar.setDateTextFormat(day, highlight)
            self._marked_dates.append(day)

    def _refresh_entry_list(self, select_id: str = "") -> None:
        self._entry_list.clear()
        metas = self._store.list_entries(date_text=self._selected_date())
        for meta in metas:
            label = meta["title"] or "无标题手账"
            if meta["mood"]:
                label = f"{meta['mood']} {label}"
            if meta["has_stickers"]:
                label += " ✧"
            item = QListWidgetItem(label)
            item.setData(_ID_ROLE, meta["id"])
            item.setToolTip(f"{meta['date']} · {meta['title'] or '无标题'}")
            self._entry_list.addItem(item)
            if select_id and meta["id"] == select_id:
                self._entry_list.setCurrentItem(item)

    def _refresh_screen(self) -> None:
        self._refresh_entry_list()
        self._refresh_insights()
        metas = self._store.list_entries(date_text=self._selected_date())
        if metas:
            self._entry_list.setCurrentRow(0)
            self._load_entry(metas[0]["id"])
        else:
            self._new_draft()

    def _refresh_insights(self) -> None:
        """刷新连续记录、本月统计和「那年今日」。"""
        if not self._store.unlocked:
            return
        try:
            stats = self._store.stats(QDate.currentDate().toString("yyyy-MM-dd"))
        except (JournalError, OSError):
            stats = {}

        streak = int(stats.get("streak") or 0)
        longest = int(stats.get("longest") or 0)
        if streak:
            self._streak_label.setText(f"连续记录 {streak} 天 · 最长 {longest} 天")
        elif stats.get("total"):
            self._streak_label.setText(f"今天还没写 · 最长连续 {longest} 天")
        else:
            self._streak_label.setText("还没有开始记录哦")

        month_entries = int(stats.get("month_entries") or 0)
        if month_entries:
            words = int(stats.get("month_words") or 0)
            self._month_label.setText(f"本月 {month_entries} 篇 · 约 {words} 字")
        else:
            self._month_label.setText("本月还没写")

        moods = stats.get("mood_counts") or []
        if moods:
            self._mood_label.setText(
                "心情 · " + "  ".join(f"{emoji}×{count}" for emoji, count in moods[:4])
            )
            self._mood_label.show()
        else:
            self._mood_label.hide()

        try:
            entries = self._store.on_this_day(self._selected_date())
        except (JournalError, OSError):
            entries = []
        self._otd_entries = entries
        if not entries:
            self._otd_card.hide()
            return
        first = entries[0]
        text = first["title"] or "无标题手账"
        if len(entries) > 1:
            text += f" 等 {len(entries)} 篇"
        self._otd_text.setText(f"{first['date']} · {text}")
        self._otd_card.show()

    def _on_otd_clicked(self) -> None:
        if not self._otd_entries:
            return
        if len(self._otd_entries) == 1:
            self._open_entry_by_meta(self._otd_entries[0])
            return

        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu {{ background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 10px;"
            f" padding: 4px; }}"
            f"QMenu::item {{ color: {INK}; padding: 5px 14px; border-radius: 7px; }}"
            f"QMenu::item:selected {{ background: {MINT}; color: {TEAL_DARK}; }}"
        )
        actions = []
        for meta in self._otd_entries:
            label = f"{meta['date']} · {meta['title'] or '无标题手账'}"
            actions.append((menu.addAction(label), meta))
        chosen = menu.exec(
            self._otd_card.mapToGlobal(QPoint(0, self._otd_card.height()))
        )
        if chosen is None:
            return
        for action, meta in actions:
            if action is chosen:
                self._open_entry_by_meta(meta)
                return

    def _open_entry_by_meta(self, meta: dict) -> None:
        """从「那年今日」跳到某篇：切换日历、选中并载入。"""
        if self._stack.currentWidget() is not self._main_page:
            return
        self._autosave()
        day = QDate.fromString(meta["date"], "yyyy-MM-dd")
        if day.isValid() and day != self._calendar.selectedDate():
            self._calendar.setSelectedDate(day)
        self._refresh_entry_list(select_id=meta["id"])
        self._load_entry(meta["id"])

    def _on_day_changed(self) -> None:
        if self._stack.currentWidget() is not self._main_page:
            return
        self._autosave()
        self._refresh_screen()

    def _on_entry_clicked(self, item: QListWidgetItem) -> None:
        entry_id = item.data(_ID_ROLE)
        if not entry_id:
            return
        if self._current is not None and self._current["id"] == entry_id:
            return
        self._autosave()
        self._load_entry(entry_id)

    # ── 编辑 ─────────────────────────────────────────────

    def _new_draft(self) -> None:
        self._current = None
        self._editor_date = self._selected_date()
        self._clear_editor()
        self._status.setText("")
        self._date_label.setText(self._editor_date)
        self._refresh_date_stamp()

    def _refresh_date_stamp(self) -> None:
        """把当前编辑日期写到纸上，像盖了一个日期章。"""
        stamp = getattr(self, "_date_stamp", None)
        if stamp is None:
            return
        date_text = (getattr(self, "_editor_date", "") or "").replace("-", " . ")
        stamp.setPlainText(date_text)

    def _load_entry(self, entry_id: str) -> None:
        try:
            entry = self._store.get_entry(entry_id)
        except JournalError as exc:
            self._status.setText(str(exc))
            return
        self._current = entry
        self._editor_date = entry["date"]
        self._loading = True
        try:
            self._title.setText(entry["title"])
            self._select_mood(entry["mood"])
            self._weather.setText(entry["weather"])
            self._tags.setText("，".join(entry["tags"]))
            self._allow_cat.setChecked(bool(entry["allow_cat"]))
            self._text.setHtml(entry.get("html") or "")
            self._clear_stickers()
            for payload in entry.get("stickers", []):
                pixmap, movie = self._load_sticker(payload.get("src", ""))
                if pixmap is not None and not pixmap.isNull():
                    self._add_sticker(pixmap, payload, movie)
            self._set_strokes(entry.get("drawing") or [])
            self._date_label.setText(entry["date"])
            self._refresh_date_stamp()
        finally:
            self._loading = False
        self._dirty = False
        self._status.setText("")

    def _select_mood(self, value: str) -> None:
        index = self._mood.findData(value)
        self._mood.setCurrentIndex(index if index >= 0 else 0)

    def _mark_dirty(self, *_args) -> None:
        if self._loading:
            return
        self._dirty = True

    def _on_save_clicked(self) -> None:
        self._save_current(silent=False)

    def _export_page_image(self) -> None:
        """把当前纸面（背景、文字、贴纸、涂鸦）导出成 2 倍清晰度的 PNG。"""
        default_dir = Path.home() / "Pictures"
        if not default_dir.is_dir():
            default_dir = Path.home()
        date_text = str(self._editor_date or QDate.currentDate().toString("yyyy-MM-dd"))
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出手账图片",
            str(default_dir / f"手账_{date_text}.png"),
            "PNG 图片 (*.png)",
        )
        if not path:
            return
        target = Path(path)
        if target.suffix.lower() != ".png":
            target = target.with_suffix(".png")

        # 导出前清掉选区和选中框，避免图片里带上高亮
        cursor = self._text.textCursor()
        if cursor.hasSelection():
            cursor.clearSelection()
            self._text.setTextCursor(cursor)
        self._scene.clearSelection()

        scale = 2.0
        width = max(1, int(self._page_w * scale))
        height = max(1, int(self._page_h * scale))
        image = QImage(width, height, QImage.Format.Format_ARGB32)
        image.fill(QColor("#FFFFFF"))
        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            self._scene.render(
                painter,
                QRectF(0, 0, width, height),
                QRectF(0, 0, self._page_w, self._page_h),
            )
        finally:
            painter.end()

        if not image.save(str(target), "PNG"):
            warn(self, "导出失败", "图片没能保存成功，换个位置再试试喵~")
            return
        self._status.setText(f"已导出图片：{target.name}")

    def _autosave(self) -> None:
        if not self._dirty or not self._store.unlocked:
            return
        self._save_current(silent=True)

    def _save_current(self, silent: bool) -> dict | None:
        if not self._store.unlocked:
            return None
        title = self._title.text().strip()
        plain = self._text.toPlainText().strip()
        stickers = [item.to_data() for item in self._sticker_items]
        drawing = [dict(stroke) for stroke in self._strokes]
        if (
            self._current is None
            and not title
            and not plain
            and not stickers
            and not drawing
        ):
            if not silent:
                self._status.setText("写点什么再保存喵~")
            return None

        payload = {
            "date_text": self._editor_date,
            "title": title,
            "mood": self._mood.currentData() or "",
            "weather": self._weather.text().strip(),
            "tags": self._tags.text().strip(),
            "html_text": self._text.toHtml(),
            "stickers": stickers,
            "drawing": drawing,
            "allow_cat": self._allow_cat.isChecked(),
        }
        try:
            if self._current is None:
                entry = self._store.create_entry(**payload)
            else:
                entry = self._store.update_entry(self._current["id"], **payload)
        except JournalError as exc:
            if not silent:
                self._status.setText(str(exc))
            return None

        self._current = self._store.get_entry(entry["id"])
        self._dirty = False
        self._refresh_calendar()
        self._refresh_insights()
        if not silent:
            self._refresh_entry_list(select_id=entry["id"])
            bits = [f"已保存 · {entry['date']}"]
            if stickers:
                bits.append(f"{len(stickers)} 张贴纸")
            if drawing:
                bits.append(f"{len(drawing)} 笔涂鸦")
            if entry["allow_cat"]:
                bits.append("猫猫可见")
            self._status.setText(" · ".join(bits))
            if self._on_written is not None:
                try:
                    self._on_written(entry)
                except Exception:
                    pass
        return entry

    def _on_new_clicked(self) -> None:
        self._autosave()
        self._new_draft()
        self._entry_list.setCurrentRow(-1)
        self._text.setFocus()

    def _on_delete_clicked(self) -> None:
        if self._current is None:
            return
        if not ask(self, "删除手账", "这篇手账删掉就找不回来了，确定吗？", ok_text="删除"):
            return
        self._store.delete_entry(self._current["id"])
        self._current = None
        self._dirty = False
        self._clear_editor()
        self._refresh_calendar()
        self._refresh_screen()
        self._status.setText("已删除")

    def _clear_editor(self) -> None:
        self._loading = True
        try:
            self._title.clear()
            self._weather.clear()
            self._tags.clear()
            self._select_mood("")
            self._allow_cat.setChecked(False)
            self._text.setHtml("")
            self._clear_stickers()
            self._clear_strokes()
            self._date_label.setText(self._editor_date)
        finally:
            self._loading = False
        self._dirty = False

    # ── 富文本格式 ───────────────────────────────────────

    def _apply_format(self, fmt: QTextCharFormat) -> None:
        cursor = self._text.textCursor()
        cursor.mergeCharFormat(fmt)
        self._text.setTextCursor(cursor)
        self._text.setFocus()
        self._mark_dirty()

    def _apply_weight(self, weight: QFont.Weight) -> None:
        fmt = QTextCharFormat()
        fmt.setFontWeight(weight)
        self._apply_format(fmt)

    def _apply_italic(self, checked: bool) -> None:
        fmt = QTextCharFormat()
        fmt.setFontItalic(checked)
        self._apply_format(fmt)

    def _apply_underline(self, checked: bool) -> None:
        fmt = QTextCharFormat()
        fmt.setFontUnderline(checked)
        self._apply_format(fmt)

    def _current_font_families(self) -> list[str]:
        """按当前字体键取出带中文/英文回退的字体族列表。"""
        for _label, candidates in _FONT_CHOICES:
            if candidates[0] == self._font_family:
                return list(candidates)
        return ["KaiTi", "STKaiti", "华文楷体", "Microsoft YaHei"]

    def _apply_font_family(self, _index: int) -> None:
        families = self._font_box.currentData()
        if not families:
            return
        families = [str(name) for name in families]
        self._font_family = families[0]
        fmt = QTextCharFormat()
        fmt.setFontFamilies(families)
        self._apply_format(fmt)
        # 让之后新输入的文字也沿用这套字体（字号跟随当前选择）
        font = QFont()
        font.setFamilies(families)
        font.setPixelSize(int(self._size_box.currentData() or 17))
        self._text.setFont(font)
        try:
            self._cfg["journal_font"] = self._font_family
            save_config(self._cfg)
        except Exception:
            pass

    def _apply_size(self, size) -> None:
        if not size:
            return
        fmt = QTextCharFormat()
        fmt.setFontPixelSize(int(size))
        self._apply_format(fmt)

    def _apply_color(self, color: str) -> None:
        fmt = QTextCharFormat()
        fmt.setForeground(QBrush(QColor(color)))
        self._apply_format(fmt)

    # ── 涂鸦与纸面交互 ───────────────────────────────────

    def _refresh_pen_button(self) -> None:
        self._pen_btn.setStyleSheet(
            f"background: {self._draw_color.name()}; border: 2px solid {BORDER};"
            " border-radius: 10px;"
        )

    def _open_color_popup(self) -> None:
        if self._color_popup is None:
            self._color_popup = _ColorPopup(self._draw_color, self._draw_width, self)
            self._color_popup.colorPicked.connect(self._set_draw_color)
            self._color_popup.widthChanged.connect(self._set_draw_width)
        else:
            self._color_popup.reset(self._draw_color, self._draw_width)
        self._color_popup.adjustSize()
        self._color_popup.move(
            self._pen_btn.mapToGlobal(QPoint(0, self._pen_btn.height() + 6))
        )
        self._color_popup.show()
        self._color_popup.raise_()

    def _set_draw_color(self, color: QColor) -> None:
        if not isinstance(color, QColor) or not color.isValid():
            return
        self._draw_color = QColor(color)
        self._refresh_pen_button()
        try:
            self._cfg["journal_pen_color"] = self._draw_color.name().upper()
            save_config(self._cfg)
        except Exception:
            pass

    def _set_draw_width(self, width: float) -> None:
        try:
            self._draw_width = max(0.5, min(20.0, float(width)))
        except (TypeError, ValueError):
            self._draw_width = 3.0

    def _toggle_draw_mode(self, checked: bool) -> None:
        self._draw_mode = bool(checked)
        if self._draw_mode:
            self._text.clearFocus()
            self._text.setTextInteractionFlags(
                Qt.TextInteractionFlag.NoTextInteraction
            )
            self._view.setCursor(Qt.CursorShape.CrossCursor)
            self._status.setText("涂鸦模式：按住鼠标在纸上画，再点一次「✏️」回到写字")
        else:
            self._text.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextEditorInteraction
            )
            self._view.setCursor(Qt.CursorShape.ArrowCursor)
            self._status.setText("")

    def _handle_canvas_press(self, scene_pos: QPointF) -> bool:
        """画布按下：涂鸦时开笔；点空白纸面时把光标送进正文。"""
        if self._draw_mode:
            self._start_stroke(scene_pos)
            return True
        item = self._scene_item_at(scene_pos)
        if item is self._text or isinstance(item, _StickerItem):
            return False
        self._focus_text_at(scene_pos)
        return True

    def _scene_item_at(self, scene_pos: QPointF) -> QGraphicsItem | None:
        for item in self._scene.items(scene_pos):
            if item is self._paper_item or item is self._date_stamp:
                continue
            return item
        return None

    def _focus_text_at(self, scene_pos: QPointF) -> None:
        """点纸面任意位置都能继续写字：光标落到最近的位置。"""
        local = self._text.mapFromScene(scene_pos)
        layout = self._text.document().documentLayout()
        pos = layout.hitTest(local, Qt.HitTestAccuracy.FuzzyHit)
        cursor = QTextCursor(self._text.document())
        if pos < 0:
            cursor.movePosition(QTextCursor.MoveOperation.End)
        else:
            cursor.setPosition(pos)
        self._text.setTextCursor(cursor)
        self._view.setFocus(Qt.FocusReason.MouseFocusReason)
        self._text.setFocus(Qt.FocusReason.MouseFocusReason)

    def _current_pen(self) -> QPen:
        pen = QPen(QColor(self._draw_color))
        pen.setWidthF(float(self._draw_width))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        return pen

    def _start_stroke(self, scene_pos: QPointF) -> None:
        self._active_points = [QPointF(scene_pos)]
        path = QPainterPath(scene_pos)
        item = QGraphicsPathItem(path)
        item.setPen(self._current_pen())
        item.setZValue(1.0)
        item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self._scene.addItem(item)
        self._active_path = path
        self._active_item = item

    def _extend_stroke(self, scene_pos: QPointF) -> None:
        if self._active_path is None or self._active_item is None:
            return
        if self._active_points:
            last = self._active_points[-1]
            if abs(last.x() - scene_pos.x()) < 0.6 and abs(last.y() - scene_pos.y()) < 0.6:
                return
        self._active_path.lineTo(scene_pos)
        self._active_points.append(QPointF(scene_pos))
        self._active_item.setPath(self._active_path)

    def _finish_stroke(self) -> None:
        item = self._active_item
        path = self._active_path
        points = self._active_points
        self._active_item = None
        self._active_path = None
        self._active_points = []
        if item is None or path is None:
            return
        if not points:
            if item.scene() is not None:
                item.scene().removeItem(item)
            return
        if len(points) == 1:
            # 只点了一下：补一段极短线段，圆头笔帽会画成一个小圆点
            dot = QPointF(points[0].x() + 0.01, points[0].y())
            path.lineTo(dot)
            item.setPath(path)
            points = [points[0], dot]
        self._strokes.append(
            {
                "color": self._draw_color.name().upper(),
                "width": round(float(self._draw_width), 2),
                "points": [[round(p.x(), 2), round(p.y(), 2)] for p in points],
            }
        )
        self._stroke_items.append(item)
        self._mark_dirty()

    @staticmethod
    def _build_stroke_path(points) -> QPainterPath | None:
        if not isinstance(points, (list, tuple)) or not points:
            return None
        try:
            x0 = float(points[0][0])
            y0 = float(points[0][1])
        except (TypeError, ValueError, IndexError):
            return None
        path = QPainterPath(QPointF(x0, y0))
        for point in points[1:]:
            try:
                path.lineTo(float(point[0]), float(point[1]))
            except (TypeError, ValueError, IndexError):
                continue
        if path.elementCount() == 1:
            path.lineTo(x0 + 0.01, y0)
        return path

    def _set_strokes(self, strokes) -> None:
        """载入一篇手账时重建纸上的笔迹。"""
        self._clear_strokes()
        if not isinstance(strokes, (list, tuple)):
            return
        for raw in strokes:
            if not isinstance(raw, dict):
                continue
            path = self._build_stroke_path(raw.get("points"))
            if path is None:
                continue
            try:
                width = max(0.5, min(20.0, float(raw.get("width") or 3.0)))
            except (TypeError, ValueError):
                width = 3.0
            color = QColor(str(raw.get("color") or "#3B3226"))
            if not color.isValid():
                color = QColor("#3B3226")
            pen = QPen(color)
            pen.setWidthF(width)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            item = QGraphicsPathItem(path)
            item.setPen(pen)
            item.setZValue(1.0)
            item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            self._scene.addItem(item)
            self._stroke_items.append(item)
            self._strokes.append(
                {
                    "color": color.name().upper(),
                    "width": width,
                    "points": raw.get("points"),
                }
            )

    def _clear_strokes(self) -> None:
        for item in self._stroke_items:
            if item.scene() is not None:
                item.scene().removeItem(item)
        self._stroke_items = []
        self._strokes = []

    def _clear_drawings(self) -> None:
        if not self._strokes:
            self._status.setText("这张纸上还没有涂鸦喵~")
            return
        if not ask(self, "清空涂鸦", "要把这张纸上的涂鸦全部擦掉吗？", ok_text="擦掉"):
            return
        self._clear_strokes()
        self._mark_dirty()
        self._status.setText("涂鸦已经擦掉啦喵~")

    # ── 贴纸 ─────────────────────────────────────────────

    def _add_builtin_sticker(self, kind: str) -> None:
        offset = (len(self._sticker_items) * 26) % 180
        payload = {
            "src": f"builtin:{kind}",
            "x": 96 + offset,
            "y": 120 + offset,
            "scale": 1.0,
            "rotation": 0,
        }
        self._add_sticker(doodle_pixmap(kind, 72, 2), payload)
        self._mark_dirty()

    def _open_stamp_menu(self) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu {{ background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 10px;"
            f" padding: 4px; }}"
            f"QMenu::item {{ color: {INK}; padding: 5px 14px; border-radius: 7px; }}"
            f"QMenu::item:selected {{ background: {MINT}; color: {TEAL_DARK}; }}"
        )
        actions = []
        for kind, label in STAMP_LABELS.items():
            if not self._gacha.is_unlocked(f"stamp:{kind}"):
                continue
            action = menu.addAction(f"🔖 {label}")
            action.setIcon(QIcon(stamp_pixmap(kind, 22, 1)))
            actions.append((action, kind))
        chosen = menu.exec(
            self._stamp_btn.mapToGlobal(QPoint(0, self._stamp_btn.height()))
        )
        for action, kind in actions:
            if action is chosen:
                self._add_stamp(kind)
                return

    def _add_stamp(self, kind: str) -> None:
        offset = (len(self._sticker_items) * 26) % 180
        payload = {
            "src": f"stamp:{kind}",
            "x": 170 + offset,
            "y": 150 + offset,
            "scale": 0.85,
            "rotation": -8,
        }
        self._add_sticker(stamp_pixmap(kind, 170, 2), payload)
        self._mark_dirty()
        self._status.setText(
            f"盖好「{STAMP_LABELS.get(kind, kind)}」印章啦~ 可以拖动，右键能调大小"
        )

    def _import_sticker(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择贴纸图片", "", "图片 (*.png *.jpg *.jpeg *.webp *.gif)"
        )
        if not path:
            return
        try:
            name = self._store.import_sticker(path)
        except JournalError as exc:
            self._status.setText(str(exc))
            return
        src = f"image:{name}"
        pixmap, movie = self._load_sticker(src)
        if pixmap is None or pixmap.isNull():
            self._status.setText("这张图片读不出来喵~")
            return
        payload = {
            "src": src,
            "x": 140,
            "y": 140,
            "scale": 1.0,
            "rotation": 0,
        }
        self._add_sticker(pixmap, payload, movie)
        self._mark_dirty()

    def _add_sticker(
        self, pixmap: QPixmap, payload: dict, movie: QMovie | None = None
    ) -> None:
        item = _StickerItem(pixmap, payload, on_change=self._mark_dirty, movie=movie)
        item.setZValue(10)
        self._scene.addItem(item)
        self._sticker_items.append(item)

    def _clear_stickers(self) -> None:
        for item in self._sticker_items:
            item.stop_animation()
            if item.scene() is not None:
                item.scene().removeItem(item)
        self._sticker_items = []

    def _load_sticker(self, src: str) -> tuple[QPixmap | None, QMovie | None]:
        """载入贴纸：返回首帧图片，GIF 额外返回一个正在播放的 QMovie。"""
        if src.startswith("builtin:"):
            kind = src.split(":", 1)[1]
            if kind not in DOODLE_KINDS:
                return None, None
            return doodle_pixmap(kind, 72, 2), None
        if src.startswith("stamp:"):
            kind = src.split(":", 1)[1]
            if kind not in STAMP_LABELS:
                return None, None
            return stamp_pixmap(kind, 170, 2), None
        if not src.startswith("image:"):
            return None, None
        name = src.split(":", 1)[1]
        path = self._store.sticker_path(name)
        if not path.exists():
            return None, None
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            return None, None
        if max(pixmap.width(), pixmap.height()) > 240:
            pixmap = pixmap.scaled(
                240,
                240,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        movie: QMovie | None = None
        if path.suffix.lower() == ".gif":
            movie = QMovie(str(path))
            if movie.isValid():
                movie.setParent(self)
                movie.setScaledSize(pixmap.size())
                movie.jumpToFrame(0)
                movie.start()
            else:
                movie = None
        return pixmap, movie

    # ── 样式与显示 ───────────────────────────────────────

    def _stylesheet(self) -> str:
        return f"""
            QWidget {{
                background: transparent;
                font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
            }}
            QLabel {{ background: transparent; color: {INK}; }}
            #title {{
                background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 14px;
                padding: 3px 12px; font-size: 15px; font-weight: 700; letter-spacing: 1px;
            }}
            #hint {{ font-size: 11px; color: {MUTED}; padding-left: 2px; }}
            #panel {{ background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 16px; }}
            #lockPanel {{ background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 20px; }}
            #lockTitle {{ font-size: 20px; font-weight: 700; }}
            #lockSub {{ font-size: 12px; color: {MUTED}; line-height: 1.6; }}
            #lockHint {{ font-size: 12px; color: {PEACH}; }}
            #sectionTitle {{ font-size: 12px; font-weight: 700; color: {INK_SOFT}; }}
            #dateLabel {{ font-size: 11px; color: {MUTED}; }}
            #statCard {{ background: {MINT}; border: 2px solid {MINT_LINE}; border-radius: 12px; }}
            #statMain {{ font-size: 12px; font-weight: 700; color: {TEAL_DARK}; }}
            #statSub {{ font-size: 11px; color: {INK_SOFT}; }}
            #otdCard {{ background: #FDE9DE; border: 2px solid #F3CDBA; border-radius: 12px; }}
            #otdTitle {{ font-size: 11px; font-weight: 700; color: {PEACH}; letter-spacing: 1px; }}
            #otdText {{ font-size: 11px; color: {INK_SOFT}; }}
            #status {{ font-size: 11px; color: {TEAL_DARK}; padding-left: 4px; }}
            QLineEdit {{
                background: #FFFDF6; border: 2px solid {BORDER}; border-radius: 12px;
                padding: 5px 9px; color: {INK}; font-size: 12px;
            }}
            QLineEdit:focus {{ border-color: {TEAL}; background: #FFFFFF; }}
            QLineEdit#titleEdit {{ font-size: 14px; font-weight: 700; font-family: "KaiTi", "STKaiti", "Microsoft YaHei"; }}
            QComboBox {{
                background: #FFFDF6; border: 2px solid {BORDER}; border-radius: 12px;
                padding: 4px 8px; color: {INK}; font-size: 12px;
            }}
            QComboBox:focus {{ border-color: {TEAL}; }}
            QComboBox QAbstractItemView {{
                background: #FFFDF6; color: {INK}; border: 2px solid {BORDER};
                selection-background-color: {MINT}; selection-color: {TEAL_DARK};
            }}
            #stickerBook {{
                background: #FFF9E9; border: 2px solid #EFDDBE; border-radius: 12px;
            }}
            #stickerBook QPushButton {{
                background: transparent; border: none; border-radius: 8px;
            }}
            #stickerBook QPushButton:hover {{ background: {MINT}; }}
            QPushButton#ghostBtn {{
                background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 12px;
                color: {INK_SOFT}; font-size: 12px; padding: 3px 10px;
            }}
            QPushButton#ghostBtn:hover {{ background: {MINT}; border-color: {MINT_LINE}; color: {TEAL_DARK}; }}
            QPushButton#pinKey, QPushButton#pinDel {{
                background: #FFFDF6; border: 2px solid {BORDER}; border-radius: 32px;
                color: {INK}; font-size: 20px; font-weight: 700;
            }}
            QPushButton#pinDel {{ font-size: 17px; color: {INK_SOFT}; }}
            QPushButton#pinKey:hover, QPushButton#pinDel:hover {{
                background: {MINT}; border-color: {MINT_LINE}; color: {TEAL_DARK};
            }}
            QPushButton#pinKey:pressed, QPushButton#pinDel:pressed {{
                background: {TEAL}; border-color: {TEAL_DARK}; color: #FFFFFF;
            }}
            QPushButton#primaryBtn {{
                background: {TEAL}; border: 2px solid {TEAL_DARK}; border-radius: 14px;
                color: #FFFFFF; font-size: 13px; font-weight: 700; padding: 6px 16px;
            }}
            QPushButton#primaryBtn:hover {{ background: {TEAL_DARK}; }}
            QPushButton#toolBtn {{
                background: #FFFDF6; border: 1.5px solid {BORDER}; border-radius: 9px;
                color: {INK}; font-size: 12px; padding: 0;
            }}
            QPushButton#toolBtn:hover {{ border-color: {TEAL}; }}
            QPushButton#toolBtn:checked {{
                background: {MINT}; border-color: {TEAL}; color: {TEAL_DARK};
            }}
            QPushButton#linkBtn {{
                background: transparent; border: none; color: {MUTED};
                font-size: 11px; padding: 2px;
            }}
            QPushButton#linkBtn:hover {{ color: {PEACH}; }}
            QCheckBox {{ font-size: 12px; color: {INK_SOFT}; spacing: 5px; }}
            QCheckBox::indicator {{
                width: 15px; height: 15px; border: 2px solid {BORDER};
                border-radius: 5px; background: #FFFDF6;
            }}
            QCheckBox::indicator:checked {{ background: {TEAL}; border-color: {TEAL_DARK}; }}
            QListWidget#entryList {{ background: transparent; border: none; outline: none; }}
            QListWidget#entryList::item {{
                background: #FFFDF6; border: 1.5px solid {BORDER}; border-radius: 11px;
                padding: 7px 9px; color: {INK}; font-size: 12px;
            }}
            QListWidget#entryList::item:selected {{
                background: {MINT}; border-color: {MINT_LINE}; color: {TEAL_DARK};
            }}
            QGraphicsView#canvas {{
                background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 14px;
            }}
            QCalendarWidget#journalCalendar {{
                background: #FFFDF6; border: 2px solid {BORDER}; border-radius: 12px;
            }}
            QCalendarWidget#journalCalendar QWidget#qt_calendar_navigationbar {{
                background: {MINT}; border-top-left-radius: 10px; border-top-right-radius: 10px;
            }}
            QCalendarWidget#journalCalendar QToolButton {{
                color: {TEAL_DARK}; background: transparent; font-size: 12px; font-weight: 700;
                padding: 3px; border: none;
            }}
            QCalendarWidget#journalCalendar QAbstractItemView {{
                background: #FFFDF6; color: {INK}; font-size: 11px;
                selection-background-color: {TEAL}; selection-color: #FFFFFF;
                outline: none;
            }}
            QScrollArea {{ background: transparent; border: none; }}
            QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
            QScrollBar::handle:vertical {{ background: {BORDER}; border-radius: 4px; min-height: 24px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        """

    def _fit_window_size(self, area) -> None:
        """按屏幕可用区域自适应：约 72% 宽、74% 高，避免固定尺寸在大屏或高缩放下显得异常。"""
        width = min(1240, max(720, int(area.width() * 0.72)))
        height = min(900, max(520, int(area.height() * 0.74)))
        if self.width() != width or self.height() != height:
            self.setFixedSize(width, height)

    def show_at(self, pos: QPoint) -> None:
        # 浏览器轻量版可能刚修改过密码或首次设置，打开前同步一下磁盘配置
        self._store.reload_config()
        if self._store.unlocked:
            self._stack.setCurrentWidget(self._main_page)
            self._lock_btn.setVisible(True)
            self._refresh_calendar()
            self._refresh_screen()
        else:
            self._stack.setCurrentWidget(self._lock_page)
            self._lock_btn.setVisible(False)
            self._refresh_lock_page()
        self._last_active = time.monotonic()

        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        self._fit_window_size(area)
        x = max(area.left() + 8, min(pos.x() + 10, area.right() - self.width() - 8))
        y = max(area.top() + 8, min(pos.y() + 10, area.bottom() - self.height() - 8))
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self._apply_view_scale()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(140)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.start()
