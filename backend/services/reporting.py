"""Unified reporting engine (Phase C).

Single source for the sales/profit aggregations that were duplicated across
stats_routes endpoints. Every route handler is now a thin adapter over these
helpers; response shapes and NUMBERS are identical to the pre-consolidation
implementations (verified before/after on the same period, same tenant).
"""
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from utils.money import FINITE_BAND, finite_or_zero  # p581-001


BUSINESS_TIMEZONE = "Africa/Algiers"
INACTIVE_SALE_STATUSES = ("returned", "cancelled")


def business_day_bounds(day=None, now=None):
    """Half-open UTC bounds for one Algeria business day.

    `day` is a local YYYY-MM-DD date. With no day, `now` (or the real clock)
    selects the local date. Both BSON datetimes and ISO strings are matched by
    `created_at_window`, so legacy rows cannot disappear at 00:00 local time.
    """
    tz = ZoneInfo(BUSINESS_TIMEZONE)
    current = now or datetime.now(timezone.utc)
    if day is None:
        local_day = current.astimezone(tz).date()
    elif isinstance(day, datetime):
        local_day = day.astimezone(tz).date()
    elif isinstance(day, date):
        local_day = day
    else:
        local_day = datetime.strptime(str(day), "%Y-%m-%d").date()
    local_start = datetime.combine(local_day, time.min, tzinfo=tz)
    return (
        local_start.astimezone(timezone.utc),
        (local_start + timedelta(days=1)).astimezone(timezone.utc),
    )


def created_at_window(start, end):
    """Match both stored BSON datetimes and their ISO-string counterparts."""
    return {"$or": [
        {"created_at": {"$gte": start, "$lt": end}},
        {"created_at": {"$gte": start.isoformat(), "$lt": end.isoformat()}},
    ]}


def active_sales_window(start, end, extra_match=None):
    """Canonical active-sale window: local-day bounds, no returns/cancellations."""
    return {
        **created_at_window(start, end),
        "status": {"$nin": list(INACTIVE_SALE_STATUSES)},
        **(extra_match or {}),
    }


async def sum_sales_window(db, start, end, extra_match=None):
    """Return {total, count} without future rows or non-finite stored totals."""
    rows = await db.sales.aggregate([
        {"$match": active_sales_window(start, end, {
            "total": dict(FINITE_BAND), **(extra_match or {}),
        })},
        {"$group": {"_id": None, "total": {"$sum": "$total"}, "count": {"$sum": 1}}},
    ]).to_list(1)
    if not rows:
        return {"total": 0, "count": 0}
    return {"total": round(finite_or_zero(rows[0].get("total")), 2),
            "count": int(rows[0].get("count") or 0)}


def effective_payment_methods(order_rows):
    """Aggregate current order receipts, excluding cancelled orders and stale overpayment.

    Editing a paid order reverses its old sale and creates a corrected one. Older
    code changed the sale reference but left the old payment amount on the order;
    capping non-debt receipts at the current net bill keeps historical Z-reports
    truthful without rewriting real customer orders.
    """
    methods = {}
    for row in order_rows:
        if row.get("status") == "cancelled":
            continue
        bill = max(0.0, finite_or_zero(row.get("bill")))
        payments = row.get("pay_list")
        if not isinstance(payments, list):
            continue
        debt_total = sum(
            max(0.0, finite_or_zero(p.get("amount")))
            for p in payments if isinstance(p, dict) and p.get("method") == "debt"
        )
        remaining_receipt = max(0.0, bill - debt_total)
        for payment in payments:
            if not isinstance(payment, dict):
                continue
            method = str(payment.get("method") or "cash")
            amount = max(0.0, finite_or_zero(payment.get("amount")))
            if method == "debt":
                effective = amount
            else:
                effective = min(amount, remaining_receipt)
                remaining_receipt = max(0.0, remaining_receipt - effective)
            entry = methods.setdefault(method, {"method": method, "amount": 0.0, "count": 0})
            entry["amount"] += effective
            entry["count"] += 1
    result = list(methods.values())
    for entry in result:
        entry["amount"] = round(entry["amount"], 2)
    return sorted(result, key=lambda entry: -entry["amount"])


async def sales_chart_rows(db, start_date: str, monthly: bool = False):
    """Sales grouped by day (YYYY-MM-DD) or month (YYYY-MM). One row per period."""
    key = {"$substr": ["$created_at", 0, 7 if monthly else 10]}
    pipeline = [
        {"$match": {"created_at": {"$gte": start_date}, "status": {"$ne": "returned"},
                    "total": dict(FINITE_BAND)}},  # p581-001
        {"$group": {"_id": key, "total": {"$sum": "$total"}, "count": {"$sum": 1}}},
        {"$sort": {"_id": 1}},
    ]
    return await db.sales.aggregate(pipeline).to_list(100)


async def top_products_rows(db, limit: int, start_date: Optional[str] = None,
                            name_field: str = "name", revenue_mode: str = "price_qty",
                            sort_key: str = "total_revenue"):
    """Top-selling products by items aggregation.

    name_field:   sale-item field carrying the product name.
    revenue_mode: "price_qty" -> price*quantity | "total" -> item.total.
    sort_key:     "total_revenue" | "total_quantity".
    """
    match = {"status": {"$ne": "returned"}}
    if start_date:
        match["created_at"] = {"$gte": start_date}
    revenue_expr = {"$multiply": ["$items.price", "$items.quantity"]} if revenue_mode == "price_qty" else "$items.total"
    pipeline = [
        {"$match": match},
        {"$unwind": "$items"},
        # p581-001: exclude legacy non-finite item numbers before the $sums —
        # one NaN item otherwise poisons its whole product group
        {"$match": {"items.quantity": dict(FINITE_BAND), "items.total": dict(FINITE_BAND)}},
        {"$group": {
            "_id": "$items.product_id",
            "product_name": {"$first": f"$items.{name_field}"},
            "total_quantity": {"$sum": "$items.quantity"},
            "total_revenue": {"$sum": revenue_expr},
        }},
        {"$sort": {sort_key: -1}},
        {"$limit": limit},
    ]
    return await db.sales.aggregate(pipeline).to_list(limit)


async def product_price_map(db, product_ids):
    """{product_id: purchase_price} for cost calculations (one query, no N+1)."""
    ids = [pid for pid in set(product_ids) if pid]
    if not ids:
        return {}
    products = await db.products.find(
        {"id": {"$in": ids}}, {"_id": 0, "id": 1, "purchase_price": 1}
    ).to_list(len(ids))
    return {p["id"]: p.get("purchase_price", 0) for p in products}


async def product_docs_map(db, product_ids):
    """{product_id: {purchase_price, name_ar, name_en}} for detailed profit reports."""
    ids = [pid for pid in set(product_ids) if pid]
    if not ids:
        return {}
    products = await db.products.find(
        {"id": {"$in": ids}},
        {"_id": 0, "id": 1, "purchase_price": 1, "name_ar": 1, "name_en": 1},
    ).to_list(len(ids))
    return {p["id"]: p for p in products}
