import asyncio
import json
from datetime import date
from types import SimpleNamespace

import pytest

from tomatocat.accounting import EXPENSE, INCOME, AccountingError, AccountingStore


def _store(tmp_path):
    return AccountingStore(tmp_path / "accounting")


def test_add_records_and_summary(tmp_path):
    store = _store(tmp_path)
    store.add_record("25.5", "餐饮", "午饭", EXPENSE)
    store.add_record(100, "红包", kind=INCOME)

    stats = store.summary()

    assert stats["expense"] == 25.5
    assert stats["income"] == 100
    assert stats["balance"] == 74.5
    assert stats["count"] == 2
    assert stats["by_category"][0]["name"] == "餐饮"


def test_legacy_month_file_is_migrated(tmp_path):
    base = tmp_path / "accounting"
    base.mkdir(parents=True)
    (base / "2026-10.json").write_text(
        json.dumps(
            {
                "expenses": [
                    {"id": 1, "amount": 12.5, "category": "餐饮", "note": "面", "date": "2026-10-02 12:00:00"}
                ],
                "income": [
                    {"id": 1, "amount": 100, "category": "红包", "date": "2026-10-01 09:00:00"}
                ],
                "budget": 200,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    store = AccountingStore(base)
    data = store.load_month(2026, 10)

    assert len(data["records"]) == 2
    assert data["budget"] == 200
    assert {item["type"] for item in data["records"]} == {EXPENSE, INCOME}
    assert store.summary(2026, 10)["expense"] == 12.5


def test_update_and_delete_record(tmp_path):
    store = _store(tmp_path)
    record = store.add_record(30, "餐饮")

    updated = store.update_record(record["id"], amount=35, note="加了个蛋")
    assert updated["amount"] == 35
    assert updated["note"] == "加了个蛋"

    assert store.delete_record(record["id"]) is True
    assert store.delete_record(record["id"]) is False
    assert store.summary()["count"] == 0


def test_category_breakdown_percentages(tmp_path):
    store = _store(tmp_path)
    store.add_record(75, "餐饮")
    store.add_record(25, "交通")

    stats = store.summary()
    by_name = {item["name"]: item for item in stats["by_category"]}

    assert by_name["餐饮"]["pct"] == 75.0
    assert by_name["交通"]["pct"] == 25.0
    assert by_name["餐饮"]["icon"] == "🍚"


def test_custom_category_and_duplicate(tmp_path):
    store = _store(tmp_path)
    store.add_category("奶茶", EXPENSE, "🧋")

    names = [item["name"] for item in store.categories(EXPENSE)]
    assert "奶茶" in names

    with pytest.raises(AccountingError, match="已存在"):
        store.add_category("奶茶", EXPENSE)

    record = store.add_record(15, "奶茶")
    assert store.category_meta(record["category"])["icon"] == "🧋"


def test_budget_and_over_budget(tmp_path):
    store = _store(tmp_path)
    store.set_budget(100)
    store.add_record(120, "购物")

    stats = store.summary()
    assert stats["budget"] == 100
    assert stats["over_budget"] is True
    assert stats["budget_used_pct"] == 120.0


def test_invalid_amount_rejected(tmp_path):
    store = _store(tmp_path)
    with pytest.raises(AccountingError):
        store.add_record("abc", "餐饮")
    with pytest.raises(AccountingError):
        store.add_record(0, "餐饮")
    with pytest.raises(AccountingError):
        store.set_budget(-1)


def test_records_go_to_the_month_of_their_date(tmp_path):
    store = _store(tmp_path)
    store.add_record(10, "餐饮", when="2026-09-15 10:00")
    store.add_record(20, "餐饮", when="2026-10-01 10:00")

    assert (tmp_path / "accounting" / "2026-09.json").exists()
    assert (tmp_path / "accounting" / "2026-10.json").exists()
    assert store.summary(2026, 9)["expense"] == 10
    assert store.summary(2026, 10)["expense"] == 20


def test_monthly_report_and_pending(tmp_path):
    store = _store(tmp_path)
    store.add_record(60, "餐饮", "火锅", when="2026-10-03 19:00")
    store.add_record(40, "交通", when="2026-10-04 08:00")
    store.set_budget(200, 2026, 10)

    text = store.generate_report(2026, 10)

    assert "2026 年 10 月账单" in text
    assert "餐饮" in text
    assert "预算" in text
    assert store.has_report(2026, 10) is True

    # 已有报告时 pending 不再重复生成
    assert store.pending_report(date(2026, 11, 2)) is None

    store2 = _store(tmp_path / "fresh")
    store2.add_record(10, "餐饮", when="2026-10-01 09:00")
    pending = store2.pending_report(date(2026, 11, 2))
    assert pending is not None
    assert pending[:2] == (2026, 10)


def test_pending_report_skips_empty_month(tmp_path):
    store = _store(tmp_path)

    assert store.pending_report(date(2026, 12, 1)) is None


def test_plugin_tools_share_store(tmp_path):
    from plugins.accounting.plugin import AccountingPlugin

    plugin = AccountingPlugin()
    plugin.context = SimpleNamespace(workspace=tmp_path)

    message = asyncio.run(plugin.record_expense(None, "25", "餐饮", "午饭"))
    assert "已记录支出" in message

    assert asyncio.run(plugin.set_budget(None, "100")).startswith("已设置本月预算")

    summary = asyncio.run(plugin.get_finance_summary(None, "month"))
    assert "支出" in summary and "预算剩余" in summary

    breakdown = asyncio.run(plugin.get_category_breakdown(None, "month", "expense"))
    assert "餐饮" in breakdown

    bad = asyncio.run(plugin.record_expense(None, "abc", "餐饮"))
    assert "不是数字" in bad

    store = AccountingStore(tmp_path / "accounting")
    assert store.summary()["expense"] == 25
