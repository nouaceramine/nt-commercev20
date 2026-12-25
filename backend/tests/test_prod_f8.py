# -*- coding: utf-8 -*-
"""p652/F8: payroll_mode gate — daily default reads workers; monthly reads employees."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.payroll_mode import payroll_mode, monthly_daily_wages


class TestPayrollMode:
    def test_default_is_daily(self):
        assert payroll_mode(None) == "daily"
        assert payroll_mode({}) == "daily"

    def test_explicit_daily(self):
        assert payroll_mode({"payroll_mode": "daily"}) == "daily"

    def test_monthly_only_when_explicit(self):
        assert payroll_mode({"payroll_mode": "monthly"}) == "monthly"

    def test_garbage_falls_back_to_daily(self):
        # أي قيمة غير معروفة → السلوك القديم (يومي) — fail safe
        assert payroll_mode({"payroll_mode": "weekly"}) == "daily"
        assert payroll_mode({"payroll_mode": 1}) == "daily"


class TestMonthlyDailyWages:
    EMPS = [
        {"id": "e1", "name": "سعيد", "salary": 60000},
        {"id": "e2", "name": "ليلى", "salary": 30000},
    ]

    def test_daily_share_is_salary_over_days(self):
        rows, total = monthly_daily_wages(self.EMPS, 30, 1)
        assert rows[0]["daily_wage"] == 2000  # 60000/30
        assert rows[1]["daily_wage"] == 1000
        assert total == 3000

    def test_days_count_multiplies_amount(self):
        rows, total = monthly_daily_wages(self.EMPS, 30, 3)
        assert rows[0]["amount"] == 6000
        assert total == 9000

    def test_skips_zero_negative_and_poison(self):
        emps = self.EMPS + [
            {"id": "e3", "name": "x", "salary": 0},
            {"id": "e4", "name": "y", "salary": -5},
            {"id": "e5", "name": "z", "salary": float("nan")},
            {"id": "e6", "name": "w", "salary": "نص"},
        ]
        rows, total = monthly_daily_wages(emps, 31, 1)
        assert [r["employee_id"] for r in rows] == ["e1", "e2"]
        assert round(rows[0]["daily_wage"], 2) == round(60000 / 31, 2)

    def test_empty_and_none(self):
        assert monthly_daily_wages([], 30, 1) == ([], 0)
        assert monthly_daily_wages(None, 30, 1) == ([], 0)

    def test_days_in_month_floor(self):
        # days_in_month=0/None → 30 (لا قسمة على صفر)
        rows, _ = monthly_daily_wages([self.EMPS[0]], 0, 1)
        assert rows[0]["daily_wage"] == 2000
