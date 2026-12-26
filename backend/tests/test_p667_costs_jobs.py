# -*- coding: utf-8 -*-
"""p667: صفحة التكاليف الموحدة + طلبات التوظيف — اختبارات المنطق النقي."""
import pytest

from routes.restaurant_routes import (
    JOB_APPLICATION_STATUSES,
    JobApplicationIn,
    clean_phone,
    recurring_cost_shares,
)


# ---------- recurring_cost_shares ----------

def test_monthly_shares():
    daily, monthly = recurring_cost_shares(90000, "monthly")
    assert daily == 3000.0
    assert monthly == 90000.0


def test_weekly_shares():
    daily, monthly = recurring_cost_shares(7000, "weekly")
    assert daily == 1000.0
    assert monthly == 30000.0


def test_quarterly_shares():
    daily, monthly = recurring_cost_shares(30000, "quarterly")
    assert daily == round(30000 / 90, 2)
    assert monthly == 10000.0


def test_yearly_shares():
    daily, monthly = recurring_cost_shares(36500, "yearly")
    assert daily == 100.0
    assert monthly == 3000.0


def test_unknown_period_falls_back_to_monthly():
    assert recurring_cost_shares(3000, "decennial") == recurring_cost_shares(3000, "monthly")
    assert recurring_cost_shares(3000, None) == recurring_cost_shares(3000, "monthly")


def test_poisoned_amount_zeroed():
    assert recurring_cost_shares(float("nan"), "monthly") == (0.0, 0.0)


def test_share_rounding_two_decimals():
    daily, _ = recurring_cost_shares(1000, "monthly")
    assert daily == 33.33


# ---------- clean_phone ----------

@pytest.mark.parametrize("ok", ["0550123456", "+213550123456", "00213550123456",
                                "0550 12 34 56", "05-50-12-34-56"])
def test_phone_valid(ok):
    assert clean_phone(ok)


@pytest.mark.parametrize("bad", ["", "123", "abc", "0550abc123", "+", "12345678901234567890"])
def test_phone_invalid_rejected(bad):
    with pytest.raises(ValueError):
        clean_phone(bad)


# ---------- JobApplicationIn ----------

def test_application_schema_defaults():
    a = JobApplicationIn(name="صالح", phone="0550123456")
    assert a.position == ""
    assert a.website == "" and a.age is None


def test_application_age_bounds():
    with pytest.raises(Exception):
        JobApplicationIn(name="x", phone="0550123456", age=5)


def test_statuses_contract():
    assert JOB_APPLICATION_STATUSES == ("new", "contacted", "hired", "rejected")
