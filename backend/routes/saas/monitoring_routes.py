"""SaaS Monitoring Routes - Stats, finance reports, payments"""
from fastapi import APIRouter, Depends, Query
import math  # p579
from utils.sale_sanitize import finite_or_zero  # p579
from utils.money import FINITE_BAND  # p597
from typing import List, Optional
from datetime import datetime, timezone, timedelta

from config.database import db, main_db, get_tenant_db
from utils.cache import cached_json
from .schemas import SubscriptionPaymentResponse
from .helpers import get_super_admin, real_tenants_q  # p621

router = APIRouter(tags=["SaaS Monitoring"])


@router.get("/saas/monitoring")
async def get_monitoring_data(admin: dict = Depends(get_super_admin)):
    now = datetime.now(timezone.utc)
    seven_days_later = now + timedelta(days=7)

    tenants = await db.saas_tenants.find({}, {"_id": 0}).to_list(1000)
    monitoring_data = []
    alerts: List[dict] = []

    for tenant in tenants:
        tenant_db = get_tenant_db(tenant['id'])
        products_count = await tenant_db.products.count_documents({})
        customers_count = await tenant_db.customers.count_documents({})
        sales_count = await tenant_db.sales.count_documents({})
        users_count = await tenant_db.users.count_documents({})

        # Total revenue = sum of all sales totals for this tenant
        rev_agg = await tenant_db.sales.aggregate([
            # p597-002: FINITE_BAND before $sum — one legacy NaN sale in ONE
            # tenant must not NaN the row and blind every tenant's surface
            {"$match": {"total": FINITE_BAND}},
            {"$group": {"_id": None, "total": {"$sum": "$total"}}}
        ]).to_list(1)
        total_revenue = finite_or_zero(rev_agg[0]["total"]) if rev_agg else 0.0

        # Last activity = most recent sale created_at
        last_sale = await tenant_db.sales.find_one(
            {}, {"_id": 0, "created_at": 1}, sort=[("created_at", -1)]
        )
        last_activity = last_sale.get("created_at") if last_sale else tenant.get("created_at", "")

        _is_test = bool(tenant.get("is_test") or tenant.get("is_permanent_test")) or str(tenant.get("name", "")).upper().startswith("TEST-")  # p621
        monitoring_data.append({
            "tenant_id": tenant["id"],
            "tenant_name": tenant.get("name", ""),
            "name": tenant.get("name", ""),
            "is_test": _is_test,  # p621: وسم المستأجر الوهمي
            "email": tenant.get("email", ""),
            "company_name": tenant.get("company_name", ""),
            "is_active": tenant.get("is_active", True),
            "products_count": products_count,
            "customers_count": customers_count,
            "sales_count": sales_count,
            "users_count": users_count,
            "total_revenue": total_revenue,
            "subscription_ends_at": tenant.get("subscription_ends_at", ""),
            "created_at": tenant.get("created_at", ""),
            "last_activity": last_activity,
        })

        # Alerts — subscription expiring in <=7 days OR overdue
        sub_end = tenant.get("subscription_ends_at")
        if sub_end and tenant.get("is_active", True):
            try:
                end_dt = datetime.fromisoformat(sub_end.replace("Z", "+00:00"))
                days_left = (end_dt - now).days
                if end_dt < now:
                    alerts.append({
                        "severity": "critical",
                        "message": f"اشتراك {tenant.get('name', tenant['id'])} منتهي",
                        "days_left": 0,
                        "tenant_id": tenant["id"],
                    })
                elif end_dt <= seven_days_later:
                    alerts.append({
                        "severity": "warning",
                        "message": f"اشتراك {tenant.get('name', tenant['id'])} ينتهي قريباً",
                        "days_left": max(0, days_left),
                        "tenant_id": tenant["id"],
                    })
            except Exception:
                pass

    # p621: الملخص للمستأجرين الحقيقيين فقط — الوهميون يظهرون في القائمة موسومين
    _real = [t for t in monitoring_data if not t.get("is_test")]
    total_products = sum(t["products_count"] for t in _real)
    total_customers = sum(t["customers_count"] for t in _real)
    total_sales = sum(t["sales_count"] for t in _real)
    total_revenue_all = sum(t["total_revenue"] for t in _real)
    total_tenants_count = len(_real)
    active_tenants_count = sum(1 for t in _real if t["is_active"])

    summary = {
        "total_tenants": total_tenants_count,
        "active_tenants": active_tenants_count,
        "total_products": total_products,
        "total_customers": total_customers,
        "total_sales": total_sales,
        "total_revenue": total_revenue_all,
    }

    return {
        "tenants": monitoring_data,
        "summary": summary,
        "alerts": alerts,
        # Legacy field — kept for backward compatibility with older consumers
        "totals": {"products": total_products, "customers": total_customers, "sales": total_sales},
    }


@router.get("/saas/payments", response_model=List[SubscriptionPaymentResponse])
async def get_payments(
    limit: int = Query(100, ge=1, le=500),  # p579-004: negatives crashed pymongo
    skip: int = Query(0, ge=0),
    tenant_id: Optional[str] = None,
    admin: dict = Depends(get_super_admin)
):
    query = {"tenant_id": tenant_id} if tenant_id else {}
    payments = await db.saas_payments.find(query, {"_id": 0}).sort("created_at", -1).skip(skip).limit(limit).to_list(limit)
    for _p in payments:  # p579-001: legacy NaN amount -> 0 for the read surface
        _v = _p.get("amount")
        if isinstance(_v, float) and not math.isfinite(_v):
            _p["amount"] = 0
    return [SubscriptionPaymentResponse(**p) for p in payments]


@router.get("/saas/finance-reports")
async def get_finance_reports(range: str = "all", admin: dict = Depends(get_super_admin)):
    now = datetime.now(timezone.utc)
    start_of_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_of_week = start_of_today - timedelta(days=now.weekday())
    start_of_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    start_of_year = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)

    range_starts = {
        "today": start_of_today.isoformat(),
        "week": start_of_week.isoformat(),
        "month": start_of_month.isoformat(),
        "year": start_of_year.isoformat(),
    }
    range_start = range_starts.get(range)
    q_range = {"created_at": {"$gte": range_start}} if range_start else {}

    total_revenue = 0.0
    monthly_revenue = 0.0
    yearly_revenue = 0.0
    pending_payments = 0.0
    expenses = 0.0
    payment_methods = {
        "ccp": {"amount": 0.0, "count": 0},
        "bank_transfer": {"amount": 0.0, "count": 0},
        "stripe": {"amount": 0.0, "count": 0},
        "cash": {"amount": 0.0, "count": 0},
        "manual": {"amount": 0.0, "count": 0},
    }

    async for payment in db.saas_payments.find({}, {"_id": 0, "amount": 1, "created_at": 1, "status": 1, "method": 1, "payment_method": 1}):
        amt = finite_or_zero(payment.get("amount"))
        created = str(payment.get("created_at") or "")
        status = str(payment.get("status") or "completed").lower()
        method = str(payment.get("method") or payment.get("payment_method") or "manual").lower()
        if method not in payment_methods:
            method = "manual"
        if status in ("pending", "waiting", "unpaid"):
            pending_payments += amt
            continue
        if created >= start_of_month.isoformat():
            monthly_revenue += amt
        if created >= start_of_year.isoformat():
            yearly_revenue += amt
        if not range_start or created >= range_start:
            total_revenue += amt
            payment_methods[method]["amount"] += amt
            payment_methods[method]["count"] += 1

    try:
        async for exp in db.platform_expenses.find(q_range, {"_id": 0, "amount": 1}):
            expenses += finite_or_zero(exp.get("amount"))
    except Exception:
        expenses = 0.0

    net_profit = round(total_revenue - expenses, 2)
    return {
        "range": range,
        "total_revenue": round(total_revenue, 2),
        "monthly_revenue": round(monthly_revenue, 2),
        "yearly_revenue": round(yearly_revenue, 2),
        "expenses": round(expenses, 2),
        "net_profit": net_profit,
        "pending_payments": round(pending_payments, 2),
        "payment_methods": payment_methods,
        "currency": "دج",
    }


@router.get("/saas/stats")
@cached_json(prefix="saas:stats", ttl=15)
async def get_saas_stats(admin: dict = Depends(get_super_admin)):
    now = datetime.now(timezone.utc)

    # p621: العدّ للمستأجرين الحقيقيين فقط — الوهميون للتطوير
    total_tenants = await db.saas_tenants.count_documents(real_tenants_q())
    active_tenants = await db.saas_tenants.count_documents(real_tenants_q({"is_active": True}))
    trial_tenants = await db.saas_tenants.count_documents(real_tenants_q({"is_trial": True}))

    seven_days_later = now + timedelta(days=7)
    expiring_soon = await db.saas_tenants.count_documents(real_tenants_q({
        "is_active": True,
        "subscription_ends_at": {"$lte": seven_days_later.isoformat()}
    }))

    start_of_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    # p597-001: the P579-001 read doctrine reached /saas/payments and
    # /saas/finance-reports but never these aggregation siblings — one legacy
    # NaN payment blinded BOTH KPI surfaces (strict-JSON 500)
    monthly_revenue_cursor = db.saas_payments.aggregate([
        {"$match": {"created_at": {"$gte": start_of_month.isoformat()},
                    "amount": FINITE_BAND}},
        {"$group": {"_id": None, "total": {"$sum": "$amount"}}}
    ])
    monthly_revenue_result = await monthly_revenue_cursor.to_list(1)
    monthly_revenue = finite_or_zero(monthly_revenue_result[0]["total"]) if monthly_revenue_result else 0.0

    total_revenue_cursor = db.saas_payments.aggregate([
        {"$match": {"amount": FINITE_BAND}},
        {"$group": {"_id": None, "total": {"$sum": "$amount"}}}
    ])
    total_revenue_result = await total_revenue_cursor.to_list(1)
    total_revenue = finite_or_zero(total_revenue_result[0]["total"]) if total_revenue_result else 0.0

    plans = await db.saas_plans.find({}, {"_id": 0, "id": 1, "name_ar": 1}).to_list(100)
    plans_distribution = {}
    for plan in plans:
        count = await db.saas_tenants.count_documents(real_tenants_q({"plan_id": plan["id"]}))  # p621
        plans_distribution[plan.get("name_ar", plan["id"])] = count

    return {
        "total_tenants": total_tenants,
        "active_tenants": active_tenants,
        "trial_tenants": trial_tenants,
        "expiring_soon": expiring_soon,
        "monthly_revenue": monthly_revenue,
        "total_revenue": total_revenue,
        "plans_distribution": plans_distribution
    }


@router.get("/saas/stats-extended")
async def get_stats_extended(admin: dict = Depends(get_super_admin)):
    now = datetime.now(timezone.utc)

    # p621: real subscribers only
    total_tenants = await db.saas_tenants.count_documents(real_tenants_q())
    active_tenants = await db.saas_tenants.count_documents(real_tenants_q({"is_active": True}))
    total_agents = await db.saas_agents.count_documents({})

    seven_days_later = now + timedelta(days=7)
    expiring_soon = await db.saas_tenants.count_documents(real_tenants_q({
        "is_active": True,
        "subscription_ends_at": {"$lte": seven_days_later.isoformat()}
    }))

    start_of_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    revenue_cursor = db.saas_payments.aggregate([  # p597-001
        {"$match": {"created_at": {"$gte": start_of_month.isoformat()},
                    "amount": FINITE_BAND}},
        {"$group": {"_id": None, "total": {"$sum": "$amount"}}}
    ])
    revenue_result = await revenue_cursor.to_list(1)
    monthly_revenue = finite_or_zero(revenue_result[0]["total"]) if revenue_result else 0.0

    return {
        "total_tenants": total_tenants,
        "active_tenants": active_tenants,
        "total_agents": total_agents,
        "expiring_soon": expiring_soon,
        "monthly_revenue": monthly_revenue
    }


# ── AI Insights snapshot (iter 18.2) ────────────────────────────────────────
# Cached 1 hour — LLM cost remains negligible even with many super-admin reloads.
@cached_json(prefix="saas:ai-insights", ttl=3600, key_fn=lambda admin: "global")
async def _generate_cached_insights(admin: dict) -> dict:
    from services.ai_insights_service import generate_ai_insights
    return await generate_ai_insights()


@router.get("/saas/ai-insights")
async def get_ai_insights(admin: dict = Depends(get_super_admin)):
    """LLM-powered platform health snapshot — refreshed hourly via Redis cache.

    Side-effect: evaluates the score and fires a Health Alert (email + DB row)
    when severity changes or 24h elapsed since the last same-severity alert.
    """
    insights = await _generate_cached_insights(admin)
    try:
        from services.health_alerts_service import evaluate_and_alert
        await evaluate_and_alert(insights)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Health alert evaluation failed: %s", exc)
    return insights


@router.post("/saas/ai-insights/refresh")
async def refresh_ai_insights(admin: dict = Depends(get_super_admin)):
    """Force a fresh snapshot (busts the 1h Redis cache for this admin)."""
    from utils.cache import cache
    try:
        await cache.delete("saas:ai-insights:global")
    except Exception:
        pass
    return await _generate_cached_insights(admin)


@router.get("/saas/health-alerts")
async def list_health_alerts(
    limit: int = 50,
    admin: dict = Depends(get_super_admin),
):
    """Recent health alerts (most recent first). Lightweight projection."""
    rows = await main_db.platform_alerts.find(
        {"kind": "health_score"},
        {"metrics_snapshot": 0},
    ).sort("created_at", -1).limit(max(1, min(limit, 200))).to_list(200)
    # Expose the Mongo _id as a string so the frontend can resolve alerts
    # (previously _id was projected out and the UI fell back to created_at,
    # producing POST .../resolve 404s).
    for _row in rows:
        if "_id" in _row:
            _row["id"] = str(_row.pop("_id"))
    open_count = await main_db.platform_alerts.count_documents(
        {"kind": "health_score", "resolved_at": None}
    )
    return {"items": rows, "open_count": open_count}


@router.post("/saas/health-alerts/{alert_id}/resolve")
async def resolve_health_alert(alert_id: str, admin: dict = Depends(get_super_admin)):
    """Mark a health alert as resolved (audit trail of admin acknowledgement)."""
    from bson import ObjectId
    try:
        oid = ObjectId(alert_id)
    except Exception:
        # Allow string id matching too (defensive)
        result = await main_db.platform_alerts.update_one(
            {"_id": alert_id, "resolved_at": None},
            {"$set": {"resolved_at": datetime.now(timezone.utc).isoformat(), "resolved_by": admin.get("id")}},
        )
        if result.matched_count == 0:
            from fastapi import HTTPException as _HE
            raise _HE(status_code=404, detail="Alert not found")
        return {"ok": True}
    result = await main_db.platform_alerts.update_one(
        {"_id": oid, "resolved_at": None},
        {"$set": {"resolved_at": datetime.now(timezone.utc).isoformat(), "resolved_by": admin.get("id")}},
    )
    if result.matched_count == 0:
        from fastapi import HTTPException as _HE
        raise _HE(status_code=404, detail="Alert not found")
    return {"ok": True}
