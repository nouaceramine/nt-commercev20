"""P650 phase-1 cost-control unit tests (no network or live tenant data)."""
from collections import defaultdict
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from models.schemas.cost_control import CostControlSettings
from models.schemas.inventory import InventorySessionCreate
from services.cost_control import (
    _group_snapshots, apply_sale_snapshot, calculate_food_cost,
    calculate_usage_row, purchase_events, report_status, resolve_period,
    select_boundary_groups,
)


def test_daily_period_is_half_open_africa_algiers():
    now = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)
    start, end = resolve_period("daily", "2026-12-24", now=now)
    assert start.isoformat() == "2026-12-23T23:00:00+00:00"
    assert end.isoformat() == "2026-12-24T23:00:00+00:00"
    assert start < now < end


def test_weekly_and_monthly_periods():
    now = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)
    week_start, week_end = resolve_period("weekly", "2026-12-24", now=now)
    month_start, month_end = resolve_period("monthly", "2026-12-24", now=now)
    assert (week_end - week_start).days == 7
    assert week_start.day == 20 and week_start.hour == 23  # Monday 00:00 in Algeria (UTC+1)
    assert month_start.day == 30 and month_start.hour == 23  # 1 December 00:00 local
    assert month_end.day == 31 and month_end.hour == 23  # 1 January 00:00 local


def test_usage_formula_and_gap_percentage():
    row = calculate_usage_row(100, 20, 90, 25)
    assert row["actual_qty"] == 30
    assert row["gap_qty"] == 5
    assert row["gap_pct"] == 20


def test_usage_fraction_and_zero_theoretical_baseline():
    row = calculate_usage_row(10.5, 2.25, 9.75, 0)
    assert row["actual_qty"] == 3
    assert row["gap_pct"] is None
    assert "no_theoretical_baseline" in row["data_flags"]


def test_food_cost_formula_and_zero_sales():
    cost = calculate_food_cost(1000, 500, 700, 4000)
    assert cost["actual_cost"] == 800
    assert cost["percentage"] == 20
    missing = calculate_food_cost(1000, 500, 700, 0)
    assert missing["percentage"] is None
    assert "no_sales_baseline" in missing["data_flags"]


def test_sale_uses_stored_consumption_without_recipe_recalculation():
    sale = {
        "items": [{
            "product_id": "dish", "quantity": 2, "recipe_id": "rcp-old",
            "recipe_consumption": [
                {"product_id": "cheese", "quantity": 0.25},
                {"product_id": "chicken", "quantity": 0.5},
            ],
        }],
    }
    theoretical = defaultdict(float)
    legacy = apply_sale_snapshot(theoretical, sale, 1, {"dish"})
    assert legacy == 0
    assert theoretical["dish"] == 2
    assert theoretical["cheese"] == 0.25
    assert theoretical["chicken"] == 0.5
    apply_sale_snapshot(theoretical, sale, -1, {"dish"})
    assert theoretical["cheese"] == 0


def test_legacy_recipe_line_is_flagged_not_estimated():
    theoretical = defaultdict(float)
    legacy = apply_sale_snapshot(
        theoretical, {"items": [{"product_id": "dish", "quantity": 3, "recipe_id": "old"}]},
        1, set(),
    )
    assert legacy == 1
    assert not theoretical


def test_purchase_confirm_reopen_event_log_is_net_zero():
    purchase = {
        "stock_events": [
            {"type": "confirmed", "at": "2026-12-24T08:00:00+00:00"},
            {"type": "reversed", "at": "2026-12-24T09:00:00+00:00"},
        ],
    }
    assert [event[0] for event in purchase_events(purchase)] == [1, -1]


def test_legacy_reopened_purchase_uses_traceable_timestamps():
    purchase = {
        "created_at": "2026-12-20T08:00:00+00:00", "updated_at": "2026-12-24T09:00:00+00:00",
        "stock_status": "draft", "reopen_count": 1,
    }
    events = list(purchase_events(purchase))
    assert [event[0] for event in events] == [1, -1]
    assert all(event[2] == "legacy_timestamp" for event in events)


def test_report_quality_states():
    complete_row = {"data_flags": []}
    assert report_status([complete_row], "physical", "physical") == "measured"
    assert report_status([complete_row], "system", "physical") == "provisional"
    assert report_status([complete_row], "physical", "physical", ["zero_purchase_price"]) == "provisional"
    assert report_status([{"data_flags": ["missing_closing_snapshot"]}], "physical", "physical") == "incomplete"


def test_same_session_system_to_physical_boundary_upgrade():
    groups = _group_snapshots([
        {"id": "s1", "session_id": "count", "source": "system", "product_id": "p",
         "counted_at": "2026-12-24T08:00:00+00:00", "quantity": 10},
        {"id": "s2", "session_id": "count", "source": "physical", "product_id": "p",
         "counted_at": "2026-12-24T09:00:00+00:00", "quantity": 8},
    ])
    opening, closing = select_boundary_groups(
        groups, "2026-12-23T23:00:00+00:00", "2026-12-24T23:00:00+00:00",
        "2026-12-24T12:00:00+00:00",
    )
    assert opening["source"] == "system"
    assert closing["source"] == "physical"
    assert opening["counted_at"] < closing["counted_at"]


def test_inventory_accepts_fractions_and_plan_type():
    session = InventorySessionCreate(
        name="TEST-P650", started_at="2026-12-24T08:00:00Z",
        session_type="random_daily", item_ids=["p1"], counted_items={"p1": 2.75},
    )
    assert session.counted_items["p1"] == 2.75
    assert session.session_type == "random_daily"


def test_settings_validate_threshold_and_random_bounds():
    with pytest.raises(ValidationError):
        CostControlSettings(gap_warning_pct=5, gap_critical_pct=3)
    with pytest.raises(ValidationError):
        CostControlSettings(daily_random_min=12, daily_random_max=8)
