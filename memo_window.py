"""备忘录窗口：奶油便签风，单窗多条目，自动保存到 workspace/memos.json。

视觉参考 animal-island-ui 的动森系设计：奶油底色、圆润轮廓、彩色便签纸。
- 单窗口管理多条备忘，而不是每条开一个窗口
- 所有改动即时落盘，退出不丢
- 保持极简：没有目录树、没有富文本，只做「记一下」这件事
"""
from __future__ import annotations

import json
import time
import uuid
import zlib
from pathlib import Path

from PyQt6.QtCore import QPoint, QPointF, QPropertyAnimation, QRectF, QSize, Qt
from PyQt6.QtGui import (
    QColor,
    QFontMetrics,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QShortcut,
)
from PyQt6.QtWidgets import (
    QApplication,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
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
    PAPER_COLORS,
    TEAL,
    TEAL_DARK,
    draw_sparkle,
    icon_label,
    icon_pixmap,
    ui_font,
)

_ID_ROLE = Qt.ItemDataRole.UserRole
_PIN_ROLE = Qt.ItemDataRole.UserRole + 1


class MemoStore:
    """memos.json 的读写，字段保持扁平，方便直接手改。"""

    def __init__(self, workspace: str = ""):
        root = Path(workspace) if workspace else Path.cwd()
        self._path = root / "memos.json"
        self._items: list[dict] = self._load()

    def _load(self) -> list[dict]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict) and item.get("text")]

    def _save(self) -> None:
        tmp = self._path.with_suffix(".json.tmp")
        try:
            tmp.write_text(
                json.dumps(self._items, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(self._path)
        except OSError:
            pass

    def add(self, text: str) -> None:
        self._items.append(
            {
                "id": uuid.uuid4().hex[:8],
                "text": text,
                "done": False,
                "pinned": False,
                "created_at": time.time(),
            }
        )
        self._save()

    def get(self, memo_id: str) -> dict | None:
        return next((item for item in self._items if item.get("id") == memo_id), None)

    def set_done(self, memo_id: str, done: bool) -> None:
        memo = self.get(memo_id)
        if memo is None:
            return
        memo["done"] = done
        self._save()

    def toggle_pin(self, memo_id: str) -> None:
        memo = self.get(memo_id)
        if memo is None:
            return
        memo["pinned"] = not memo.get("pinned")
        self._save()

    def delete(self, memo_id: str) -> None:
        self._items = [item for item in self._items if item.get("id") != memo_id]
        self._save()

    def sorted_items(self) -> list[dict]:
        """置顶优先，其次未完成优先，同组内新的在上。"""
        return sorted(
            self._items,
            key=lambda item: (
                not item.get("pinned"),
                bool(item.get("done")),
                -float(item.get("created_at", 0)),
            ),
        )

    @property
    def count(self) -> int:
        return len(self._items)


class MemoDelegate(QStyledItemDelegate):
    """把每条备忘画成一张奶油小纸条：圆角纸片 + 左上角胶带 + 圆形勾选框。"""

    def sizeHint(self, option, index) -> QSize:
        # 空态项会显式给出高一点的 SizeHint，普通条目保持 44
        hint = index.data(Qt.ItemDataRole.SizeHintRole)
        if isinstance(hint, QSize) and hint.height() > 0:
            return QSize(240, hint.height())
        return QSize(240, 44)

    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        memo_id = index.data(_ID_ROLE)
        rect = QRectF(option.rect).adjusted(1.0, 2.0, -1.0, -2.0)

        if not memo_id:
            # 空列表占位：薄荷小圆徽章里的气泡图标 + 一句提示
            cx = option.rect.center().x()
            cy = option.rect.center().y()
            painter.setPen(QPen(QColor(MINT_LINE), 2))
            painter.setBrush(QColor(MINT))
            painter.drawEllipse(QRectF(cx - 22, cy - 37, 44, 44))
            pixmap = icon_pixmap("Property-Chat", 26)
            if pixmap is not None:
                painter.drawPixmap(int(cx - 13), int(cy - 28), pixmap)
            painter.setFont(ui_font(13))
            painter.setPen(QColor(MUTED))
            painter.drawText(
                QRectF(option.rect.left(), cy + 11, option.rect.width(), 24),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                "还没有备忘，写一条吧喵~",
            )
            painter.restore()
            return

        # data() 返回的是 int，不能直接和枚举比较
        done = index.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked.value
        pinned = bool(index.data(_PIN_ROLE))
        paper = QColor(
            PAPER_COLORS[zlib.crc32(str(memo_id).encode()) % len(PAPER_COLORS)]
        )

        path = QPainterPath()
        path.addRoundedRect(rect, 14, 14)
        painter.fillPath(path, paper)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        painter.setPen(QPen(QColor(TEAL) if selected else QColor(198, 176, 142, 70), 1.6))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

        # 左上角一小截半透明胶带，位置稍微歪一点更像手贴的
        tape = QRectF(rect.left() + 15, rect.top() - 1.5, 30, 6)
        painter.save()
        painter.translate(tape.center())
        painter.rotate(-6)
        painter.translate(-tape.center())
        tape_path = QPainterPath()
        tape_path.addRoundedRect(tape, 3, 3)
        painter.fillPath(tape_path, QColor(255, 255, 255, 150))
        painter.restore()

        # 圆形勾选框（动森风：厚米色描边，勾选后青绿实心 + 外圈浅色光环）
        cx, cy = rect.left() + 22.0, rect.center().y()
        box = QRectF(cx - 10.0, cy - 10.0, 20.0, 20.0)
        if done:
            painter.setPen(QPen(QColor(MINT_LINE), 1.2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(box.adjusted(-2.6, -2.6, 2.6, 2.6))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(TEAL))
            painter.drawEllipse(box)
            check = QPainterPath()
            check.moveTo(cx - 4.8, cy + 0.3)
            check.lineTo(cx - 1.4, cy + 3.8)
            check.lineTo(cx + 5.0, cy - 3.6)
            painter.setPen(
                QPen(
                    QColor("#FFFFFF"),
                    2.2,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(check)
        else:
            painter.setPen(QPen(QColor("#C9B79B"), 2.6))
            painter.setBrush(QColor("#FFFDF6"))
            painter.drawEllipse(box)

        # 文字：完成态置灰并加删除线
        font = ui_font(13)
        font.setStrikeOut(done)
        painter.setFont(font)
        painter.setPen(QColor(MUTED if done else INK))
        left = rect.left() + 40
        right = rect.right() - (30 if pinned else 12)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        elided = QFontMetrics(font).elidedText(
            text, Qt.TextElideMode.ElideRight, int(right - left)
        )
        painter.drawText(
            QRectF(left, rect.top(), right - left, rect.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided,
        )

        if pinned:
            draw_sparkle(painter, QPointF(rect.right() - 16, cy), 10, "#F5C31C")

        painter.restore()


class MemoWindow(QWidget):
    """右键菜单打开的备忘录浮窗。"""

    def __init__(self, parent=None, workspace: str = ""):
        super().__init__(parent)
        self._store = MemoStore(workspace)
        self._refreshing = False
        self._fade: QPropertyAnimation | None = None

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(352, 484)
        self.setWindowTitle("📝 番茄猫备忘录")

        self._setup_ui()
        self._refresh()

    # ─── UI ───────────────────────────────────────────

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
        layout.setContentsMargins(20, 16, 20, 14)
        layout.setSpacing(9)

        # 顶部标题
        header = QHBoxLayout()
        header.setSpacing(6)
        header.addWidget(icon_label("Property-Recipes", 20))
        title = QLabel("备忘录")
        title.setObjectName("title")
        header.addWidget(title)

        self._count = QLabel("")
        self._count.setObjectName("count")
        header.addWidget(self._count)
        header.addStretch(1)

        close_btn = QPushButton("×")
        close_btn.setObjectName("ghostBtn")
        close_btn.setFixedSize(26, 26)
        close_btn.setStyleSheet("font-size: 17px;")
        close_btn.setToolTip("关闭备忘录")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.hide)
        header.addWidget(close_btn)
        layout.addLayout(header)

        # 输入行
        input_row = QHBoxLayout()
        input_row.setSpacing(6)
        self._input = QLineEdit()
        self._input.setObjectName("memoInput")
        self._input.setPlaceholderText("写点要记住的事… 回车添加")
        self._input.returnPressed.connect(self._add_memo)
        input_row.addWidget(self._input, stretch=1)

        add_btn = QPushButton("+")
        add_btn.setObjectName("addBtn")
        add_btn.setFixedSize(32, 32)
        add_btn.setToolTip("添加备忘")
        add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_btn.clicked.connect(self._add_memo)
        input_row.addWidget(add_btn)
        layout.addLayout(input_row)

        # 备忘列表
        self._list = QListWidget()
        self._list.setObjectName("memoList")
        self._list.setSpacing(4)
        self._list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self._list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.customContextMenuRequested.connect(self._show_context_menu)
        self._list.itemChanged.connect(self._on_item_changed)
        self._list.setItemDelegate(MemoDelegate(self._list))
        self._list.setUniformItemSizes(True)
        layout.addWidget(self._list, stretch=1)

        hint = QLabel("右键可置顶 / 删除 · Ctrl+N 新建")
        hint.setObjectName("hint")
        layout.addWidget(hint)

        QShortcut(QKeySequence("Ctrl+N"), self, activated=self._focus_input)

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
            #count {{
                font-size: 11px;
                color: {MUTED};
                padding-left: 6px;
            }}
            #hint {{
                font-size: 11px;
                color: {MUTED};
                padding-left: 2px;
            }}
            #memoInput {{
                background: #FFFDF6;
                border: 2px solid {BORDER};
                border-radius: 15px;
                padding: 7px 12px;
                color: {INK};
                font-size: 13px;
                selection-background-color: {MINT_LINE};
                selection-color: {TEAL_DARK};
            }}
            #memoInput:focus {{
                border-color: {TEAL};
                background: #FFFFFF;
            }}
            QPushButton#addBtn {{
                background: {TEAL};
                border: 2px solid {TEAL_DARK};
                border-radius: 16px;
                color: #FFFFFF;
                font-size: 19px;
                font-weight: 700;
                padding: 0;
            }}
            QPushButton#addBtn:hover {{ background: {TEAL_DARK}; }}
            QPushButton#ghostBtn {{
                background: #FDFDF5;
                border: 2px solid {BORDER};
                border-radius: 12px;
                color: {INK_SOFT};
                font-size: 15px;
                padding: 0;
            }}
            QPushButton#ghostBtn:hover {{
                background: {MINT};
                border-color: {MINT_LINE};
                color: {TEAL_DARK};
            }}
            QListWidget#memoList {{
                background: transparent;
                border: none;
                outline: none;
            }}
        """

    # ─── 数据渲染 ─────────────────────────────────────

    def _refresh(self) -> None:
        self._refreshing = True
        self._list.clear()
        items = self._store.sorted_items()
        for memo in items:
            item = QListWidgetItem(str(memo.get("text", "")))
            item.setData(_ID_ROLE, memo.get("id"))
            item.setData(_PIN_ROLE, bool(memo.get("pinned")))
            item.setToolTip(str(memo.get("text", "")))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if memo.get("done") else Qt.CheckState.Unchecked
            )
            self._list.addItem(item)

        if not items:
            empty = QListWidgetItem("")
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            # 占满列表可视高度，让提示语居中显示
            empty.setSizeHint(QSize(0, max(120, self._list.viewport().height() - 8)))
            self._list.addItem(empty)

        self._count.setText(f"共 {self._store.count} 条")
        self._refreshing = False

    # ─── 交互 ─────────────────────────────────────────

    def _focus_input(self) -> None:
        self._input.setFocus()

    def _add_memo(self) -> None:
        text = self._input.text().strip()
        if not text:
            self._input.setFocus()
            return
        self._store.add(text)
        self._input.clear()
        self._refresh()
        self._list.scrollToTop()

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        if self._refreshing:
            return
        memo_id = item.data(_ID_ROLE)
        if not memo_id:
            return
        self._store.set_done(memo_id, item.checkState() == Qt.CheckState.Checked)
        self._refresh()

    def _show_context_menu(self, pos: QPoint) -> None:
        item = self._list.itemAt(pos)
        if item is None:
            return
        memo_id = item.data(_ID_ROLE)
        memo = self._store.get(memo_id) if memo_id else None
        if memo is None:
            return

        menu = QMenu(self)
        menu.setStyleSheet(
            f"""
            QMenu {{
                background: #FFFDF6;
                border: 1.5px solid {BORDER};
                border-radius: 12px;
                padding: 5px;
            }}
            QMenu::item {{ padding: 6px 22px; border-radius: 8px; color: {INK}; }}
            QMenu::item:selected {{ background: {MINT}; color: {TEAL_DARK}; }}
            QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 8px; }}
            """
        )
        pin_action = menu.addAction("取消置顶" if memo.get("pinned") else "置顶")
        menu.addSeparator()
        delete_action = menu.addAction("删除")

        chosen = menu.exec(self._list.mapToGlobal(pos))
        if chosen is pin_action:
            self._store.toggle_pin(memo_id)
            self._refresh()
        elif chosen is delete_action:
            self._store.delete(memo_id)
            self._refresh()

    # ─── 显示 ─────────────────────────────────────────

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

    def showEvent(self, event):
        self._refresh()
        self._input.setFocus()
        super().showEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)
