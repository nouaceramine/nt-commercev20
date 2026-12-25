# -*- coding: utf-8 -*-
"""p656/F5: expense accrual — due-date math + accrued doc builder."""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.expense_accrual import (
    build_accrued_doc, next_recurring_due, parse_expense_date)

D = lambda y, m, d: datetime(y, m, d, tzinfo=timezone.utc)


class TestNextDue:
    def test_monthly_same_day(self):
        assert next_recurring_due(D(2026, 1, 15), "monthly") == D(2026, 2, 15)

    def test_monthly_year_rollover(self):
        assert next_recurring_due(D(2026, 12, 10), "monthly") == D(2027, 1, 10)

    def test_monthly_31_falls_to_28(self):
        # 31 جانفي → فيفري بلا 31 → يسقط على 28
        assert next_recurring_due(D(2026, 1, 31), "monthly").day == 28

    def test_weekly_plus_7(self):
        assert next_recurring_due(D(2026, 3, 1), "weekly") == D(2026, 3, 8)

    def test_quarterly_plus_90(self):
        assert next_recurring_due(D(2026, 1, 1), "quarterly") == D(2026, 4, 1)

    def test_yearly(self):
        assert next_recurring_due(D(2026, 6, 1), "yearly") == D(2027, 6, 1)

    def test_unknown_period_30_days(self):
        assert next_recurring_due(D(2026, 1, 1), "weird") == D(2026, 1, 31)


class TestParseDate:
    def test_iso_with_z(self):
        assert parse_expense_date("2026-01-15T10:00:00Z") == D(2026, 1, 15).replace(hour=10)

    def test_plain_date(self):
        assert parse_expense_date("2026-01-15") == D(2026, 1, 15)

    def test_garbage_falls_back(self):
        fb = D(2026, 5, 5)
        assert parse_expense_date("garbage", fallback=fb) == fb


class TestBuildAccruedDoc:
    TPL = {"id": "t1", "title": "إيجار", "category": "إيجار",
           "amount": 30000, "payment_method": "cash", "currency": "DZD",
           "notes": "شهري"}

    def test_builds_child(self):
        doc = build_accrued_doc(self.TPL, D(2026, 2, 1), "new1", "CH-1", D(2026, 1, 20))
        assert doc["accrued_from"] == "t1"
        assert doc["accrue_period"] == D(2026, 2, 1).isoformat()
        assert doc["recurring"] is False
        assert doc["auto_accrued"] is True
        assert doc["amount"] == 30000
        assert doc["expense_number"] == "CH-1"

    def test_rejects_usd_template(self):
        tpl = dict(self.TPL, currency="USD")
        assert build_accrued_doc(tpl, D(2026, 2, 1), "x", "c", D(2026, 1, 1)) is None

    def test_rejects_bad_amount(self):
        for bad in (0, -5, float("nan"), float("inf"), "نص", None):
            tpl = dict(self.TPL, amount=bad)
            assert build_accrued_doc(tpl, D(2026, 2, 1), "x", "c", D(2026, 1, 1)) is None
