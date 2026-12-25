# -*- coding: utf-8 -*-
"""p657/F9 + p662/F15 — تحليلات التقارير.

F9: التكلفة الأولية (Prime Cost = COGS + أجور) ونسبتها من الإيراد،
    ونقطة التعادل = التكاليف الثابتة ÷ (1 − نسبة تكلفة المبيعات).
F15: مقارنة شهر بسابقه (إيراد/تكلفة/مصروفات/أجور/صافي + فروق ونِسَب).

قراءة فقط — لا كتابة ولا معاملات. المصادر:
- الإيراد/COGS: sales (الحالات النشطة عبر active_sales_window) مع
  purchase_price المخزَّن وقت البيع (p650) — لا إعادة اشتقاق.
- المصروفات: expenses بالدينار فقط (نفس منطق daily-ops).
- الأجور: daily → worker_attendance×daily_wage؛ monthly → utils.payroll_mode.
"""
import calendar
import math
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from services.reporting import active_sales_window
from utils.money import finite_or_zero as _fz

_TZ = timezone(timedelta(hours=1))  # توقيت الجزائر — نفس daily-ops


# ── دوال نقية (قابلة للاختبار) ─────────────────────────────────

def month_bounds(month: str):
    """'YYYY-MM' → (start_utc, end_utc) بحدود اليوم المحلي، أو ValueError."""
    if len(month) != 7 or month[4] != "-":
        raise ValueError("month")
    y, m = int(month[:4]), int(month[5:7])
    if not (2000 <= y <= 2100) or not (1 <= m <= 12):
        raise ValueError("month")
    start = datetime(y, m, 1, tzinfo=_TZ).astimezone(timezone.utc)
    end = (datetime(y + 1, 1, 1, tzinfo=_TZ) if m == 12
           else datetime(y, m + 1, 1, tzinfo=_TZ)).astimezone(timezone.utc)
    return start, end


def prev_month(month: str) -> str:
    y, m = int(month[:4]), int(month[5:7])
    return f"{y - 1}-12" if m == 1 else (f"{y}-{m - 1:02d}" if m > 2 else f"{y}-0{m - 1}")


def _pct_delta(cur: float, prev: float):
    """نسبة التغير % — None عند غياب الأساس."""
    cur, prev = _fz(cur), _fz(prev)
    if prev == 0:
        return None
    return round((cur - prev) / abs(prev) * 100, 1)


def _block(revenue: float, cogs: float, labor: float, expenses: float) -> dict:
    """كتلة المؤشرات المشتقة — نقية بالكامل."""
    revenue, cogs = _fz(revenue), _fz(cogs)
    labor, expenses = _fz(labor), _fz(expenses)
    prime = round(cogs + labor, 2)
    cogs_ratio = (cogs / revenue) if revenue > 0 else None
    fixed = round(labor + expenses, 2)
    cm_ratio = (1 - cogs_ratio) if cogs_ratio is not None else None
    break_even = (round(fixed / cm_ratio, 2)
                  if cm_ratio and cm_ratio > 0 else None)
    return {
        "revenue": round(revenue, 2),
        "cogs": round(cogs, 2),
        "labor": round(labor, 2),
        "expenses": round(expenses, 2),
        "prime_cost": prime,
        "prime_cost_pct": (round(prime / revenue * 100, 1) if revenue > 0 else None),
        "cogs_pct": (round(cogs_ratio * 100, 1) if cogs_ratio is not None else None),
        "fixed_costs": fixed,
        "break_even_revenue": break_even,
        "net": round(revenue - cogs - labor - expenses, 2),
    }


def create_reports_analytics_routes(db, get_current_user, get_tenant_admin,
                                    require_tenant):
    router = APIRouter()

    async def _sales_cogs(start, end):
        """إيراد + COGS من purchase_price المخزَّن وقت البيع (p650)."""
        revenue = cogs = 0.0
        count = 0
        async for s in db.sales.find(
                active_sales_window(start, end),
                {"_id": 0, "total": 1, "items": 1}):
            revenue += _fz(s.get("total"))
            count += 1
            items = s.get("items")
            if isinstance(items, list):
                for it in items:
                    cogs += _fz(it.get("quantity")) * _fz(it.get("purchase_price"))
        return round(revenue, 2), round(cogs, 2), count

    async def _expenses_dzd(start, end) -> float:
        total = 0.0
        async for e in db.expenses.find(
                {"date": {"$gte": start.isoformat(), "$lt": end.isoformat()}},
                {"_id": 0, "amount": 1, "currency": 1}):
            if (e.get("currency") or "DZD") != "DZD":
                continue
            total += _fz(e.get("amount"))
        return round(total, 2)

    async def _labor(start, end) -> float:
        from utils.payroll_mode import payroll_mode as _pm, monthly_daily_wages as _mdw
        doc = await db.restaurant_settings.find_one(
            {"_id": "order_settings"}, {"_id": 0, "payroll_mode": 1}) or {}
        if _pm(doc) == "monthly":
            emps = await db.employees.find(
                {"active": {"$ne": False}},
                {"_id": 0, "id": 1, "name": 1, "salary": 1}).to_list(500)
            days = max(1, (end - start).days)
            rows, total = _mdw(emps, calendar.monthrange(
                end.year, end.month)[1], days)
            return round(total, 2)
        # daily: حضور × أجر يومي (الأجر الحالي — تغييره بأثر رجعي غير مدعوم)
        att = await db.worker_attendance.find(
            {"date": {"$gte": start.date().isoformat(),
                      "$lt": end.date().isoformat()},
             "present": True},
            {"_id": 0, "worker_id": 1}).to_list(5000)
        days_by_w = {}
        for a in att:
            wid = a.get("worker_id")
            if wid:
                days_by_w[wid] = days_by_w.get(wid, 0) + 1
        if not days_by_w:
            return 0.0
        total = 0.0
        async for w in db.workers.find(
                {"id": {"$in": list(days_by_w)}, "active": {"$ne": False}},
                {"_id": 0, "id": 1, "daily_wage": 1}):
            total += _fz(w.get("daily_wage")) * days_by_w.get(w.get("id"), 0)
        return round(total, 2)

    async def _window_block(start, end):
        revenue, cogs, _n = await _sales_cogs(start, end)
        expenses = await _expenses_dzd(start, end)
        labor = await _labor(start, end)
        return _block(revenue, cogs, labor, expenses)

    # ── F9: التكلفة الأولية + نقطة التعادل ──
    @router.get("/reports/prime-cost")
    async def prime_cost(days: int = Query(30, ge=1, le=365),
                         admin: dict = Depends(get_tenant_admin)):
        end = datetime.now(timezone.utc)
        start = end - timedelta(days=days)
        out = await _window_block(start, end)
        out["days"] = days
        out["from"] = start.date().isoformat()
        out["to"] = end.date().isoformat()
        return out

    # ── F15: مقارنة شهر بسابقه ──
    @router.get("/reports/month-compare")
    async def month_compare(month: Optional[str] = None,
                            admin: dict = Depends(get_tenant_admin)):
        now = datetime.now(_TZ)
        month = (month or f"{now.year}-{now.month:02d}")[:7]
        try:
            cs, ce = month_bounds(month)
            pm = prev_month(month)
            ps, pe = month_bounds(pm)
        except (ValueError, IndexError):
            raise HTTPException(status_code=400, detail="صيغة الشهر YYYY-MM")
        cur = await _window_block(cs, ce)
        prev = await _window_block(ps, pe)
        deltas = {k: {"delta": round(cur[k] - (prev[k] or 0), 2),
                      "pct": _pct_delta(cur[k], prev[k] or 0)}
                  for k in ("revenue", "cogs", "labor", "expenses", "net")}
        return {"month": month, "prev_month": pm,
                "current": cur, "previous": prev, "deltas": deltas}

    return {"reports_analytics_router": router}
