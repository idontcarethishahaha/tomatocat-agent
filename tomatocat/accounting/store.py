"""记账数据层。

一个月的流水是一个文件，面板、聊天工具、月度报告共用同一份数据：

    <workspace>/accounting/
        2026-11.json              当月流水与预算
        categories.json           分类（内置 + 自定义）
        reports/2026-10.md        月度报告

兼容旧版结构：``{"expenses": [...], "income": [...], "budget": 0}``
读取时会自动迁移为统一的 records 列表，写回时使用新结构。
"""

from __future__ import annotations

import json
import math
import re
import threading
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any

EXPENSE = "expense"
INCOME = "income"
TYPES = (EXPENSE, INCOME)

DEFAULT_EXPENSE_CATEGORIES: list[dict[str, str]] = [
    {"name": "餐饮", "icon": "🍚", "color": "#F2A65A"},
    {"name": "交通", "icon": "🚌", "color": "#7FB7E8"},
    {"name": "购物", "icon": "🛍️", "color": "#F08CA0"},
    {"name": "日用", "icon": "🧴", "color": "#9BCF9B"},
    {"name": "娱乐", "icon": "🎮", "color": "#B59BE0"},
    {"name": "学习", "icon": "📚", "color": "#5CB8B2"},
    {"name": "医疗", "icon": "💊", "color": "#E58E8E"},
    {"name": "房租", "icon": "🏠", "color": "#C9A227"},
    {"name": "其他", "icon": "✨", "color": "#B3A188"},
]

DEFAULT_INCOME_CATEGORIES: list[dict[str, str]] = [
    {"name": "工资", "icon": "💰", "color": "#E7B84B"},
    {"name": "红包", "icon": "🧧", "color": "#E2695F"},
    {"name": "兼职", "icon": "💼", "color": "#8FA8C8"},
    {"name": "其他", "icon": "✨", "color": "#B3A188"},
]

FALLBACK_CATEGORY = {"name": "其他", "icon": "✨", "color": "#B3A188"}

_MONTH_FILE_RE = re.compile(r"^(\d{4})-(\d{2})\.json$")
_FALLBACK_NAME = "其他"


class AccountingError(ValueError):
    """面向用户的校验错误，工具层直接把消息回给模型/界面。"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _parse_when(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return datetime.now()


def _fmt_when(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M")


def _month_of(value: Any = None) -> tuple[int, int]:
    moment = _parse_when(value) if value is not None else datetime.now()
    return moment.year, moment.month


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


class AccountingStore:
    """记账数据的读写与统计，桌面面板和插件工具共用同一份实现。"""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.categories_path = self.root / "categories.json"
        self.reports_dir = self.root / "reports"
        self._lock = threading.RLock()

    # ── 路径与读写 ───────────────────────────────────────

    def month_path(self, year: int, month: int) -> Path:
        return self.root / f"{year:04d}-{month:02d}.json"

    def load_month(self, year: int | None = None, month: int | None = None) -> dict[str, Any]:
        if year is None or month is None:
            now = datetime.now()
            year = year or now.year
            month = month or now.month
        raw = _read_json(self.month_path(year, month), None)
        records: list[dict[str, Any]] = []
        budget = 0.0

        if isinstance(raw, dict):
            try:
                budget = max(0.0, float(raw.get("budget") or 0))
            except (TypeError, ValueError):
                budget = 0.0
            if isinstance(raw.get("records"), list):
                for item in raw["records"]:
                    record = self._normalize_record(item)
                    if record is not None:
                        records.append(record)
            else:
                # 旧结构：expenses / income 两段
                for key, kind in (("expenses", EXPENSE), ("income", INCOME)):
                    items = raw.get(key)
                    if isinstance(items, list):
                        for item in items:
                            record = self._normalize_record(item, kind)
                            if record is not None:
                                records.append(record)

        records.sort(key=lambda item: item["date"])
        return {"year": year, "month": month, "records": records, "budget": budget}

    def _save_month(self, data: dict[str, Any]) -> None:
        records = sorted(data.get("records") or [], key=lambda item: item["date"])
        with self._lock:
            _write_json(
                self.month_path(int(data["year"]), int(data["month"])),
                {"records": records, "budget": float(data.get("budget") or 0)},
            )

    @staticmethod
    def _normalize_record(raw: Any, kind: str = EXPENSE) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        try:
            amount = round(float(raw.get("amount")), 2)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(amount) or amount <= 0:
            return None

        record_type = str(raw.get("type") or "").strip()
        if record_type not in TYPES:
            record_type = kind
        category = str(raw.get("category") or "").strip() or _FALLBACK_NAME
        moment = _parse_when(raw.get("date"))
        return {
            "id": str(raw.get("id") or uuid.uuid4().hex[:12]),
            "type": record_type,
            "amount": amount,
            "category": category,
            "note": str(raw.get("note") or "").strip(),
            "date": _fmt_when(moment),
            "created_at": str(raw.get("created_at") or _now()),
        }

    # ── 流水 ─────────────────────────────────────────────

    def add_record(
        self,
        amount: Any,
        category: str,
        note: str = "",
        kind: str = EXPENSE,
        when: Any = None,
    ) -> dict[str, Any]:
        if kind not in TYPES:
            raise AccountingError(f"收支类型必须是 {'/'.join(TYPES)}")
        try:
            value = round(float(str(amount).replace("元", "").strip()), 2)
        except (TypeError, ValueError):
            raise AccountingError(f"金额 {amount!r} 不是数字") from None
        if not math.isfinite(value) or value <= 0:
            raise AccountingError("金额必须大于 0")

        moment = _parse_when(when) if when is not None else datetime.now()
        year, month = moment.year, moment.month
        data = self.load_month(year, month)
        record = {
            "id": uuid.uuid4().hex[:12],
            "type": kind,
            "amount": value,
            "category": (category or "").strip() or _FALLBACK_NAME,
            "note": (note or "").strip(),
            "date": _fmt_when(moment),
            "created_at": _now(),
        }
        data["records"].append(record)
        self._save_month(data)
        return record

    def update_record(
        self,
        record_id: str,
        amount: Any = None,
        category: str | None = None,
        note: str | None = None,
        year: int | None = None,
        month: int | None = None,
    ) -> dict[str, Any] | None:
        year, month = (year, month) if year and month else _month_of()
        data = self.load_month(year, month)
        for record in data["records"]:
            if record["id"] != record_id:
                continue
            if amount is not None:
                try:
                    value = round(float(str(amount).replace("元", "").strip()), 2)
                except (TypeError, ValueError):
                    raise AccountingError(f"金额 {amount!r} 不是数字") from None
                if not math.isfinite(value) or value <= 0:
                    raise AccountingError("金额必须大于 0")
                record["amount"] = value
            if category is not None and category.strip():
                record["category"] = category.strip()
            if note is not None:
                record["note"] = note.strip()
            self._save_month(data)
            return record
        return None

    def delete_record(
        self,
        record_id: str,
        year: int | None = None,
        month: int | None = None,
    ) -> bool:
        year, month = (year, month) if year and month else _month_of()
        data = self.load_month(year, month)
        remaining = [item for item in data["records"] if item["id"] != record_id]
        if len(remaining) == len(data["records"]):
            return False
        data["records"] = remaining
        self._save_month(data)
        return True

    def list_records(
        self,
        year: int | None = None,
        month: int | None = None,
        kind: str = "",
        category: str = "",
    ) -> list[dict[str, Any]]:
        records = self.load_month(year, month)["records"]
        if kind in TYPES:
            records = [item for item in records if item["type"] == kind]
        if category:
            records = [item for item in records if item["category"] == category]
        return records

    # ── 分类 ─────────────────────────────────────────────

    def categories(self, kind: str | None = None) -> Any:
        raw = _read_json(self.categories_path, None)
        data: dict[str, list[dict[str, str]]] = {}
        for key, defaults in (
            (EXPENSE, DEFAULT_EXPENSE_CATEGORIES),
            (INCOME, DEFAULT_INCOME_CATEGORIES),
        ):
            items = raw.get(key) if isinstance(raw, dict) else None
            data[key] = self._normalize_categories(items, defaults)
        if kind in TYPES:
            return data[kind]
        return data

    @staticmethod
    def _normalize_categories(items: Any, defaults: list[dict[str, str]]) -> list[dict[str, str]]:
        if not isinstance(items, list) or not items:
            return [dict(item) for item in defaults]
        result: list[dict[str, str]] = []
        seen: set[str] = set()
        for raw in items:
            if not isinstance(raw, dict):
                continue
            name = str(raw.get("name") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            result.append(
                {
                    "name": name,
                    "icon": str(raw.get("icon") or "✨"),
                    "color": str(raw.get("color") or FALLBACK_CATEGORY["color"]),
                }
            )
        return result or [dict(item) for item in defaults]

    def add_category(
        self,
        name: str,
        kind: str = EXPENSE,
        icon: str = "✨",
        color: str = "",
    ) -> dict[str, str]:
        if kind not in TYPES:
            raise AccountingError(f"收支类型必须是 {'/'.join(TYPES)}")
        name = (name or "").strip()
        if not name:
            raise AccountingError("分类名不能为空")
        data = self.categories()
        if any(item["name"] == name for item in data[kind]):
            raise AccountingError(f"分类「{name}」已存在")
        entry = {
            "name": name,
            "icon": (icon or "✨").strip() or "✨",
            "color": (color or "").strip() or FALLBACK_CATEGORY["color"],
        }
        data[kind].append(entry)
        with self._lock:
            _write_json(self.categories_path, data)
        return entry

    def category_meta(self, name: str, kind: str = EXPENSE) -> dict[str, str]:
        for item in self.categories(kind):
            if item["name"] == name:
                return item
        return {"name": name, "icon": "✨", "color": FALLBACK_CATEGORY["color"]}

    # ── 预算 ─────────────────────────────────────────────

    def set_budget(
        self,
        amount: Any,
        year: int | None = None,
        month: int | None = None,
    ) -> float:
        try:
            value = round(float(str(amount).replace("元", "").strip()), 2)
        except (TypeError, ValueError):
            raise AccountingError(f"预算 {amount!r} 不是数字") from None
        if not math.isfinite(value) or value < 0:
            raise AccountingError("预算不能是负数")
        data = self.load_month(year, month)
        data["budget"] = value
        self._save_month(data)
        return value

    # ── 统计 ─────────────────────────────────────────────

    def months(self) -> list[tuple[int, int]]:
        if not self.root.exists():
            return []
        result: list[tuple[int, int]] = []
        for path in self.root.iterdir():
            match = _MONTH_FILE_RE.match(path.name)
            if match:
                result.append((int(match.group(1)), int(match.group(2))))
        return sorted(result, reverse=True)

    def summary(self, year: int | None = None, month: int | None = None) -> dict[str, Any]:
        data = self.load_month(year, month)
        year, month = data["year"], data["month"]
        records = data["records"]
        expenses = [item for item in records if item["type"] == EXPENSE]
        incomes = [item for item in records if item["type"] == INCOME]

        total_expense = round(sum(item["amount"] for item in expenses), 2)
        total_income = round(sum(item["amount"] for item in incomes), 2)
        budget = float(data["budget"])

        used_pct = round(total_expense / budget * 100, 1) if budget > 0 else None
        by_category = self._group(expenses, total_expense, EXPENSE)
        income_by_category = self._group(incomes, total_income, INCOME)

        per_day: dict[str, float] = {}
        for item in expenses:
            day = item["date"][:10]
            per_day[day] = per_day.get(day, 0.0) + item["amount"]
        max_day = None
        if per_day:
            day, value = max(per_day.items(), key=lambda pair: pair[1])
            max_day = {"date": day, "amount": round(value, 2)}

        return {
            "year": year,
            "month": month,
            "expense": total_expense,
            "income": total_income,
            "balance": round(total_income - total_expense, 2),
            "budget": budget,
            "budget_used_pct": used_pct,
            "over_budget": budget > 0 and total_expense > budget,
            "count": len(records),
            "days": len(per_day) or len({item["date"][:10] for item in records}),
            "max_day": max_day,
            "by_category": by_category,
            "income_by_category": income_by_category,
        }

    def _group(
        self, records: list[dict[str, Any]], total: float, kind: str
    ) -> list[dict[str, Any]]:
        grouped: dict[str, dict[str, Any]] = {}
        for item in records:
            name = item["category"]
            bucket = grouped.setdefault(
                name, {"name": name, "amount": 0.0, "count": 0}
            )
            bucket["amount"] += item["amount"]
            bucket["count"] += 1
        result = []
        for bucket in grouped.values():
            meta = self.category_meta(bucket["name"], kind)
            amount = round(bucket["amount"], 2)
            result.append(
                {
                    "name": bucket["name"],
                    "icon": meta["icon"],
                    "color": meta["color"],
                    "amount": amount,
                    "count": bucket["count"],
                    "pct": round(amount / total * 100, 1) if total > 0 else 0.0,
                }
            )
        result.sort(key=lambda item: item["amount"], reverse=True)
        return result

    def compare(self, year: int, month: int) -> dict[str, Any]:
        prev_year, prev_month = _shift_month(year, month, -1)
        previous = self.summary(prev_year, prev_month)["expense"]
        current = self.summary(year, month)["expense"]
        diff = round(current - previous, 2)
        pct = round(diff / previous * 100, 1) if previous > 0 else None
        return {
            "prev_year": prev_year,
            "prev_month": prev_month,
            "prev_expense": previous,
            "diff": diff,
            "pct": pct,
        }

    # ── 月度报告 ─────────────────────────────────────────

    def report_path(self, year: int, month: int) -> Path:
        return self.reports_dir / f"{year:04d}-{month:02d}.md"

    def has_report(self, year: int, month: int) -> bool:
        return self.report_path(year, month).exists()

    def build_report(self, year: int | None = None, month: int | None = None) -> str:
        if year is None or month is None:
            year, month = _month_of()
        stats = self.summary(year, month)
        diff = self.compare(year, month)
        lines = [f"# {year} 年 {month} 月账单", ""]

        if stats["count"] == 0:
            lines.append("这个月还没有记账记录喵，下个月一起记起来吧 (｡•ᴗ-｡)♡")
            return "\n".join(lines) + "\n"

        lines.extend(
            [
                f"- 总支出：¥{stats['expense']:.2f}",
                f"- 总收入：¥{stats['income']:.2f}",
                f"- 结余：¥{stats['balance']:.2f}",
                f"- 记账：{stats['days']} 天，共 {stats['count']} 笔",
            ]
        )

        if stats["budget"] > 0:
            used = stats["budget_used_pct"] or 0
            lines.append(f"- 预算：¥{stats['budget']:.2f}，已用 {used:.0f}%")

        if stats["by_category"]:
            lines.extend(["", "## 支出分类", ""])
            for item in stats["by_category"][:8]:
                bar = "▰" * max(1, round(item["pct"] / 10)) + "▱" * max(0, 10 - round(item["pct"] / 10))
                lines.append(
                    f"- {item['icon']} {item['name']}  ¥{item['amount']:.2f}"
                    f"（{item['pct']:.0f}%）{bar}"
                )

        if diff["prev_expense"] > 0:
            direction = "多花" if diff["diff"] > 0 else "省下"
            pct = f"，{abs(diff['pct']):.0f}%" if diff["pct"] is not None else ""
            lines.append(
                f"\n环比上月：{direction} ¥{abs(diff['diff']):.2f}{pct}"
            )

        if stats["max_day"]:
            day = stats["max_day"]["date"]
            lines.append(f"花钱最多的一天：{day}，¥{stats['max_day']['amount']:.2f}")

        lines.extend(["", self._cat_comment(stats)])
        return "\n".join(lines) + "\n"

    @staticmethod
    def _cat_comment(stats: dict[str, Any]) -> str:
        if stats["over_budget"]:
            return "猫猫点评：这个月超支啦，下个月要省着点喵 (・_・;)"
        if stats["by_category"]:
            top = stats["by_category"][0]
            if top["pct"] >= 40:
                return f"猫猫点评：{top['icon']} {top['name']}花得最多，注意控制一下喵"
        return "猫猫点评：花得挺均匀，继续保持喵 (≧∇≦)ﾉ"

    def generate_report(self, year: int, month: int, force: bool = False) -> str:
        path = self.report_path(year, month)
        if path.exists() and not force:
            try:
                return path.read_text(encoding="utf-8")
            except OSError:
                pass
        text = self.build_report(year, month)
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return text

    def pending_report(self, today: date | None = None) -> tuple[int, int, str] | None:
        """启动时调用：上月有流水但还没生成报告时补生成。"""
        current = today or date.today()
        year, month = _shift_month(current.year, current.month, -1)
        if self.summary(year, month)["count"] == 0:
            return None
        if self.has_report(year, month):
            return None
        return year, month, self.generate_report(year, month)
