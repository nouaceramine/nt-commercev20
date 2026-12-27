# -*- coding: utf-8 -*-
"""p668: pure regression tests for date windows and employee-meal deductions."""
from datetime import datetime, timezone

import pytest

from routes.stats_routes import report_date_bounds, _local_day_key
from routes.production_routes import StaffMealCreate, _meal_deduction_amount


def test_report_date_bounds_today_local_algeria():
    start, end, sk, ek = report_date_bounds("2026-12-27", "2026-12-27", 30)
    assert (sk, ek) == ("2026-12-27", "2026-12-27")
    # Africa/Algiers is UTC+1: local midnight is 23:00 UTC on previous date.
    assert start == datetime(2026, 12, 26, 23, 0, tzinfo=timezone.utc)
    assert end == datetime(2026, 12, 27, 23, 0, tzinfo=timezone.utc)


def test_report_date_bounds_custom_multi_day_inclusive():
    _, _, sk, ek = report_date_bounds("2026-12-01", "2026-12-31", 30)
    assert (sk, ek) == ("2026-12-01", "2026-12-31")


@pytest.mark.parametrize("args", [
    ("2026-12-28", "2026-12-27", 30),
    ("2026/12/01", "2026-12-02", 30),
    ("garbage", "2026-12-02", 30),
])
def test_report_date_bounds_invalid(args):
    with pytest.raises(ValueError):
        report_date_bounds(*args)


def test_local_day_key_handles_iso_and_datetime():
    assert _local_day_key("2026-12-26T23:30:00+00:00") == "2026-12-27"
    assert _local_day_key("bad-date") == ""


def test_staff_meal_schema_accepts_worker_and_rejects_bad_qty():
    m = StaffMealCreate(product_id="p1", quantity=2, worker_id="w1")
    assert m.worker_id == "w1"
    with pytest.raises(Exception):
        StaffMealCreate(product_id="p1", quantity=0, worker_id="w1")


def test_meal_deduction_amount_and_walls():
    assert _meal_deduction_amount(350, 2) == 700.0
    assert _meal_deduction_amount(33.33, 3) == 99.99
    for bad in ((0, 1), (-5, 1), (float("nan"), 1), (float("inf"), 1)):
        with pytest.raises(ValueError):
            _meal_deduction_amount(*bad)
