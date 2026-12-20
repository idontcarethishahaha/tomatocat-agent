"""养鱼小游戏内嵌窗口：用 QtWebEngine 装载 fish_game/index.html。

游戏本身是纯前端 canvas 单页，存档在 WebEngine 的 localStorage 里，
窗口关掉再打开会接着上次的鱼缸。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QPoint, QTimer, Qt, QUrl
from PyQt6.QtGui import QColor
from PyQt6.QtWebEngineCore import QWebEngineSettings
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedLayout,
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
    TEAL_DARK,
    _DragBar,
)

_GAME_HTML = Path(__file__).with_name("fish_game") / "index.html"


class FishWindow(QWidget):
    """右键菜单打开的养鱼浮窗。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        # 不做半透明窗口：Windows 上分层窗口（逐像素 alpha）拖动和重绘都很慢，
        # 鱼缸内是持续动画的 WebEngine，必须用不透明窗口才跟手。
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setObjectName("fishRoot")
        self.setFixedSize(1080, 760)
        self.setWindowTitle("🐟 番茄猫的鱼缸")
        self._warmed = False
        self._user_visible = False
        self._build_ui()

    def _build_ui(self) -> None:
        self.setStyleSheet(self._stylesheet())
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)

        card = CuteCard(self)
        outer.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 14)
        layout.setSpacing(8)

        header = _DragBar(card)
        head = QHBoxLayout(header)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        icon = QLabel("🐟")
        icon.setObjectName("fishIcon")
        head.addWidget(icon)
        title = QLabel("鱼缸")
        title.setObjectName("title")
        head.addWidget(title)
        hint = QLabel("买鱼、喂食、布置你的小鱼缸")
        hint.setObjectName("hint")
        head.addWidget(hint)
        head.addStretch(1)
        close_btn = QPushButton("×")
        close_btn.setObjectName("ghostBtn")
        close_btn.setFixedSize(26, 26)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.close)
        head.addWidget(close_btn)
        layout.addWidget(header)

        frame = QFrame(card)
        frame.setObjectName("gameFrame")
        frame_layout = QVBoxLayout(frame)
        frame_layout.setContentsMargins(0, 0, 0, 0)

        # 页面加载完成前先显示奶油色加载提示，避免首次打开时一片黑
        self._stack = QStackedLayout()
        self._loading = QLabel("🐟 鱼缸准备中喵…")
        self._loading.setObjectName("loading")
        self._loading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._stack.addWidget(self._loading)

        self._view = QWebEngineView(frame)
        settings = self._view.settings()
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True
        )
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False
        )
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalStorageEnabled, True)
        self._view.page().setBackgroundColor(QColor("#0E2A38"))
        self._view.loadFinished.connect(self._on_load_finished)
        self._stack.addWidget(self._view)
        frame_layout.addLayout(self._stack)
        layout.addWidget(frame, stretch=1)

        if _GAME_HTML.exists():
            self._view.load(QUrl.fromLocalFile(str(_GAME_HTML)))
        else:
            self._view.setHtml(
                "<body style='background:#0E2A38;color:#FDF8EC;"
                "font-family:Microsoft YaHei;padding:40px'>"
                "<h2>鱼缸文件不见了喵~</h2>"
                "<p>请确认 fish_game/index.html 还在项目目录里。</p></body>"
            )

    def _on_load_finished(self, ok: bool) -> None:
        if ok:
            self._stack.setCurrentWidget(self._view)
        else:
            self._loading.setText("鱼缸没加载出来喵…稍后再点一次试试")

    def prewarm(self) -> None:
        """屏幕外先显示一下再收起，让 Chromium 提前建好渲染表面。

        不做这步的话，第一次真正打开时会黑一下（GPU 交换链在首帧才创建）。
        """
        if self._warmed:
            return
        self._warmed = True
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.move(-30000, -30000)
        self.show()

        def _hide_if_unused() -> None:
            if not self._user_visible:
                self.hide()

        QTimer.singleShot(1500, _hide_if_unused)

    def show_at(self, pos: QPoint) -> None:
        self._user_visible = True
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
            #fishRoot {{ background: #FDF8EC; }}
            QWidget {{ background: transparent; }}
            QLabel {{ background: transparent; color: {INK}; }}
            #fishIcon {{ font-size: 18px; }}
            #title {{
                background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 14px;
                padding: 3px 12px; font-size: 15px; font-weight: 700; letter-spacing: 1px;
            }}
            #hint {{ font-size: 11px; color: {MUTED}; padding-left: 2px; }}
            #gameFrame {{
                background: #FDF8EC; border: none; border-radius: 0;
            }}
            #loading {{
                background: #0E2A38; color: #EAF6FF; font-size: 14px;
            }}
            QPushButton#ghostBtn {{
                background: #FDFDF5; border: 2px solid {BORDER}; border-radius: 12px;
                color: {INK_SOFT}; font-size: 13px; padding: 0;
            }}
            QPushButton#ghostBtn:hover {{
                background: {MINT}; border-color: {MINT_LINE}; color: {TEAL_DARK};
            }}
        """
