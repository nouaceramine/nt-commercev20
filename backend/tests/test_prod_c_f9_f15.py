# -*- coding: utf-8 -*-
"""p657/F9 + p662/F15: reports analytics — pure math + bounds."""
import os
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from routes.reports_analytics_routes import (
    _block, _pct_delta, month_bounds, prev_month)


class TestMonthBounds:
    def test_mid_year(self):
        s, e = month_bounds("2026-06")
        assert s.tzinfo == timezone.utc and s < e
        assert (e - s).days == 30

    def test_december_rolls_year(self):
        s, e = month_bounds("2026-12")
        assert (e - s).days == 31

    def test_february(self):
        s, e = month_bounds("2026-02")
        assert (e - s).days == 28

    @pytest.mark.parametrize("bad", ["2026-13", "2026-00", "2026-1",
                                     "26-06", "2026/06", "2026-6x", "999-01"])
    def test_rejects_bad(self, bad):
        with pytest.raises((ValueError, IndexError)):
            month_bounds(bad)


class TestPrevMonth:
    def test_january_rolls(self):
        assert prev_month("2026-01") == "2025-12"

    def test_regular(self):
        assert prev_month("2026-10") == "2026-09"

    def test_march(self):
        assert prev_month("2026-03") == "2026-02"


class TestPctDelta:
    def test_growth(self):
        assert _pct_delta(110, 100) == 10.0

    def test_decline(self):
        assert _pct_delta(90, 100) == -10.0

    def test_zero_base(self):
        assert _pct_delta(50, 0) is None

    def test_nan_safe(self):
        assert _pct_delta(float("nan"), 100) == -100.0  # NaN→0 تعقيمًا


class TestBlock:
    def test_full(self):
        b = _block(revenue=10000, cogs=3000, labor=2000, expenses=1500)
        assert b["prime_cost"] == 5000
        assert b["prime_cost_pct"] == 50.0
        assert b["cogs_pct"] == 30.0
        assert b["fixed_costs"] == 3500
        # break-even = 3500 / (1 - 0.3) = 5000
        assert b["break_even_revenue"] == 5000.0
        assert b["net"] == 3500.0

    def test_zero_revenue_no_ratios(self):
        b = _block(0, 500, 100, 100)
        assert b["prime_cost_pct"] is None
        assert b["cogs_pct"] is None
        assert b["break_even_revenue"] is None
        assert b["net"] == -700.0

    def test_cogs_exceeds_revenue_no_breakeven(self):
        b = _block(1000, 1200, 100, 100)
        assert b["break_even_revenue"] is None  # cm_ratio سالب

    def test_nan_inputs_sanitized(self):
        b = _block(float("nan"), float("inf"), float("nan"), float("nan"))
        assert b["revenue"] == 0.0 and b["cogs"] == 0.0
        assert b["labor"] == 0.0 and b["expenses"] == 0.0
