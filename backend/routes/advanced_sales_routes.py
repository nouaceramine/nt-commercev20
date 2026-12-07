"""
Advanced Sales Tracking & Reports Routes - Extracted from server.py
Advanced reports, employee sales, peak hours, returns analysis
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from typing import Optional
from datetime import datetime, timezone, timedelta
from utils.sale_sanitize import sanitize_sale_numbers, finite_or_zero  # P577 + P609-002

# p494b: business-hour grouping follows Africa/Algiers (fixed UTC+1, no DST)
# like every other report in the system (restaurant reports use the same
# timezone in their $dateToString/$hour aggregations).
DZ_TZ = timezone(timedelta(hours=1))


def _local_dt(iso_value):
    """Parse a stored ISO timestamp into Africa/Algiers local time."""
    try:
        dt = datetime.fromisoformat(str(iso_value).replace("Z", "+00:00"))
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(DZ_TZ)


def _date_wall(value, label):
    """p614-001: P603-006 doctrine — garbage bounds are rejected, never a
    silent wrong window (validation only; the original string keeps the
    exact window semantics)."""
    if value is None:
        return
    try:
        datetime.strptime(str(value)[:10], "%Y-%m-%d")
    except (TypeError, ValueError):
        raise HTTPException(status_code=400,
                            detail=f"{label} غير صالح — المطلوب YYYY-MM-DD")


def create_advanced_sales_routes(db, get_current_user, get_tenant_admin, require_tenant) -> dict:
    router = APIRouter(prefix="/sales", tags=["advanced-sales"])

    @router.get("/advanced-report")
    async def get_advanced_sales_report(start_date: Optional[str] = None, end_date: Optional[str] = None, employee_id: Optional[str] = None, customer_id: Optional[str] = None, product_id: Optional[str] = None, payment_method: Optional[str] = None, admin: dict = Depends(get_tenant_admin)):
        query = {"status": {"$ne": "returned"}}
        _date_wall(start_date, "تاريخ البداية")  # p614-001
        _date_wall(end_date, "تاريخ النهاية")  # p614-001
        if start_date:
            query["created_at"] = {"$gte": start_date}
        if end_date:
            query.setdefault("created_at", {})["$lte"] = end_date + "T23:59:59"
        if employee_id:
            query["employee_id"] = employee_id
        if customer_id:
            query["customer_id"] = customer_id
        if payment_method:
            query["payment_method"] = payment_method
        sales = await db.sales.find(query, {"_id": 0}).sort("created_at", -1).to_list(1000)
        sales = [sanitize_sale_numbers(s) for s in sales]  # P577
        if product_id:
            sales = [s for s in sales if any(i.get("product_id") == product_id for i in s.get("items", []))]
        # P609-002: the P577 clamp fixes non-finite FLOATS only — legacy
        # TEXT slips through (the P594-005 lesson) and used to 500 the whole
        # report. Coerce at consumption; poison counts 0, the surface lives.
        total_amount = sum(finite_or_zero(s.get("total")) for s in sales)
        total_paid = sum(finite_or_zero(s.get("paid_amount")) for s in sales)
        total_discount = sum(finite_or_zero(s.get("discount")) for s in sales)
        # p564-010: p548-002 doctrine — a legacy row without a purchase_price
        # snapshot falls back to the PRODUCT cost; the old 0.7x heuristic
        # fabricated a 30% margin on every legacy line
        from services.reporting import product_price_map as _ppm
        _costs = await _ppm(db, (i.get("product_id") for s in sales for i in s.get("items", [])))
        total_profit = 0
        for s in sales:
            for i in s.get("items", []):
                _pp = i.get("purchase_price")
                if _pp is None:
                    _pp = _costs.get(i.get("product_id"), 0)
                _iq = i.get("quantity")
                _iq = 1 if _iq is None else finite_or_zero(_iq)  # missing -> 1 (legacy default)
                total_profit += (finite_or_zero(i.get("unit_price")) - finite_or_zero(_pp)) * _iq
        by_employee, by_payment, product_sales = {}, {}, {}
        for sale in sales:
            eid = sale.get("employee_id", "unknown")
            by_employee.setdefault(eid, {"employee_id": eid, "name": sale.get("employee_name", "غير محدد"), "count": 0, "total": 0})
            by_employee[eid]["count"] += 1
            by_employee[eid]["total"] += finite_or_zero(sale.get("total"))
            m = sale.get("payment_method", "cash")
            by_payment.setdefault(m, {"count": 0, "total": 0})
            by_payment[m]["count"] += 1
            by_payment[m]["total"] += finite_or_zero(sale.get("total"))
            for i in sale.get("items", []):
                pid = i.get("product_id", "unknown")
                product_sales.setdefault(pid, {"name": i.get("product_name", "غير محدد"), "quantity": 0, "total": 0})
                _pq = i.get("quantity")
                product_sales[pid]["quantity"] += 1 if _pq is None else finite_or_zero(_pq)
                product_sales[pid]["total"] += finite_or_zero(i.get("total"))
        return {"sales": sales, "statistics": {"total_sales": len(sales), "total_amount": total_amount, "total_paid": total_paid, "total_remaining": total_amount - total_paid, "total_discount": total_discount, "total_profit": total_profit, "average_sale": total_amount / len(sales) if sales else 0}, "by_employee": list(by_employee.values()), "by_payment_method": by_payment, "top_products": sorted(product_sales.values(), key=lambda x: x["total"], reverse=True)[:10]}

    @router.get("/employee-report/{employee_id}")
    async def get_employee_sales_report(employee_id: str, start_date: Optional[str] = None, end_date: Optional[str] = None, admin: dict = Depends(get_tenant_admin)):
        query = {"employee_id": employee_id, "status": {"$ne": "returned"}}
        _date_wall(start_date, "تاريخ البداية")  # p614-001
        _date_wall(end_date, "تاريخ النهاية")  # p614-001
        if start_date:
            query["created_at"] = {"$gte": start_date}
        if end_date:
            query.setdefault("created_at", {})["$lte"] = end_date + "T23:59:59"
        sales = await db.sales.find(query, {"_id": 0}).sort("created_at", -1).to_list(1000)
        sales = [sanitize_sale_numbers(s) for s in sales]  # P577
        employee = await db.employees.find_one({"id": employee_id}, {"_id": 0})
        if not employee:
            # p494b: sales made by tenant users (owner/manager) carry their user
            # id; fall back to the users collection so the report still names them
            employee = await db.users.find_one({"id": employee_id}, {"_id": 0, "id": 1, "name": 1, "email": 1, "role": 1})
        total_amount = sum(finite_or_zero(s.get("total")) for s in sales)
        total_paid = sum(finite_or_zero(s.get("paid_amount")) for s in sales)
        by_hour = {}
        for sale in sales:
            local = _local_dt(sale.get("created_at"))
            if local is None:
                continue
            hour = f"{local.hour:02d}"
            by_hour.setdefault(hour, {"count": 0, "total": 0})
            by_hour[hour]["count"] += 1
            by_hour[hour]["total"] += finite_or_zero(sale.get("total"))
        return {"employee": employee, "sales": sales, "statistics": {"total_sales": len(sales), "total_amount": total_amount, "total_paid": total_paid, "total_remaining": total_amount - total_paid, "average_sale": total_amount / len(sales) if sales else 0}, "by_hour": by_hour}

    @router.get("/peak-hours")
    async def get_peak_hours_report(days: int = Query(30, ge=1, le=366), admin: dict = Depends(get_tenant_admin)):
        start_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        sales = await db.sales.find({"created_at": {"$gte": start_date}, "status": {"$ne": "returned"}}, {"_id": 0, "created_at": 1, "total": 1}).to_list(10000)
        sales = [sanitize_sale_numbers(s) for s in sales]  # P577
        by_hour = {str(i).zfill(2): {"count": 0, "total": 0} for i in range(24)}
        day_names_ar = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]
        by_day = {i: {"count": 0, "total": 0, "name_ar": day_names_ar[i]} for i in range(7)}
        for sale in sales:
            local = _local_dt(sale.get("created_at"))
            if local is None:
                continue
            hour = f"{local.hour:02d}"
            by_hour[hour]["count"] += 1
            by_hour[hour]["total"] += finite_or_zero(sale.get("total"))
            by_day[local.weekday()]["count"] += 1
            by_day[local.weekday()]["total"] += finite_or_zero(sale.get("total"))
        return {"by_hour": by_hour, "by_day": list(by_day.values()), "peak_hour": max(by_hour.items(), key=lambda x: x[1]["total"])[0] if by_hour else None, "peak_day": max(by_day.items(), key=lambda x: x[1]["total"])[0] if by_day else None}

    @router.get("/returns-report")
    async def get_returns_report(start_date: Optional[str] = None, end_date: Optional[str] = None, admin: dict = Depends(get_tenant_admin)):
        query = {"status": "returned"}
        _date_wall(start_date, "تاريخ البداية")  # p614-001
        _date_wall(end_date, "تاريخ النهاية")  # p614-001
        if start_date:
            query["returned_at"] = {"$gte": start_date}
        if end_date:
            query.setdefault("returned_at", {})["$lte"] = end_date + "T23:59:59"
        returns = await db.sales.find(query, {"_id": 0}).sort("returned_at", -1).to_list(1000)
        returns = [sanitize_sale_numbers(s) for s in returns]  # P577
        by_reason = {}
        for ret in returns:
            reason = ret.get("return_reason") or "غير محدد"
            by_reason.setdefault(reason, {"count": 0, "total": 0})
            by_reason[reason]["count"] += 1
            by_reason[reason]["total"] += finite_or_zero(ret.get("total"))
        return {"returns": returns, "statistics": {"total_returns": len(returns), "total_amount": sum(finite_or_zero(r.get("total")) for r in returns)}, "by_reason": by_reason}

    @router.get("/{sale_id}/audit-log")
    async def get_sale_audit_log(sale_id: str, admin: dict = Depends(get_tenant_admin)):
        # p494b: a ghost sale id must not answer 200 — same contract as the
        # sale resource itself; also closes cross-tenant probing
        sale = await db.sales.find_one({"id": sale_id}, {"_id": 0, "id": 1})
        if not sale:
            raise HTTPException(status_code=404, detail="Sale not found")
        return await db.sale_audit_logs.find({"sale_id": sale_id}, {"_id": 0}).sort("created_at", -1).to_list(100)

    return router
