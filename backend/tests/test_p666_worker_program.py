# -*- coding: utf-8 -*-
"""p666: برنامج العمال — أجر بفترة (يومي/أسبوعي/شهري)، دوام، رصيد نقي.

اختبارات المنطق النقي فقط (عقد المشروع): تُستورد الدوال من وحدة المسار
وتُختبر بلا قاعدة بيانات ولا HTTP.
"""
import math

import pytest

from routes.restaurant_routes import (
    WAGE_PERIOD_DIVISORS,
    clean_hhmm,
    clean_work_days,
    compute_worker_fin,
    effective_daily_wage,
)


# ---------- effective_daily_wage ----------

def test_daily_period_is_identity():
    assert effective_daily_wage(750, "daily") == 750


def test_weekly_divides_by_six_workdays():
    assert effective_daily_wage(6000, "weekly") == 1000


def test_monthly_divides_by_thirty():
    assert effective_daily_wage(30000, "monthly") == 1000


def test_monthly_rounds_to_two_decimals():
    # 1000/30 = 33.333… → 33.33 (فلسان كحد أقصى — لا كسور أطول)
    assert effective_daily_wage(1000, "monthly") == 33.33


def test_default_period_is_daily():
    assert effective_daily_wage(500) == 500


def test_unknown_period_rejected():
    with pytest.raises(ValueError):
        effective_daily_wage(1000, "hourly")


@pytest.mark.parametrize("bad", [0, -5, -0.01])
def test_non_positive_amount_rejected(bad):
    with pytest.raises(ValueError):
        effective_daily_wage(bad, "daily")


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), "x", None])
def test_poisoned_amount_rejected(bad):
    with pytest.raises(ValueError):
        effective_daily_wage(bad, "daily")


def test_above_ceiling_rejected():
    with pytest.raises(ValueError):
        effective_daily_wage(1e12 + 1, "daily")


def test_divisors_contract():
    # العقد المعلن: أسبوع=6 أيام عمل، شهر=30 يومًا — تغييره قرار مالك
    assert WAGE_PERIOD_DIVISORS == {"daily": 1, "weekly": 6, "monthly": 30}


# ---------- clean_hhmm ----------

@pytest.mark.parametrize("ok", ["08:00", "23:59", "00:00", "14:30"])
def test_hhmm_valid(ok):
    assert clean_hhmm(ok) == ok


@pytest.mark.parametrize("empty", [None, "", "   "])
def test_hhmm_empty_passes(empty):
    assert clean_hhmm(empty) == ""


@pytest.mark.parametrize("bad", ["8:00", "24:00", "12:60", "صباحا", "12-30", "12345"])
def test_hhmm_invalid_rejected(bad):
    with pytest.raises(ValueError):
        clean_hhmm(bad)


# ---------- clean_work_days ----------

def test_work_days_none_becomes_empty():
    assert clean_work_days(None) == []


def test_work_days_deduped_and_sorted():
    assert clean_work_days([6, 0, 0, 3]) == [0, 3, 6]


@pytest.mark.parametrize("bad", [[7], [-1], ["1"], [0, 8]])
def test_work_days_out_of_range_rejected(bad):
    with pytest.raises(ValueError):
        clean_work_days(bad)


# ---------- compute_worker_fin ----------

def test_fin_balance_math():
    fin = compute_worker_fin(["2026-12-01", "2026-12-02"], 750,
                             [500], [200])
    assert fin == {
        "present_days": 2,
        "wages_accrued": 1500,
        "advances_total": 500,
        "payouts_total": 200,
        "balance": 800,
    }


def test_fin_duplicate_dates_counted_once():
    # عقيدة p637-005: سباق upsert لا يضاعف الاستحقاق
    fin = compute_worker_fin(["2026-12-01", "2026-12-01", "2026-12-02"], 750,
                             [], [])
    assert fin["present_days"] == 2
    assert fin["wages_accrued"] == 1500


def test_fin_non_string_dates_ignored():
    fin = compute_worker_fin([None, 5, "2026-12-01"], 750, [], [])
    assert fin["present_days"] == 1


def test_fin_poisoned_amounts_sanitized():
    fin = compute_worker_fin(["2026-12-01"], float("nan"),
                             [float("nan")], [float("inf")])
    assert fin["wages_accrued"] == 0
    assert fin["advances_total"] == 0
    # inf تُصفَّر بـ finite_or_zero — لا رصيد سالب مسموم
    assert fin["payouts_total"] == 0
    assert fin["balance"] == 0


def test_fin_amounts_capped_at_ceiling():
    fin = compute_worker_fin([], 0, [5e12], [])
    assert fin["advances_total"] == 1e12


def test_fin_empty_inputs():
    fin = compute_worker_fin([], 0, None, None)
    assert fin["balance"] == 0
    assert math.isfinite(fin["balance"])
