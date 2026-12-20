"""双时间尺度好感度模型。

- 短期：mood（心情），反应快、回落快，只影响当下语气
- 长期：relationship（关系值），由事件驱动缓慢累积，带收益递减与指数衰减

设计要点：
1. 收益递减：同一天内累积得越多，单次事件的实际增量越小
2. 每日上限：防止刷分（刷五子棋、狂点番茄钟）
3. 指数衰减：长期不互动时关系值与心情都会回落，但衰减很慢
4. 记忆耦合：关系值可作为一个权重因子参与记忆召回排序

状态持久化到 workspace/affection.json。
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

# ── 可调参数 ──────────────────────────────────────────────

DAILY_GAIN_CAP = 12.0          # 每日关系值增益上限
DIMINISH_K = 0.6               # 收益递减强度
DIMINISH_UNIT = 6.0            # 递减参考基准
MOOD_GAIN_PER_POINT = 2.0      # 每点关系增益同步到心情的倍数

RELATIONSHIP_DECAY_PER_DAY = 0.008   # 关系值每日衰减系数（半衰期约 87 天）
MOOD_DECAY_PER_DAY = 0.35            # 心情每日回归系数
MOOD_BASELINE = 50.0

# 记忆召回权重区间：[0.85, 1.15]
MEMORY_WEIGHT_MIN = 0.85
MEMORY_WEIGHT_SPAN = 0.30

# 关系阶段：(下限, 名称)
STAGES: tuple[tuple[float, str], ...] = (
    (95.0, "心灵相通"),
    (80.0, "默契"),
    (60.0, "熟络"),
    (40.0, "亲近"),
    (20.0, "眼熟"),
    (0.0, "陌生"),
)


@dataclass
class AffectionState:
    relationship: float = 0.0
    mood: float = 70.0
    last_ts: float = 0.0
    day: str = ""
    daily_gain: float = 0.0
    daily_events: int = 0
    total_events: int = 0
    streak_days: int = 0


@dataclass
class AffectionDelta:
    """一次事件的结算结果，供 UI 展示。"""

    gain: float
    relationship: float
    mood: float
    stage: str
    capped: bool = False
    reason: str = ""


@dataclass
class AffectionModel:
    path: Path
    state: AffectionState = field(default_factory=AffectionState)
    loaded_existing: bool = False
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    # ── 构造与持久化 ──────────────────────────────────────

    @classmethod
    def open(cls, path: str | Path) -> "AffectionModel":
        model = cls(path=Path(path))
        model.reload()
        return model

    def reload(self) -> None:
        with self._lock:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.state = AffectionState()
                self.loaded_existing = False
                return
            self.state = AffectionState(
                relationship=_clamp(float(raw.get("relationship", 0.0))),
                mood=_clamp(float(raw.get("mood", 70.0))),
                last_ts=float(raw.get("last_ts") or 0.0),
                day=str(raw.get("day") or ""),
                daily_gain=float(raw.get("daily_gain") or 0.0),
                daily_events=int(raw.get("daily_events") or 0),
                total_events=int(raw.get("total_events") or 0),
                streak_days=int(raw.get("streak_days") or 0),
            )
            self.loaded_existing = True

    def seed(self, *, relationship: float | None = None, mood: float | None = None) -> None:
        """首次启用时用旧字段（config 里的 bond / mood）初始化。"""
        with self._lock:
            if relationship is not None:
                self.state.relationship = _clamp(float(relationship))
            if mood is not None:
                self.state.mood = _clamp(float(mood))
            self.save()

    def save(self) -> None:
        with self._lock:
            payload = asdict(self.state)
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".json.tmp")
                tmp.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                tmp.replace(self.path)
            except OSError:
                # 状态落盘失败不应影响主流程
                pass

    # ── 读属性 ────────────────────────────────────────────

    @property
    def relationship(self) -> float:
        return self.state.relationship

    @property
    def mood(self) -> float:
        return self.state.mood

    @property
    def stage(self) -> str:
        return stage_of(self.state.relationship)

    @property
    def memory_weight(self) -> float:
        """记忆召回权重：关系越近，共同记忆越容易被想起。"""
        return MEMORY_WEIGHT_MIN + MEMORY_WEIGHT_SPAN * (self.state.relationship / 100.0)

    def build_prompt_block(self) -> str:
        """生成注入系统提示词的简短关系状态，用于调节语气。"""
        stage = self.stage
        mood = self.state.mood
        if mood >= 75:
            mood_text = "很好"
        elif mood >= 55:
            mood_text = "还不错"
        elif mood >= 35:
            mood_text = "有点低落"
        else:
            mood_text = "不太好"
        return (
            "## 当前关系状态\n"
            f"- 关系阶段：{stage}\n"
            f"- 当前心情：{mood_text}\n"
            "据此调整语气：关系越亲近越自然随意；心情低落时少一点热情，"
            "多一点安静陪伴。不要主动报出数值。"
        )

    # ── 主逻辑 ────────────────────────────────────────────

    def apply_event(
        self,
        base_gain: float = 1.0,
        *,
        kind: str = "interaction",
        now: float | None = None,
    ) -> AffectionDelta:
        """结算一次正向事件。

        base_gain 是事件的名义收益（如赢一局 3 点），实际增量还会被
        收益递减与每日上限压缩。
        """
        now = time.time() if now is None else now
        with self._lock:
            self.decay(now)
            self._roll_day(now)

            base = max(0.0, float(base_gain))
            remaining = max(0.0, DAILY_GAIN_CAP - self.state.daily_gain)
            damp = 1.0 / (1.0 + DIMINISH_K * self.state.daily_gain / DIMINISH_UNIT)
            gain = min(base * damp, remaining)

            capped = gain < base * damp - 1e-9
            self.state.relationship = _clamp(self.state.relationship + gain)
            self.state.daily_gain += gain
            self.state.daily_events += 1
            self.state.total_events += 1
            # 心情是短期量，反应比关系值快，且不受每日上限约束
            self.state.mood = _clamp(
                self.state.mood + base * MOOD_GAIN_PER_POINT, upper=100.0
            )
            self.state.last_ts = now
            self.save()

            return AffectionDelta(
                gain=round(gain, 3),
                relationship=round(self.state.relationship, 2),
                mood=round(self.state.mood, 2),
                stage=self.stage,
                capped=capped,
                reason=kind,
            )

    def apply_mood(self, delta: float, *, now: float | None = None) -> float:
        """只调整短期心情，不影响长期关系值。"""
        now = time.time() if now is None else now
        with self._lock:
            self.state.mood = _clamp(self.state.mood + float(delta))
            self.state.last_ts = now
            self.save()
            return self.state.mood

    def decay(self, now: float | None = None) -> None:
        """按未互动天数做指数衰减（不足一天不衰减，余数保留）。"""
        now = time.time() if now is None else now
        if self.state.last_ts <= 0:
            self.state.last_ts = now
            return
        idle_days = (now - self.state.last_ts) / 86400.0
        if idle_days < 1:
            return
        days = int(idle_days)
        self.state.relationship = _clamp(
            self.state.relationship * math.exp(-RELATIONSHIP_DECAY_PER_DAY * days)
        )
        self.state.mood = _clamp(
            MOOD_BASELINE
            + (self.state.mood - MOOD_BASELINE) * math.exp(-MOOD_DECAY_PER_DAY * days)
        )
        self.state.last_ts += days * 86400.0

    # ── 内部 ──────────────────────────────────────────────

    def _roll_day(self, now: float) -> None:
        today = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        if self.state.day == today:
            return
        if self.state.day:
            try:
                prev = datetime.strptime(self.state.day, "%Y-%m-%d").date()
            except ValueError:
                prev = None
            if prev is not None and prev == (
                datetime.fromtimestamp(now).date() - timedelta(days=1)
            ):
                self.state.streak_days += 1
            else:
                self.state.streak_days = 1
        else:
            self.state.streak_days = 1
        self.state.day = today
        self.state.daily_gain = 0.0
        self.state.daily_events = 0


def stage_of(relationship: float) -> str:
    value = _clamp(float(relationship))
    for threshold, name in STAGES:
        if value >= threshold:
            return name
    return STAGES[-1][1]


def _clamp(value: float, *, upper: float = 100.0) -> float:
    return max(0.0, min(upper, value))


# ── 进程级默认实例（供记忆检索等模块读取）──────────────

_default: AffectionModel | None = None
_default_lock = threading.Lock()


def configure(path: str | Path) -> AffectionModel:
    """显式指定状态文件位置，桌面端与服务端启动时各调用一次。"""
    global _default
    with _default_lock:
        _default = AffectionModel.open(path)
        return _default


def get_default() -> AffectionModel:
    global _default
    with _default_lock:
        if _default is None:
            _default = AffectionModel.open(_default_path())
        return _default


def relationship_now() -> float:
    """当前关系值（0-100）。读取失败时返回 0，不影响主流程。"""
    try:
        return get_default().relationship
    except Exception:
        return 0.0


def memory_weight_now() -> float:
    try:
        return get_default().memory_weight
    except Exception:
        return 1.0


def _default_path() -> Path:
    workspace = os.environ.get("TOMATOCAT_WORKSPACE", "").strip()
    base = Path(workspace) if workspace else Path.cwd()
    return base / "affection.json"
