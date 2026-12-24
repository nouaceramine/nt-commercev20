"""P652 phase-3 operations unit tests; no network or tenant data."""
from datetime import date

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from models.schemas.operations import (
    ForecastGenerate, OperationsSettings, PurchaseDraftCreate,
)
from services.operations import (
    calculate_forecast_factor, calculate_purchase_recommendation,
    calculate_staff_schedule, calculate_unexplained_gap,
    ensure_operations_indexes, local_day_bounds, weekday_average,
    validate_purchase_draft_group,
)


def test_purchase_recommendation_formula_with_existing_draft():
    result = calculate_purchase_recommendation(70, 7, 20, 7, 7, 10)
    assert result["daily_usage_qty"] == 10
    assert result["coverage_target_qty"] == 77
    assert result["suggested_qty"] == 50
    assert result["status"] == "recommended"


def test_existing_stock_and_drafts_can_cover_target():
    result = calculate_purchase_recommendation(70, 7, 60, 20, 7, 10)
    assert result["coverage_target_qty"] == 77
    assert result["suggested_qty"] == 0
    assert result["status"] == "covered"


def test_fractional_usage_and_safety_margin_are_preserved():
    result = calculate_purchase_recommendation(2.5, 2, 0.25, 0, 4, 20)
    assert result["daily_usage_qty"] == 1.25
    assert result["coverage_target_qty"] == 6
    assert result["suggested_qty"] == 5.75


@pytest.mark.parametrize("actual", [0, -2])
def test_non_positive_usage_never_becomes_fake_zero_recommendation(actual):
    result = calculate_purchase_recommendation(actual, 7, 0, 0, 7, 15)
    assert result["suggested_qty"] is None
    assert result["coverage_target_qty"] is None
    assert result["status"] == "no_usage_baseline"


def test_invalid_measurement_window_is_explicit():
    result = calculate_purchase_recommendation(70, 0, 0, 0, 7, 15)
    assert result["suggested_qty"] is None
    assert result["daily_usage_qty"] is None
    assert result["status"] == "invalid_measurement"


def test_unexplained_gap_is_additive_and_signed():
    assert calculate_unexplained_gap(8, 3) == 5
    assert calculate_unexplained_gap(-2, 1) == -3
    assert calculate_unexplained_gap(4, 0) == 4


def test_staff_schedule_rounds_up_required_shifts():
    result = calculate_staff_schedule(100000, 5000, 8, 1, 20)
    assert result["required_labor_hours"] == 20
    assert result["suggested_staff"] == 3
    assert result["scheduled_labor_hours"] == 24
    assert result["capacity_capped"] is False


def test_staff_schedule_respects_minimum_and_maximum():
    minimum = calculate_staff_schedule(0, 5000, 8, 2, 20)
    capped = calculate_staff_schedule(10000000, 100, 8, 1, 3)
    assert minimum["suggested_staff"] == 2
    assert capped["suggested_staff"] == 3
    assert capped["capacity_capped"] is True


def test_staff_schedule_without_productivity_is_not_configured():
    result = calculate_staff_schedule(1000, 0, 8, 1, 20)
    assert result["status"] == "not_configured"
    assert result["suggested_staff"] is None


def test_weekday_average_uses_only_matching_weekday_count():
    totals = [0, 100, 0, 0, 0, 0, 0]
    counts = [0, 4, 0, 0, 0, 0, 0]
    assert weekday_average(totals, counts, 1) == 25
    assert weekday_average(totals, counts, 0) == 0


def test_weather_and_event_adjustments_compose_multiplicatively():
    assert calculate_forecast_factor(10, 20) == pytest.approx(1.32)
    assert calculate_forecast_factor(-20, 0) == pytest.approx(0.8)


def test_local_day_is_half_open():
    start, end = local_day_bounds(date(2026, 12, 24), "Africa/Algiers")
    assert start.isoformat() == "2026-12-23T23:00:00+00:00"
    assert end.isoformat() == "2026-12-24T23:00:00+00:00"


def test_operations_settings_defaults_and_staff_bounds():
    settings = OperationsSettings()
    assert settings.purchase_coverage_days == 7
    assert settings.purchase_safety_pct == 15
    assert settings.forecast_lookback_days == 28
    with pytest.raises(ValidationError):
        OperationsSettings(min_staff=5, max_staff=4)
    with pytest.raises(ValidationError):
        OperationsSettings(purchase_safety_pct=float("nan"))


def test_forecast_request_rejects_duplicate_or_invalid_dates():
    request = ForecastGenerate(
        start_date="2026-12-25", days=2,
        adjustments=[{"date": "2026-12-25", "weather": "rain", "weather_impact_pct": -10}],
    )
    assert request.adjustments[0].weather_impact_pct == -10
    with pytest.raises(ValidationError):
        ForecastGenerate(adjustments=[{"date": "2026-12-25"}, {"date": "2026-12-25"}])
    with pytest.raises(ValidationError):
        ForecastGenerate(start_date="25-12-2026")
    with pytest.raises(ValidationError):
        ForecastGenerate(days=15)


def test_draft_selection_is_deduplicated_and_cannot_be_blank():
    data = PurchaseDraftCreate(row_ids=[" p2 ", "p1", "p2"], supplier_overrides={" p1 ": " sup1 "})
    assert data.row_ids == ["p1", "p2"]
    assert data.supplier_overrides == {"p1": "sup1"}
    with pytest.raises(ValidationError):
        PurchaseDraftCreate(row_ids=["  "])


def test_generated_drafts_obey_official_purchase_contract():
    items = [{"product_id": "p", "product_name": "Composant", "quantity": 1.25,
              "unit_price": 100, "total": 125}]
    validated = validate_purchase_draft_group("s", items, 125, "draft")
    assert validated["items"][0]["quantity"] == 1.25
    assert validated["paid_amount"] == 0 and validated["total"] == 125
    with pytest.raises(HTTPException) as exc:
        validate_purchase_draft_group("s", [{**items[0], "quantity": 1000001, "total": 100000100}], 100000100, "draft")
    assert exc.value.status_code == 422
    with pytest.raises(HTTPException):
        validate_purchase_draft_group("s", items, 999, "draft")


class _FakeCollection:
    def __init__(self):
        self.indexes = []

    async def create_index(self, keys, **options):
        self.indexes.append((keys, options))


class _FakeDB:
    def __init__(self):
        self.collections = {}

    def __getattr__(self, name):
        return self.collections.setdefault(name, _FakeCollection())


@pytest.mark.asyncio
async def test_draft_link_index_allows_multi_product_purchase():
    db = _FakeDB()
    await ensure_operations_indexes(db)
    links = db.purchase_recommendation_drafts.indexes
    purchase_link = next(options for keys, options in links if keys == [("purchase_id", 1)])
    row_link = next(options for keys, options in links if keys == [("recommendation_id", 1), ("product_id", 1)])
    assert "unique" not in purchase_link
    assert row_link["unique"] is True
