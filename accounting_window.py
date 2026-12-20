"""记账面板：快速记一笔、本月流水、分类占比与月度报告。

数据来自 tomatocat.accounting.AccountingStore，和聊天里的记账工具共用同一份工作区。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QPoint, QPropertyAnimation, Qt
from PyQt6.QtGui import QBrush, QColor, QDoubleValidator
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from cute_ui import (
    BORDER,
    ConfirmDialog,
    ThemedDialog,
    warn,
    CuteCard,
    INK,
    INK_SOFT,
    MINT,
    MINT_LINE,
    MUTED,
    PEACH,
    TEAL,
    TEAL_DARK,
    _DragBar,
    icon_label,
)
from tomatocat.accounting import EXPENSE, INCOME, AccountingError, AccountingStore

_ID_ROLE = Qt.ItemDataRole.UserRole
_INCOME_COLOR = "#4E9C62"

class _EditRecordDialog(ThemedDialog):
    """修改一笔：金额和备注放在同一个操作窗里。"""

    def __init__(self, parent: QWidget | None, amount: float, note: str) -> None:
        super().__init__(parent, "修改这一笔")
        self._amount_value = float(amount)
        self._note_value = note or ""

        self.add_text("改完点保存，猫猫会帮你记得清清楚楚喵~")
        self._amount = QLineEdit(f"{amount:.2f}")
        self._amount.setObjectName("amount")
        validator = QDoubleValidator(0.01, 1e9, 2, self)
        validator.setNotation(QDoubleValidator.Notation.StandardNotation)
        self._amount.setValidator(validator)
        self.add_row("金额（元）", self._amount)

        self._note = QLineEdit(note or "")
        self._note.setPlaceholderText("备注（可选）")
        self._note.returnPressed.connect(self.accept)
        self.add_row("备注", self._note)

        self.add_buttons("保存")
        self._amount.setFocus()
        self._amount.selectAll()

    def accept(self) -> None:
        text = self._amount.text().strip()
        try:
            value = float(text)
        except ValueError:
            self.warn("金额要填数字喵~")
            return
        if value <= 0:
            self.warn("金额要大于 0 喵~")
            return
        self._amount_value = round(value, 2)
        self._note_value = self._note.text().strip()
        super().accept()

    def values(self) -> tuple[float, str]:
        return self._amount_value, self._note_value


class _CategoryDialog(ThemedDialog):
    """新建分类：名字 + emoji 图标。"""

    def __init__(self, parent: QWidget | None, kind_label: str) -> None:
        super().__init__(parent, "新建分类")
        self._name_value = ""
        self._icon_value = "✨"

        self.add_text(f"给{kind_label}加一个新口袋喵~")
        self._name = QLineEdit()
        self._name.setPlaceholderText("分类名（如：奶茶）")
        self.add_row("分类名", self._name)
        self._icon = QLineEdit()
        self._icon.setPlaceholderText("图标（可填 emoji，留空用 ✨）")
        self.add_row("图标", self._icon)

        self.add_buttons("建好啦")
        self._name.setFocus()

    def accept(self) -> None:
        name = self._name.text().strip()
        if not name:
            self.warn("分类名不能空着喵~")
            return
        self._name_value = name
        self._icon_value = self._icon.text().strip() or "✨"
        super().accept()

    def values(self) -> tuple[str, str]:
        return self._name_value, self._icon_value


class _AmountDialog(ThemedDialog):
    """只填一个金额的窗口（设预算用）。"""

    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        caption: str,
        value: float,
        minimum: float = 0.0,
    ) -> None:
        super().__init__(parent, title)
        self._value = float(value)
        self._minimum = minimum

        self._edit = QLineEdit(f"{value:.2f}" if value else "")
        self._edit.setObjectName("amount")
        validator = QDoubleValidator(minimum, 1e9, 2, self)
        validator.setNotation(QDoubleValidator.Notation.StandardNotation)
        self._edit.setValidator(validator)
        self._edit.returnPressed.connect(self.accept)
        self.add_row(caption, self._edit)
        self.add_buttons("确定")
        self._edit.setFocus()
        self._edit.selectAll()

    def accept(self) -> None:
        text = self._edit.text().strip()
        try:
            value = float(text)
        except ValueError:
            self.warn("要填数字喵~")
            return
        if value < self._minimum:
            self.warn("金额不能小于 0 喵~")
            return
        self._value = round(value, 2)
        super().accept()

    def value(self) -> float:
        return self._value


class _CategoryBar(QWidget):
    """分类占比：图标 + 名称 + 金额 + 一根细彩条。"""

    def __init__(self, item: dict) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(2)

        row = QHBoxLayout()
        row.setSpacing(6)
        icon = QLabel(item.get("icon", "✨"))
        icon.setStyleSheet("font-size: 14px;")
        row.addWidget(icon)
        name = QLabel(item["name"])
        name.setStyleSheet(f"font-size: 12px; color: {INK};")
        row.addWidget(name)
        row.addStretch(1)
        amount = QLabel(f"¥{item['amount']:.2f}  {item['pct']:.0f}%")
        amount.setStyleSheet(f"font-size: 11px; color: {INK_SOFT};")
        row.addWidget(amount)
        layout.addLayout(row)

        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(max(1, int(round(item["pct"]))))
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        color = item.get("color") or TEAL
        bar.setStyleSheet(
            "QProgressBar { background: #F1E8D4; border: none; border-radius: 3px; }"
            f"QProgressBar::chunk {{ background: {color}; border-radius: 3px; }}"
        )
        layout.addWidget(bar)


class ReportDialog(QDialog):
    """月度报告的只读视图，可切换月份。"""

    def __init__(self, parent: QWidget, store: AccountingStore, year: int, month: int) -> None:
        super().__init__(parent)
        self._store = store
        self._year, self._month = year, month

        self.setWindowTitle("月度账单")
        self.setMinimumSize(520, 520)
        self.setStyleSheet(
            f"""
            QDialog {{ background: #FDF8EC; color: {INK}; }}
            QLabel {{ color: {INK}; font-size: 13px; }}
            QTextBrowser {{
                background: #FFFDF6; border: 2px solid {BORDER}; border-radius: 14px;
                padding: 10px 12px; color: {INK}; font-size: 13px;
            }}
            QPushButton {{
                background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 12px;
                color: {INK_SOFT}; font-size: 12px; padding: 4px 12px;
            }}
            QPushButton:hover {{ background: {MINT}; border-color: {MINT_LINE}; color: {TEAL_DARK}; }}
            """
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        header = QHBoxLayout()
        prev = QPushButton("◀")
        prev.clicked.connect(lambda: self._shift(-1))
        header.addWidget(prev)
        self._title = QLabel("")
        self._title.setStyleSheet(f"font-size: 15px; font-weight: 700; color: {INK};")
        header.addWidget(self._title)
        nxt = QPushButton("▶")
        nxt.clicked.connect(lambda: self._shift(1))
        header.addWidget(nxt)
        header.addStretch(1)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        header.addWidget(close)
        layout.addLayout(header)

        self._view = QTextBrowser()
        layout.addWidget(self._view, stretch=1)

        self._load()

    def _shift(self, delta: int) -> None:
        index = self._year * 12 + (self._month - 1) + delta
        self._year, self._month = index // 12, index % 12 + 1
        self._load()

    def _load(self) -> None:
        self._title.setText(f"{self._year} 年 {self._month} 月账单")
        text = self._store.generate_report(self._year, self._month)
        self._view.setMarkdown(text)


class AccountingWindow(QWidget):
    """右键菜单打开的记账浮窗。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        workspace: str = "",
        on_record=None,
    ) -> None:
        super().__init__(parent)
        base = Path(workspace) if workspace else Path.cwd()
        self._store = AccountingStore(base / "accounting")
        self._on_record = on_record
        self._year, self._month = datetime.now().year, datetime.now().month
        self._kind = EXPENSE
        self._selected_category = ""
        self._cat_buttons: dict[str, QPushButton] = {}
        self._fade: QPropertyAnimation | None = None

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(880, 640)
        self.setWindowTitle("📒 番茄猫记账")

        self._setup_ui()
        self._refresh_all()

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
        header_layout.addWidget(icon_label("Property-Shopping", 20))
        title = QLabel("记账")
        title.setObjectName("title")
        header_layout.addWidget(title)
        hint = QLabel("每一笔都算数喵")
        hint.setObjectName("hint")
        header_layout.addWidget(hint)
        header_layout.addStretch(1)

        prev_btn = QPushButton("◀")
        prev_btn.setObjectName("ghostBtn")
        prev_btn.setFixedSize(28, 26)
        prev_btn.clicked.connect(lambda: self._shift_month(-1))
        header_layout.addWidget(prev_btn)
        self._month_label = QLabel("")
        self._month_label.setObjectName("monthLabel")
        self._month_label.setFixedWidth(104)
        self._month_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header_layout.addWidget(self._month_label)
        next_btn = QPushButton("▶")
        next_btn.setObjectName("ghostBtn")
        next_btn.setFixedSize(28, 26)
        next_btn.clicked.connect(lambda: self._shift_month(1))
        header_layout.addWidget(next_btn)

        report_btn = QPushButton("月报")
        report_btn.setObjectName("ghostBtn")
        report_btn.clicked.connect(self._open_report)
        header_layout.addWidget(report_btn)
        close_btn = QPushButton("×")
        close_btn.setObjectName("ghostBtn")
        close_btn.setFixedSize(26, 26)
        close_btn.clicked.connect(self.hide)
        header_layout.addWidget(close_btn)
        layout.addWidget(header)

        layout.addWidget(self._build_summary())
        layout.addWidget(self._build_quick_add())
        layout.addLayout(self._build_body(), stretch=1)

    def _build_summary(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("panel")
        layout = QHBoxLayout(panel)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(18)

        self._expense_value, layout = self._stat(layout, "本月支出", PEACH)
        self._income_value, layout = self._stat(layout, "本月收入", _INCOME_COLOR)
        self._balance_value, layout = self._stat(layout, "结余", INK)

        budget_box = QVBoxLayout()
        budget_box.setSpacing(3)
        budget_head = QHBoxLayout()
        budget_head.setSpacing(6)
        caption = QLabel("预算")
        caption.setStyleSheet(f"font-size: 11px; color: {MUTED};")
        budget_head.addWidget(caption)
        self._budget_label = QLabel("还没设预算")
        self._budget_label.setStyleSheet(f"font-size: 11px; color: {INK_SOFT};")
        budget_head.addWidget(self._budget_label)
        budget_head.addStretch(1)
        set_btn = QPushButton("设预算")
        set_btn.setObjectName("ghostBtn")
        set_btn.clicked.connect(self._set_budget)
        budget_head.addWidget(set_btn)
        budget_box.addLayout(budget_head)

        self._budget_bar = QProgressBar()
        self._budget_bar.setRange(0, 100)
        self._budget_bar.setValue(0)
        self._budget_bar.setTextVisible(False)
        self._budget_bar.setFixedHeight(8)
        budget_box.addWidget(self._budget_bar)
        layout.addLayout(budget_box, stretch=1)
        return panel

    @staticmethod
    def _stat(layout: QHBoxLayout, caption: str, color: str):
        box = QVBoxLayout()
        box.setSpacing(1)
        label = QLabel(caption)
        label.setStyleSheet(f"font-size: 11px; color: {MUTED};")
        box.addWidget(label)
        value = QLabel("¥0.00")
        value.setStyleSheet(f"font-size: 19px; font-weight: 700; color: {color};")
        box.addWidget(value)
        layout.addLayout(box)
        return value, layout

    def _build_quick_add(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(7)

        row = QHBoxLayout()
        row.setSpacing(8)
        self._expense_btn = QPushButton("支出")
        self._expense_btn.setObjectName("kindBtn")
        self._expense_btn.setCheckable(True)
        self._expense_btn.setChecked(True)
        self._expense_btn.clicked.connect(lambda: self._set_kind(EXPENSE))
        row.addWidget(self._expense_btn)
        self._income_btn = QPushButton("收入")
        self._income_btn.setObjectName("kindBtn")
        self._income_btn.setCheckable(True)
        self._income_btn.clicked.connect(lambda: self._set_kind(INCOME))
        row.addWidget(self._income_btn)

        self._amount = QLineEdit()
        self._amount.setObjectName("amount")
        self._amount.setPlaceholderText("0.00")
        self._amount.setFixedWidth(110)
        validator = QDoubleValidator(0.0, 1e9, 2, self)
        validator.setNotation(QDoubleValidator.Notation.StandardNotation)
        self._amount.setValidator(validator)
        self._amount.returnPressed.connect(self._add_record)
        row.addWidget(self._amount)

        self._note = QLineEdit()
        self._note.setPlaceholderText("备注（可选）")
        self._note.returnPressed.connect(self._add_record)
        row.addWidget(self._note, stretch=1)

        add_btn = QPushButton("记一笔")
        add_btn.setObjectName("primaryBtn")
        add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_btn.clicked.connect(self._add_record)
        row.addWidget(add_btn)
        layout.addLayout(row)

        grid_row = QHBoxLayout()
        grid_row.setSpacing(8)
        self._cat_grid = QGridLayout()
        self._cat_grid.setSpacing(5)
        grid_row.addLayout(self._cat_grid, stretch=1)
        new_cat = QPushButton("＋ 分类")
        new_cat.setObjectName("ghostBtn")
        new_cat.clicked.connect(self._add_category)
        grid_row.addWidget(new_cat)
        layout.addLayout(grid_row)

        self._status = QLabel("")
        self._status.setObjectName("status")
        layout.addWidget(self._status)
        return panel

    def _build_body(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)

        left = QFrame()
        left.setObjectName("panel")
        left.setFixedWidth(316)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(12, 9, 12, 9)
        left_layout.setSpacing(4)
        label = QLabel("支出分类")
        label.setObjectName("sectionTitle")
        left_layout.addWidget(label)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._cat_box = QWidget()
        self._cat_layout = QVBoxLayout(self._cat_box)
        self._cat_layout.setContentsMargins(0, 0, 0, 0)
        self._cat_layout.setSpacing(4)
        scroll.setWidget(self._cat_box)
        left_layout.addWidget(scroll, stretch=1)
        row.addWidget(left)

        right = QFrame()
        right.setObjectName("panel")
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(12, 9, 10, 9)
        right_layout.setSpacing(4)
        label2 = QLabel("本月流水")
        label2.setObjectName("sectionTitle")
        right_layout.addWidget(label2)
        self._record_list = QListWidget()
        self._record_list.setObjectName("recordList")
        self._record_list.setSpacing(2)
        self._record_list.itemDoubleClicked.connect(self._edit_record)
        self._record_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._record_list.customContextMenuRequested.connect(self._record_menu)
        right_layout.addWidget(self._record_list, stretch=1)
        row.addWidget(right, stretch=1)
        return row

    # ── 数据刷新 ─────────────────────────────────────────

    def _refresh_all(self) -> None:
        self._month_label.setText(f"{self._year} 年 {self._month} 月")
        stats = self._store.summary(self._year, self._month)
        self._expense_value.setText(f"¥{stats['expense']:.2f}")
        self._income_value.setText(f"¥{stats['income']:.2f}")
        self._balance_value.setText(f"¥{stats['balance']:.2f}")

        if stats["budget"] > 0:
            used = stats["budget_used_pct"] or 0
            self._budget_label.setText(f"¥{stats['budget']:.0f} · 已用 {used:.0f}%")
            self._budget_bar.setValue(min(100, int(round(used))))
            chunk = PEACH if stats["over_budget"] else TEAL
            self._budget_bar.setStyleSheet(
                "QProgressBar { background: #F1E8D4; border: none; border-radius: 4px; }"
                f"QProgressBar::chunk {{ background: {chunk}; border-radius: 4px; }}"
            )
        else:
            self._budget_label.setText("还没设预算")
            self._budget_bar.setValue(0)

        self._rebuild_categories()
        self._rebuild_breakdown(stats)
        self._refresh_records()

    def _rebuild_categories(self) -> None:
        while self._cat_grid.count():
            item = self._cat_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._cat_buttons = {}

        categories = self._store.categories(self._kind)
        names = {item["name"] for item in categories}
        if self._selected_category not in names:
            self._selected_category = categories[0]["name"] if categories else "其他"

        for index, item in enumerate(categories):
            button = QPushButton(f"{item['icon']} {item['name']}")
            button.setObjectName("catBtn")
            button.setCheckable(True)
            button.setChecked(item["name"] == self._selected_category)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked, name=item["name"]: self._pick_category(name))
            self._cat_grid.addWidget(button, index // 5, index % 5)
            self._cat_buttons[item["name"]] = button

    def _rebuild_breakdown(self, stats: dict) -> None:
        while self._cat_layout.count():
            item = self._cat_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        if not stats["by_category"]:
            empty = QLabel("这个月还没有支出\n记下第一笔吧喵~")
            empty.setObjectName("emptyHint")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._cat_layout.addWidget(empty)
        else:
            for item in stats["by_category"]:
                self._cat_layout.addWidget(_CategoryBar(item))
        self._cat_layout.addStretch(1)

    def _refresh_records(self) -> None:
        self._record_list.clear()
        records = self._store.list_records(self._year, self._month)
        if not records:
            placeholder = QListWidgetItem("还没有记录，记下第一笔吧喵~")
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            self._record_list.addItem(placeholder)
            return
        for record in reversed(records):
            meta = self._store.category_meta(record["category"], record["type"])
            sign = "-" if record["type"] == EXPENSE else "+"
            text = (
                f"{record['date'][5:10]}  {meta['icon']} {record['category']}  "
                f"{sign}¥{record['amount']:.2f}"
            )
            if record["note"]:
                text += f"   {record['note']}"
            item = QListWidgetItem(text)
            item.setData(_ID_ROLE, record["id"])
            item.setForeground(QBrush(QColor(PEACH if record["type"] == EXPENSE else _INCOME_COLOR)))
            self._record_list.addItem(item)

    # ── 交互 ─────────────────────────────────────────────

    def _set_kind(self, kind: str) -> None:
        self._kind = kind
        self._expense_btn.setChecked(kind == EXPENSE)
        self._income_btn.setChecked(kind == INCOME)
        self._selected_category = ""
        self._rebuild_categories()

    def _pick_category(self, name: str) -> None:
        self._selected_category = name
        for key, button in self._cat_buttons.items():
            button.setChecked(key == name)

    def _add_record(self) -> None:
        text = self._amount.text().strip()
        if not text:
            self._status.setText("先填金额喵~")
            return
        try:
            record = self._store.add_record(
                text,
                self._selected_category or "其他",
                self._note.text().strip(),
                self._kind,
            )
        except AccountingError as exc:
            self._status.setText(str(exc))
            return

        self._amount.clear()
        self._note.clear()
        label = "支出" if record["type"] == EXPENSE else "收入"
        self._status.setText(f"已记下{label} ¥{record['amount']:.2f} · {record['category']}")
        self._refresh_all()
        if self._on_record is not None:
            self._on_record(record)

    def _edit_record(self, item: QListWidgetItem) -> None:
        record_id = item.data(_ID_ROLE)
        current = next(
            (r for r in self._store.list_records(self._year, self._month) if r["id"] == record_id),
            None,
        )
        if current is None:
            return
        dialog = _EditRecordDialog(self, float(current["amount"]), current["note"])
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        amount, note = dialog.values()
        try:
            self._store.update_record(record_id, amount=amount, note=note,
                                      year=self._year, month=self._month)
        except AccountingError as exc:
            warn(self, "修改失败", str(exc))
            return
        self._refresh_all()

    def _record_menu(self, pos: QPoint) -> None:
        item = self._record_list.itemAt(pos)
        if item is None or item.data(_ID_ROLE) is None:
            return
        menu = QMenu(self)
        menu.setStyleSheet(
            f"""
            QMenu {{
                background: #FFFDF6; border: 2px solid {BORDER}; border-radius: 12px;
                padding: 4px; color: {INK};
            }}
            QMenu::item {{ padding: 5px 20px; border-radius: 8px; font-size: 12px; }}
            QMenu::item:selected {{ background: {MINT}; color: {TEAL_DARK}; }}
            """
        )
        edit = menu.addAction("修改")
        delete = menu.addAction("删除")
        action = menu.exec(self._record_list.mapToGlobal(pos))
        if action == edit:
            self._edit_record(item)
        elif action == delete:
            confirm = ConfirmDialog(
                self,
                "删掉这一笔？",
                f"{item.text()}\n\n删掉就找不回来啦喵~",
                ok_text="删除",
            )
            if confirm.exec() == QDialog.DialogCode.Accepted:
                self._store.delete_record(
                    item.data(_ID_ROLE), year=self._year, month=self._month
                )
                self._refresh_all()

    def _add_category(self) -> None:
        dialog = _CategoryDialog(self, "支出" if self._kind == EXPENSE else "收入")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        name, icon = dialog.values()
        try:
            entry = self._store.add_category(name, self._kind, icon)
        except AccountingError as exc:
            warn(self, "新建失败", str(exc))
            return
        self._selected_category = entry["name"]
        self._rebuild_categories()

    def _set_budget(self) -> None:
        current = self._store.summary(self._year, self._month)["budget"]
        dialog = _AmountDialog(self, "设置预算", "本月预算（元）", current)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._store.set_budget(dialog.value(), self._year, self._month)
        self._refresh_all()

    def _shift_month(self, delta: int) -> None:
        index = self._year * 12 + (self._month - 1) + delta
        self._year, self._month = index // 12, index % 12 + 1
        self._status.setText("")
        self._refresh_all()

    def _open_report(self) -> None:
        ReportDialog(self, self._store, self._year, self._month).exec()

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
            #monthLabel {{ font-size: 12px; color: {INK_SOFT}; }}
            #panel {{ background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 16px; }}
            #sectionTitle {{ font-size: 12px; font-weight: 700; color: {INK_SOFT}; }}
            #emptyHint {{ font-size: 12px; color: {MUTED}; padding-top: 18px; }}
            #status {{ font-size: 11px; color: {TEAL_DARK}; padding-left: 4px; }}
            QLineEdit#amount {{
                background: #FFFDF6; border: 2px solid {BORDER}; border-radius: 12px;
                padding: 5px 8px; color: {INK}; font-size: 15px; font-weight: 700;
            }}
            QLineEdit {{
                background: #FFFDF6; border: 2px solid {BORDER}; border-radius: 12px;
                padding: 5px 8px; color: {INK}; font-size: 12px;
            }}
            QLineEdit:focus {{ border-color: {TEAL}; background: #FFFFFF; }}
            QPushButton#ghostBtn {{
                background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 12px;
                color: {INK_SOFT}; font-size: 12px; padding: 3px 10px;
            }}
            QPushButton#ghostBtn:hover {{ background: {MINT}; border-color: {MINT_LINE}; color: {TEAL_DARK}; }}
            QPushButton#primaryBtn {{
                background: {TEAL}; border: 2px solid {TEAL_DARK}; border-radius: 14px;
                color: #FFFFFF; font-size: 13px; font-weight: 700; padding: 5px 16px;
            }}
            QPushButton#primaryBtn:hover {{ background: {TEAL_DARK}; }}
            QPushButton#kindBtn {{
                background: #FFFDF6; border: 2px solid {BORDER}; border-radius: 12px;
                color: {MUTED}; font-size: 12px; padding: 4px 14px;
            }}
            QPushButton#kindBtn:checked {{
                background: {MINT}; border-color: {MINT_LINE}; color: {TEAL_DARK}; font-weight: 700;
            }}
            QPushButton#catBtn {{
                background: #FFFDF6; border: 1.5px solid {BORDER}; border-radius: 11px;
                color: {INK_SOFT}; font-size: 11px; padding: 4px 6px;
            }}
            QPushButton#catBtn:hover {{ border-color: {TEAL}; }}
            QPushButton#catBtn:checked {{
                background: {MINT}; border-color: {TEAL}; color: {TEAL_DARK}; font-weight: 700;
            }}
            QListWidget#recordList {{
                background: transparent; border: none; outline: none;
            }}
            QListWidget#recordList::item {{
                background: #FFFDF6; border: 1.5px solid {BORDER}; border-radius: 11px;
                padding: 6px 10px; font-size: 12px;
            }}
            QListWidget#recordList::item:selected {{
                background: {MINT}; border-color: {MINT_LINE};
            }}
            QScrollArea {{ background: transparent; border: none; }}
            QScrollArea > QWidget > QWidget {{ background: transparent; }}
            QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
            QScrollBar::handle:vertical {{ background: {BORDER}; border-radius: 4px; min-height: 24px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        """

    def show_at(self, pos: QPoint) -> None:
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        x = max(area.left() + 8, min(pos.x() + 10, area.right() - self.width() - 8))
        y = max(area.top() + 8, min(pos.y() + 10, area.bottom() - self.height() - 8))
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(140)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.start()
