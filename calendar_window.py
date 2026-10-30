"""日历窗口：奶油贴纸风的月历，标记有日记的日期。

视觉参考 animal-island-ui 的动森系设计（圆润轮廓 + 奶油配色 + 手绘小装饰）：
- 不用 QCalendarWidget 的原生表格，改为自绘日期格，圆角高亮更可控
- 今天 / 选中用薄荷绿与蜜桃色的圆形色块，有日记的日期画一颗小星星
- 点标题栏圆角按钮切月，点日期在底部显示详情
"""
from __future__ import annotations

import calendar
from datetime import date, timedelta
from pathlib import Path

from PyQt6.QtCore import Qt, QPoint, QPointF, QPropertyAnimation, QRectF, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QApplication,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextBrowser,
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
    PINK,
    TEAL,
    TEAL_DARK,
    draw_sparkle,
    icon_label,
    ui_font,
)

_WEEKDAYS = ("一", "二", "三", "四", "五", "六", "日")
_WEEKDAY_CN = "一二三四五六日"


class DayCell(QWidget):
    """单个日期格：自绘圆角高亮、今天描边、日记圆点。"""

    clicked = pyqtSignal(object)  # datetime.date

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(42, 38)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._date: date | None = None
        self._in_month = True
        self._today = False
        self._selected = False
        self._has_note = False
        self._hover = False

    def set_day(
        self,
        day: date,
        *,
        in_month: bool,
        today: bool,
        selected: bool,
        has_note: bool,
    ) -> None:
        self._date = day
        self._in_month = in_month
        self._today = today
        self._selected = selected
        self._has_note = has_note
        self.setToolTip(f"{day.isoformat()} · 有日记" if has_note else "")
        self.update()

    def enterEvent(self, event):
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._date is not None:
            self.clicked.emit(self._date)
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        if self._date is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(self.rect()).adjusted(1.5, 1.0, -1.5, -1.5)
        filled = self._selected and self._today
        if filled:
            # 今天 + 选中：实心薄荷绿小圆片
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(TEAL))
            painter.drawRoundedRect(rect, 13, 13)
        elif self._today:
            painter.setPen(QPen(QColor(TEAL), 1.8))
            painter.setBrush(QColor(MINT))
            painter.drawRoundedRect(rect, 13, 13)
        elif self._selected:
            painter.setPen(QPen(QColor(PEACH), 1.6))
            painter.setBrush(QColor("#FDEADE"))
            painter.drawRoundedRect(rect, 13, 13)
        elif self._hover and self._in_month:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#FFF8DE"))
            painter.drawRoundedRect(rect, 13, 13)

        if filled:
            color = QColor("#FFFFFF")
        elif self._today:
            color = QColor(TEAL_DARK)
        elif self._selected:
            color = QColor("#B5623E")
        elif not self._in_month:
            color = QColor("#D8CBB4")
        elif self._date.weekday() >= 5:
            color = QColor(PEACH)
        else:
            color = QColor(INK)

        painter.setFont(ui_font(14, bold=self._selected or self._today))
        painter.setPen(color)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, str(self._date.day))

        if self._has_note:
            # 小星星比圆点更可爱，也不会和数字抢位置
            draw_sparkle(
                painter,
                QPointF(rect.center().x(), rect.bottom() - 5.0),
                8.0,
                "#FFFFFF" if filled else PINK,
            )


class JournalWindow(QWidget):
    """某一天的日记阅读窗：只读，Markdown 渲染。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(400, 470)
        self.setWindowTitle("📖 番茄猫日记")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)

        card = CuteCard(self)
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 7)
        shadow.setColor(QColor(120, 90, 60, 80))
        card.setGraphicsEffect(shadow)
        outer.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(8)

        header = QHBoxLayout()
        self._title = QLabel("")
        self._title.setObjectName("journalTitle")
        header.addWidget(self._title, stretch=1)
        close_btn = QPushButton("×")
        close_btn.setObjectName("journalClose")
        close_btn.setFixedSize(26, 26)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setToolTip("关闭日记")
        close_btn.clicked.connect(self.hide)
        header.addWidget(close_btn)
        layout.addLayout(header)

        self._browser = QTextBrowser()
        self._browser.setObjectName("journalBody")
        self._browser.setOpenExternalLinks(False)
        self._browser.setStyleSheet(self._body_style())
        layout.addWidget(self._browser, stretch=1)

        self.setStyleSheet(self._window_style())

    def _window_style(self) -> str:
        return f"""
            QLabel#journalTitle {{
                background: transparent; color: {INK};
                font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
                font-size: 15px; font-weight: 700;
            }}
            QPushButton#journalClose {{
                background: #FDFDF5; border: 2px solid {BORDER};
                border-radius: 13px; color: {INK_SOFT};
                font-size: 16px; font-weight: 600; padding: 0;
            }}
            QPushButton#journalClose:hover {{
                background: {PEACH}; border-color: {PEACH}; color: #FFFFFF;
            }}
        """

    def _body_style(self) -> str:
        return f"""
            QTextBrowser#journalBody {{
                background: #FDFDF5;
                border: 2px solid {BORDER};
                border-radius: 14px;
                padding: 10px 12px;
                color: {INK_SOFT};
                font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
                font-size: 13px;
                line-height: 160%;
                selection-background-color: {MINT};
            }}
        """

    def show_journal(self, day: date, text: str, anchor: QWidget) -> None:
        weekday = _WEEKDAY_CN[day.weekday()]
        self._title.setText(f"{day.year}年{day.month}月{day.day}日 · 周{weekday}")
        self._browser.setMarkdown(text.strip() or "（这天还没有写下什么）")
        self._browser.verticalScrollBar().setValue(0)

        screen = QApplication.screenAt(anchor.mapToGlobal(QPoint(0, 0)))
        area = (screen or QApplication.primaryScreen()).availableGeometry()
        center = anchor.mapToGlobal(anchor.rect().center())
        x = center.x() - self.width() // 2
        y = center.y() - self.height() // 2 + 30
        x = max(area.left() + 8, min(x, area.right() - self.width() - 8))
        y = max(area.top() + 8, min(y, area.bottom() - self.height() - 8))
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)


class CalendarWindow(QWidget):
    """右键菜单打开的月历浮窗。"""

    def __init__(self, parent=None, workspace: str = ""):
        super().__init__(parent)
        self._workspace = workspace
        self._selected = date.today()
        self._view = self._selected.replace(day=1)
        self._journal_dates: set[date] = set()
        self._fade: QPropertyAnimation | None = None
        self._journal: JournalWindow | None = None

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(392, 420)
        self.setWindowTitle("📅 番茄猫日历")

        self._setup_ui()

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
        layout.setSpacing(8)

        # 顶部：月份切换 + 今天 + 关闭
        header = QHBoxLayout()
        header.setSpacing(4)

        prev_btn = self._ghost_button("‹", "上个月", 28)
        prev_btn.clicked.connect(lambda: self._shift_month(-1))
        header.addWidget(prev_btn)

        self._title = QLabel("")
        self._title.setObjectName("monthTitle")
        self._title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self._title, stretch=1)

        next_btn = self._ghost_button("›", "下个月", 28)
        next_btn.clicked.connect(lambda: self._shift_month(1))
        header.addWidget(next_btn)

        today_btn = QPushButton("今天")
        today_btn.setObjectName("todayBtn")
        today_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        today_btn.clicked.connect(self._go_today)
        header.addWidget(today_btn)

        close_btn = self._ghost_button("×", "关闭日历", 26)
        close_btn.setStyleSheet("font-size: 17px;")
        close_btn.clicked.connect(self.hide)
        header.addWidget(close_btn)
        layout.addLayout(header)

        # 星期表头
        week_row = QHBoxLayout()
        week_row.setSpacing(3)
        for index, name in enumerate(_WEEKDAYS):
            label = QLabel(name)
            label.setObjectName("weekday")
            label.setFixedWidth(42)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            if index >= 5:
                label.setStyleSheet(f"color: {PEACH};")
            week_row.addWidget(label)
        week_row.addStretch(1)
        layout.addLayout(week_row)

        # 日期网格（固定 6 行 × 7 列，切换月份只刷新状态）
        grid = QGridLayout()
        grid.setSpacing(3)
        grid.setContentsMargins(0, 0, 0, 0)
        self._cells: list[DayCell] = []
        for index in range(42):
            cell = DayCell(card)
            cell.clicked.connect(self._on_day_clicked)
            grid.addWidget(cell, index // 7, index % 7)
            self._cells.append(cell)
        layout.addLayout(grid)

        # 底部：选中日期 + 图例
        footer = QHBoxLayout()
        self._footer = QLabel("")
        self._footer.setObjectName("footer")
        footer.addWidget(self._footer, stretch=1)

        chat_icon = icon_label("Property-Chat", 19)
        chat_icon.setStyleSheet(
            f"background: {MINT}; border: 1px solid {MINT_LINE}; border-radius: 9px;"
        )
        footer.addWidget(chat_icon)
        legend = QLabel("日记")
        legend.setObjectName("legend")
        footer.addWidget(legend)

        self._journal_btn = QPushButton("看日记")
        self._journal_btn.setObjectName("journalBtn")
        self._journal_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._journal_btn.setToolTip("打开选中日期的日记")
        self._journal_btn.clicked.connect(self._open_journal)
        footer.addWidget(self._journal_btn)
        layout.addLayout(footer)

        self._refresh()

    def _ghost_button(self, text: str, tip: str, size: int) -> QPushButton:
        btn = QPushButton(text)
        btn.setObjectName("ghostBtn")
        btn.setFixedSize(size, size)
        btn.setToolTip(tip)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        return btn

    def _stylesheet(self) -> str:
        return f"""
            QLabel {{
                background: transparent;
                color: {INK};
                font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
            }}
            #monthTitle {{
                background: #FDFDF5;
                border: 2px solid {BORDER};
                border-radius: 14px;
                padding: 3px 12px;
                font-size: 16px;
                font-weight: 700;
                letter-spacing: 1px;
                color: {INK};
            }}
            #weekday {{
                font-size: 11px;
                color: {MUTED};
            }}
            #footer {{
                background: rgba(240, 232, 216, 150);
                border-radius: 12px;
                padding: 5px 11px;
                font-size: 12px;
                color: {INK_SOFT};
            }}
            #legend {{
                font-size: 11px;
                color: {MUTED};
            }}
            QPushButton#ghostBtn {{
                background: #FDFDF5;
                border: 2px solid {BORDER};
                border-radius: 14px;
                color: {INK_SOFT};
                font-size: 16px;
                font-weight: 600;
                padding: 0;
            }}
            QPushButton#ghostBtn:hover {{
                background: {MINT};
                border-color: {MINT_LINE};
                color: {TEAL_DARK};
            }}
            QPushButton#todayBtn {{
                background: {MINT};
                border: 2px solid {MINT_LINE};
                border-radius: 12px;
                color: {TEAL_DARK};
                font-size: 12px;
                font-weight: 600;
                padding: 2px 11px;
            }}
            QPushButton#todayBtn:hover {{
                background: #D5F3EE;
                border-color: {TEAL};
            }}
            QPushButton#journalBtn {{
                background: {PEACH};
                border: 2px solid {PEACH};
                border-radius: 11px;
                color: #FFFFFF;
                font-size: 11px;
                font-weight: 600;
                padding: 1px 9px;
            }}
            QPushButton#journalBtn:hover {{
                background: {PINK};
                border-color: {PINK};
            }}
        """

    # ─── 数据与渲染 ───────────────────────────────────

    def _scan_journal(self) -> set[date]:
        """扫描 workspace/memory/journal 下以日期命名的日记文件。"""
        if not self._workspace:
            return set()
        journal_dir = Path(self._workspace) / "memory" / "journal"
        if not journal_dir.is_dir():
            return set()
        dates: set[date] = set()
        for path in journal_dir.glob("*.md"):
            try:
                dates.add(date.fromisoformat(path.stem[:10]))
            except ValueError:
                continue
        return dates

    def _month_days(self) -> list[date]:
        """6 周 × 7 天，第一格是当月 1 号所在周的周一。"""
        first = self._view.replace(day=1)
        start = first - timedelta(days=first.weekday())
        return [start + timedelta(days=index) for index in range(42)]

    def _refresh(self) -> None:
        self._title.setText(f"{self._view.year}年 {self._view.month}月")
        today = date.today()
        for cell, day in zip(self._cells, self._month_days()):
            cell.set_day(
                day,
                in_month=day.month == self._view.month and day.year == self._view.year,
                today=day == today,
                selected=day == self._selected,
                has_note=day in self._journal_dates,
            )
        self._refresh_footer()

    def _refresh_footer(self) -> None:
        sel = self._selected
        text = f"{sel.year}年{sel.month}月{sel.day}日 · 周{_WEEKDAY_CN[sel.weekday()]}"
        if sel == date.today():
            text += " · 今天"
        if sel in self._journal_dates:
            text += " · 有日记"
        self._footer.setText(text)
        self._journal_btn.setVisible(sel in self._journal_dates)

    # ─── 交互 ─────────────────────────────────────────

    def _open_journal(self) -> None:
        """打开选中日期的日记文件，Markdown 渲染后只读展示。"""
        path = (
            Path(self._workspace) / "memory" / "journal"
            / f"{self._selected.isoformat()}.md"
        )
        if not self._workspace or not path.is_file():
            return
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return
        if self._journal is None:
            self._journal = JournalWindow(self)
        self._journal.show_journal(self._selected, text, self)

    def _on_day_clicked(self, day: date) -> None:
        self._selected = day
        if (day.year, day.month) != (self._view.year, self._view.month):
            self._view = day.replace(day=1)
        self._refresh()

    def _shift_month(self, delta: int) -> None:
        year, month = self._view.year, self._view.month
        index = year * 12 + (month - 1) + delta
        self._view = date(index // 12, index % 12 + 1, 1)
        self._refresh()

    def _go_today(self) -> None:
        self._selected = date.today()
        self._view = self._selected.replace(day=1)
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
        # 每次打开都重新扫描日记，避免新写的日志不出圆点
        self._journal_dates = self._scan_journal()
        self._refresh()
        super().showEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)

    def hideEvent(self, event):
        if self._journal is not None:
            self._journal.hide()
        super().hideEvent(event)
