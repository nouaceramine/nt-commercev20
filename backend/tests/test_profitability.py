"""P651 phase-2 profitability unit tests; no network or tenant data."""
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError
from pymongo.errors import PyMongoError

import routes.cost_control_routes as cost_control_routes
from models.schemas.profitability import (
    FixedCostCreate, ProfitabilityReportGenerate, ProfitabilitySettings,
)
from services.profitability import (
    allocate_fixed_costs, allocate_labor, calculate_break_even,
    calculate_contribution_margin, prorate_cost_entry,
)


def test_contribution_margin_formula():
    result = calculate_contribution_margin(1000, 600)
    assert result["contribution_margin"] == 400
    assert result["margin_pct"] == 40


def test_contribution_margin_without_revenue_has_no_percentage():
    result = calculate_contribution_margin(0, 100)
    assert result["contribution_margin"] == -100
    assert result["margin_pct"] is None


def test_break_even_formula():
    result = calculate_break_even(60000, 40000, 0.4)
    assert result["revenue"] == 250000
    assert result["status"] == "calculated"


def test_break_even_unavailable_or_unreachable_is_honest():
    assert calculate_break_even(0, 0, 0.4)["status"] == "not_configured"
    assert calculate_break_even(1000, 0, 0)["status"] == "unreachable"
    assert calculate_break_even(1000, 0, -0.2)["revenue"] is None


def test_monthly_cost_prorated_to_one_day():
    result = prorate_cost_entry(
        {"amount": 3100, "frequency": "monthly", "is_active": True},
        datetime(2026, 12, 1, tzinfo=timezone.utc),
        datetime(2026, 12, 2, tzinfo=timezone.utc), "UTC",
    )
    assert result == {"allocated_amount": 100.0, "allocation_days": 1.0}


def test_partial_day_uses_exact_fraction():
    result = prorate_cost_entry(
        {"amount": 3100, "frequency": "monthly", "is_active": True},
        datetime(2026, 12, 1, tzinfo=timezone.utc),
        datetime(2026, 12, 1, 12, tzinfo=timezone.utc), "UTC",
    )
    assert result["allocated_amount"] == 50
    assert result["allocation_days"] == 0.5


def test_weekly_daily_and_leap_year_allocation():
    start = datetime(2028, 2, 1, tzinfo=timezone.utc)
    end = datetime(2028, 2, 8, tzinfo=timezone.utc)
    weekly = prorate_cost_entry({"amount": 700, "frequency": "weekly"}, start, end, "UTC")
    daily = prorate_cost_entry({"amount": 100, "frequency": "daily"}, start, end, "UTC")
    yearly = prorate_cost_entry(
        {"amount": 3660, "frequency": "yearly"},
        datetime(2028, 1, 1, tzinfo=timezone.utc),
        datetime(2029, 1, 1, tzinfo=timezone.utc), "UTC",
    )
    assert weekly["allocated_amount"] == 700
    assert daily["allocated_amount"] == 700
    assert yearly["allocated_amount"] == 3660


def test_validity_dates_and_soft_deactivation_are_respected():
    entry = {
        "id": "rent", "amount": 3100, "frequency": "monthly", "is_active": True,
        "start_date": "2026-12-10", "end_date": "2026-12-20",
    }
    start, end = datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2027, 1, 1, tzinfo=timezone.utc)
    assert prorate_cost_entry(entry, start, end, "UTC")["allocated_amount"] == 1100
    entry["is_active"] = False
    assert prorate_cost_entry(entry, start, end, "UTC")["allocated_amount"] == 0


def test_allocate_fixed_costs_keeps_traceable_entry_snapshot():
    result = allocate_fixed_costs([{
        "id": "rent", "version": 3, "name": "Loyer", "name_ar": "إيجار",
        "amount": 3100, "frequency": "monthly", "start_date": "2026-01-01",
    }], datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2027, 1, 1, tzinfo=timezone.utc), "UTC")
    assert result["total"] == 3100
    assert result["entries"][0]["version"] == 3
    assert result["entries"][0]["name"] == "Loyer"


def test_labor_uses_base_salary_not_advances_or_commissions():
    employees = [{
        "id": "e1", "name": "Employee", "salary": 31000, "hire_date": "2026-01-01",
        "total_advances": 9000, "commission": 5000,
    }, {"id": "off", "name": "Off", "salary": 99999, "is_active": False}]
    result = allocate_labor(
        employees, ProfitabilitySettings().model_dump(),
        datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2027, 1, 1, tzinfo=timezone.utc), "UTC",
    )
    assert result["total"] == 31000
    assert result["commissions_included"] is False
    assert result["advances_included"] is False
    assert len(result["employees"]) == 1


def test_labor_hire_date_prorates_monthly_salary():
    result = allocate_labor(
        [{"id": "e", "name": "New", "salary": 31000, "hire_date": "2026-12-16"}],
        ProfitabilitySettings().model_dump(),
        datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2027, 1, 1, tzinfo=timezone.utc), "UTC",
    )
    assert result["total"] == 16000


def test_manual_and_excluded_labor_modes():
    start, end = datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2027, 1, 1, tzinfo=timezone.utc)
    manual = allocate_labor([], {"labor_cost_mode": "manual_monthly", "manual_monthly_labor_cost": 62000}, start, end, "UTC")
    excluded = allocate_labor([], {"labor_cost_mode": "excluded"}, start, end, "UTC")
    assert manual["total"] == 62000
    assert excluded["total"] == 0


def test_fixed_cost_model_requires_french_arabic_names_and_valid_range():
    entry = FixedCostCreate(
        name="Loyer", name_ar="إيجار", amount=50000, frequency="monthly", start_date="2026-12-01",
    )
    assert entry.name == "Loyer" and entry.name_ar == "إيجار"
    with pytest.raises(ValidationError):
        FixedCostCreate(name="Loyer", name_ar="إيجار", amount=0, frequency="monthly", start_date="2026-12-01")
    with pytest.raises(ValidationError):
        FixedCostCreate(
            name="Loyer", name_ar="إيجار", amount=10, frequency="monthly",
            start_date="2026-12-20", end_date="2026-12-01",
        )


def test_report_date_and_labor_settings_validation():
    assert ProfitabilityReportGenerate(period_type="monthly", anchor_date="2026-12-24").period_type == "monthly"
    with pytest.raises(ValidationError):
        ProfitabilityReportGenerate(period_type="daily", anchor_date="24-12-2026")
    with pytest.raises(ValidationError):
        ProfitabilitySettings(manual_monthly_labor_cost=float("nan"))


class _FakeTransaction:
    def __init__(self, events):
        self.events = events

    async def __aenter__(self):
        self.events.append("transaction_enter")
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        self.events.append("transaction_error" if exc_type else "transaction_commit")
        return False


class _FakeSession:
    def __init__(self, events):
        self.events = events

    def start_transaction(self):
        return _FakeTransaction(self.events)

    async def __aenter__(self):
        self.events.append("session_enter")
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        self.events.append("session_exit")
        return False


class _FakeClient:
    def __init__(self, events):
        self.events = events

    async def start_session(self):
        return _FakeSession(self.events)


class _TransientFailure(PyMongoError):
    def has_error_label(self, label):
        return label == "TransientTransactionError"


@pytest.mark.asyncio
async def test_transaction_runner_retries_transient_failure(monkeypatch):
    events = []
    monkeypatch.setattr(cost_control_routes, "client", _FakeClient(events))
    attempts = 0

    async def operation(session):
        nonlocal attempts
        attempts += 1
        events.append("write_and_audit")
        if attempts == 1:
            raise _TransientFailure("transient")
        return "committed"

    assert await cost_control_routes.run_transaction(operation) == "committed"
    assert attempts == 2
    assert events.count("transaction_error") == 1
    assert events.count("transaction_commit") == 1


@pytest.mark.asyncio
async def test_transaction_runner_aborts_permanent_failure_without_retry(monkeypatch):
    events = []
    monkeypatch.setattr(cost_control_routes, "client", _FakeClient(events))
    attempts = 0

    async def operation(session):
        nonlocal attempts
        attempts += 1
        raise PyMongoError("permanent")

    with pytest.raises(PyMongoError, match="permanent"):
        await cost_control_routes.run_transaction(operation)
    assert attempts == 1
    assert events == [
        "session_enter", "transaction_enter", "transaction_error", "session_exit",
    ]
