"""Analytics Routes - Complete analytics dashboard data"""
import logging
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Depends, HTTPException

from utils.money import finite_or_zero, sanitize_finite_tree  # p581
from services.reporting import (
    active_sales_window, business_day_bounds, created_at_window,
)  # P654

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/analytics", tags=["analytics"])

# p581-004: the `period` mediator was unwalled — a garbage value silently fell
# through to the month window and echoed back as if honored (the P573-006 wall
# covered stats_routes, not this factory).
_PERIODS = ("today", "week", "month", "year")


def _check_period(period: str):
    if period not in _PERIODS:
        raise HTTPException(status_code=422,
                            detail="الفترة غير صالحة — المسموح: today, week, month, year")


def _window_start(now, period: str) -> str:
    """p581: date-string windows — the sales ledger stores created_at as
    YYYY-MM-DD or ISO datetime strings; an isoformat() window carrying a time
    component silently drops date-only rows on the boundary day."""
    if period == "today":
        return now.strftime("%Y-%m-%d")
    if period == "week":
        return (now - timedelta(days=7)).strftime("%Y-%m-%d")
    if period == "year":
        return (now - timedelta(days=365)).strftime("%Y-%m-%d")
    return (now - timedelta(days=30)).strftime("%Y-%m-%d")  # month


def create_analytics_routes(db, get_current_user, require_tenant):
    from utils.permissions import create_permission_checker
    require_permission = create_permission_checker(db, get_current_user)

    @router.get("/dashboard")
    async def get_dashboard_analytics(
        period: str = "month",  # today, week, month, year
        admin: dict = Depends(require_permission("reports.view"))
    ):
        """Get full dashboard analytics"""
        _check_period(period)  # p581-004
        # p581-001/004: read every number through finite_or_zero. One legacy
        # poisoned document (NaN/Inf, or a STRING total like "abc") used to
        # throw into the blanket except below, which answered success:true
        # with ZEROED data — a lying report while Mongo held sound numbers.
        # The swallow is gone: corrupt cells read as 0, sound values keep
        # flowing, and a real operational error now fails honestly (500).
        now = datetime.now(timezone.utc)
        start_date = _window_start(now, period)

        # p548: the db handle is already tenant-scoped — the tenant_id
        # filter matched NOTHING (docs never carry it) and zeroed every
        # number; sales exclude returned rows like every other endpoint
        if period == "today":
            today_start, today_end = business_day_bounds(now=now)
            query = created_at_window(today_start, min(today_end, now))
            sales_query = active_sales_window(today_start, min(today_end, now))
        else:
            query = {"created_at": {"$gte": start_date}}
            sales_query = {**query, "status": {"$nin": ["returned", "cancelled"]}}  # P654

        # Sales data
        # p639: cursor stream — the 1000-doc cap silently truncated the
        # totals of any tenant beyond it (measured 2905/2906 truth)
        sales = [s async for s in db.sales.find(sales_query, {"_id": 0})]

        total_sales = sum(finite_or_zero(s.get("total")) for s in sales)
        orders_count = len(sales)

        # Average order value
        aov = total_sales / orders_count if orders_count > 0 else 0

        # Orders data (for COD cancellation rate)
        orders = [o async for o in db.orders.find(query, {"_id": 0})]  # p639

        total_orders = len(orders)
        cancelled_orders = len([o for o in orders if o.get("status") in ["cancelled", "returned", "refused"]])
        cod_cancellation_rate = (cancelled_orders / total_orders * 100) if total_orders > 0 else 0

        # Leads
        leads = [lead async for lead in db.leads.find(query, {"_id": 0})]  # p639
        leads_count = len(leads)

        # Leads to orders conversion
        leads_to_orders = 0
        if leads_count > 0:
            converted = len([lead for lead in leads if lead.get("converted_to_order")])
            leads_to_orders = (converted / leads_count * 100)

        # Top products
        product_sales = {}
        for sale in sales:
            items = sale.get("items")
            if not isinstance(items, list):
                continue  # p639: hostile stored doc reads as zero items
            for item in items:
                if not isinstance(item, dict):
                    continue  # p639
                pid = item.get("product_id", "unknown")
                pname = item.get("product_name", "Unknown")
                qty = finite_or_zero(item.get("quantity"))
                revenue = finite_or_zero(item.get("total"))
                if pid in product_sales:
                    product_sales[pid]["quantity"] += qty
                    product_sales[pid]["revenue"] += revenue
                else:
                    product_sales[pid] = {
                        "id": pid,
                        "name": pname,
                        "quantity": qty,
                        "revenue": revenue
                    }

        top_products = sorted(
            product_sales.values(),
            key=lambda x: x["revenue"],
            reverse=True
        )[:5]

        # Sales by wilaya
        sales_by_wilaya = {}
        for sale in sales:
            wilaya = sale.get("wilaya", "غير محدد")
            sales_by_wilaya[wilaya] = sales_by_wilaya.get(wilaya, 0) + finite_or_zero(sale.get("total"))

        return sanitize_finite_tree({
            "success": True,
            "data": {
                "sales_total": round(total_sales, 2),
                "orders_count": orders_count,
                "aov": round(aov, 2),
                "conversion_rate": round(leads_to_orders, 2),
                "cod_cancellation_rate": round(cod_cancellation_rate, 2),
                "leads_count": leads_count,
                "leads_to_orders": round(leads_to_orders, 2),
                "top_products": top_products,
                "sales_by_wilaya": sales_by_wilaya,
                "period": period,
                "generated_at": now.isoformat()
            }
        })

    @router.get("/summary")
    async def get_summary(admin: dict = Depends(require_permission("reports.view"))):
        """Quick summary for dashboard cards"""
        now = datetime.now(timezone.utc)
        today_start, today_end = business_day_bounds(now=now)  # P654
        month_start = (now - timedelta(days=30)).strftime("%Y-%m-%d")

        # P654: today is bounded and local; the rolling month keeps its contract.
        query_today = active_sales_window(today_start, min(today_end, now))
        query_month = {"created_at": {"$gte": month_start}, "status": {"$nin": ["returned", "cancelled"]}}

        # Today
        sales_today = [s async for s in db.sales.find(query_today, {"_id": 0, "total": 1})]  # p639
        sales_today_total = sum(finite_or_zero(s.get("total")) for s in sales_today)

        # Month
        sales_month = [s async for s in db.sales.find(query_month, {"_id": 0, "total": 1})]  # p639
        sales_month_total = sum(finite_or_zero(s.get("total")) for s in sales_month)

        # Products count
        products_query = {}  # p548: tenant-scoped db — the tenant_id filter zeroed the counts
        products_count = await db.products.count_documents(products_query)

        # Customers count
        customers_count = await db.customers.count_documents(products_query)

        # p548: canonical low-stock doctrine (per-product threshold) —
        # the hardcoded qty<5 contradicted /stats and restock-suggestions
        from utils.inventory_queries import low_stock_filter
        low_stock = await db.products.count_documents(low_stock_filter())
        # p639: real pending count — the stub answered 0 with 3 pending
        # orders in the collection (measured); the field now tells the truth
        pending_orders = await db.orders.count_documents({"status": "pending"})
        # p639: real pending count — the stub answered 0 with 3 pending
        # orders in the collection (measured); the field now tells the truth
        pending_orders = await db.orders.count_documents({"status": "pending"})

        return sanitize_finite_tree({
            "success": True,
            "data": {
                "sales_today": round(sales_today_total, 2),
                "sales_month": round(sales_month_total, 2),
                "products_count": products_count,
                "customers_count": customers_count,
                "low_stock_count": low_stock,
                "pending_orders": pending_orders  # p639: was a lying 0 stub
            }
        })

    return router
