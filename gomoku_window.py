"""五子棋窗口：和猫猫下一局，赢了会长亲密度。

引擎在 tomatocat/games/gomoku.py，这个文件只负责画棋盘、处理点击和回合流转。
视觉延续备忘录 / 日历的奶油贴纸风，不引入新的依赖。
"""
from __future__ import annotations

from PyQt6.QtCore import (
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QIcon, QMouseEvent, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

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
    draw_sparkle,
    ui_font,
)
from tomatocat.games.gomoku import CAT, EMPTY, HUMAN, Board, GomokuAI


def _cross_icon() -> QIcon:
    """直接画叉号，不依赖字体里是否有 ✕ 字形。"""
    pixmap = QPixmap(14, 14)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(
        QPen(
            QColor(INK_SOFT),
            2.2,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
        )
    )
    painter.drawLine(3, 3, 11, 11)
    painter.drawLine(11, 3, 3, 11)
    painter.end()
    return QIcon(pixmap)


class BoardWidget(QWidget):
    """棋盘画布：QPainter 手绘网格和棋子，点击换算成最近的交点。"""

    CELL = 28
    PADDING = 18

    def __init__(self, board: Board, parent=None):
        super().__init__(parent)
        self._board = board
        self.point_clicked = None  # callable(x, y)
        self._last: tuple[int, int] | None = None
        self._hover: tuple[int, int] | None = None
        self._locked = False

        side = board.size * self.CELL + self.PADDING * 2
        self.setFixedSize(side, side)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    # ── 状态 ──────────────────────────────────────────

    def reset(self, board: Board) -> None:
        self._board = board
        self._last = None
        self._hover = None
        self._locked = False
        self.update()

    def set_locked(self, locked: bool) -> None:
        self._locked = locked
        if locked:
            self._hover = None
        self.update()

    def set_last(self, point: tuple[int, int] | None) -> None:
        self._last = point
        self.update()

    # ── 绘制 ──────────────────────────────────────────

    def _to_pixel(self, x: int, y: int) -> tuple[float, float]:
        return self.PADDING + x * self.CELL, self.PADDING + y * self.CELL

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.setPen(QPen(QColor(BORDER), 2))
        painter.setBrush(QColor("#FFFDF4"))
        painter.drawRoundedRect(rect, 18, 18)

        origin = float(self.PADDING)
        end = origin + (self._board.size - 1) * self.CELL
        painter.setPen(QPen(QColor("#DCCBAE"), 1.2))
        for i in range(self._board.size):
            v = origin + i * self.CELL
            painter.drawLine(QPointF(origin, v), QPointF(end, v))
            painter.drawLine(QPointF(v, origin), QPointF(v, end))

        # 星位：15 路棋盘取 3 / 7 / 11 三个刻度
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#C9B79B"))
        ticks = (3, self._board.size // 2, self._board.size - 4)
        for gx in ticks:
            for gy in ticks:
                cx, cy = self._to_pixel(gx, gy)
                painter.drawEllipse(QPointF(cx, cy), 2.6, 2.6)

        for y in range(self._board.size):
            for x in range(self._board.size):
                player = self._board.get(x, y)
                if player != EMPTY:
                    self._draw_stone(painter, x, y, player)

        if self._hover and not self._locked and self._board.is_empty(*self._hover):
            x, y = self._hover
            cx, cy = self._to_pixel(x, y)
            radius = self.CELL * 0.42
            painter.setPen(QPen(QColor(228, 140, 111, 150), 1.5))
            painter.setBrush(QColor(228, 140, 111, 70))
            painter.drawEllipse(QPointF(cx, cy), radius, radius)

    def _draw_stone(self, painter: QPainter, x: int, y: int, player: int) -> None:
        cx, cy = self._to_pixel(x, y)
        radius = self.CELL * 0.42
        if player == HUMAN:
            fill, stroke = QColor(PEACH), QColor("#C46B4E")
        else:
            fill, stroke = QColor("#725D42"), QColor("#5A4933")

        painter.setPen(QPen(stroke, 1.6))
        painter.setBrush(fill)
        painter.drawEllipse(QPointF(cx, cy), radius, radius)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 95))
        painter.drawEllipse(
            QPointF(cx - radius * 0.3, cy - radius * 0.34),
            radius * 0.26,
            radius * 0.2,
        )

        if self._last == (x, y):
            draw_sparkle(painter, QPointF(cx, cy), self.CELL * 0.52, "#FFE9A8")

    # ── 交互 ──────────────────────────────────────────

    def _hit(self, pos: QPointF) -> tuple[int, int] | None:
        x = round((pos.x() - self.PADDING) / self.CELL)
        y = round((pos.y() - self.PADDING) / self.CELL)
        if not self._board.in_bounds(x, y):
            return None
        cx, cy = self._to_pixel(x, y)
        if (pos.x() - cx) ** 2 + (pos.y() - cy) ** 2 > (self.CELL * 0.55) ** 2:
            return None
        return int(x), int(y)

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() != Qt.MouseButton.LeftButton or self._locked:
            return
        point = self._hit(event.position())
        if point is not None and self.point_clicked:
            self.point_clicked(*point)

    def mouseMoveEvent(self, event: QMouseEvent):
        point = self._hit(event.position())
        if point != self._hover:
            self._hover = point
            self.update()

    def leaveEvent(self, event):
        if self._hover is not None:
            self._hover = None
            self.update()


class GomokuWindow(QWidget):
    """右键菜单打开的棋局浮窗。"""

    finished = pyqtSignal(str)  # 'win' / 'lose' / 'draw'

    DIFFICULTY_LABELS = {"easy": "简单", "normal": "普通", "hard": "困难"}
    DIFFICULTY_ORDER = ("easy", "normal", "hard")

    def __init__(self, parent=None, difficulty: str = "normal"):
        super().__init__(parent)
        self._board = Board()
        self._ai = GomokuAI(self._board, difficulty=difficulty)
        self._difficulty = self._ai.difficulty
        self._player_turn = True
        self._over = False
        self._fade: QPropertyAnimation | None = None

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(524, 604)
        self.setWindowTitle("♟️ 番茄猫五子棋")

        self._setup_ui()

    # ── UI ───────────────────────────────────────────

    def _setup_ui(self) -> None:
        self.setStyleSheet(self._stylesheet())
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)

        card = CuteCard(self)
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(30)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(120, 90, 60, 80))
        card.setGraphicsEffect(shadow)
        outer.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel("五子棋")
        title.setObjectName("title")
        header.addWidget(title)

        self._status = QLabel("轮到你啦，点棋盘落子喵~")
        self._status.setObjectName("status")
        header.addWidget(self._status)
        header.addStretch(1)

        close_btn = QPushButton()
        close_btn.setObjectName("closeBtn")
        close_btn.setFixedSize(26, 26)
        close_btn.setIcon(_cross_icon())
        close_btn.setIconSize(QSize(12, 12))
        close_btn.setToolTip("关闭棋盘")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.hide)
        header.addWidget(close_btn)
        layout.addLayout(header)

        self._board_widget = BoardWidget(self._board, self)
        self._board_widget.point_clicked = self._on_player_move
        layout.addWidget(self._board_widget, alignment=Qt.AlignmentFlag.AlignCenter)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        restart_btn = QPushButton("重新开始")
        restart_btn.setObjectName("primaryBtn")
        restart_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        restart_btn.clicked.connect(self._restart)
        footer.addWidget(restart_btn)

        self._difficulty_btn = QPushButton(
            f"难度 · {self.DIFFICULTY_LABELS[self._difficulty]}"
        )
        self._difficulty_btn.setObjectName("ghostBtn")
        self._difficulty_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._difficulty_btn.clicked.connect(self._cycle_difficulty)
        footer.addWidget(self._difficulty_btn)
        footer.addStretch(1)

        hint = QLabel("橙子是你 · 咖啡豆是猫猫")
        hint.setObjectName("hint")
        footer.addWidget(hint)
        layout.addLayout(footer)

    def _stylesheet(self) -> str:
        return f"""
            QLabel {{
                background: transparent;
                color: {INK};
                font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
            }}
            #title {{
                background: #FDFDF5;
                border: 2px solid {BORDER};
                border-radius: 14px;
                padding: 3px 12px;
                font-size: 15px;
                font-weight: 700;
                letter-spacing: 1px;
            }}
            #status {{
                font-size: 11px;
                color: {INK_SOFT};
            }}
            #hint {{
                font-size: 11px;
                color: {MUTED};
            }}
            QPushButton#primaryBtn {{
                background: {TEAL};
                border: 2px solid {TEAL_DARK};
                border-radius: 14px;
                color: #FFFFFF;
                font-size: 12px;
                font-weight: 700;
                padding: 5px 16px;
            }}
            QPushButton#primaryBtn:hover {{ background: {TEAL_DARK}; }}
            QPushButton#ghostBtn {{
                background: #FDFDF5;
                border: 2px solid {BORDER};
                border-radius: 12px;
                color: {INK_SOFT};
                font-size: 12px;
                padding: 4px 12px;
            }}
            QPushButton#ghostBtn:hover {{
                background: {MINT};
                border-color: {MINT_LINE};
                color: {TEAL_DARK};
            }}
            QPushButton#closeBtn {{
                background: #FDFDF5;
                border: 2px solid {BORDER};
                border-radius: 13px;
                color: {INK_SOFT};
                font-size: 13px;
                font-weight: 700;
                padding: 0px;
            }}
            QPushButton#closeBtn:hover {{
                background: {MINT};
                border-color: {MINT_LINE};
                color: {TEAL_DARK};
            }}
        """

    # ── 回合 ──────────────────────────────────────────

    def _on_player_move(self, x: int, y: int):
        if self._over or not self._player_turn:
            return
        if not self._board.place(x, y, HUMAN):
            return
        self._board_widget.set_last((x, y))
        self._board_widget.update()
        if self._check_end():
            return

        self._player_turn = False
        self._board_widget.set_locked(True)
        self._status.setText("猫猫思考中… (=･ω･=)")
        QTimer.singleShot(220, self._ai_move)

    def _ai_move(self):
        if self._over or self._player_turn:
            return
        chosen = self._ai.choose()
        if chosen is None:
            self._end("draw")
            return

        x, y = chosen
        self._board.place(x, y, CAT)
        self._board_widget.set_last((x, y))
        self._board_widget.update()
        if self._check_end():
            return

        self._player_turn = True
        self._board_widget.set_locked(False)
        self._status.setText("轮到你啦，点棋盘落子喵~")

    def _check_end(self) -> bool:
        outcome = self._board.outcome()
        if outcome is None:
            return False
        self._end({"human": "win", "cat": "lose", "draw": "draw"}[outcome])
        return True

    def _end(self, result: str):
        self._over = True
        self._player_turn = False
        self._board_widget.set_locked(True)
        texts = {
            "win": "你赢啦！猫猫有点不服气喵~ (｡•́︿•̀｡)",
            "lose": "猫猫赢啦！(=^･ω･^=) 再来一局？",
            "draw": "棋盘满了，平局喵~",
        }
        self._status.setText(texts.get(result, "这一局结束啦"))
        self.finished.emit(result)

    def _restart(self):
        self._board = Board()
        self._ai = GomokuAI(self._board, difficulty=self._difficulty)
        self._player_turn = True
        self._over = False
        self._board_widget.reset(self._board)
        self._status.setText("轮到你啦，点棋盘落子喵~")

    def _cycle_difficulty(self):
        idx = (self.DIFFICULTY_ORDER.index(self._difficulty) + 1) % len(
            self.DIFFICULTY_ORDER
        )
        self._difficulty = self.DIFFICULTY_ORDER[idx]
        self._ai.difficulty = self._difficulty
        self._difficulty_btn.setText(f"难度 · {self.DIFFICULTY_LABELS[self._difficulty]}")

    # ── 显示 ─────────────────────────────────────────

    def show_at(self, pos: QPoint) -> None:
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        x = max(area.left() + 8, min(pos.x() + 10, area.right() - self.width() - 8))
        y = max(area.top() + 8, min(pos.y() + 10, area.bottom() - self.height() - 8))
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self._fade_in()

    def _fade_in(self) -> None:
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(140)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.start()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)
