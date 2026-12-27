from datetime import datetime, timezone
import pytest
from routes.stats_routes import revenue_bucket_specs, _revenue_bucket_key
from services.profitability import _worker_monthly_salary, allocate_labor
from models.schemas.profitability import ProfitabilitySettings


def test_revenue_bucket_specs_shapes():
    now = datetime(2026, 12, 27, 12, tzinfo=timezone.utc)
    daily = revenue_bucket_specs('daily', now)
    weekly = revenue_bucket_specs('weekly', now)
    monthly = revenue_bucket_specs('monthly', now)
    assert len(daily) == 14 and daily[-1]['key'] == '2026-12-27'
    assert len(weekly) == 8 and weekly[-1]['start_d'].weekday() == 5  # Saturday
    assert len(monthly) == 6 and monthly[-1]['key'] == '2026-12'


def test_bucket_key_local_and_invalid_mode():
    assert _revenue_bucket_key('2026-12-27', 'daily') == '2026-12-27'
    assert _revenue_bucket_key('2026-12-27', 'weekly') == '2026-12-26'
    with pytest.raises(ValueError):
        revenue_bucket_specs('yearly')


def test_worker_monthly_salary_periods():
    assert _worker_monthly_salary({'wage_amount': 100, 'wage_period': 'daily'}) == 3000
    assert _worker_monthly_salary({'wage_amount': 600, 'wage_period': 'weekly'}) == 3000
    assert _worker_monthly_salary({'wage_amount': 45000, 'wage_period': 'monthly'}) == 45000
    assert _worker_monthly_salary({'daily_wage': 500}) == 15000


def test_workers_payroll_allocation_uses_real_workers():
    from datetime import datetime, timezone
    settings = {'labor_cost_mode': 'workers_payroll'}
    out = allocate_labor([], settings, datetime(2026,12,1,tzinfo=timezone.utc), datetime(2027,1,1,tzinfo=timezone.utc), 'Africa/Algiers', workers=[
        {'id': 'w1', 'name': 'A', 'wage_amount': 100, 'wage_period': 'daily', 'active': True},
    ])
    assert out['mode'] == 'workers_payroll' and out['total'] == 3000
    assert out['basis'] == 'workers_wage_period_prorated'


def test_profitability_schema_accepts_linked_worker_mode():
    s = ProfitabilitySettings(labor_cost_mode='workers_payroll')
    assert s.labor_cost_mode == 'workers_payroll'
