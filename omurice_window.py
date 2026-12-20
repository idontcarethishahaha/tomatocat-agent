"""蛋包饭工坊：右键菜单打开的内嵌网页小游戏窗口。

游戏本身是单页前端，存档在 WebEngine 的 localStorage 里。
"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QPoint, Qt, QUrl
from PyQt6.QtGui import QColor
from PyQt6.QtWebEngineCore import QWebEngineSettings
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from cute_ui import BORDER, INK_SOFT, MINT, MINT_LINE, TEAL_DARK, _DragBar

_GAME_HTML = (
    Path(__file__).parent / "tomatocat" / "channels" / "omurice" / "index.html"
)


class OmuriceWindow(QWidget):
    """右键菜单打开的蛋包饭工坊浮窗。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        # WebEngine 持续渲染，用不透明窗口避免分层窗口拖动的卡顿
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setObjectName("omuriceRoot")
        self.setFixedSize(1100, 780)
        self.setWindowTitle("🍳 蛋包饭工坊")
        self._build_ui()

    def _build_ui(self) -> None:
        self.setStyleSheet(
            f"""
            #omuriceRoot {{ background: #FBEFD9; }}
            #omuriceFrame {{ background: #FBEFD9; border: none; }}
            QLabel#omuriceTitle {{
                background: transparent; color: {TEAL_DARK};
                font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
                font-size: 15px; font-weight: 800;
            }}
            QPushButton#omuriceClose {{
                background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 13px;
                color: {INK_SOFT}; font-size: 16px; font-weight: 700; padding: 0;
            }}
            QPushButton#omuriceClose:hover {{
                background: {MINT}; border-color: {MINT_LINE}; color: {TEAL_DARK};
            }}
            """
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 10)

        frame = QFrame()
        frame.setObjectName("omuriceFrame")
        frame_layout = QVBoxLayout(frame)
        frame_layout.setContentsMargins(0, 0, 0, 0)
        frame_layout.setSpacing(0)

        bar = _DragBar(frame)
        bar.setObjectName("omuriceBar")
        bar.setFixedHeight(40)
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(14, 0, 8, 0)
        title = QLabel("🍳 蛋包饭工坊")
        title.setObjectName("omuriceTitle")
        bar_layout.addWidget(title)
        bar_layout.addStretch(1)
        close_btn = QPushButton("×")
        close_btn.setObjectName("omuriceClose")
        close_btn.setFixedSize(26, 26)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.close)
        bar_layout.addWidget(close_btn)
        frame_layout.addWidget(bar)

        self._view = QWebEngineView(frame)
        settings = self._view.settings()
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True
        )
        # 游戏页面引用了在线字体，允许本地页访问远程资源
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True
        )
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalStorageEnabled, True)
        self._view.page().setBackgroundColor(QColor("#FBEFD9"))
        frame_layout.addWidget(self._view, stretch=1)
        layout.addWidget(frame, stretch=1)

        if _GAME_HTML.exists():
            self._view.load(QUrl.fromLocalFile(str(_GAME_HTML)))
        else:
            self._view.setHtml(
                "<body style='background:#FBEFD9;color:#5A3A2C;"
                "font-family:Microsoft YaHei;padding:40px'>"
                "<h2>蛋包饭工坊文件不见了喵~</h2>"
                "<p>请确认 tomatocat/channels/omurice/index.html 还在。</p></body>"
            )

    def show_at(self, pos: QPoint) -> None:
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        x = max(area.left() + 8, min(pos.x() + 10, area.right() - self.width() - 8))
        y = max(area.top() + 8, min(pos.y() + 10, area.bottom() - self.height() - 8))
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
