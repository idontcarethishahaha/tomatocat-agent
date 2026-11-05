"""本地提醒：待办拖延、生日/纪念日、节日。

不依赖联网抓取，全部按本地数据计算；推送仍然走 ProactiveEngine 的
send_fn，所以和主动推送共用同一套目标渠道与前端通知。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

try:  # 农历换算可选依赖：缺失时自动退回公历
    from lunar_python import Lunar, LunarYear, Solar
except Exception:  # pragma: no cover - 仅在依赖缺失时触发
    Lunar = None
    LunarYear = None
    Solar = None


CONFIG_FILE = "reminders.json"
MEMO_FILE = "memos.json"

_DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": True,
    "todo": {"enabled": True, "days": 3, "cooldown_days": 2, "max_per_run": 3},
    "festivals": {"enabled": True, "remind_before": [0, 1]},
    "birthdays": [],
    "birthdays_enabled": True,
    "quiet_hours": {"start": 23, "end": 8},
    "last_sent": {},
}

# 固定公历节日（lunar-python 缺失时的兜底，也用于补充库未内置的日期）
_SOLAR_FESTIVALS = {
    (1, 1): "元旦",
    (2, 14): "情人节",
    (3, 8): "妇女节",
    (4, 1): "愚人节",
    (5, 1): "劳动节",
    (5, 4): "青年节",
    (6, 1): "儿童节",
    (7, 1): "建党节",
    (8, 1): "建军节",
    (9, 10): "教师节",
    (10, 1): "国庆节",
    (11, 11): "双十一",
    (12, 24): "平安夜",
    (12, 25): "圣诞节",
}


@dataclass
class Reminder:
    """一条待发送的提醒。prompt 非空时交给模型润色，text 是兜底文案。"""

    key: str
    kind: str
    text: str
    prompt: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _weekday_index(d: date, weekday: int, nth: int) -> bool:
    """d 是否是该月第 nth 个 weekday（0=周一）。"""
    if d.weekday() != weekday:
        return False
    return (d.day - 1) // 7 + 1 == nth


def festival_names(d: date) -> list[str]:
    """当天命中的节日/节气名称，顺序去重。"""
    names: list[str] = []
    if (d.month, d.day) in _SOLAR_FESTIVALS:
        names.append(_SOLAR_FESTIVALS[(d.month, d.day)])
    if Solar is not None:
        try:
            solar = Solar.fromYmd(d.year, d.month, d.day)
            lunar = solar.getLunar()
            names.extend(x for x in solar.getFestivals() if x)
            names.extend(x for x in lunar.getFestivals() if x)
            jieqi = lunar.getJieQi()
            if jieqi:
                names.append(jieqi)
        except Exception:
            pass
    if d.month == 5 and _weekday_index(d, 6, 2):
        names.append("母亲节")
    if d.month == 6 and _weekday_index(d, 6, 3):
        names.append("父亲节")
    if d.month == 11 and _weekday_index(d, 3, 4):
        names.append("感恩节")
    seen: list[str] = []
    for name in names:
        if name not in seen:
            seen.append(name)
    return seen


def _lunar_to_solar(year: int, month: int, day: int, leap: bool) -> date | None:
    if Lunar is None or LunarYear is None:
        return None
    try:
        leap_month = LunarYear.fromYear(year).getLeapMonth()
        lunar_month = -month if (leap and leap_month == month) else month
        solar = Lunar.fromYmd(year, lunar_month, day).getSolar()
        return date(solar.getYear(), solar.getMonth(), solar.getDay())
    except Exception:
        return None


class LocalReminders:
    """读取 workspace 下的 memos.json / reminders.json，算出该提醒的事项。"""

    def __init__(self, workspace: Path, memos_file: str = MEMO_FILE) -> None:
        self.workspace = Path(workspace)
        self.config_path = self.workspace / CONFIG_FILE
        self.memos_path = self.workspace / memos_file
        self._config = self._load()

    # ── 配置读写 ──────────────────────────────────────────

    def _load(self) -> dict[str, Any]:
        data = _read_json(self.config_path, None)
        if not isinstance(data, dict):
            data = {}
        merged = json.loads(json.dumps(_DEFAULT_CONFIG))
        for key, value in data.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key].update(value)
            else:
                merged[key] = value
        merged["birthdays"] = [
            b for b in data.get("birthdays", []) if isinstance(b, dict)
        ]
        merged["last_sent"] = (
            data.get("last_sent") if isinstance(data.get("last_sent"), dict) else {}
        )
        return merged

    def config(self) -> dict[str, Any]:
        return self._config

    def save(self) -> None:
        tmp = self.config_path.with_suffix(".json.tmp")
        try:
            tmp.write_text(
                json.dumps(self._config, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(self.config_path)
        except Exception:
            pass

    def mark_sent(self, reminder: Reminder, today: str) -> None:
        self._config.setdefault("last_sent", {})[reminder.key] = today
        self.save()

    # ── 供前端调用的配置操作 ───────────────────────────────

    def snapshot(self) -> dict[str, Any]:
        """返回给前端展示的精简配置（不含发送记录）。"""
        todo = self._config.get("todo") or {}
        festivals = self._config.get("festivals") or {}
        return {
            "enabled": bool(self._config.get("enabled", True)),
            "todo": {
                "enabled": bool(todo.get("enabled", True)),
                "days": int(todo.get("days", 3) or 3),
            },
            "festivals": {
                "enabled": bool(festivals.get("enabled", True)),
            },
            "birthdays": self._config.get("birthdays") or [],
            "birthdays_enabled": bool(self._config.get("birthdays_enabled", True)),
            "today_festivals": festival_names(date.today()),
        }

    def update_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        if "enabled" in payload:
            self._config["enabled"] = bool(payload.get("enabled"))
        todo = self._config.setdefault("todo", {})
        if "todo_enabled" in payload:
            todo["enabled"] = bool(payload.get("todo_enabled"))
        if "todo_days" in payload:
            try:
                todo["days"] = max(1, min(60, int(payload.get("todo_days"))))
            except (TypeError, ValueError):
                pass
        festivals = self._config.setdefault("festivals", {})
        if "festivals_enabled" in payload:
            festivals["enabled"] = bool(payload.get("festivals_enabled"))
        if "birthdays_enabled" in payload:
            self._config["birthdays_enabled"] = bool(payload.get("birthdays_enabled"))
        self.save()
        return self.snapshot()

    def add_birthday(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        name = str(payload.get("name") or "").strip()[:24]
        if not name:
            return None
        try:
            month = int(payload.get("month"))
            day = int(payload.get("day"))
        except (TypeError, ValueError):
            return None
        if not (1 <= month <= 12 and 1 <= day <= 31):
            return None
        kind = "lunar" if str(payload.get("type")) == "lunar" else "solar"
        entry: dict[str, Any] = {
            "id": uuid4().hex[:8],
            "name": name,
            "type": kind,
            "month": month,
            "day": day,
        }
        year = payload.get("year")
        try:
            year_int = int(year) if year else 0
        except (TypeError, ValueError):
            year_int = 0
        if 1900 <= year_int <= date.today().year:
            entry["year"] = year_int
        if payload.get("leap"):
            entry["leap"] = True
        self._config.setdefault("birthdays", []).append(entry)
        self.save()
        return entry

    def delete_birthday(self, birthday_id: str) -> bool:
        items = self._config.get("birthdays") or []
        kept = [b for b in items if b.get("id") != birthday_id]
        if len(kept) == len(items):
            return False
        self._config["birthdays"] = kept
        self.save()
        return True

    # ── 各类提醒 ──────────────────────────────────────────

    def _in_quiet_hours(self, now: datetime) -> bool:
        quiet = self._config.get("quiet_hours") or {}
        try:
            start = int(quiet.get("start", 23))
            end = int(quiet.get("end", 8))
        except (TypeError, ValueError):
            return False
        hour = now.hour
        if start == end:
            return False
        if start < end:
            return start <= hour < end
        return hour >= start or hour < end

    def _todo_reminders(self, now: datetime) -> list[Reminder]:
        cfg = self._config.get("todo") or {}
        if not cfg.get("enabled", True):
            return []
        try:
            days = max(1, int(cfg.get("days", 3) or 3))
            cooldown = max(0, int(cfg.get("cooldown_days", 2) or 0))
            limit = max(1, int(cfg.get("max_per_run", 3) or 3))
        except (TypeError, ValueError):
            days, cooldown, limit = 3, 2, 3

        memos = _read_json(self.memos_path, [])
        if not isinstance(memos, list):
            return []
        today = now.date()
        last_sent = self._config.get("last_sent") or {}
        overdue: list[tuple[float, dict[str, Any]]] = []
        for memo in memos:
            if not isinstance(memo, dict) or memo.get("done"):
                continue
            text = str(memo.get("text") or "").strip()
            if not text:
                continue
            try:
                created = float(memo.get("created_at") or 0)
            except (TypeError, ValueError):
                created = 0.0
            if created <= 0:
                continue
            age_days = int((now.timestamp() - created) // 86400)
            if age_days < days:
                continue
            key = f"todo:{memo.get('id')}"
            last = last_sent.get(key)
            if isinstance(last, str):
                try:
                    if (today - date.fromisoformat(last)).days < cooldown:
                        continue
                except ValueError:
                    pass
            overdue.append((created, memo))

        overdue.sort(key=lambda item: item[0])
        reminders: list[Reminder] = []
        for created, memo in overdue[:limit]:
            text = str(memo.get("text") or "").strip()
            age_days = int((now.timestamp() - created) // 86400)
            snippet = text if len(text) <= 30 else text[:30] + "…"
            reminders.append(
                Reminder(
                    key=f"todo:{memo.get('id')}",
                    kind="todo",
                    text=(
                        f"「{snippet}」这件事已经放了 {age_days} 天还没做啦喵~"
                        f" (･ω･)? 要不要今天花几分钟把它搞定？"
                    ),
                )
            )
        return reminders

    def _birthday_reminders(self, now: datetime) -> list[Reminder]:
        if not self._config.get("birthdays_enabled", True):
            return []
        today = now.date()
        last_sent = self._config.get("last_sent") or {}
        reminders: list[Reminder] = []
        for entry in self._config.get("birthdays") or []:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            try:
                month = int(entry.get("month"))
                day = int(entry.get("day"))
            except (TypeError, ValueError):
                continue
            if not (1 <= month <= 12 and 1 <= day <= 31):
                continue

            this_year: date | None = None
            if str(entry.get("type") or "solar") == "lunar":
                this_year = _lunar_to_solar(
                    today.year, month, day, bool(entry.get("leap"))
                )
            if this_year is None:
                try:
                    this_year = date(today.year, month, day)
                except ValueError:
                    continue

            try:
                before = [int(x) for x in (entry.get("remind_before") or [0, 1])]
            except (TypeError, ValueError):
                before = [0, 1]
            before = [x for x in before if 0 <= x <= 7] or [0]

            birth_year = entry.get("year")
            age = None
            try:
                if birth_year:
                    age = this_year.year - int(birth_year)
            except (TypeError, ValueError):
                age = None

            for offset in before:
                target = this_year - timedelta(days=offset)
                if target != today:
                    continue
                key = f"birthday:{entry.get('id')}:{offset}:{target.isoformat()}"
                if last_sent.get(key) == today.isoformat():
                    continue
                when = "今天" if offset == 0 else f"还有 {offset} 天就是"
                date_text = f"{this_year.month}月{this_year.day}日"
                if entry.get("type") == "lunar":
                    date_text = f"农历{month}月{day}日（今年是公历 {date_text}）"
                age_text = f"，就满 {age} 岁啦" if age and age > 0 else ""
                prompt = (
                    f"{when}{name}的生日（{date_text}{age_text}）。"
                    "请用番茄猫的口吻写一句温暖可爱的生日祝福，"
                    "可以带颜文字，60 字以内，不要提自己是 AI。"
                )
                reminders.append(
                    Reminder(
                        key=key,
                        kind="birthday",
                        text=f"{when}{name}的生日喵！(=^･ω･^=) 生日快乐呀~",
                        prompt=prompt,
                        meta={"name": name, "offset": offset, "age": age},
                    )
                )
        return reminders

    def _festival_reminders(self, now: datetime) -> list[Reminder]:
        cfg = self._config.get("festivals") or {}
        if not cfg.get("enabled", True):
            return []
        try:
            before = [int(x) for x in (cfg.get("remind_before") or [0])]
        except (TypeError, ValueError):
            before = [0]
        before = [x for x in before if 0 <= x <= 7] or [0]
        today = now.date()
        last_sent = self._config.get("last_sent") or {}
        reminders: list[Reminder] = []
        for offset in sorted(set(before), reverse=True):
            target = today + timedelta(days=offset)
            for name in festival_names(target):
                key = f"festival:{name}:{target.isoformat()}"
                if last_sent.get(key) == today.isoformat():
                    continue
                when = "今天" if offset == 0 else f"再过 {offset} 天"
                reminders.append(
                    Reminder(
                        key=key,
                        kind="festival",
                        text=f"{when}是{name}喵~ 节日快乐！(=^･ω･^=)",
                        prompt=(
                            f"{when}是{name}。"
                            "请用番茄猫的口吻写一句节日祝福，"
                            "30 字以内，可以带颜文字，不要提自己是 AI。"
                        ),
                        meta={"name": name, "offset": offset},
                    )
                )
        return reminders

    # ── 对外入口 ──────────────────────────────────────────

    def collect(self, now: datetime | None = None) -> list[Reminder]:
        """返回本轮需要推送的提醒（已完成去重与免打扰判断）。"""
        if not self._config.get("enabled", True):
            return []
        now = now or datetime.now()
        if self._in_quiet_hours(now):
            return []
        self._prune()
        reminders = (
            self._todo_reminders(now)
            + self._birthday_reminders(now)
            + self._festival_reminders(now)
        )
        return reminders[:4]

    def _prune(self) -> None:
        """清掉 60 天前的发送记录，避免文件无限增长。"""
        last_sent = self._config.get("last_sent") or {}
        cutoff = (date.today() - timedelta(days=60)).isoformat()
        stale = [
            key
            for key, value in last_sent.items()
            if not isinstance(value, str) or value < cutoff
        ]
        for key in stale:
            last_sent.pop(key, None)
        if stale:
            self.save()
