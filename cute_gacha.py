"""手账扭蛋：每天免费抽一次，解锁内置贴纸 / 印章 / 纸张素材。

素材全部用 QPainter 程序化绘制，不引入外部图片；状态只记录已解锁列表和上次抽取日期。
"""
from __future__ import annotations

import json
import random
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from PyQt6.QtCore import QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from cute_doodles import doodle_pixmap, stamp_pixmap
from cute_ui import (
    BORDER,
    CuteCard,
    INK,
    INK_SOFT,
    MINT,
    MINT_LINE,
    MUTED,
    TEAL,
    TEAL_DARK,
)

RARITY_LABELS = {"N": "普通", "R": "稀有", "SR": "超稀有"}
RARITY_COLORS = {"N": "#9C8F7A", "R": "#4E9C62", "SR": "#D98324"}
_RARITY_WEIGHTS = (("N", 70), ("R", 25), ("SR", 5))


@dataclass(frozen=True)
class GachaItem:
    key: str      # 例如 sticker:cat / stamp:full / paper:starry
    name: str
    kind: str     # sticker / stamp / paper
    rarity: str   # N / R / SR


# 扭蛋池：初始赠送 3 件，其余按稀有度抽取
CATALOG = (
    GachaItem("sticker:fish", "小鱼", "sticker", "N"),
    GachaItem("sticker:candy", "糖果", "sticker", "R"),
    GachaItem("sticker:cat", "小猫", "sticker", "N"),
    GachaItem("sticker:rice", "饭团", "sticker", "N"),
    GachaItem("sticker:cloud", "云朵", "sticker", "N"),
    GachaItem("sticker:rainbow", "彩虹", "sticker", "SR"),
    GachaItem("sticker:tape_stripe", "斜纹胶带", "sticker", "N"),
    GachaItem("sticker:tape_wave", "波浪胶带", "sticker", "R"),
    GachaItem("sticker:tape_dash", "虚线胶带", "sticker", "N"),
    GachaItem("stamp:great", "绝赞", "stamp", "R"),
    GachaItem("stamp:sleepy", "困困", "stamp", "N"),
    GachaItem("stamp:foodie", "小吃货", "stamp", "R"),
    GachaItem("stamp:anniversary", "纪念日", "stamp", "R"),
    GachaItem("stamp:full", "满分", "stamp", "SR"),
    GachaItem("stamp:lazy", "躺平", "stamp", "N"),
    GachaItem("paper:gingham", "格纹纸", "paper", "R"),
    GachaItem("paper:starry", "星空纸", "paper", "SR"),
)
_BY_KEY = {item.key: item for item in CATALOG}

# 初始自带的扭蛋素材（其余常规贴纸/印章本来就默认可用）
INITIAL_ITEMS = ("sticker:fish", "sticker:candy", "stamp:great")

PAPER_LABELS = {"gingham": "格纹", "starry": "星空"}

# 一开始就默认可用的基础素材
_BASE_KINDS = {
    "sticker": ("heart", "star", "flower", "bow", "swirl"),
    "stamp": ("done", "read", "today", "love", "cheer"),
    "paper": (),
}


class GachaState:
    """扭蛋存档：已解锁素材 + 上次抽取日期（每天一次）。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.owned: set[str] = set(INITIAL_ITEMS)
        self.last_draw = ""
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        owned = data.get("owned")
        if isinstance(owned, list):
            self.owned = {str(key) for key in owned if key in _BY_KEY} | set(INITIAL_ITEMS)
        self.last_draw = str(data.get("last_draw") or "")

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(
                    {"owned": sorted(self.owned), "last_draw": self.last_draw},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except OSError:
            pass

    @property
    def can_draw(self) -> bool:
        return self.last_draw != date.today().isoformat()

    @property
    def complete(self) -> bool:
        return all(item.key in self.owned for item in CATALOG)

    def draw(self) -> GachaItem | None:
        """抽一次；今天抽过或已集齐时返回 None。"""
        if not self.can_draw or self.complete:
            return None
        unowned = [item for item in CATALOG if item.key not in self.owned]
        rarity = random.choices(
            [name for name, _weight in _RARITY_WEIGHTS],
            weights=[weight for _name, weight in _RARITY_WEIGHTS],
            k=1,
        )[0]
        pool = [item for item in unowned if item.rarity == rarity] or unowned
        item = random.choice(pool)
        self.owned.add(item.key)
        self.last_draw = date.today().isoformat()
        self.save()
        return item

    def unlocked_keys(self, kind: str) -> list[str]:
        keys = list(_BASE_KINDS.get(kind, ()))
        keys += [
            item.key.split(":", 1)[1]
            for item in CATALOG
            if item.kind == kind and item.key in self.owned
        ]
        return keys

    def is_unlocked(self, key: str) -> bool:
        # 不在扭蛋池里的都是基础素材，默认可用
        if key not in _BY_KEY:
            return True
        return key in self.owned

    def paper_styles(self) -> list[tuple[str, str]]:
        return [
            (key, PAPER_LABELS[key])
            for key in self.unlocked_keys("paper")
            if key in PAPER_LABELS
        ]


def item_pixmap(item: GachaItem, size: int = 64) -> QPixmap:
    if item.kind == "sticker":
        return doodle_pixmap(item.key.split(":", 1)[1], size, 2)
    if item.kind == "stamp":
        return stamp_pixmap(item.key.split(":", 1)[1], size, 2)
    return paper_swatch(item.key.split(":", 1)[1], size)


def paper_swatch(style: str, size: int = 64) -> QPixmap:
    """纸张预览小图：底色 + 图案。"""
    scale = 2
    pixmap = QPixmap(size * scale, size * scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.scale(scale, scale)
        rect = QRectF(6, 6, size - 12, size - 12)
        if style == "starry":
            base, accent = "#EEF2FB", "#8FA6D9"
        else:
            base, accent = "#FBEDF0", "#E8A3B4"
        painter.fillRect(rect, QColor(base))
        if style == "starry":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(accent))
            for row, y in enumerate((16, 28, 40, 52)):
                for col, x in enumerate((16, 28, 40, 52)):
                    if (row + col) % 2 == 0:
                        painter.drawEllipse(QRectF(x - 1.4, y - 1.4, 2.8, 2.8))
        else:
            pen = QColor(accent)
            pen.setAlpha(150)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(pen)
            for x in range(8, size - 6, 10):
                painter.drawRect(QRectF(x, rect.top(), 5, rect.height()))
            for y in range(8, size - 6, 10):
                painter.drawRect(QRectF(rect.left(), y, rect.width(), 5))
        painter.setPen(QColor(BORDER))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 6, 6)
    finally:
        painter.end()
    return pixmap


class GachaDialog(QDialog):
    """扭蛋浮窗：每日一抽 + 图鉴。"""

    unlocked_changed = pyqtSignal()

    def __init__(self, state: GachaState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self._pending: GachaItem | None = None
        self._spinning = False
        self._spin_index = 0
        self._spin_timer = QTimer(self)
        self._spin_timer.timeout.connect(self._spin_tick)

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Dialog
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(480, 620)
        self.setWindowTitle("🎰 番茄猫手账扭蛋")
        self._build_ui()
        self._refresh()

    # ── 界面 ────────────────────────────────────────────

    def _build_ui(self) -> None:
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
        layout.setContentsMargins(20, 14, 20, 16)
        layout.setSpacing(8)

        header = QHBoxLayout()
        title = QLabel("🎰 手账扭蛋")
        title.setObjectName("gachaTitle")
        header.addWidget(title, stretch=1)
        close_btn = QPushButton("×")
        close_btn.setObjectName("gachaClose")
        close_btn.setFixedSize(28, 28)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.close)
        header.addWidget(close_btn)
        layout.addLayout(header)

        desc = QLabel("每天可以免费抽 1 次，抽到就会出现在贴纸 / 印章 / 纸张里喵~")
        desc.setObjectName("gachaDesc")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        self._stage = QLabel("🥚")
        self._stage.setObjectName("gachaStage")
        self._stage.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._stage.setFixedHeight(118)
        layout.addWidget(self._stage)

        self._result = QLabel("")
        self._result.setObjectName("gachaResult")
        self._result.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._result.setFixedHeight(26)
        layout.addWidget(self._result)

        self._draw_btn = QPushButton("今日免费一抽")
        self._draw_btn.setObjectName("gachaPrimary")
        self._draw_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._draw_btn.setFixedHeight(42)
        self._draw_btn.clicked.connect(self._on_draw)
        layout.addWidget(self._draw_btn)

        self._book_title = QLabel("图鉴")
        self._book_title.setObjectName("gachaBookTitle")
        layout.addWidget(self._book_title)

        scroll = QScrollArea()
        scroll.setObjectName("gachaScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        self._grid = QGridLayout(holder)
        self._grid.setContentsMargins(2, 2, 2, 2)
        self._grid.setSpacing(6)
        scroll.setWidget(holder)
        layout.addWidget(scroll, stretch=1)

    def _stylesheet(self) -> str:
        return f"""
            QLabel {{ background: transparent; color: {INK};
                      font-family: "Microsoft YaHei", "PingFang SC", sans-serif; }}
            #gachaTitle {{ font-size: 19px; font-weight: 800; color: {TEAL_DARK}; }}
            #gachaDesc {{ font-size: 12px; color: {INK_SOFT}; }}
            #gachaStage {{ font-size: 60px; }}
            #gachaResult {{ font-size: 14px; font-weight: 700; color: {TEAL_DARK}; }}
            #gachaBookTitle {{ font-size: 13px; font-weight: 700; color: {INK_SOFT};
                               padding-top: 2px; }}
            QPushButton#gachaClose {{
                background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 14px;
                font-size: 16px; font-weight: 700; color: {INK_SOFT}; padding: 0;
            }}
            QPushButton#gachaClose:hover {{ background: {MINT}; border-color: {MINT_LINE};
                                            color: {TEAL_DARK}; }}
            QPushButton#gachaPrimary {{
                background: {TEAL}; border: 2px solid {TEAL}; border-radius: 17px;
                color: #FFFFFF; font-size: 15px; font-weight: 700;
            }}
            QPushButton#gachaPrimary:hover {{ background: {TEAL_DARK};
                                              border-color: {TEAL_DARK}; }}
            QPushButton#gachaPrimary:disabled {{
                background: #EFE7D8; border-color: #E2D6C2; color: {MUTED};
            }}
            QScrollArea#gachaScroll {{ background: transparent; border: none; }}
            QScrollArea#gachaScroll > QWidget > QWidget {{ background: transparent; }}
            QFrame#gachaCell {{
                background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 12px;
            }}
            QLabel#gachaCellName {{ font-size: 10px; color: {INK_SOFT}; }}
            QLabel#gachaCellLock {{ font-size: 20px; color: #CBBFA9; }}
        """

    def _refresh(self) -> None:
        if self._state.complete:
            self._draw_btn.setText("已集齐全部素材喵~")
            self._draw_btn.setEnabled(False)
        elif self._state.can_draw:
            self._draw_btn.setText("🎁 今日免费一抽")
            self._draw_btn.setEnabled(True)
        else:
            self._draw_btn.setText("明天再来喵~")
            self._draw_btn.setEnabled(False)
        self._book_title.setText(
            f"图鉴 · 已收集 {len(self._state.owned & set(_BY_KEY))}/{len(CATALOG)}"
        )
        self._fill_grid()

    def _fill_grid(self) -> None:
        while self._grid.count():
            item = self._grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for index, item in enumerate(CATALOG):
            owned = item.key in self._state.owned
            cell = QFrame()
            cell.setObjectName("gachaCell")
            cell.setFixedSize(96, 82)
            layout = QVBoxLayout(cell)
            layout.setContentsMargins(4, 6, 4, 4)
            layout.setSpacing(2)
            icon = QLabel()
            icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            if owned:
                icon.setPixmap(item_pixmap(item, 40))
            else:
                icon.setObjectName("gachaCellLock")
                icon.setText("🔒")
            layout.addWidget(icon, stretch=1)
            name = QLabel(item.name if owned else "未解锁")
            name.setObjectName("gachaCellName")
            name.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(name)
            rarity = QLabel(RARITY_LABELS[item.rarity] if owned else item.rarity)
            rarity.setFixedHeight(14)
            rarity.setAlignment(Qt.AlignmentFlag.AlignCenter)
            rarity.setStyleSheet(
                f"font-size: 9px; font-weight: 700; color: "
                f"{RARITY_COLORS[item.rarity] if owned else '#CBBFA9'};"
            )
            layout.addWidget(rarity)
            self._grid.addWidget(cell, index // 4, index % 4)

    # ── 抽取动画 ────────────────────────────────────────

    def _on_draw(self) -> None:
        if self._spinning or not self._state.can_draw or self._state.complete:
            return
        item = self._state.draw()
        if item is None:
            self._refresh()
            return
        self._pending = item
        self._spinning = True
        self._draw_btn.setEnabled(False)
        self._draw_btn.setText("扭蛋转啊转…")
        self._result.setText("")
        self._spin_index = 0
        self._spin_timer.start(90)

    def _spin_tick(self) -> None:
        frames = ("🥚", "✨", "🎁", "🎀", "⭐", "🎉")
        self._spin_index += 1
        self._stage.setText(frames[self._spin_index % len(frames)])
        if self._spin_index >= 10:
            self._spin_timer.stop()
            self._reveal()

    def _reveal(self) -> None:
        self._spinning = False
        item = self._pending
        self._pending = None
        if item is not None:
            self._stage.setText("")
            self._stage.setPixmap(item_pixmap(item, 96))
            self._result.setText(
                f"{item.name} · {RARITY_LABELS[item.rarity]}"
            )
            self._result.setStyleSheet(
                f"font-size: 14px; font-weight: 700; color: {RARITY_COLORS[item.rarity]};"
            )
            self.unlocked_changed.emit()
        self._refresh()
