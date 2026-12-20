"""记账插件 - 番茄猫记账助手

所有工具都走 tomatocat.accounting.AccountingStore，
和桌面记账面板共用同一份工作区数据。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from tomatocat.accounting import EXPENSE, INCOME, AccountingError, AccountingStore
from tomatocat.plugins import Plugin, tool


def _money(value: float) -> str:
    return f"¥{value:.2f}"


class AccountingPlugin(Plugin):
    name = "accounting"
    desc = "番茄猫记账助手"

    def _store(self) -> AccountingStore:
        base = self.context.workspace if self.context and self.context.workspace else Path.cwd()
        return AccountingStore(Path(base) / "accounting")

    @tool(name="record_expense", description="记录一笔支出")
    async def record_expense(
        self,
        event: object,
        amount: str,
        category: str,
        note: str = "",
    ) -> str:
        """
        记录一笔支出

        Args:
            amount: 金额
            category: 支出类别（餐饮、交通、购物等）
            note: 备注
        """
        store = self._store()
        try:
            record = store.add_record(amount, category, note, EXPENSE)
        except AccountingError as exc:
            return f"喵？{exc} (=｀ω´=)"

        stats = store.summary()
        msg = f"已记录支出：{record['category']} {_money(record['amount'])}\n"
        msg += f"本月总支出：{_money(stats['expense'])}"
        if stats["budget"] > 0:
            remaining = stats["budget"] - stats["expense"]
            if remaining >= 0:
                msg += f"\n预算剩余：{_money(remaining)} (≧∇≦)ﾉ"
            else:
                msg += f"\n已超支：{_money(abs(remaining))} (・_・;)"
        return msg

    @tool(name="record_income", description="记录一笔收入")
    async def record_income(
        self,
        event: object,
        amount: str,
        category: str = "其他",
        note: str = "",
    ) -> str:
        """
        记录一笔收入

        Args:
            amount: 金额
            category: 收入类别（工资、奖金、红包等）
            note: 备注
        """
        store = self._store()
        try:
            record = store.add_record(amount, category, note, INCOME)
        except AccountingError as exc:
            return f"喵？{exc} (=｀ω´=)"

        stats = store.summary()
        return (
            f"已记录收入：{record['category']} {_money(record['amount'])}\n"
            f"本月总收入：{_money(stats['income'])} (≧∇≦)ﾉ"
        )

    @tool(name="get_finance_summary", description="获取收支统计")
    async def get_finance_summary(
        self,
        event: object,
        period: str = "month",
    ) -> str:
        """
        获取收支统计

        Args:
            period: 统计周期（today/month）
        """
        store = self._store()
        if period == "today":
            today = datetime.now().strftime("%Y-%m-%d")
            records = [
                item
                for item in store.list_records()
                if item["date"].startswith(today)
            ]
            expenses = [item for item in records if item["type"] == EXPENSE]
            incomes = [item for item in records if item["type"] == INCOME]
            total_expense = sum(item["amount"] for item in expenses)
            total_income = sum(item["amount"] for item in incomes)

            msg = "📊 今日收支\n"
            msg += f"支出：{_money(total_expense)}\n"
            msg += f"收入：{_money(total_income)}\n"
            msg += f"结余：{_money(total_income - total_expense)}"
            if expenses:
                msg += "\n\n支出明细："
                for item in expenses[:5]:
                    msg += f"\n  {item['category']}: {_money(item['amount'])}"
            return msg

        stats = store.summary()
        msg = f"📊 {stats['month']}月收支\n"
        msg += f"支出：{_money(stats['expense'])}\n"
        msg += f"收入：{_money(stats['income'])}\n"
        msg += f"结余：{_money(stats['balance'])}"
        if stats["budget"] > 0:
            remaining = stats["budget"] - stats["expense"]
            if remaining >= 0:
                msg += f"\n预算剩余：{_money(remaining)} (≧∇≦)ﾉ"
            else:
                msg += f"\n已超支：{_money(abs(remaining))} (・_・;)"
        return msg

    @tool(name="get_category_breakdown", description="按分类统计收支")
    async def get_category_breakdown(
        self,
        event: object,
        period: str = "month",
        type: str = "expense",
    ) -> str:
        """
        按分类统计收支

        Args:
            period: 统计周期（today/month）
            type: 统计类型（expense/income/both）
        """
        store = self._store()
        if period == "today":
            today = datetime.now().strftime("%Y-%m-%d")
            records = [
                item
                for item in store.list_records()
                if item["date"].startswith(today)
            ]
            title = "📊 今日分类统计"
            expense_total = sum(item["amount"] for item in records if item["type"] == EXPENSE)
            income_total = sum(item["amount"] for item in records if item["type"] == INCOME)
        else:
            stats = store.summary()
            records = store.list_records()
            title = f"📊 {stats['month']}月分类统计"
            expense_total = stats["expense"]
            income_total = stats["income"]

        def _lines(kind: str, total: float, label: str) -> list[str]:
            grouped: dict[str, float] = {}
            for item in records:
                if item["type"] != kind:
                    continue
                grouped[item["category"]] = grouped.get(item["category"], 0) + item["amount"]
            if not grouped:
                return []
            lines = [f"\n{label}（共 {_money(total)}）"]
            for name, amount in sorted(grouped.items(), key=lambda pair: pair[1], reverse=True):
                pct = amount / total * 100 if total > 0 else 0
                bar = "█" * int(pct / 10)
                lines.append(f"  {name}: {_money(amount)} ({pct:.0f}%) {bar}")
            return lines

        msg = title
        if type in ("expense", "both"):
            msg += "\n".join(_lines(EXPENSE, expense_total, "💰 支出"))
        if type in ("income", "both"):
            msg += "\n".join(_lines(INCOME, income_total, "💵 收入"))
        return msg

    @tool(name="set_budget", description="设置月度预算")
    async def set_budget(
        self,
        event: object,
        amount: str,
    ) -> str:
        """
        设置本月预算

        Args:
            amount: 预算金额
        """
        try:
            value = self._store().set_budget(amount)
        except AccountingError as exc:
            return f"喵？{exc} (=｀ω´=)"
        return f"已设置本月预算：{_money(value)} 要省着花哦 (｡•ᴗ-｡)♡"

    @tool(name="get_monthly_report", description="生成或读取月度账单报告")
    async def get_monthly_report(
        self,
        event: object,
        month: str = "",
    ) -> str:
        """
        生成或读取月度账单报告

        Args:
            month: 月份，格式 YYYY-MM；留空表示上个月
        """
        store = self._store()
        now = datetime.now()
        if month.strip():
            try:
                parsed = datetime.strptime(month.strip(), "%Y-%m")
            except ValueError:
                return "喵？月份格式要写成 2026-10 这样 (=｀ω´=)"
            year, month_no = parsed.year, parsed.month
        else:
            index = now.year * 12 + (now.month - 1) - 1
            year, month_no = index // 12, index % 12 + 1

        if not store.has_report(year, month_no) and store.summary(year, month_no)["count"] == 0:
            return f"{year} 年 {month_no} 月还没有记账记录喵，先记几笔吧 (｡•ᴗ-｡)♡"
        return store.generate_report(year, month_no)
