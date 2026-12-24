from datetime import date, datetime, timezone

import pytest
from routes.analytics_routes import create_analytics_routes
from services.reporting import (
    active_sales_window, business_day_bounds, effective_payment_methods,
)

@pytest.fixture
def analytics_router(mock_db):
    # p573-007: the factory gained `require_tenant` in 6af7c12/3c0181e (P548)
    # but this test was never updated — permanent TypeError outside the two
    # sanctioned suites. Pass a fake tenant dep like the factory expects.
    async def fake_get_current_user():
        return {"id": "user-1", "email": "test@test.com", "role": "admin"}
    async def fake_require_tenant():
        return {"id": "user-1", "email": "test@test.com", "role": "admin",
                "tenant_id": "t1"}
    return create_analytics_routes(mock_db, fake_get_current_user, fake_require_tenant)

@pytest.mark.asyncio
async def test_analytics_overview(analytics_router, mock_db):
    router = analytics_router
    # Test that the route exists
    assert router is not None


def test_p654_business_day_uses_algeria_and_half_open_utc_bounds():
    start, end = business_day_bounds(date(2026, 12, 24))
    assert start.isoformat() == "2026-12-23T23:00:00+00:00"
    assert end.isoformat() == "2026-12-24T23:00:00+00:00"

    now = datetime(2026, 12, 24, 0, 30, tzinfo=timezone.utc)
    current_start, _ = business_day_bounds(now=now)
    assert current_start == start  # 01:30 in Algeria is still December 24


def test_p654_active_sales_window_is_bounded_and_supports_both_storage_types():
    start, end = business_day_bounds("2026-12-24")
    match = active_sales_window(start, end, {"source": {"$ne": "webstore"}})
    assert match["status"] == {"$nin": ["returned", "cancelled"]}
    assert match["source"] == {"$ne": "webstore"}
    assert match["$or"][0]["created_at"] == {"$gte": start, "$lt": end}
    assert match["$or"][1]["created_at"] == {
        "$gte": "2026-12-23T23:00:00+00:00",
        "$lt": "2026-12-24T23:00:00+00:00",
    }


def test_p654_edited_overpayment_and_cancelled_orders_never_inflate_revenue():
    rows = [
        {"bill": 540, "status": "pending", "pay_list": [
            {"method": "cash", "amount": 18000},  # old pre-edit amount
        ]},
        {"bill": 1000, "status": "paid", "pay_list": [
            {"method": "cash", "amount": 400},
            {"method": "card", "amount": 600},
        ]},
        {"bill": 800, "status": "paid", "pay_list": [
            {"method": "debt", "amount": 800},
        ]},
        {"bill": 500, "status": "cancelled", "pay_list": [
            {"method": "cash", "amount": 500},
        ]},
    ]
    methods = effective_payment_methods(rows)
    by_method = {row["method"]: row["amount"] for row in methods}
    assert by_method == {"debt": 800, "cash": 940, "card": 600}
    revenue = sum(row["amount"] for row in methods if row["method"] != "debt")
    assert revenue == 1540


def test_p654_partial_receipt_is_not_rounded_up_to_the_bill():
    methods = effective_payment_methods([
        {"bill": 1000, "status": "pending", "pay_list": [
            {"method": "cash", "amount": 250},
        ]},
    ])
    assert methods == [{"method": "cash", "amount": 250, "count": 1}]
