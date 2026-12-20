"""Backend systems for the desktop pet: tray, menu, idle, mood, clipboard."""
import asyncio
import random
import time
import sys

from PyQt6.QtWidgets import QMenu, QSystemTrayIcon, QLabel
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import (
    QPainter,
    QColor,
    QIcon,
    QPixmap,
    QAction,
    QCursor,
)

from sprites import ANIMATIONS
from config_mgr import load_config, save_config
from cute_ui import MENU_STYLE, ThemedDialog
from tomatocat.affection import AffectionModel, configure as configure_affection
from tomato_timer import TomatoTimer
from calendar_window import CalendarWindow
from memo_window import MemoWindow
from gomoku_window import GomokuWindow
from accounting_window import AccountingWindow
from journal_window import JournalWindow


class IdleDetector:
    """Cross-platform user idle time detection."""
    @staticmethod
    def get_idle_seconds():
        if sys.platform == "win32":
            return IdleDetector._windows_idle()
        elif sys.platform == "darwin":
            return IdleDetector._macos_idle()
        else:
            return IdleDetector._linux_idle()

    @staticmethod
    def _windows_idle():
        try:
            import ctypes
            class LASTINPUTINFO(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint),
                            ("dwTime", ctypes.c_uint)]
            lii = LASTINPUTINFO()
            lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
            if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
                millis = ctypes.windll.kernel32.GetTickCount() - lii.dwTime
                return millis / 1000.0
        except Exception:
            pass
        return 0

    @staticmethod
    def _macos_idle():
        try:
            import subprocess
            out = subprocess.check_output(
                ["ioreg", "-c", "IOHIDSystem"],
                stderr=subprocess.DEVNULL
            ).decode()
            for line in out.splitlines():
                if "HIDIdleTime" in line:
                    val = line.split("=")[-1].strip()
                    return int(val) / 1_000_000_000.0
        except Exception:
            pass
        return 0

    @staticmethod
    def _linux_idle():
        try:
            import subprocess
            out = subprocess.check_output(
                ["xprintidle"], stderr=subprocess.DEVNULL
            ).decode()
            return int(out.strip()) / 1000.0
        except Exception:
            pass
        return 0


class PetSystems:
    """Manages tray, menu, idle detection, mood, proactive chat, clipboard."""

    def __init__(self, pet_window, workspace: str = ""):
        self.pet = pet_window
        self.workspace = workspace
        self._cfg = load_config()
        self._tray = None
        self._menu = None
        self._bubble_label = None
        self._tomato_timer = None
        self._calendar = None
        self._memo = None
        self._gomoku = None
        self._accounting = None
        self._journal = None
        self._fish = None
        self._omurice = None
        self._dashboard = None

        # Mood / 好感度：短期心情 + 长期关系值，统一由 AffectionModel 维护
        self._affection = self._init_affection()
        self._mood = int(round(self._affection.mood))
        self._bond = int(round(self._affection.relationship))
        self._last_save_time = 0

        # Idle sleep
        self._is_sleeping = False
        self._user_idle_seconds = 0

        # Clipboard
        self._last_clipboard = ""

        self._setup_tray()
        self._setup_menu()
        self._setup_timers()
        QTimer.singleShot(4000, self._check_monthly_report)
        # 提前把鱼缸窗口建好并加载页面，避免首次点开时黑屏等 WebEngine 初始化
        QTimer.singleShot(6000, self._prewarm_fish)

    def _init_affection(self) -> AffectionModel:
        """加载好感度状态；首次启用时从旧的 bond / mood 字段迁移。"""
        from pathlib import Path

        base = Path(self.workspace) if self.workspace else Path(__file__).parent
        model = AffectionModel.open(base / "affection.json")
        if not model.loaded_existing:
            model.seed(
                relationship=self._safe_percentage(self._cfg.get("bond", 0), 0),
                mood=self._safe_percentage(self._cfg.get("mood", 70), 70),
            )
        # 让记忆检索等模块读到同一份状态
        configure_affection(model.path)
        return model

    # ─── timers ─────────────────────────────────────────

    def _setup_timers(self):
        # Idle check every 3s
        self._idle_timer = QTimer(self.pet)
        self._idle_timer.timeout.connect(self._check_user_idle)
        self._idle_timer.start(3000)

        # Mood decay every 60s
        self._mood_timer = QTimer(self.pet)
        self._mood_timer.timeout.connect(self._decay_mood)
        self._mood_timer.start(60000)

        # Proactive behavior every 5-12s
        self._behave_timer = QTimer(self.pet)
        self._behave_timer.timeout.connect(self._random_behavior)
        self._behave_timer.start(random.randint(5000, 12000))

        # 月度账单：启动时补检查一次，之后每 6 小时检查，跨月长开也能补生成
        self._report_timer = QTimer(self.pet)
        self._report_timer.timeout.connect(self._check_monthly_report)
        self._report_timer.start(6 * 3600 * 1000)

    # ─── tray ───────────────────────────────────────────

    def _setup_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return

        # 优先使用用户自定义图标
        from pathlib import Path
        ROOT = Path(__file__).parent
        icon_paths = [
            ROOT / "icon.ico",
            ROOT / "icon.png",
            ROOT / "cat.ico",
            ROOT / "cat.png",
            ROOT / "pet.ico",
            ROOT / "pet.png",
        ]
        icon = None
        for ip in icon_paths:
            if ip.exists():
                icon = QIcon(str(ip))
                break

        if icon is None:
            # fallback: draw a simple pixel cat
            pixmap = QPixmap(32, 32)
            pixmap.fill(Qt.GlobalColor.transparent)
            p = QPainter(pixmap)
            p.fillRect(10, 6, 4, 4, QColor("#D4692B"))
            p.fillRect(18, 6, 4, 4, QColor("#D4692B"))
            p.fillRect(4, 10, 24, 16, QColor("#FF8C42"))
            p.fillRect(8, 14, 8, 8, QColor("#FFFFFF"))
            p.fillRect(16, 14, 8, 8, QColor("#FFFFFF"))
            p.fillRect(11, 17, 3, 3, QColor("#2D2D2D"))
            p.fillRect(19, 17, 3, 3, QColor("#2D2D2D"))
            p.end()
            icon = QIcon(pixmap)

        self._tray = QSystemTrayIcon(icon, self.pet)
        self._tray.setToolTip(" 🍅🐱 番茄猫")

        m = QMenu()
        m.setStyleSheet(MENU_STYLE)
        m.addAction("显示/隐藏").triggered.connect(self._toggle_visible)
        m.addAction("聊天").triggered.connect(self.pet._open_chat)
        m.addAction("重置位置").triggered.connect(self.reset_position)
        m.addSeparator()
        m.addAction("退出").triggered.connect(self.pet._quit_app)
        self._tray.setContextMenu(m)
        self._tray.activated.connect(self._on_tray_activate)
        self._tray.show()

    def _on_tray_activate(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._toggle_visible()

    def _toggle_visible(self):
        self.pet.setVisible(not self.pet.isVisible())

    @property
    def tray(self):
        return self._tray

    # ─── menu ───────────────────────────────────────────

    def _setup_menu(self):
        self._menu = QMenu(self.pet)
        self._menu.setStyleSheet(MENU_STYLE)

        # -- Primary actions --
        self._menu.addAction("💬 聊天").triggered.connect(self.pet._open_chat)
        self._menu.addAction("😴 睡觉/醒来").triggered.connect(self._toggle_sleep)
        self._menu.addAction("🍅 番茄钟").triggered.connect(self._open_tomato_timer)
        self._menu.addAction("📅 日历").triggered.connect(self._open_calendar)
        self._menu.addAction("📝 备忘录").triggered.connect(self._open_memo)
        self._menu.addAction("📒 记账").triggered.connect(self._open_accounting)
        self._menu.addAction("📔 手账").triggered.connect(self._open_journal)
        self._menu.addAction("♟️ 下五子棋").triggered.connect(self._open_gomoku)
        self._menu.addAction("🐟 养鱼").triggered.connect(self._open_fish)
        self._menu.addAction("🍳 蛋包饭工坊").triggered.connect(self._open_omurice)
        self._menu.addAction("📊 数据看板").triggered.connect(self._open_dashboard)
        self._menu.addAction("🧠 整理记忆").triggered.connect(self._organize_memory)
        self._menu.addSeparator()

        # -- Quick launch --
        launch = self._menu.addMenu("🚀 快速启动")
        apps = self._cfg.get("quick_launch", [])
        if not apps:
            import shutil
            for name, exe in [("VS Code", "code"), ("Calculator", "calc")]:
                found = shutil.which(exe)
                if found:
                    apps.append({"name": name, "path": found})
        if apps:
            for app in apps:
                if isinstance(app, dict):
                    a = launch.addAction(app["name"])
                    a.triggered.connect(lambda checked, p=app["path"]: self._launch_app(p))
                elif isinstance(app, list) and len(app) == 2:
                    a = launch.addAction(app[0])
                    a.triggered.connect(lambda checked, p=app[1]: self._launch_app(p))
        else:
            launch.addAction("(在 config.json 中配置)").setEnabled(False)

        # -- Settings --
        settings = self._menu.addMenu("⚙️ 设置")
        self._top_action = settings.addAction("📌 窗口置顶")
        self._top_action.setCheckable(True)
        self._top_action.setChecked(True)
        self._top_action.triggered.connect(self._toggle_top)

        self._auto_sleep_action = settings.addAction("💤 自动休眠")
        self._auto_sleep_action.setCheckable(True)
        self._auto_sleep_action.setChecked(True)
        self._auto_sleep_action.triggered.connect(self._toggle_auto_sleep)

        self._clipboard_action = settings.addAction("📋 剪贴板提示")
        self._clipboard_action.setCheckable(True)
        self._clipboard_action.setChecked(True)
        self._clipboard_action.triggered.connect(self._toggle_clipboard)

        settings.addAction("重置位置").triggered.connect(self.reset_position)

        self._auto_chat_action = settings.addAction("💭 主动搭话")
        self._auto_chat_action.setCheckable(True)
        self._auto_chat_action.setChecked(True)
        self._auto_chat_action.triggered.connect(self._toggle_auto_chat)

        # -- Status --
        self._menu.addSeparator()
        mood_label = "😊" if self._mood >= 70 else ("😐" if self._mood >= 40 else "😿")
        self._mood_action = self._menu.addAction(f"心情 {mood_label} {self._mood}%")
        self._mood_action.setEnabled(False)
        self._bond_action = self._menu.addAction(
            f"亲密度 {self._bond}% · {self._affection.stage}"
        )
        self._bond_action.setEnabled(False)

        # -- About & Quit --
        self._menu.addSeparator()
        self._menu.addAction("ℹ️ 关于").triggered.connect(self._show_about)
        self._menu.addAction("❌ 退出").triggered.connect(self.pet._quit_app)

    def _refresh_mood_display(self):
        if hasattr(self, '_mood_action') and self._mood_action:
            mood_label = "😊" if self._mood >= 70 else ("😐" if self._mood >= 40 else "😿")
            self._mood_action.setText(f"心情 {mood_label} {self._mood}%")

    def _toggle_auto_sleep(self):
        if hasattr(self, '_idle_timer'):
            if self._idle_timer.isActive():
                self._idle_timer.stop()
            else:
                self._idle_timer.start()

    def _toggle_clipboard(self):
        pass  # handled by checkbox state visually; timer always runs

    def _toggle_auto_chat(self):
        if hasattr(self, '_behave_timer'):
            if self._behave_timer.isActive():
                self._behave_timer.stop()
            else:
                self._behave_timer.start()

    def _show_about(self):
        dialog = ThemedDialog(self.pet, "关于 🍅🐱 番茄猫", icon="Property-Chat")
        dialog.add_text(
            "一只住在你桌面上的像素小猫咪。\n"
            "PyQt6 + AI 驱动，会记事、会记账、也会陪你下棋。\n\n"
            "GitHub: https://github.com/idontcarethishahaha/tomatocat-agent\n"
            "License: MIT"
        )
        dialog.add_buttons("知道啦", "")
        dialog.exec()

    @property
    def menu(self):
        return self._menu

    def _launch_app(self, path):
        import os
        os.startfile(path)

    def _toggle_top(self):
        flags = self.pet.windowFlags()
        if flags & Qt.WindowType.WindowStaysOnTopHint:
            self.pet.setWindowFlags(flags & ~Qt.WindowType.WindowStaysOnTopHint)
        else:
            self.pet.setWindowFlags(flags | Qt.WindowType.WindowStaysOnTopHint)
        self.pet.show()

    # ─── idle / sleep ───────────────────────────────────

    def _check_user_idle(self):
        self._user_idle_seconds = IdleDetector.get_idle_seconds()
        if self._user_idle_seconds > 300 and not self._is_sleeping:
            self._enter_sleep()
        elif self._user_idle_seconds < 2 and self._is_sleeping:
            self._wake_up()

    def _enter_sleep(self):
        self._is_sleeping = True
        self.pet.set_animation("sleep")
        if self.pet._chat:
            self.pet._chat.hide()

    def _wake_up(self):
        self._is_sleeping = False
        self.pet.set_animation("happy", 1500)
        self.boost_mood(5)
        hour = time.localtime().tm_hour
        if 6 <= hour < 12:
            self._show_bubble("早上好喵~")
        elif 12 <= hour < 18:
            self._show_bubble("下午好喵~")
        elif 18 <= hour < 23:
            self._show_bubble("晚上好喵~")
        else:
            self._show_bubble("还不睡吗？别熬夜太晚喵~")

    def _toggle_sleep(self):
        if self._is_sleeping:
            self._wake_up()
        else:
            self._enter_sleep()

    def _open_tomato_timer(self):
        if self._tomato_timer is None:
            self._tomato_timer = TomatoTimer(pet_window=self.pet, workspace=self.workspace)
        self._tomato_timer.show()
        self._tomato_timer.raise_()
        self._tomato_timer.activateWindow()

    def _open_calendar(self):
        if self._calendar is None:
            self._calendar = CalendarWindow(workspace=self.workspace)
        self._calendar.show_at(QCursor.pos())

    def _open_memo(self):
        if self._memo is None:
            self._memo = MemoWindow(workspace=self.workspace)
        self._memo.show_at(QCursor.pos())

    def _open_gomoku(self):
        if self._gomoku is None:
            self._gomoku = GomokuWindow()
            self._gomoku.finished.connect(self._on_gomoku_finished)
        self._gomoku.show_at(QCursor.pos())

    def _prewarm_fish(self):
        """后台预热鱼缸窗口（隐藏不显示），首次点开即可直接出画面。"""
        if self._fish is not None:
            return
        try:
            from fish_window import FishWindow
        except ImportError:
            return
        self._fish = FishWindow()
        self._fish.prewarm()

    def _open_fish(self):
        """在桌面端内嵌窗口里打开养鱼小游戏，不跳浏览器。"""
        try:
            from fish_window import FishWindow
        except ImportError:
            self._show_bubble("内嵌鱼缸需要先安装 PyQt6-WebEngine 喵~")
            return
        if self._fish is None:
            self._fish = FishWindow()
        self._fish.show_at(QCursor.pos())

    def _open_omurice(self):
        """在桌面端内嵌窗口里打开蛋包饭工坊，不跳浏览器。"""
        try:
            from omurice_window import OmuriceWindow
        except ImportError:
            self._show_bubble("内嵌蛋包饭工坊需要先安装 PyQt6-WebEngine 喵~")
            return
        if self._omurice is None:
            self._omurice = OmuriceWindow()
        self._omurice.show_at(QCursor.pos())

    def _open_dashboard(self):
        """在桌面端内嵌窗口里打开数据看板。"""
        from dashboard_window import DashboardWindow

        if self._dashboard is None:
            self._dashboard = DashboardWindow(
                workspace=self.workspace or "",
                affection=self._affection,
            )
        self._dashboard.show_at(QCursor.pos())

    def _open_accounting(self):
        if self._accounting is None:
            self._accounting = AccountingWindow(
                workspace=self.workspace,
                on_record=self._on_accounting_record,
            )
        self._accounting.show_at(QCursor.pos())

    def _on_accounting_record(self, record: dict):
        """每天第一次记账加 1 点亲密度；后续只提示不加分。"""
        import time

        today = time.strftime("%Y-%m-%d")
        state = self._cfg.setdefault("accounting", {})
        if state.get("date") == today:
            return
        state["date"] = today
        self._save_state()

        delta = self.boost_bond(1)
        if delta is None:
            return
        if delta.capped:
            self._show_bubble("记好啦喵！今天亲密度已经攒满，明天继续~")
            return
        self._show_bubble(f"记好啦喵！今天也好好理财，亲密度 +{delta.gain:g} (≧∇≦)ﾉ")

    def _open_journal(self):
        """桌面版手账：贴纸、涂鸦、印章、背景纸等完整功能。"""
        if self._journal is None:
            self._journal = JournalWindow(workspace=self.workspace)
        self._journal.show_at(QCursor.pos())

    # ─── body interaction ───────────────────────────────

    _PET_LINES = {
        "head": (
            "摸头好舒服喵~ (=^･ω･^=)",
            "呼噜呼噜…再摸一下嘛喵~",
            "头被摸到啦，今天也要加油喵！",
        ),
        "body": (
            "顺毛好舒服喵~ (｡•ᴗ-｡)",
            "肚子暖暖的喵~",
            "被撸到了，开心 (≧∇≦)ﾉ",
        ),
        "tail": (
            "尾巴不能乱碰啦！(〃ω〃)",
            "喵！吓我一跳…",
            "尾巴是敏感部位喵~",
        ),
    }

    def on_pet_clicked(self, region: str) -> None:
        """单击身体不同部位：只有表情和气泡，不改关系值。"""
        if self._is_sleeping:
            self._wake_up()
            return
        lines = self._PET_LINES.get(region) or self._PET_LINES["body"]
        anim = "idle_sad" if region == "tail" else "idle_happy"
        self.pet.set_animation(anim, 1200)
        self._show_bubble(random.choice(lines))

    def on_pet_double_click(self) -> None:
        """双击摸头：更长的开心动画 + 专属台词。"""
        if self._is_sleeping:
            self._wake_up()
            return
        self.pet.set_animation("happy", 2000)
        self._show_bubble(
            random.choice(("呼噜呼噜~ 最喜欢被摸头了喵", "摸摸头，烦恼都跑掉喵~"))
        )

    def _check_monthly_report(self):
        """启动后检查上月账单，有流水但没生成过报告时补一份并播报。"""
        if not self.workspace:
            return
        try:
            from pathlib import Path

            from tomatocat.accounting import AccountingStore

            pending = AccountingStore(Path(self.workspace) / "accounting").pending_report()
        except Exception:
            return
        if pending:
            year, month, _text = pending
            self._show_bubble(f"{year} 年 {month} 月的账单出来啦，右键「📒 记账」看看吧喵~")

    def _on_gomoku_finished(self, result: str):
        """下完一局加亲密度：完成 +1，赢 +3，平 +2；每天前 3 局才计分。"""
        import time

        record = self._cfg.setdefault("gomoku", {})
        today = time.strftime("%Y-%m-%d")
        if record.get("date") != today:
            record["date"] = today
            record["games"] = 0
        played = int(record.get("games", 0) or 0)
        record["games"] = played + 1
        self._save_state()

        if played >= 3:
            self._show_bubble("今天已经陪我下够啦，剩下的棋就留着明天喵~")
            return

        gain = 1 + {"win": 3, "draw": 2}.get(str(result), 0)
        delta = self.boost_bond(gain)
        if delta is not None and delta.capped:
            # 触发每日上限：仍陪伴了，但没有额外加分
            self._show_bubble("今天已经攒够亲密度啦，剩下的陪伴明天继续喵~")
            return
        actual = delta.gain if delta is not None else 0
        messages = {
            "win": f"你赢啦！猫猫也有认真下哦~ 亲密度 +{actual:g} (=｀ω´=)",
            "lose": f"猫猫赢啦！(=^･ω･^=) 亲密度 +{actual:g}",
            "draw": f"平局，我们势均力敌喵~ 亲密度 +{actual:g}",
        }
        self._show_bubble(messages.get(str(result), f"谢谢陪我玩喵~ 亲密度 +{actual:g}"))

    def _organize_memory(self):
        """手动触发一次记忆整固（dream），结果通过信号回到主线程气泡。"""
        ctx = getattr(self.pet, "agent_context", None) or {}
        memory = ctx.get("memory")
        loop = getattr(self.pet, "agent_loop", None)
        if memory is None or loop is None:
            self.show_bubble("记忆系统还没准备好喵~")
            return
        if getattr(self, "_dream_running", False):
            self.show_bubble("正在整理记忆，稍等一下喵~")
            return

        self._dream_running = True
        self.show_bubble("让我整理一下记忆，像做个小梦一样… (=｀ω´=)")

        async def _dream():
            return await memory.dream(force=True)

        future = asyncio.run_coroutine_threadsafe(_dream(), loop)

        def _done(fut):
            self._dream_running = False
            try:
                result = fut.result()
                status = result.get("status")
                if status == "completed":
                    message = "记忆整理好啦喵！" + result.get("summary", "")
                elif status == "busy":
                    message = "我还在整理上一条记忆，等下再来喵~"
                elif status == "failed":
                    message = "做梦失败了…" + str(result.get("reason", ""))
                else:
                    message = str(result.get("summary") or "记忆还不用整理，先歇会儿喵~")
            except Exception as exc:
                message = f"整理记忆时出错了：{exc}"
            self.pet.dream_done.emit(message)

        future.add_done_callback(_done)

    @property
    def is_sleeping(self):
        return self._is_sleeping

    # ─── mood ───────────────────────────────────────────

    @property
    def mood(self):
        return self._mood

    def boost_mood(self, amount):
        self._mood = int(round(self._affection.apply_mood(amount)))
        self._refresh_mood_display()
        self._save_state_debounced()

    @property
    def bond(self):
        return self._bond

    @property
    def stage(self):
        return self._affection.stage

    @staticmethod
    def _safe_percentage(value, default=0):
        try:
            return max(0, min(100, int(value)))
        except (TypeError, ValueError):
            return default

    def boost_bond(self, amount=1):
        """由事件驱动的亲密度增长（收益递减 + 每日上限）。

        返回本次结算结果 AffectionDelta；无效输入返回 None。
        """
        try:
            base = max(0, int(amount))
        except (TypeError, ValueError):
            base = 0
        if base <= 0:
            return None
        delta = self._affection.apply_event(base)
        self._bond = int(round(delta.relationship))
        self._mood = int(round(delta.mood))
        self._refresh_mood_display()
        if hasattr(self, "_bond_action"):
            self._bond_action.setText(f"亲密度 {self._bond}% · {delta.stage}")
        # Bond changes are infrequent and meaningful, so persist immediately.
        self._save_state()
        return delta

    def _decay_mood(self):
        # 心情走短周期衰减，关系值走长周期衰减，都由模型统一计算
        self._affection.decay()
        self._mood = int(round(self._affection.mood))
        self._bond = int(round(self._affection.relationship))
        self._refresh_mood_display()
        self._save_state_debounced()

    def _save_state_debounced(self):
        # 防抖：5 分钟内最多写一次磁盘，避免文件时间一直在变
        import time
        now = time.time()
        if now - self._last_save_time < 300:
            return
        self._last_save_time = now
        self._save_state()

    def _save_state(self):
        self._cfg["window_pos"] = [self.pet.x(), self.pet.y()]
        # 保留旧字段，兼容其他读取 bond / mood 的模块
        self._cfg["mood"] = self._mood
        self._cfg["bond"] = self._bond
        self._affection.save()
        save_config(self._cfg)

    def restore_position(self):
        pos = self._cfg.get("window_pos")
        if pos and len(pos) == 2:
            try:
                x, y = self.pet._clamp(int(pos[0]), int(pos[1]))
            except (TypeError, ValueError):
                self.reset_position()
                return
            self.pet.move(x, y)

    def reset_position(self):
        """Move the complete pet window back onto the primary screen."""
        from PyQt6.QtWidgets import QApplication

        screen = QApplication.primaryScreen().availableGeometry()
        x = screen.right() - self.pet.width() - 40
        y = screen.bottom() - self.pet.height() - 100
        x, y = self.pet._clamp(x, y)
        self.pet.move(x, y)
        self.pet.show()
        self.pet.raise_()
        self._save_state()

    # ─── proactive behavior ─────────────────────────────

    def _random_behavior(self):
        if self._is_sleeping:
            return
        actions = ["blink", "blink", "walk", "sit", "sit", "chat"]
        action = random.choice(actions)
        if action == "blink":
            self.pet.set_animation("idle_blink", 900)  # mood-aware in set_animation
        elif action == "walk":
            self._start_auto_walk()
        elif action == "chat":
            self._proactive_chat()
        self._behave_timer.setInterval(random.randint(5000, 12000))

    def _proactive_chat(self):
        hour = time.localtime().tm_hour
        if self._mood < 30:
            msgs = ["好孤独...摸摸我喵~", "没人跟我说话了...喵..."]
        elif hour < 9:
            msgs = ["早安！今天也要元气满满喵~", "该吃早饭了喵！"]
        elif hour < 12:
            msgs = ["在努力工作吗？加油喵！", "别忘了伸个懒腰喵~"]
        elif hour < 14:
            msgs = ["午饭时间到！快去吃饭喵~", "我也饿了喵..."]
        elif hour < 18:
            msgs = ["下午是写代码的好时间喵~", "要喝茶吗？喵？"]
        elif hour < 22:
            msgs = ["今天过得怎么样？喵~", "该放松一下了喵~"]
        else:
            msgs = ["很晚了...该睡了喵~", "还在熬夜？别太累了喵~"]
        if random.random() < 0.4:
            self._show_bubble(random.choice(msgs))

    # ─── auto walk ──────────────────────────────────────

    def _start_auto_walk(self):
        d = random.choice([-1, 1])
        steps = random.randint(5, 15)
        self.pet._facing_right = (d > 0)
        self.pet.set_animation("walk", 3000)

        def step():
            nonlocal steps
            if steps <= 0:
                return
            x, y = self.pet._clamp(self.pet.x() + d * 4, self.pet.y())
            self.pet.move(x, y)
            self.pet._facing_right = (d > 0)
            steps -= 1
            if steps > 0:
                QTimer.singleShot(120, step)

        QTimer.singleShot(0, step)

    # ─── clipboard ──────────────────────────────────────

    def check_clipboard(self):
        try:
            from PyQt6.QtWidgets import QApplication
            cb = QApplication.clipboard()
            text = cb.text()
            if text and text != self._last_clipboard and len(text) > 5:
                self._last_clipboard = text
                preview = text[:50].replace("\n", " ")
                self._show_bubble(f"你复制了：{preview}... 需要帮忙吗？")
        except:
            pass

    # ─── bubble ─────────────────────────────────────────

    def _show_bubble(self, text):
        if self._is_sleeping:
            return
        if self._bubble_label:
            self._bubble_label.close()
        bubble = QLabel(text, self.pet)
        bubble.setStyleSheet("""
            background: #FFFFFF; color: #FF6B9D; font-size: 13px;
            border: 1.5px solid #FFB6C1; border-radius: 12px; padding: 6px 12px;
            font-weight: 500;
        """)
        bubble.adjustSize()
        bubble.move(self.pet.width() + 5, -10)
        bubble.show()
        self._bubble_label = bubble
        QTimer.singleShot(4000, bubble.close)

    def show_bubble(self, text):
        self._show_bubble(text)

    # ─── cleanup ────────────────────────────────────────

    def save_and_cleanup(self):
        self._save_state()
        if self._tray:
            self._tray.hide()
