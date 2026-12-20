"""数据看板内嵌窗口：关系值、心情、记忆与用量统计。

设计约束：
- 沿用项目奶油色主题，内嵌浮窗，不打开系统浏览器
- 只读统计：记忆库与观测库都通过 observe_reader.snapshot() 读副本，
  避免 Windows 上运行中的 sqlite 写锁导致 disk I/O error
- 好感度没有现成历史，每次打开看板时按天记一个点，曲线随使用慢慢长出来
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PyQt6.QtCore import QPoint, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QProgressBar,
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
    PINK,
    TEAL,
    TEAL_DARK,
    _DragBar,
    ui_font,
)
from tomatocat import observe_reader

_TYPE_LABELS = (
    ("preference", "偏好"),
    ("event", "事件"),
    ("procedure", "流程"),
    ("profile", "画像"),
    ("general", "通用"),
)


def _fmt_tokens(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"{value / 1_000:.1f}k"
    return str(value)


def _history_path(workspace: Path) -> Path:
    return workspace / "affection_history.json"


def _load_history(workspace: Path) -> list[dict]:
    try:
        data = json.loads(_history_path(workspace).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)][-60:]


def _record_history(workspace: Path, relationship: float, mood: float) -> list[dict]:
    """按天记录一个点：同一天覆盖，最多保留 60 天。"""
    history = _load_history(workspace)
    today = datetime.now().strftime("%Y-%m-%d")
    point = {"d": today, "r": round(float(relationship), 2), "m": round(float(mood), 2)}
    if history and history[-1].get("d") == today:
        history[-1] = point
    else:
        history.append(point)
        history = history[-60:]
    try:
        path = _history_path(workspace)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(history, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass
    return history


def _memory_stats(workspace: Path) -> dict:
    stats = {
        "active": 0,
        "superseded": 0,
        "embeddings": 0,
        "recent": 0,
        "emotion_avg": 0.0,
        "types": {},
    }
    db_path = workspace / "memory2" / "memory.db"
    if not db_path.exists():
        return stats
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    with observe_reader.snapshot(db_path) as conn:
        if conn is None:
            return stats

        def one(sql: str, args: tuple = ()) -> float:
            try:
                return conn.execute(sql, args).fetchone()[0] or 0
            except sqlite3.Error:
                return 0

        stats["active"] = int(one("SELECT COUNT(*) FROM memory_items WHERE status='active'"))
        stats["superseded"] = int(
            one("SELECT COUNT(*) FROM memory_items WHERE status='superseded'")
        )
        stats["embeddings"] = int(one("SELECT COUNT(*) FROM memory_embeddings"))
        stats["recent"] = int(
            one(
                "SELECT COUNT(*) FROM memory_items WHERE status='active' AND created_at >= ?",
                (cutoff,),
            )
        )
        stats["emotion_avg"] = float(
            one("SELECT AVG(emotional_weight) FROM memory_items WHERE status='active'")
        )
        try:
            rows = conn.execute(
                "SELECT memory_type, COUNT(*) FROM memory_items "
                "WHERE status='active' GROUP BY memory_type"
            ).fetchall()
            stats["types"] = {str(row[0]): int(row[1]) for row in rows}
        except sqlite3.Error:
            pass
    return stats


def _usage_stats(workspace: Path) -> dict:
    db_path = workspace / "observe" / "observe.db"
    with observe_reader.snapshot(db_path) as conn:
        return observe_reader.fetch_summary(conn)


class _TrendChart(QWidget):
    """关系值 / 心情双折线，纵轴固定 0~100。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._days: list[str] = []
        self._relationship: list[float] = []
        self._mood: list[float] = []
        self.setMinimumHeight(150)

    def set_points(self, history: list[dict]) -> None:
        self._days = [str(item.get("d", "")) for item in history]
        self._relationship = [float(item.get("r", 0.0)) for item in history]
        self._mood = [float(item.get("m", 0.0)) for item in history]
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#FDFDF5"))
        painter.drawRoundedRect(self.rect(), 12, 12)

        rect = self.rect().adjusted(34, 12, -12, -24)
        for value in (0, 25, 50, 75, 100):
            y = rect.bottom() - rect.height() * value / 100.0
            painter.setPen(QPen(QColor("#EFE6D4"), 1, Qt.PenStyle.DashLine))
            painter.drawLine(rect.left(), int(y), rect.right(), int(y))
            painter.setPen(QColor(MUTED))
            painter.setFont(ui_font(9))
            painter.drawText(
                QRectF(0, y - 8, 30, 16),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                str(value),
            )

        if not self._relationship:
            painter.setPen(QColor(MUTED))
            painter.setFont(ui_font(12))
            painter.drawText(
                rect,
                int(Qt.AlignmentFlag.AlignCenter),
                "还没有历史点，明天再来看看喵~",
            )
            return

        def draw_line(values: list[float], color: str) -> None:
            if not values:
                return
            path = QPainterPath()
            count = len(values)
            for index, value in enumerate(values):
                if count > 1:
                    x = rect.left() + rect.width() * index / (count - 1)
                else:
                    x = rect.center().x()
                y = rect.bottom() - rect.height() * max(0.0, min(100.0, value)) / 100.0
                if index == 0:
                    path.moveTo(x, y)
                else:
                    path.lineTo(x, y)
            painter.setPen(QPen(QColor(color), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color))
            painter.drawEllipse(QRectF(x - 3, y - 3, 6, 6))

        draw_line(self._mood, PINK)
        draw_line(self._relationship, TEAL)

        painter.setPen(QColor(MUTED))
        painter.setFont(ui_font(9))
        first = self._days[0][5:] if self._days and len(self._days[0]) >= 10 else ""
        last = self._days[-1][5:] if self._days and len(self._days[-1]) >= 10 else ""
        if first:
            painter.drawText(
                QRectF(rect.left(), rect.bottom() + 6, 60, 14),
                int(Qt.AlignmentFlag.AlignLeft),
                first,
            )
        if last:
            painter.drawText(
                QRectF(rect.right() - 60, rect.bottom() + 6, 60, 14),
                int(Qt.AlignmentFlag.AlignRight),
                last,
            )


class DashboardWindow(QWidget):
    """右键菜单「📊 数据看板」打开的内嵌浮窗。"""

    def __init__(
        self,
        workspace: str | Path,
        affection,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._workspace = Path(workspace) if str(workspace) else Path(__file__).parent
        self._affection = affection
        self._type_bars: dict[str, tuple[QLabel, QProgressBar]] = {}

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setObjectName("dashRoot")
        self.setFixedSize(660, 640)
        self.setWindowTitle("📊 番茄猫数据看板")
        self._build_ui()
        self.refresh()

    # ── UI ───────────────────────────────────────────────

    def _build_ui(self) -> None:
        self.setStyleSheet(self._stylesheet())
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)

        card = CuteCard(self)
        outer.addWidget(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 14)
        layout.setSpacing(10)

        header = _DragBar(card)
        head = QHBoxLayout(header)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        icon = QLabel("📊")
        icon.setObjectName("dashIcon")
        head.addWidget(icon)
        title = QLabel("数据看板")
        title.setObjectName("title")
        head.addWidget(title)
        hint = QLabel("关系、记忆与用量一览")
        hint.setObjectName("hint")
        head.addWidget(hint)
        head.addStretch(1)
        refresh_btn = QPushButton("刷新")
        refresh_btn.setObjectName("ghostBtn")
        refresh_btn.setFixedSize(48, 26)
        refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        refresh_btn.clicked.connect(self.refresh)
        head.addWidget(refresh_btn)
        close_btn = QPushButton("×")
        close_btn.setObjectName("ghostBtn")
        close_btn.setFixedSize(26, 26)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.close)
        head.addWidget(close_btn)
        layout.addWidget(header)

        layout.addWidget(self._build_relation_card())
        layout.addWidget(self._build_chart_card())
        layout.addWidget(self._build_memory_card())
        layout.addWidget(self._build_usage_card())
        layout.addStretch(1)

    def _build_relation_card(self) -> QWidget:
        box = CuteCard(self)
        col = QVBoxLayout(box)
        col.setContentsMargins(14, 10, 14, 10)
        col.setSpacing(6)

        row = QHBoxLayout()
        self._stage_label = QLabel("陌生")
        self._stage_label.setObjectName("stage")
        row.addWidget(self._stage_label)
        self._relation_value = QLabel("0 / 100")
        self._relation_value.setObjectName("value")
        row.addWidget(self._relation_value)
        row.addStretch(1)
        self._mood_label = QLabel("心情 --")
        self._mood_label.setObjectName("mood")
        row.addWidget(self._mood_label)
        col.addLayout(row)

        self._relation_bar = QProgressBar()
        self._relation_bar.setObjectName("relationBar")
        self._relation_bar.setRange(0, 100)
        self._relation_bar.setTextVisible(False)
        self._relation_bar.setFixedHeight(12)
        col.addWidget(self._relation_bar)

        self._relation_meta = QLabel("连续 0 天 · 累计事件 0 次")
        self._relation_meta.setObjectName("meta")
        col.addWidget(self._relation_meta)
        return box

    def _build_chart_card(self) -> QWidget:
        box = CuteCard(self)
        col = QVBoxLayout(box)
        col.setContentsMargins(14, 10, 14, 10)
        col.setSpacing(6)

        row = QHBoxLayout()
        title = QLabel("好感度走势")
        title.setObjectName("section")
        row.addWidget(title)
        row.addStretch(1)
        legend = QLabel("● 关系值   ● 心情")
        legend.setObjectName("legend")
        row.addWidget(legend)
        col.addLayout(row)

        self._chart = _TrendChart(box)
        col.addWidget(self._chart)

        self._chart_hint = QLabel("每天打开看板记录一个点，曲线会随使用慢慢长出来喵~")
        self._chart_hint.setObjectName("meta")
        col.addWidget(self._chart_hint)
        return box

    def _build_memory_card(self) -> QWidget:
        box = CuteCard(self)
        col = QVBoxLayout(box)
        col.setContentsMargins(14, 10, 14, 10)
        col.setSpacing(6)

        row = QHBoxLayout()
        title = QLabel("记忆")
        title.setObjectName("section")
        row.addWidget(title)
        row.addStretch(1)
        self._memory_meta = QLabel("--")
        self._memory_meta.setObjectName("meta")
        row.addWidget(self._memory_meta)
        col.addLayout(row)

        for key, label_text in _TYPE_LABELS:
            bar_row = QHBoxLayout()
            name = QLabel(label_text)
            name.setObjectName("typeName")
            name.setFixedWidth(38)
            bar_row.addWidget(name)
            bar = QProgressBar()
            bar.setObjectName("memBar")
            bar.setRange(0, 100)
            bar.setTextVisible(False)
            bar.setFixedHeight(10)
            bar_row.addWidget(bar, stretch=1)
            count = QLabel("0")
            count.setObjectName("typeCount")
            count.setFixedWidth(42)
            count.setAlignment(Qt.AlignmentFlag.AlignRight)
            bar_row.addWidget(count)
            col.addLayout(bar_row)
            self._type_bars[key] = (count, bar)
        return box

    def _build_usage_card(self) -> QWidget:
        box = CuteCard(self)
        col = QVBoxLayout(box)
        col.setContentsMargins(14, 10, 14, 10)
        col.setSpacing(6)

        title = QLabel("使用情况")
        title.setObjectName("section")
        col.addWidget(title)

        self._usage_label = QLabel("对话回合 -- · 近 24h -- · tokens --")
        self._usage_label.setObjectName("meta")
        col.addWidget(self._usage_label)

        self._last_turn_label = QLabel("最后对话：--")
        self._last_turn_label.setObjectName("meta")
        col.addWidget(self._last_turn_label)
        return box

    # ── 数据刷新 ─────────────────────────────────────────

    def refresh(self) -> None:
        affection = self._affection
        relationship = float(affection.relationship)
        mood = float(affection.mood)

        self._stage_label.setText(affection.stage)
        self._relation_value.setText(f"{relationship:.0f} / 100")
        self._relation_bar.setValue(int(round(relationship)))
        self._mood_label.setText(f"心情 {mood:.0f}")
        state = affection.state
        self._relation_meta.setText(
            f"连续 {state.streak_days} 天 · 累计事件 {state.total_events} 次"
            f" · 今日 {state.daily_events} 次"
        )

        history = _record_history(self._workspace, relationship, mood)
        self._chart.set_points(history)
        self._chart_hint.setText(
            f"已记录 {len(history)} 天" if history else "还没有历史点，明天再来看看喵~"
        )

        memory = _memory_stats(self._workspace)
        self._memory_meta.setText(
            f"活跃 {memory['active']} · 已替换 {memory['superseded']}"
            f" · 向量 {memory['embeddings']} · 近 7 天 +{memory['recent']}"
            f" · 平均情绪 {memory['emotion_avg']:.1f}"
        )
        max_count = max([1] + list(memory["types"].values()))
        for key, (count_label, bar) in self._type_bars.items():
            value = int(memory["types"].get(key, 0))
            count_label.setText(str(value))
            bar.setValue(int(round(value / max_count * 100)))

        usage = _usage_stats(self._workspace)
        self._usage_label.setText(
            f"对话回合 {usage.get('turns', 0)} · 近 24h {usage.get('turns_24h', 0)}"
            f" · tokens {_fmt_tokens(int(usage.get('total_tokens', 0)))}"
        )
        last_ts = str(usage.get("last_turn_ts") or "")
        self._last_turn_label.setText(
            f"最后对话：{last_ts[:16].replace('T', ' ')}" if last_ts else "最后对话：--"
        )

    # ── 展示 ─────────────────────────────────────────────

    def show_at(self, pos: QPoint) -> None:
        self.refresh()
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        x = max(area.left() + 8, min(pos.x() + 10, area.right() - self.width() - 8))
        y = max(area.top() + 8, min(pos.y() + 10, area.bottom() - self.height() - 8))
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()

    def _stylesheet(self) -> str:
        return f"""
            #dashRoot {{ background: #FDF8EC; }}
            QWidget {{ background: transparent; }}
            QLabel {{ background: transparent; color: {INK}; }}
            #dashIcon {{ font-size: 18px; }}
            #title {{
                background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 14px;
                padding: 3px 12px; font-size: 15px; font-weight: 700; letter-spacing: 1px;
            }}
            #hint {{ font-size: 11px; color: {MUTED}; padding-left: 2px; }}
            QPushButton#ghostBtn {{
                background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 12px;
                color: {INK_SOFT}; font-size: 12px; padding: 0;
            }}
            QPushButton#ghostBtn:hover {{
                background: {MINT}; border-color: {MINT_LINE}; color: {TEAL_DARK};
            }}
            #stage {{ font-size: 20px; font-weight: 700; color: {TEAL_DARK}; }}
            #value {{ font-size: 13px; color: {INK_SOFT}; }}
            #mood {{ font-size: 12px; color: {PEACH}; font-weight: 600; }}
            #meta {{ font-size: 11px; color: {MUTED}; }}
            #section {{ font-size: 13px; font-weight: 700; color: {INK}; }}
            #legend {{ font-size: 10px; color: {MUTED}; }}
            #typeName {{ font-size: 11px; color: {INK_SOFT}; }}
            #typeCount {{ font-size: 11px; color: {INK_SOFT}; }}
            QProgressBar#relationBar {{
                background: #F1E9D7; border: none; border-radius: 6px;
            }}
            QProgressBar#relationBar::chunk {{
                background: {TEAL}; border-radius: 6px;
            }}
            QProgressBar#memBar {{
                background: #F1E9D7; border: none; border-radius: 5px;
            }}
            QProgressBar#memBar::chunk {{
                background: {PINK}; border-radius: 5px;
            }}
        """
