"""
Stats, Reports & Analytics Routes - Extracted from server.py
Dashboard stats, sales analytics, profit reports, AI predictions
"""
import io
import math

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from typing import Optional
from datetime import date, datetime, time, timezone, timedelta
from zoneinfo import ZoneInfo
from utils.inventory_queries import low_stock_filter
from utils.money import FINITE_BAND, finite_or_zero, sanitize_finite_tree  # p581
from services.reporting import (
    active_sales_window, business_day_bounds, created_at_window,
    sales_chart_rows, sum_sales_window, top_products_rows,
    product_price_map, product_docs_map,
)  # P654


def _sound_number(v) -> bool:
    """p581: True only for real finite numbers (bool excluded). The falsy-`or`
    idiom cannot be fixed blindly — 0 is a LEGAL snapshot (gift rows, p148)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


_REPORT_TZ = ZoneInfo("Africa/Algiers")


def report_date_bounds(start_date=None, end_date=None, days: int = 30):
    """Inclusive local calendar dates -> half-open UTC bounds."""
    days = int(days)
    if days < 1 or days > 3660:
        raise ValueError("عدد أيام الفترة غير صالح")
    try:
        if start_date or end_date:
            end_d = date.fromisoformat(str(end_date)) if end_date else date.today()
            start_d = date.fromisoformat(str(start_date)) if start_date else end_d - timedelta(days=days - 1)
        else:
            end_d = datetime.now(_REPORT_TZ).date()
            start_d = end_d - timedelta(days=days - 1)
    except (TypeError, ValueError):
        raise ValueError("صيغة التاريخ غير صالحة — المطلوب YYYY-MM-DD")
    if start_d > end_d or (end_d - start_d).days > 3660:
        raise ValueError("نطاق التاريخ غير صالح")
    start_local = datetime.combine(start_d, time.min, tzinfo=_REPORT_TZ)
    end_local = datetime.combine(end_d + timedelta(days=1), time.min, tzinfo=_REPORT_TZ)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc), start_d.isoformat(), end_d.isoformat()


# p672: محاور أسماء الأيام/الأسابيع/الشهور — بلا تواريخ أرقام على المحور الأفقي
_WEEKDAY_AR = ("الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد")
_WEEKDAY_FR = ("Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche")
_MONTH_AR = ("جانفي", "فيفري", "مارس", "أفريل", "ماي", "جوان", "جويلية", "أوت", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر")
_MONTH_FR = ("Janvier", "Février", "Mars", "Avril", "Mai", "Juin", "Juillet", "Août", "Septembre", "Octobre", "Novembre", "Décembre")


def _annotate_bucket_labels(spec, mode: str, idx: int):
    sd, ed = spec["start_d"], spec["end_d"]
    last_d = ed - timedelta(days=1)
    rng_ar = f"{sd.strftime('%d/%m/%Y')}" if sd == last_d else f"{sd.strftime('%d/%m')} – {last_d.strftime('%d/%m/%Y')}"
    rng_fr = rng_ar
    if mode == "daily":
        wd = sd.weekday()
        spec["label_ar"] = _WEEKDAY_AR[wd]
        spec["label_fr"] = _WEEKDAY_FR[wd]
        spec["range_label_ar"] = f"{_WEEKDAY_AR[wd]} {sd.strftime('%d/%m/%Y')}"
        spec["range_label_fr"] = f"{_WEEKDAY_FR[wd]} {sd.strftime('%d/%m/%Y')}"
        spec["sub_label"] = sd.strftime("%d/%m")
    elif mode == "weekly":
        spec["label_ar"] = f"الأسبوع {idx + 1}"
        spec["label_fr"] = f"Semaine {idx + 1}"
        spec["range_label_ar"] = f"الأسبوع {idx + 1} ({rng_ar})"
        spec["range_label_fr"] = f"Semaine {idx + 1} ({rng_fr})"
        spec["sub_label"] = rng_ar
    else:
        m = sd.month
        spec["label_ar"] = _MONTH_AR[m - 1]
        spec["label_fr"] = _MONTH_FR[m - 1]
        spec["range_label_ar"] = f"{_MONTH_AR[m - 1]} {sd.year}" if sd.month == last_d.month else rng_ar
        spec["range_label_fr"] = f"{_MONTH_FR[m - 1]} {sd.year}" if sd.month == last_d.month else rng_fr
        spec["sub_label"] = f"{sd.year}"
    spec["label"] = spec["label_ar"]
    spec["range_label"] = spec["range_label_ar"]
    return spec


def revenue_bucket_specs(mode: str, now=None, start_date=None, end_date=None):
    """Dashboard revenue buckets — default trailing windows or custom local date range."""
    if mode not in ("daily", "weekly", "monthly"):
        raise ValueError("الوضع يجب أن يكون daily أو weekly أو monthly")
    current = (now or datetime.now(timezone.utc))
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    local_today = current.astimezone(_REPORT_TZ).date()
    specs = []
    custom = bool(start_date or end_date)
    if custom:
        if not (start_date and end_date):
            raise ValueError("حدّد تاريخ البداية وتاريخ النهاية معًا")
        try:
            s_str, e_str = str(start_date).strip(), str(end_date).strip()
            start_d = date.fromisoformat(s_str)
            end_d = date.fromisoformat(e_str)
            if start_d.isoformat() != s_str or end_d.isoformat() != e_str:
                raise ValueError()
        except (TypeError, ValueError):
            raise ValueError("صيغة التاريخ غير صالحة — المطلوب YYYY-MM-DD")
        if start_d > end_d:
            raise ValueError("تاريخ البداية يجب أن يسبق تاريخ النهاية أو يساويه")
        span = (end_d - start_d).days + 1
        if mode == "daily":
            if span > 366:
                raise ValueError("المدة القصوى للرسم اليومي 366 يومًا — اختر أسبوعيًا أو شهريًا للمدد الأطول")
            d = start_d
            while d <= end_d:
                specs.append({"key": d.isoformat(), "start_d": d, "end_d": d + timedelta(days=1)})
                d += timedelta(days=1)
        elif mode == "weekly":
            if span > 1900:
                raise ValueError("المدة القصوى للرسم الأسبوعي 5 سنوات — اختر شهريًا للمدد الأطول")
            # Align buckets to Saturday business weeks, clamped to chosen range
            this_sat = start_d - timedelta(days=(start_d.weekday() + 2) % 7)
            end_excl = end_d + timedelta(days=1)
            sat = this_sat
            while sat < end_excl:
                bs = max(sat, start_d)
                be = min(sat + timedelta(days=7), end_excl)
                if bs < be:
                    specs.append({"key": sat.isoformat(), "start_d": bs, "end_d": be})
                sat += timedelta(days=7)
        else:
            if span > 3660:
                raise ValueError("المدة القصوى للرسم الشهري 10 سنوات")
            y, m = start_d.year, start_d.month
            end_excl = end_d + timedelta(days=1)
            while True:
                ms = date(y, m, 1)
                ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
                me = date(ny, nm, 1)
                if ms >= end_excl:
                    break
                bs, be = max(ms, start_d), min(me, end_excl)
                if bs < be:
                    specs.append({"key": f"{y:04d}-{m:02d}", "start_d": bs, "end_d": be})
                y, m = ny, nm
        for i, spec in enumerate(specs):
            _annotate_bucket_labels(spec, mode, i)
    elif mode == "daily":
        for i in range(13, -1, -1):
            d = local_today - timedelta(days=i)
            specs.append({"key": d.isoformat(), "start_d": d, "end_d": d + timedelta(days=1)})
    elif mode == "weekly":
        # Business week starts Saturday.
        days_since_sat = (local_today.weekday() + 2) % 7
        this_sat = local_today - timedelta(days=days_since_sat)
        for i in range(7, -1, -1):
            d = this_sat - timedelta(days=7 * i)
            specs.append({"key": d.isoformat(), "start_d": d, "end_d": d + timedelta(days=7)})
    else:
        y, m = local_today.year, local_today.month
        keys = []
        for i in range(5, -1, -1):
            mm = m - i
            yy = y
            while mm <= 0:
                mm += 12
                yy -= 1
            keys.append((yy, mm))
        for yy, mm in keys:
            ny, nm = (yy + 1, 1) if mm == 12 else (yy, mm + 1)
            specs.append({"key": f"{yy:04d}-{mm:02d}", "start_d": date(yy, mm, 1), "end_d": date(ny, nm, 1)})
    for i, spec in enumerate(specs):
        spec["start"] = datetime.combine(spec["start_d"], time.min, tzinfo=_REPORT_TZ).astimezone(timezone.utc)
        spec["end"] = datetime.combine(spec["end_d"], time.min, tzinfo=_REPORT_TZ).astimezone(timezone.utc)
        if "label_ar" not in spec:
            _annotate_bucket_labels(spec, mode, i)
    return specs


def _revenue_bucket_key(local_key: str, mode: str) -> str:
    d = date.fromisoformat(local_key)
    if mode == "daily":
        return local_key
    if mode == "weekly":
        return (d - timedelta(days=(d.weekday() + 2) % 7)).isoformat()
    return local_key[:7]


def _field_window(field: str, start, end):
    return {"$or": [
        {field: {"$gte": start, "$lt": end}},
        {field: {"$gte": start.isoformat(), "$lt": end.isoformat()}},
    ]}


def _local_day_key(value) -> str:
    # p670: date-only strings and plain dates are local calendar keys directly.
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str):
        s = value.strip()
        if len(s) == 10 and s[4] == "-" and s[7] == "-":
            try:
                return date.fromisoformat(s).isoformat()
            except ValueError:
                return ""
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_REPORT_TZ).date().isoformat()
    except (TypeError, ValueError):
        return ""


def _sale_remaining_amount(sale: dict) -> float:
    """p670: outstanding credit of a sale — GostoFood partial rows store `remaining`
    while `debt_amount` is 0. Fall back to total - paid_amount only when absent."""
    rem = sale.get("remaining")
    if _sound_number(rem):
        return max(0.0, float(rem))
    return round(max(0.0, finite_or_zero(sale.get("total")) - finite_or_zero(sale.get("paid_amount"))), 2)


def _in_local_range(value, start_key: str, end_key: str) -> bool:
    key = _local_day_key(value)
    return bool(key) and start_key <= key <= end_key


def _ts_sort_value(value) -> float:
    """p670: chronological sort key for mixed BSON datetime / ISO string rows."""
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _wide_field_window(field: str, start, end, pad_days: int = 2):
    """Wider Mongo prefilter (catches date-only and non-UTC offset strings);
    callers MUST post-filter in Python with _in_local_range / _local_day_key."""
    ws, we = start - timedelta(days=pad_days), end + timedelta(days=pad_days)
    return {"$or": [
        {field: {"$gte": ws, "$lt": we}},
        {field: {"$gte": ws.isoformat(), "$lt": we.isoformat()}},
    ]}


def _item_list(sale) -> list:
    """p643: only real lists iterate — a poisoned non-array `items` (string/
    None) skips the sale's cost rows; it must never crash the report
    (P639-D10 parity) nor zero the whole month's COGS."""
    items = sale.get("items")
    return items if isinstance(items, list) else []


def create_stats_routes(db, get_current_user, get_tenant_admin, require_tenant, init_cash_boxes, CURRENCY="DZD", main_db=None) -> dict:
    from utils.permissions import create_cashier_block
    router = APIRouter(tags=["stats-reports"])
    block_cashier = create_cashier_block(get_current_user)

    # p573-006: the P554-007 walls covered numeric limit/days, but the string
    # `period` stayed open — a garbage value was silently accepted with the
    # WRONG window (sales-chart fell back to 30d, the others to 365d).
    _PERIODS = ("week", "month", "year")

    def _check_period(period: str):
        if period not in _PERIODS:
            raise HTTPException(status_code=422,
                                detail="الفترة غير صالحة — المسموح: week, month, year")

    # ── Main Dashboard Stats ──
    @router.get("/stats")
    async def get_stats(admin: dict = Depends(get_tenant_admin)):
        from services.cache_service import cache
        tenant_id = admin.get("tenant_id", "main")
        cache_key = f"stats:dashboard:{tenant_id}"
        cached = cache.get(cache_key)
        if cached:
            return cached

        await init_cash_boxes()
        total_products = await db.products.count_documents({})
        total_customers = await db.customers.count_documents({})
        total_suppliers = await db.suppliers.count_documents({})
        total_employees = await db.employees.count_documents({})

        pipeline = [
            {"$match": low_stock_filter()},
            {"$count": "count"}
        ]
        result = await db.products.aggregate(pipeline).to_list(1)
        low_stock = result[0]["count"] if result else 0

        now = datetime.now(timezone.utc)
        today = (now + timedelta(hours=1)).strftime("%Y-%m-%d")  # P654: Algeria
        today_start, today_end = business_day_bounds(today)
        today_sales = await sum_sales_window(db, today_start, min(today_end, now))

        cash_boxes = await db.cash_boxes.find({}, {"_id": 0}).to_list(100)
        total_cash = sum(finite_or_zero(b.get("balance")) for b in cash_boxes if b.get("id") != "personal")  # p68: personal money is outside business capital; p581-001: NaN box balances read as 0

        # ── p162: Real capital ──
        # capital = stock value at purchase cost + business cash boxes (excl. personal)
        #           − today's expenses NOT charged to any box (boxed expenses already reduced balances → no double count)
        stock_val_agg = await db.products.aggregate([
            {"$match": {"purchase_price": dict(FINITE_BAND), "quantity": dict(FINITE_BAND)}},  # p581-001
            {"$group": {"_id": None, "total": {"$sum": {"$multiply": [
                {"$convert": {"input": "$purchase_price", "to": "double", "onError": 0, "onNull": 0}},
                {"$convert": {"input": "$quantity", "to": "double", "onError": 0, "onNull": 0}}
            ]}}}}
        ]).to_list(1)
        stock_value = round(stock_val_agg[0]["total"], 2) if stock_val_agg else 0
        next_day = (datetime.strptime(today, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
        unboxed_exp_agg = await db.expenses.aggregate([
            {"$match": {
                "date": {"$gte": today, "$lt": next_day},
                "amount": dict(FINITE_BAND),  # p614-005: one NaN expense NaN'd the whole capital
                "$or": [{"payment_method": {"$exists": False}}, {"payment_method": None}, {"payment_method": ""}],
                "currency": {"$ne": "USD"},
            }},
            {"$group": {"_id": None, "total": {"$sum": "$amount"}}}
        ]).to_list(1)
        unboxed_expenses_today = round(unboxed_exp_agg[0]["total"], 2) if unboxed_exp_agg else 0

        # ── p165: flexy/IPTV platform wallet + operator SIM balances count toward capital ──
        flexy_wallet_balance = 0.0
        try:
            if main_db is not None:
                _ent = admin.get("tenant_id") or admin.get("id", "")
                _w = await main_db.wallets.find_one({"entity_id": _ent}, {"_id": 0, "balance": 1})
                # p614-005: float(x or 0) kept NaN truthy -> nan -> capital 0
                flexy_wallet_balance = round(finite_or_zero((_w or {}).get("balance")), 2)
        except Exception:
            flexy_wallet_balance = 0.0
        sim_slots_list = await db.sim_slots.find({}, {"_id": 0}).to_list(20)
        # p593-002: float(x or 0) crashed on TEXT poison ("abc" -> ValueError ->
        # /stats 500) and float(NaN) NaNed the WHOLE sim total (the sound bonus
        # was lost). finite_or_zero — poison displays 0, sound values flow.
        sim_balance_total = round(sum(finite_or_zero(s.get("balance")) + finite_or_zero(s.get("bonus_balance")) for s in sim_slots_list), 2)
        sim_stock_value = round(sum(finite_or_zero(s.get("empty_sims")) * finite_or_zero(s.get("sim_unit_cost")) for s in sim_slots_list), 2)
        # ── p166: physical card stock (scratch/idoom/other) at cost + prepaid IPTV panel balance ──
        card_stock_list = await db.card_stock.find({}, {"_id": 0, "quantity": 1, "unit_cost": 1}).to_list(500)
        card_stock_value = round(sum(finite_or_zero(c.get("quantity")) * finite_or_zero(c.get("unit_cost")) for c in card_stock_list), 2)  # p593-002
        _panel_doc = await db.digital_panel_balance.find_one({"id": "default"}, {"_id": 0, "balance": 1})
        iptv_panel_balance = round(finite_or_zero((_panel_doc or {}).get("balance")), 2)  # p593-002
        capital = round(stock_value + total_cash - unboxed_expenses_today + flexy_wallet_balance + sim_balance_total + sim_stock_value + card_stock_value + iptv_panel_balance, 2)

        unread_notifications = await db.notifications.count_documents({"read": False})

        total_receivables = await db.debts.aggregate([
            {"$match": {"type": "receivable", "status": {"$ne": "paid"},
                        "remaining_amount": dict(FINITE_BAND)}},  # p643: one NaN NaN'd the whole receivables line
            {"$group": {"_id": None, "total": {"$sum": "$remaining_amount"}}}
        ]).to_list(1)
        total_payables = await db.debts.aggregate([
            {"$match": {"type": "payable", "status": {"$ne": "paid"},
                        "remaining_amount": dict(FINITE_BAND)}},  # p643
            {"$group": {"_id": None, "total": {"$sum": "$remaining_amount"}}}
        ]).to_list(1)

        # Customer wallet aggregates ─ used by dashboard cards
        # "رصيد محفظة الزبون" — total positive prepaid credit held by customers
        customer_balance_agg = await db.customers.aggregate([
            {"$match": {"balance": {"$gt": 0}}},
            {"$group": {"_id": None, "total": {"$sum": "$balance"}, "count": {"$sum": 1}}}
        ]).to_list(1)
        customer_balance_total = customer_balance_agg[0]["total"] if customer_balance_agg else 0
        customer_balance_count = customer_balance_agg[0]["count"] if customer_balance_agg else 0

        # "ديون محفظة الزبون" — total outstanding from unpaid sales (debt_amount > 0)
        customer_debt_agg = await db.sales.aggregate([
            {"$match": {"debt_amount": {"$gt": 0}, "status": {"$ne": "returned"}}},
            {"$group": {"_id": "$customer_id", "total_debt": {"$sum": "$debt_amount"}}},
            {"$group": {"_id": None, "total": {"$sum": "$total_debt"}, "count": {"$sum": 1}}}
        ]).to_list(1)
        customer_debt_total = customer_debt_agg[0]["total"] if customer_debt_agg else 0
        customers_with_debt = customer_debt_agg[0]["count"] if customer_debt_agg else 0

        # p115: today's NEW debt — what went out as debt today
        customer_debt_today_agg = await db.sales.aggregate([
            {"$match": active_sales_window(today_start, min(today_end, now), {"debt_amount": {"$gt": 0}})},
            {"$group": {"_id": None, "total": {"$sum": "$debt_amount"}, "count": {"$sum": 1}}}
        ]).to_list(1)
        customer_debt_today = customer_debt_today_agg[0]["total"] if customer_debt_today_agg else 0
        customer_debt_today_count = customer_debt_today_agg[0]["count"] if customer_debt_today_agg else 0

        supplier_debt_today_agg = await db.purchases.aggregate([
            {"$match": {**created_at_window(today_start, min(today_end, now)), "remaining": {"$gt": 0}}},
            {"$group": {"_id": None, "total": {"$sum": "$remaining"}, "count": {"$sum": 1}}}
        ]).to_list(1)
        supplier_debt_today = supplier_debt_today_agg[0]["total"] if supplier_debt_today_agg else 0
        supplier_debt_today_count = supplier_debt_today_agg[0]["count"] if supplier_debt_today_agg else 0

        supplier_debt_agg = await db.suppliers.aggregate([
            {"$match": {"balance": {"$gt": 0}}},
            {"$group": {"_id": None, "total": {"$sum": "$balance"}, "count": {"$sum": 1}}}
        ]).to_list(1)
        supplier_debt_total = supplier_debt_agg[0]["total"] if supplier_debt_agg else 0

        response = {
            "total_products": total_products, "total_customers": total_customers,
            "total_suppliers": total_suppliers, "total_employees": total_employees,
            "low_stock_count": low_stock,
            "today_sales_total": today_sales["total"],
            "today_sales_count": today_sales["count"],
            "total_cash": total_cash, "cash_boxes": cash_boxes,
            "stock_value": stock_value,
            "unboxed_expenses_today": unboxed_expenses_today,
            "flexy_wallet_balance": flexy_wallet_balance,
            "sim_balance_total": sim_balance_total,
            "sim_stock_value": sim_stock_value,
            "card_stock_value": card_stock_value,
            "iptv_panel_balance": iptv_panel_balance,
            "capital": capital,
            "unread_notifications": unread_notifications,
            "total_receivables": total_receivables[0]["total"] if total_receivables else 0,
            "total_payables": total_payables[0]["total"] if total_payables else 0,
            "customer_balance_total": customer_balance_total,
            "customer_balance_count": customer_balance_count,
            "customer_debt_total": customer_debt_total,
            "customers_with_debt": customers_with_debt,
            "customer_debt_today": customer_debt_today,
            "customer_debt_today_count": customer_debt_today_count,
            "supplier_debt_today": supplier_debt_today,
            "supplier_debt_today_count": supplier_debt_today_count,
            "supplier_debt_total": supplier_debt_total,
            "currency": CURRENCY
        }
        response = sanitize_finite_tree(response)  # p581-001: poisoned legacy numbers display as 0
        cache.set(cache_key, response, ttl=60)  # Cache for 1 minute
        return response

    # ── Dashboard Sales Stats ──
    @router.get("/dashboard/sales-stats")
    async def get_sales_stats(user: dict = Depends(block_cashier)):
        from services.cache_service import cache  # p273
        _ck = f"stats:sales:{user.get('tenant_id', 'main')}"
        _hit = cache.get(_ck)
        if _hit:
            return _hit
        now = datetime.now(timezone.utc)
        local_now = now + timedelta(hours=1)  # P654: Africa/Algiers, no DST
        today_start, today_end = business_day_bounds(local_now.strftime("%Y-%m-%d"))
        month_start = business_day_bounds(local_now.strftime("%Y-%m-01"))[0]
        next_month = (local_now.replace(day=1) + timedelta(days=32)).strftime("%Y-%m-01")
        month_end = business_day_bounds(next_month)[0]
        year_start = business_day_bounds(local_now.strftime("%Y-01-01"))[0]
        next_year = f"{local_now.year + 1}-01-01"
        year_end = business_day_bounds(next_year)[0]

        POS_MATCH = {"source": {"$ne": "webstore"}}  # p87: split POS vs webstore halves

        async def _sum(start, end, source_match):
            # P654: one bounded, local-day sales doctrine for POS + webstore.
            return await sum_sales_window(db, start, min(end, now), source_match)

        pos_today = await _sum(today_start, today_end, POS_MATCH)
        pos_month = await _sum(month_start, month_end, POS_MATCH)
        pos_year = await _sum(year_start, year_end, POS_MATCH)
        store_today = await _sum(today_start, today_end, {"source": "webstore"})
        store_month = await _sum(month_start, month_end, {"source": "webstore"})
        store_year = await _sum(year_start, year_end, {"source": "webstore"})

        def _merge(pos, store):
            return {"total": round(pos["total"] + store["total"], 2), "count": pos["count"] + store["count"]}

        _out = {
            "today": _merge(pos_today, store_today),
            "month": _merge(pos_month, store_month),
            "year": _merge(pos_year, store_year),
            "store": {"today": store_today, "month": store_month, "year": store_year},
        }
        _out = sanitize_finite_tree(_out)  # p581-001
        cache.set(_ck, _out, ttl=60)  # p273
        return _out

    # ── Profit Stats ──
    @router.get("/dashboard/profit-stats")
    async def get_profit_stats(user: dict = Depends(block_cashier)):
        from services.cache_service import cache  # p273
        _ck = f"stats:profit:{user.get('tenant_id', 'main')}"
        _hit = cache.get(_ck)
        if _hit:
            return _hit
        # p670: Algeria local month-to-date window, exact local-day Python filter.
        # Previously used UTC string comparisons (`created_at >= "YYYY-MM-01"`) which
        # dropped local-midnight sales (2026-11-30T23:00Z = Dec 1 00:00 local) and
        # never excluded cancelled sales or BSON datetime expense dates.
        from services.reporting import INACTIVE_SALE_STATUSES
        now = datetime.now(timezone.utc)
        local_today = now.astimezone(_REPORT_TZ).date()
        month_start_d = local_today.replace(day=1)
        next_month_d = (month_start_d.replace(day=28) + timedelta(days=8)).replace(day=1)
        month_start = datetime.combine(month_start_d, time.min, tzinfo=_REPORT_TZ).astimezone(timezone.utc)
        month_end = datetime.combine(next_month_d, time.min, tzinfo=_REPORT_TZ).astimezone(timezone.utc)
        sk, ek = month_start_d.isoformat(), local_today.isoformat()

        monthly_sales = await db.sales.find(
            {
                "status": {"$nin": list(INACTIVE_SALE_STATUSES)},
                "total": dict(FINITE_BAND),
                **_wide_field_window("created_at", month_start, month_end),
            },
            {"_id": 0},
        ).to_list(50000)
        monthly_sales = [s for s in monthly_sales if _in_local_range(s.get("created_at"), sk, ek)]
        monthly_revenue = round(sum(finite_or_zero(s.get("total")) for s in monthly_sales), 2)

        monthly_purchase_cost = 0.0
        ecom_revenue, ecom_cogs = 0.0, 0.0
        try:
            product_ids = {it.get("product_id") for s in monthly_sales for it in _item_list(s)}
            products_cache = await product_price_map(db, product_ids)
            for sale in monthly_sales:
                is_ecom = sale.get("source") == "webstore"
                stotal = finite_or_zero(sale.get("total"))
                if is_ecom:
                    ecom_revenue += stotal
                for item in _item_list(sale):
                    purchase_price = item.get("purchase_price")
                    if not _sound_number(purchase_price):
                        purchase_price = products_cache.get(item.get("product_id"), 0)
                    line_cost = finite_or_zero(item.get("quantity")) * finite_or_zero(purchase_price)
                    monthly_purchase_cost += line_cost
                    if is_ecom:
                        ecom_cogs += line_cost
        except Exception:
            monthly_purchase_cost = 0.0
            ecom_revenue = round(sum(finite_or_zero(s.get("total")) for s in monthly_sales if s.get("source") == "webstore"), 2)
            ecom_cogs = 0.0
        monthly_purchase_cost = round(monthly_purchase_cost, 2)
        ecom_revenue, ecom_cogs = round(ecom_revenue, 2), round(ecom_cogs, 2)

        month_exp_docs = await db.expenses.find(
            {"amount": dict(FINITE_BAND), **_wide_field_window("date", month_start, month_end)},
            {"_id": 0, "amount": 1, "date": 1},
        ).to_list(100000)
        month_exp_docs = [e for e in month_exp_docs if _in_local_range(e.get("date"), sk, ek)]
        monthly_expenses = round(sum(finite_or_zero(e.get("amount")) for e in month_exp_docs), 2)

        _out = {
            "monthly_revenue": monthly_revenue,
            "monthly_purchase_cost": monthly_purchase_cost,
            "monthly_expenses": monthly_expenses,
            "monthly_profit": round(monthly_revenue - monthly_purchase_cost - monthly_expenses, 2),
            "ecom_revenue": ecom_revenue,
            "ecom_cogs": ecom_cogs,
            "period_start": sk,
            "period_end": ek,
        }
        _out = sanitize_finite_tree(_out)  # p581-001
        cache.set(_ck, _out, ttl=60)  # p273
        return _out

    # ── p273: lightweight product counts (dashboard fallback — no doc transfer) ──
    @router.get("/stats/stock-summary")
    async def get_stock_summary(user: dict = Depends(require_tenant)):
        total = await db.products.count_documents({})
        agg = await db.products.aggregate([{"$match": low_stock_filter()}, {"$count": "count"}]).to_list(1)
        return {"total": total, "low_stock_count": agg[0]["count"] if agg else 0}

    # ── Analytics: Sales Chart ──
    @router.get("/analytics/sales-chart")
    async def get_sales_chart_data(period: str = "week", admin: dict = Depends(get_tenant_admin)):
        _check_period(period)  # p573-006
        now = datetime.now(timezone.utc)
        if period == "year":
            start_date = (now - timedelta(days=365)).strftime("%Y-%m-%d")
        else:
            days = 7 if period == "week" else 30
            start_date = (now - timedelta(days=days)).strftime("%Y-%m-%d")

        result = await sales_chart_rows(db, start_date, monthly=(period == "year"))
        # p593-005: banded overflow — Mongo $sum saturates to inf (probe-
        # measured) and the raw row killed strict-JSON with a 500
        return sanitize_finite_tree({"period": period, "data": [{"date": r["_id"], "total": r["total"], "count": r["count"]} for r in result]})

    # ── Analytics: Top Products ──
    @router.get("/analytics/top-products")
    async def get_top_products(limit: int = Query(10, ge=1, le=100), period: str = "month", admin: dict = Depends(get_tenant_admin)):  # p554
        _check_period(period)  # p573-006
        now = datetime.now(timezone.utc)
        days = {"week": 7, "month": 30}.get(period, 365)
        start_date = (now - timedelta(days=days)).strftime("%Y-%m-%d")

        # p148: items carry product_name/total (not name/price) — defaults produced null names and zero revenue
        result = await top_products_rows(db, limit, start_date,
                                         name_field="product_name", revenue_mode="total",
                                         sort_key="total_revenue")
        return sanitize_finite_tree({"period": period, "products": result})  # p593-005

    # ── Analytics: Top Customers ──
    @router.get("/analytics/top-customers")
    async def get_top_customers(limit: int = Query(10, ge=1, le=100), period: str = "month", admin: dict = Depends(get_tenant_admin)):  # p554
        _check_period(period)  # p573-006
        now = datetime.now(timezone.utc)
        days = {"week": 7, "month": 30}.get(period, 365)
        start_date = (now - timedelta(days=days)).strftime("%Y-%m-%d")

        pipeline = [
            # p573-004: `$ne: ""` keeps customer_id=None — every anonymous
            # webstore mirror (p87) collapsed into a phantom «زبون المتجر»
            # bucket that topped the chart (proven: 900). Null is not a
            # customer; exclude it with the empty string.
            {"$match": {"created_at": {"$gte": start_date}, "status": {"$ne": "returned"},
                        "total": dict(FINITE_BAND),  # p581-001
                        "customer_id": {"$exists": True, "$nin": [None, ""]}}},
            {"$group": {"_id": "$customer_id", "customer_name": {"$first": "$customer_name"}, "total_purchases": {"$sum": "$total"}, "orders_count": {"$sum": 1}}},
            {"$sort": {"total_purchases": -1}},
            {"$limit": limit}
        ]
        result = await db.sales.aggregate(pipeline).to_list(limit)
        return sanitize_finite_tree({"period": period, "customers": result})  # p593-005

    # ── Analytics: Employee Performance ──
    @router.get("/analytics/employee-performance")
    async def get_employee_performance(period: str = "month", admin: dict = Depends(get_tenant_admin)):
        _check_period(period)  # p573-006
        now = datetime.now(timezone.utc)
        days = {"week": 7, "month": 30}.get(period, 365)
        start_date = (now - timedelta(days=days)).strftime("%Y-%m-%d")

        # p593-004: $convert every numeric operand (text -> 0 via onError,
        # missing/null -> 0 via onNull) — a TEXT-poisoned legacy session field
        # ("abc" opening_cash) failed the WHOLE aggregation with a 500
        # ($subtract on a string operand). NaN still converts cleanly and is
        # clamped by the exit sanitizer below (P581 doctrine: rows are kept).
        def _D(f):
            return {"$convert": {"input": "$" + f, "to": "double", "onError": 0, "onNull": 0}}
        pipeline = [
            {"$match": {"closed_at": {"$gte": start_date}, "status": "closed"}},
            # p564-007: same cash-difference doctrine as /daily-sessions/summary
            # (p216) — debt collections add to the drawer, payouts subtract;
            # without them the two endpoints disagreed on the same sessions
            {"$group": {"_id": "$user_id", "user_name": {"$first": "$user_name"}, "total_sales": {"$sum": _D("total_sales")}, "sessions_count": {"$sum": 1}, "total_difference": {"$sum": {"$subtract": [_D("closing_cash"), {"$add": [_D("opening_cash"), _D("cash_sales"), _D("debt_collections"), {"$multiply": [_D("debt_payouts"), -1]}]}]}}}},
            {"$sort": {"total_sales": -1}}
        ]
        result = await db.daily_sessions.aggregate(pipeline).to_list(50)
        # p581-001: a legacy-poisoned session NaNs its group's $sums — clamp
        # non-finite group values to 0 on the way out instead of a 500 (the
        # sessions collection keeps legacy docs; excluding them would hide rows)
        return sanitize_finite_tree({"period": period, "employees": result})

    # ── Analytics: Sales Prediction ──
    @router.get("/analytics/sales-prediction")
    async def get_sales_prediction(admin: dict = Depends(get_tenant_admin)):
        now = datetime.now(timezone.utc)
        start_date = (now - timedelta(days=30)).strftime("%Y-%m-%d")
        pipeline = [
            {"$match": {"created_at": {"$gte": start_date}, "status": {"$ne": "returned"},
                        "total": dict(FINITE_BAND)}},  # p581-001
            {"$group": {"_id": {"$substr": ["$created_at", 0, 10]}, "total": {"$sum": "$total"}}},
            {"$sort": {"_id": 1}}
        ]
        result = await db.sales.aggregate(pipeline).to_list(30)
        if not result:
            return {"prediction": 0, "confidence": 0, "trend": "neutral"}

        totals = [r["total"] for r in result]
        avg = sum(totals) / len(totals) if totals else 0
        trend = "neutral"
        if len(totals) >= 7:
            recent_avg = sum(totals[-7:]) / 7
            older_avg = sum(totals[:7]) / 7 if len(totals) >= 14 else avg
            trend = "up" if recent_avg > older_avg * 1.1 else ("down" if recent_avg < older_avg * 0.9 else "neutral")

        prediction = avg * (1.05 if trend == "up" else (0.95 if trend == "down" else 1))
        return sanitize_finite_tree({  # p593-005: inf prediction -> 0, not a 500
            "predicted_daily_sales": round(prediction, 2),
            "predicted_monthly_sales": round(prediction * 30, 2),
            "average_daily_sales": round(avg, 2),
            "trend": trend,
            "confidence": 0.7 if len(totals) >= 14 else 0.5,
            "recommendation": {
                "ar": "بناءً على البيانات، يُنصح بزيادة المخزون للمنتجات الأكثر مبيعاً" if trend == "up" else "حافظ على مستوى المخزون الحالي",
                "fr": "Basé sur les données, il est recommandé d'augmenter le stock" if trend == "up" else "Maintenez le niveau de stock actuel"
            }
        })

    # ── Analytics: Restock Suggestions ──
    @router.get("/analytics/restock-suggestions")
    async def get_restock_suggestions(admin: dict = Depends(get_tenant_admin)):
        # p492: product documents carry `quantity` / `low_stock_threshold`
        # (see utils.inventory_queries.low_stock_filter) — the old filter on
        # `stock` / `min_stock` matched zero documents, so the suggestions
        # panel rendered permanently empty. Use the canonical filter.
        low_stock_products = await db.products.find(
            low_stock_filter(),
            {"_id": 0}
        ).to_list(100)
        now = datetime.now(timezone.utc)
        start_date = (now - timedelta(days=30)).strftime("%Y-%m-%d")

        suggestions = []
        for product in low_stock_products:
            pipeline = [
                {"$match": {"created_at": {"$gte": start_date}, "status": {"$ne": "returned"}}},
                {"$unwind": "$items"},
                {"$match": {"items.product_id": product["id"],
                            "items.quantity": dict(FINITE_BAND)}},  # p581-002
                {"$group": {"_id": None, "total_sold": {"$sum": "$items.quantity"}}}
            ]
            sales_result = await db.sales.aggregate(pipeline).to_list(1)
            monthly_sales = sales_result[0]["total_sold"] if sales_result else 0
            if not _sound_number(monthly_sales):  # p581-002: NaN velocity must not reach int()
                monthly_sales = 0
            daily_velocity = monthly_sales / 30
            current_stock = product.get("quantity", 0)
            if not _sound_number(current_stock):  # p581-002: NaN stock displays as 0
                current_stock = 0
            days_until_stockout = current_stock / daily_velocity if daily_velocity > 0 else 999
            _th = product.get("low_stock_threshold")  # p581-002: NaN threshold is truthy
            _th = _th if _sound_number(_th) and _th > 0 else 10
            suggested_quantity = max(int(daily_velocity * 60), _th * 2)
            urgency = "critical" if days_until_stockout <= 3 else ("high" if days_until_stockout <= 7 else ("medium" if days_until_stockout <= 14 else "low"))
            suggestions.append({
                "product_id": product["id"],
                "product_name": product.get("name_ar") or product.get("name_en", ""),
                "current_stock": current_stock,
                "monthly_sales": monthly_sales,
                "daily_velocity": round(daily_velocity, 2),
                "days_until_stockout": round(days_until_stockout, 1),
                "suggested_restock": suggested_quantity,
                "urgency": urgency
            })

        urgency_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        suggestions.sort(key=lambda x: urgency_order.get(x["urgency"], 4))
        return sanitize_finite_tree({"suggestions": suggestions, "total_products_needing_restock": len(suggestions)})  # p593-005

    # ── Reports: Sales Chart (Legacy) ──
    @router.get("/reports/sales-chart")
    async def get_sales_chart(days: int = Query(7, ge=1, le=3660), admin: dict = Depends(get_tenant_admin)):  # p554
        start_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        result = await sales_chart_rows(db, start_date)
        return sanitize_finite_tree([{"date": r["_id"], "total": r["total"], "count": r["count"]} for r in result])  # p593-005

    # ── Reports: Top Products (Legacy) ──
    @router.get("/reports/top-products")
    async def get_report_top_products(limit: int = Query(10, ge=1, le=100),
                                      days: int = Query(30, ge=1, le=3660),
                                      admin: dict = Depends(get_tenant_admin)):  # p554/p649
        start_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        return sanitize_finite_tree(await top_products_rows(db, limit, start_date, name_field="product_name",
                                                            revenue_mode="total", sort_key="total_quantity"))

    # ── Reports: Top Customers (Legacy) ──
    @router.get("/reports/top-customers")
    async def get_report_top_customers(limit: int = Query(10, ge=1, le=100),
                                       days: int = Query(30, ge=1, le=3660),
                                       admin: dict = Depends(get_tenant_admin)):  # p554/p649
        start_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        rows = await db.sales.aggregate([
            {"$match": {"created_at": {"$gte": start_date}, "status": {"$ne": "returned"},
                        "customer_id": {"$exists": True, "$nin": [None, ""]},
                        "total": dict(FINITE_BAND)}},
            {"$sort": {"created_at": 1}},
            {"$group": {"_id": "$customer_id", "sale_name": {"$last": "$customer_name"},
                        "total_purchases": {"$sum": "$total"}, "sales_count": {"$sum": 1}}},
            {"$sort": {"total_purchases": -1}},
            {"$limit": limit},
        ]).to_list(limit)
        ids = [r["_id"] for r in rows]
        customers = await db.customers.find({"id": {"$in": ids}}, {"_id": 0}).to_list(len(ids))
        by_id = {c.get("id"): c for c in customers}
        result = []
        for row in rows:
            customer = by_id.get(row["_id"], {})
            result.append({**customer, "id": row["_id"],
                           "name": customer.get("name") or row.get("sale_name") or "",
                           "total_purchases": row["total_purchases"],
                           "sales_count": row["sales_count"]})
        return sanitize_finite_tree(result)

    # ── p669: exact date summary independent of AI cache and independent of AI feature flag ──
    @router.get("/reports/day-summary")
    async def get_day_summary(date: Optional[str] = None, user: dict = Depends(block_cashier)):
        from services.reporting import active_sales_window
        day = date or datetime.now(_REPORT_TZ).date().isoformat()
        try:
            start, end, sk, ek = report_date_bounds(day, day, 1)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        sales = await db.sales.find(
            {**active_sales_window(start, end), "total": dict(FINITE_BAND)}, {"_id": 0, "total": 1, "paid_amount": 1, "created_at": 1}
        ).to_list(10000)
        expenses = await db.expenses.find(
            {**_field_window("date", start, end), "amount": dict(FINITE_BAND)}, {"_id": 0, "amount": 1}
        ).to_list(10000)
        sales = [x for x in sales if _local_day_key(x.get("created_at")) == sk]
        expenses = [x for x in expenses if _local_day_key(x.get("date")) == sk]
        revenue = round(sum(finite_or_zero(x.get("total")) for x in sales), 2)
        cash_in = round(sum(finite_or_zero(x.get("paid_amount")) for x in sales), 2)
        exp_total = round(sum(finite_or_zero(x.get("amount")) for x in expenses), 2)
        net = round(revenue - exp_total, 2)
        highlights = [
            f"عدد فواتير البيع {len(sales)}، والمحصّل {cash_in:.2f} دج.",
            f"المصروفات المسجّلة {exp_total:.2f} دج، وصافي الإيراد بعد المصاريف {net:.2f} دج.",
        ]
        return sanitize_finite_tree({
            "date": sk, "revenue": revenue, "cash_in": cash_in, "expenses": exp_total,
            "net_income": net, "transactions_count": len(sales) + len(expenses),
            "sales_count": len(sales), "expenses_count": len(expenses), "highlights": highlights,
        })

    @router.get("/reports/revenue-bars")
    async def get_revenue_bars(
        mode: str = "daily",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        user: dict = Depends(block_cashier),
    ):
        from services.reporting import INACTIVE_SALE_STATUSES
        try:
            specs = revenue_bucket_specs(mode, start_date=start_date, end_date=end_date)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        start, end = specs[0]["start"], specs[-1]["end"]
        min_lk = specs[0]["start_d"].isoformat()
        max_lk = (specs[-1]["end_d"] - timedelta(days=1)).isoformat()
        # Wide prefilter tolerates both BSON datetime and ISO strings (Z / +00:00),
        # then exact local-day + UTC window filter in Python (p670/p672 pattern).
        q = {
            **_field_window("created_at", start - timedelta(days=2), end + timedelta(days=2)),
            "status": {"$nin": list(INACTIVE_SALE_STATUSES)},
            "total": dict(FINITE_BAND),
        }
        rows = await db.sales.find(q, {"_id": 0, "created_at": 1, "total": 1}).to_list(100000)
        buckets = {
            sp["key"]: {
                "key": sp["key"], "total": 0.0, "count": 0,
                "label": sp["label"], "label_ar": sp["label_ar"], "label_fr": sp["label_fr"],
                "range_label": sp["range_label"], "range_label_ar": sp["range_label_ar"], "range_label_fr": sp["range_label_fr"],
                "sub_label": sp["sub_label"],
            }
            for sp in specs
        }
        for sale in rows:
            lk = _local_day_key(sale.get("created_at"))
            if not lk or not (min_lk <= lk <= max_lk):
                continue
            try:
                key = _revenue_bucket_key(lk, mode)
            except ValueError:
                continue
            if key in buckets:
                buckets[key]["total"] += finite_or_zero(sale.get("total"))
                buckets[key]["count"] += 1
        items = []
        for sp in specs:
            b = buckets[sp["key"]]
            b["total"] = round(b["total"], 2)
            items.append(b)
        return sanitize_finite_tree({
            "mode": mode,
            "custom": bool(start_date or end_date),
            "start_date": min_lk,
            "end_date": max_lk,
            "items": items,
            "total": round(sum(x["total"] for x in items), 2),
        })

    # ── p668: unified exact-period report (local YYYY-MM-DD, inclusive) ──
    @router.get("/reports/period")
    async def get_report_period(
        start_date: Optional[str] = None, end_date: Optional[str] = None,
        days: int = Query(30, ge=1, le=3660),
        limit: int = Query(10, ge=1, le=100),
        admin: dict = Depends(get_tenant_admin),
    ):
        try:
            start, end, start_key, end_key = report_date_bounds(start_date, end_date, days)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        # p670: wide Mongo prefilter then exact local-day Python filter so mixed
        # datetime / ISO-offset / date-only rows never cross local midnight.
        sales = await db.sales.find(
            {"status": {"$nin": ["returned", "cancelled"]}, "total": dict(FINITE_BAND),
             **_wide_field_window("created_at", start, end)},
            {"_id": 0},
        ).to_list(50000)
        sales = [s for s in sales if _in_local_range(s.get("created_at"), start_key, end_key)]
        sales.sort(key=lambda s: _ts_sort_value(s.get("created_at")), reverse=True)
        purchases = await db.purchases.find(
            {"status": {"$nin": ["cancelled"]},
             **_wide_field_window("created_at", start, end)},
            {"_id": 0},
        ).to_list(50000)
        purchases = [p for p in purchases if _in_local_range(p.get("created_at"), start_key, end_key)]
        purchases.sort(key=lambda p: _ts_sort_value(p.get("created_at")), reverse=True)
        expenses = await db.expenses.find(
            {**_wide_field_window("date", start, end), "amount": dict(FINITE_BAND)},
            {"_id": 0, "amount": 1, "date": 1},
        ).to_list(100000)
        expenses = [e for e in expenses if _in_local_range(e.get("date"), start_key, end_key)]

        sales_by_day, pur_by_day = {}, {}
        for sale in sales:
            key = _local_day_key(sale.get("created_at"))
            if key:
                row = sales_by_day.setdefault(key, {"date": key, "total": 0.0, "count": 0})
                row["total"] += finite_or_zero(sale.get("total"))
                row["count"] += 1
        for purchase in purchases:
            key = _local_day_key(purchase.get("created_at"))
            if key:
                row = pur_by_day.setdefault(key, {"date": key, "total": 0.0, "count": 0})
                row["total"] += finite_or_zero(purchase.get("total"))
                row["count"] += 1
        sales_data = [{"date": k, "total": round(v["total"], 2), "count": v["count"]}
                      for k, v in sorted(sales_by_day.items())]
        purchases_data = [{"date": k, "total": round(v["total"], 2), "count": v["count"]}
                          for k, v in sorted(pur_by_day.items())]

        prod_stats, cust_stats = {}, {}
        total_revenue = 0.0
        total_cost = 0.0
        docs = await product_docs_map(
            db, (it.get("product_id") for sale in sales for it in _item_list(sale)))
        for sale in sales:
            sale_total = finite_or_zero(sale.get("total"))
            total_revenue += sale_total
            for item in _item_list(sale):
                qty = item.get("quantity")
                if not _sound_number(qty):
                    continue
                pid = item.get("product_id") or item.get("product_name") or "unknown"
                ps = prod_stats.setdefault(pid, {
                    "product_name": item.get("product_name") or item.get("name") or "",
                    "total_quantity": 0.0, "total_revenue": 0.0,
                })
                ps["total_quantity"] += qty
                revenue = item.get("total")
                if not _sound_number(revenue):
                    price = item.get("price") if item.get("price") is not None else item.get("unit_price", 0)
                    revenue = (price if _sound_number(price) else 0) * qty
                ps["total_revenue"] += finite_or_zero(revenue)
                product = docs.get(item.get("product_id")) or {}
                pp = item.get("purchase_price")
                if not _sound_number(pp):
                    pp = product.get("purchase_price", 0)
                total_cost += (pp if _sound_number(pp) else 0) * qty
            cid = sale.get("customer_id")
            if cid:
                cs = cust_stats.setdefault(cid, {
                    "id": cid, "name": sale.get("customer_name") or "",
                    "total_purchases": 0.0, "sales_count": 0,
                })
                cs["total_purchases"] += sale_total
                cs["sales_count"] += 1
        total_revenue = round(total_revenue, 2)
        total_cost = round(total_cost, 2)
        gross_profit = round(total_revenue - total_cost, 2)
        top_products = sorted(prod_stats.values(), key=lambda x: x["total_quantity"], reverse=True)[:limit]
        top_customers = sorted(cust_stats.values(), key=lambda x: x["total_purchases"], reverse=True)[:limit]
        result = {
            "start_date": start_key, "end_date": end_key,
            "period_days": (date.fromisoformat(end_key) - date.fromisoformat(start_key)).days + 1,
            "sales_data": sales_data, "purchases_data": purchases_data,
            "top_products": sanitize_finite_tree(top_products),
            "top_customers": sanitize_finite_tree(top_customers),
            "profit": sanitize_finite_tree({
                "total_revenue": total_revenue, "total_cost": total_cost,
                "gross_profit": gross_profit,
                "profit_margin": round(gross_profit / total_revenue * 100, 2) if total_revenue > 0 else 0,
                "period_days": (date.fromisoformat(end_key) - date.fromisoformat(start_key)).days + 1,
            }),
            "sales": sanitize_finite_tree(sales),
            "purchases": sanitize_finite_tree(purchases),
            "expenses_total": round(sum(finite_or_zero(e.get("amount")) for e in expenses), 2),
            "expenses_count": len(expenses),
            "sales_count": len(sales),
            "paid_total": round(sum(finite_or_zero(s.get("paid_amount")) for s in sales), 2),
            "remaining_debt": round(sum(_sale_remaining_amount(s) for s in sales), 2),
        }
        return sanitize_finite_tree(result)

    # ── Reports: period-matched Excel workbook ──
    @router.get("/reports/export/excel")
    async def export_reports_excel(days: int = Query(30, ge=1, le=3660),
                                   start_date: Optional[str] = None,
                                   end_date: Optional[str] = None,
                                   admin: dict = Depends(get_tenant_admin)):
        pdata = await get_report_period(
            start_date=start_date, end_date=end_date, days=days, limit=100, admin=admin)
        sales = pdata["sales"]
        purchases = pdata["purchases"]
        profit = pdata["profit"]
        top_products = pdata["top_products"]
        top_customers = pdata["top_customers"]

        from routes.notifications_routes import set_product_excel_cell

        wb = Workbook()
        summary = wb.active
        summary.title = "الملخص"

        def append_safe(ws, values):
            ws.append(values)
            for cell in ws[ws.max_row]:
                set_product_excel_cell(cell, cell.value)

        append_safe(summary, ["المؤشر", "القيمة"])
        for label, value in (
            ("الفترة بالأيام", profit["period_days"]),
            ("إجمالي المبيعات", finite_or_zero(profit["total_revenue"])),
            ("تكلفة الأصناف المباعة", finite_or_zero(profit["total_cost"])),
            ("ربح المبيعات", finite_or_zero(profit["gross_profit"])),
            ("هامش الربح %", finite_or_zero(profit["profit_margin"])),
            ("إجمالي المشتريات", sum(finite_or_zero(p.get("total")) for p in purchases)),
            ("عدد المبيعات", len(sales)),
            ("عدد المشتريات", len(purchases)),
        ):
            append_safe(summary, [label, value])

        sheets = (
            ("المبيعات", ["الفاتورة", "الزبون", "التاريخ", "الإجمالي", "المتبقي", "الحالة"],
             [[s.get("invoice_number", ""), s.get("customer_name", ""), s.get("created_at", ""),
               finite_or_zero(s.get("total")), finite_or_zero(s.get("remaining")), s.get("status", "")] for s in sales]),
            ("المشتريات", ["الفاتورة", "المورد", "التاريخ", "الإجمالي", "المتبقي", "الحالة"],
             [[p.get("invoice_number", ""), p.get("supplier_name", ""), p.get("created_at", ""),
               finite_or_zero(p.get("total")), finite_or_zero(p.get("remaining")), p.get("status", "")] for p in purchases]),
            ("أفضل المنتجات", ["المنتج", "الكمية", "الإيراد"],
             [[p.get("product_name", ""), finite_or_zero(p.get("total_quantity")),
               finite_or_zero(p.get("total_revenue"))] for p in top_products]),
            ("أفضل الزبائن", ["الزبون", "عدد المبيعات", "إجمالي المشتريات"],
             [[c.get("name", ""), c.get("sales_count", 0),
               finite_or_zero(c.get("total_purchases"))] for c in top_customers]),
        )
        for title, headers, rows in sheets:
            ws = wb.create_sheet(title)
            append_safe(ws, headers)
            for row in rows:
                append_safe(ws, row)
        for ws in wb.worksheets:
            ws.freeze_panes = "A2"
            for column in ws.columns:
                width = min(45, max(12, max(len(str(cell.value or "")) for cell in column) + 2))
                ws.column_dimensions[column[0].column_letter].width = width

        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return StreamingResponse(
            output,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename=reports_{days}d.xlsx"},
        )

    # ── Reports: Profit ──
    @router.get("/reports/profit")
    async def get_profit_report(days: int = Query(30, ge=1, le=3660), admin: dict = Depends(get_tenant_admin)):  # p554
        start_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        sales = await db.sales.find({"created_at": {"$gte": start_date}, "status": {"$ne": "returned"}}, {"_id": 0, "items": 1, "total": 1}).to_list(10000)
        total_revenue = sum(finite_or_zero(s.get("total")) for s in sales)  # p581-001: "abc"/NaN totals are 0, not a 500
        docs = await product_docs_map(db, (it.get("product_id") for s in sales for it in _item_list(s)))  # p643
        total_cost = 0
        for sale in sales:
            for item in _item_list(sale):  # p643
                product = docs.get(item["product_id"])
                if product:
                    # p548: sale-time purchase_price snapshot first (the
                    # profit-stats doctrine) — the live product price is only
                    # a fallback for legacy rows; using it alone made this
                    # report disagree with profit-stats after a price change
                    pp = item.get("purchase_price")
                    if not _sound_number(pp):  # p581-001: NaN/string snapshots fall back
                        pp = product.get("purchase_price", 0)
                    if not _sound_number(pp):
                        pp = 0
                    total_cost += pp * finite_or_zero(item.get("quantity"))
        gross_profit = total_revenue - total_cost
        profit_margin = (gross_profit / total_revenue * 100) if total_revenue > 0 else 0
        # p593-005: Python overflow — banded 1.7e308 totals sum to +inf and
        # the raw dict killed strict-JSON with a 500; poison displays as 0
        return sanitize_finite_tree({"total_revenue": total_revenue, "total_cost": total_cost, "gross_profit": gross_profit, "profit_margin": round(profit_margin, 2), "period_days": days})

    # ── Reports: Profit Detailed ──
    @router.get("/reports/profit-detailed")
    async def get_detailed_profit_report(days: int = Query(30, ge=1, le=3660), admin: dict = Depends(get_tenant_admin)):  # p554
        start_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        sales = await db.sales.find({"created_at": {"$gte": start_date}, "status": {"$ne": "returned"}}, {"_id": 0}).to_list(10000)
        docs = await product_docs_map(db, (it.get("product_id") for s in sales for it in _item_list(s)))  # p643

        daily_data = {}
        product_profits = {}
        for sale in sales:
            sale_date = sale.get("created_at", "")[:10]
            if sale_date not in daily_data:
                daily_data[sale_date] = {"revenue": 0, "cost": 0, "profit": 0, "sales_count": 0}
            daily_data[sale_date]["sales_count"] += 1
            daily_data[sale_date]["revenue"] += finite_or_zero(sale.get("total"))  # p581-001
            for item in _item_list(sale):  # p643
                product_id = item.get("product_id")
                if product_id:
                    product = docs.get(product_id)
                    if product:
                        # p548: items carry unit_price (never "price" — p148)
                        # and a sale-time purchase_price snapshot; reading
                        # "price" made every line's profit equal to -cost
                        purchase_price = item.get("purchase_price")
                        if not _sound_number(purchase_price):  # p581-001
                            purchase_price = product.get("purchase_price", 0)
                        if not _sound_number(purchase_price):
                            purchase_price = 0
                        # p581-003: `or` re-read the phantom legacy "price"
                        # (999) on LEGAL 0-priced gift rows (+1998 phantom
                        # profit proven on staging) — None-only fallback
                        sale_price = item.get("unit_price")
                        if sale_price is None:
                            sale_price = item.get("price")
                        if not _sound_number(sale_price):
                            sale_price = 0
                        quantity = item.get("quantity", 1)
                        if not _sound_number(quantity):
                            quantity = 0
                        item_cost = purchase_price * quantity
                        item_profit = (sale_price - purchase_price) * quantity
                        daily_data[sale_date]["cost"] += item_cost
                        daily_data[sale_date]["profit"] += item_profit
                        if product_id not in product_profits:
                            product_profits[product_id] = {"name": product.get("name_ar") or product.get("name_en", ""), "total_sold": 0, "total_profit": 0}
                        product_profits[product_id]["total_sold"] += quantity
                        product_profits[product_id]["total_profit"] += item_profit

        for pdata in product_profits.values():
            if pdata["total_sold"] > 0:
                pdata["profit_per_unit"] = round(pdata["total_profit"] / pdata["total_sold"], 2)

        sorted_daily = [{"date": k, **v} for k, v in sorted(daily_data.items(), reverse=True)]
        top_products = sorted(product_profits.values(), key=lambda x: x["total_profit"], reverse=True)[:10]
        total_revenue = sum(d["revenue"] for d in daily_data.values())
        total_cost = sum(d["cost"] for d in daily_data.values())
        total_profit = sum(d["profit"] for d in daily_data.values())

        return sanitize_finite_tree({  # p593-005: same overflow doctrine
            "summary": {
                "total_revenue": total_revenue, "total_cost": total_cost,
                "total_profit": total_profit,
                "profit_margin": round((total_profit / total_revenue * 100) if total_revenue > 0 else 0, 2),
                "avg_daily_profit": round(total_profit / days, 2) if days > 0 else 0,
                "period_days": days
            },
            "daily_breakdown": sorted_daily[:30],
            "top_profitable_products": top_products
        })

    # ── p119: Comprehensive Daily Report — every business line, one endpoint ──
    @router.get("/reports/daily-full")
    async def get_daily_full_report(date: Optional[str] = None, admin: dict = Depends(get_tenant_admin)):
        day = date or (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%d")  # P654
        try:
            day_start, day_end = business_day_bounds(day)
            now = datetime.now(timezone.utc)
            local_today = (now + timedelta(hours=1)).strftime("%Y-%m-%d")
            report_end = min(day_end, now) if day == local_today else day_end  # P654
            next_day = (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
        except (TypeError, ValueError, OverflowError):
            # p593-001: 9999-12-31 parses fine, then +1 day overflows the
            # datetime range with a bare OverflowError (P592-003 class)
            raise HTTPException(status_code=400,
                                detail="صيغة التاريخ غير صالحة — المطلوب YYYY-MM-DD")
        in_day = {"$gte": day, "$lt": next_day}
        from services.cache_service import cache  # p273
        _ck = f"stats:dailyfull:{admin.get('tenant_id', 'main')}:{day}"
        _hit = cache.get(_ck)
        if _hit:
            return _hit

        # 1) POS / inventory sales (webstore mirror rows are counted in the ecom line)
        pos_docs = await db.sales.find({**created_at_window(day_start, report_end), "source": {"$ne": "webstore"},
                                        "type": {"$nin": ["recharge_credit", "recharge_cash", "digital_subscription", "sim_activation", "card_sale"]}}, {"_id": 0}).to_list(5000)  # P654
        pos_active = [s for s in pos_docs if s.get("status") not in ("returned", "cancelled")]
        pos_returned = [s for s in pos_docs if s.get("status") == "returned"]
        pos_ids = [it.get("product_id") for s in pos_active for it in _item_list(s)]  # p643
        pmap = await product_docs_map(db, pos_ids)
        pos_profit = 0.0
        for s in pos_active:
            for it in _item_list(s):  # p643
                pp = it.get("purchase_price")
                if not _sound_number(pp):  # p581-001: NaN/string snapshot -> product cost
                    pp = (pmap.get(it.get("product_id")) or {}).get("purchase_price", 0)
                if not _sound_number(pp):
                    pp = 0
                # p148: sale items store unit_price (never "price") — wrong field made profit negative
                # p581-003: `or` re-read the phantom legacy "price" (999) on
                # LEGAL 0-priced gift rows (+1998 phantom proven) — None-only
                # fallback; `quantity or 1` counted 0-qty lines as one
                sp = it.get("unit_price")
                if sp is None:
                    sp = it.get("price")
                if not _sound_number(sp):
                    sp = 0
                qty = it.get("quantity")
                if qty is None:
                    qty = 1
                elif not _sound_number(qty):
                    qty = 0
                pos_profit += (sp - pp) * qty
        pos = {
            "count": len(pos_active),
            "total": round(sum(finite_or_zero(s.get("total")) for s in pos_active), 2),  # p581-001
            "cash": round(sum(finite_or_zero(s.get("paid_amount")) for s in pos_active if s.get("payment_method") == "cash"), 2),
            "debt": round(sum(_sale_remaining_amount(s) for s in pos_active), 2),
            "profit": round(pos_profit, 2),
            "returned_count": len(pos_returned),
            "returned_total": round(sum(finite_or_zero(s.get("total")) for s in pos_returned), 2),
        }

        # 2) E-commerce store (status_history drives delivered/cancelled/refunded "today")
        ecom_new = await db.ecom_orders.find({"created_at": in_day}, {"_id": 0, "status": 1, "total": 1}).to_list(3000)
        ecom_delivered = await db.ecom_orders.find(
            {"status_history": {"$elemMatch": {"status": "delivered", "at": in_day}}},
            {"_id": 0, "total": 1, "shipping_fee": 1}).to_list(3000)
        ecom_cancelled = await db.ecom_orders.count_documents(
            {"status_history": {"$elemMatch": {"status": "cancelled", "at": in_day}}})
        ecom_refunded = await db.ecom_orders.count_documents(
            {"status_history": {"$elemMatch": {"status": "refunded", "at": in_day}}})
        ecom_shipped = await db.ecom_orders.find({"status": "shipped"}, {"_id": 0, "total": 1, "shipping_fee": 1}).to_list(3000)
        ecom = {
            "new_count": len(ecom_new),
            "new_total": round(sum(finite_or_zero(o.get("total")) for o in ecom_new), 2),  # p593-003
            "delivered_count": len(ecom_delivered),
            "delivered_total": round(sum(finite_or_zero(o.get("total")) for o in ecom_delivered), 2),  # p593-003
            "cancelled_today": ecom_cancelled,
            "refunded_today": ecom_refunded,
            "in_transit_count": len(ecom_shipped),
            # p593-003: `or 0` kept the TEXT poison truthy ("abc"+0 -> TypeError
        # -> 500 on the whole daily report). finite_or_zero — poison is 0.
        "in_transit_total": round(sum(max(finite_or_zero(o.get("total")) - finite_or_zero(o.get("shipping_fee")), 0) for o in ecom_shipped), 2),
        }

        # 3) Balance recharge service
        # p614-004: P581-001/P603-001 doctrine — one NaN recharge NaN'd
        # the whole $sum (`or 0` keeps NaN truthy), zeroing total_revenue and
        # hiding the day's SOUND revenue. Band the poison out of the match
        # and clamp the read: poison counts 0, the sound rows flow.
        recharge_agg = await db.recharges.aggregate([
            {"$match": {"created_at": in_day, "amount": dict(FINITE_BAND),
                        "profit": dict(FINITE_BAND)}},
            {"$group": {"_id": None, "count": {"$sum": 1}, "amount": {"$sum": "$amount"}, "profit": {"$sum": "$profit"}}}
        ]).to_list(1)
        recharge = {"count": 0, "amount": 0, "profit": 0}
        if recharge_agg:
            r0 = recharge_agg[0]
            recharge = {"count": r0.get("count", 0), "amount": round(finite_or_zero(r0.get("amount")), 2), "profit": round(finite_or_zero(r0.get("profit")), 2)}

        # 4) Digital services / IPTV
        dig_docs = await db.digital_orders.find({"created_at": in_day}, {"_id": 0, "status": 1, "amount": 1, "product_type": 1}).to_list(3000)
        dig_done = [d for d in dig_docs if d.get("status") == "COMPLETED"]
        by_type = {}
        for d in dig_docs:
            tpe = d.get("product_type") or "OTHER"
            by_type[tpe] = by_type.get(tpe, 0) + 1
        # p165: IPTV/digital panel subscriptions sold today (the real IPTV sales line)
        subs_docs = await db.digital_subscriptions.find({"created_at": in_day}, {"_id": 0, "price": 1, "profit": 1, "category": 1}).to_list(3000)
        subs_revenue = round(sum(finite_or_zero(s.get("price")) for s in subs_docs), 2)  # p593-003
        digital = {
            "count": len(dig_docs),
            "completed_count": len(dig_done),
            # p603-001: same P593-003 doctrine — `or 0` kept TEXT poison
            # truthy ("abc" + 0 -> TypeError -> 500 on the whole report)
            "revenue": round(sum(finite_or_zero(d.get("amount")) for d in dig_done), 2),
            "pending_count": len([d for d in dig_docs if d.get("status") == "PENDING"]),
            "by_type": by_type,
            "subs_count": len(subs_docs),
            "subs_revenue": subs_revenue,
            "subs_profit": round(sum(finite_or_zero(s.get("profit")) for s in subs_docs), 2),  # p593-003
        }

        # p165: SIM card activations sold today
        sim_act_docs = await db.sim_activations.find({"created_at": in_day}, {"_id": 0, "sale_price": 1, "profit": 1}).to_list(3000)
        sim_activations = {
            "count": len(sim_act_docs),
            "revenue": round(sum(finite_or_zero(s.get("sale_price")) for s in sim_act_docs), 2),  # p593-003
            "profit": round(sum(finite_or_zero(s.get("profit")) for s in sim_act_docs), 2),  # p593-003
        }

        # p166: physical card sales (scratch/idoom/other) sold today
        card_sale_docs = await db.sales.find(active_sales_window(day_start, report_end, {"type": "card_sale"}),
                                             {"_id": 0, "total": 1, "items": 1}).to_list(3000)
        cards_profit = 0.0
        for s in card_sale_docs:
            for it in _item_list(s):  # p643
                # p581-003: same gift-row doctrine as the POS loop above
                _csp = it.get("unit_price")
                if _csp is None:
                    _csp = it.get("price")
                if not _sound_number(_csp):
                    _csp = 0
                _cpp = it.get("purchase_price")
                if not _sound_number(_cpp):
                    _cpp = 0
                _cq = it.get("quantity")
                if _cq is None:
                    _cq = 1
                elif not _sound_number(_cq):
                    _cq = 0
                cards_profit += (_csp - _cpp) * _cq
        cards = {
            "count": len(card_sale_docs),
            "revenue": round(sum(finite_or_zero(s.get("total")) for s in card_sale_docs), 2),  # p593-003
            "profit": round(cards_profit, 2),
        }

        # 5) Repairs / maintenance
        rep_received = await db.repair_tickets.count_documents({"received_at": in_day})
        rep_delivered_docs = await db.repair_tickets.find({"delivered_at": in_day}, {"_id": 0, "final_cost": 1}).to_list(2000)
        rep_in_progress = await db.repair_tickets.count_documents({"status": {"$nin": ["delivered", "cancelled"]}})
        repairs = {
            "received_today": rep_received,
            "delivered_today": len(rep_delivered_docs),
            "revenue": round(sum(finite_or_zero(t.get("final_cost")) for t in rep_delivered_docs), 2),  # p593-003
            "in_progress": rep_in_progress,
        }

        # 6) Expenses + capital snapshot
        # p148: expenses.date is a full ISO datetime — exact string match never hits; use the day range
        # p670: expenses date may be BSON datetime, ISO string or YYYY-MM-DD —
        # string-only `in_day` missed BSON dates. Filter by exact local day in Python.
        _exp_rows = await db.expenses.find(
            {**_wide_field_window("date", day_start, day_end), "amount": dict(FINITE_BAND)},
            {"_id": 0, "amount": 1, "date": 1, "payment_method": 1, "currency": 1},
        ).to_list(50000)
        _exp_rows = [e for e in _exp_rows if _local_day_key(e.get("date")) == day]
        expenses = {
            "total": round(sum(finite_or_zero(e.get("amount")) for e in _exp_rows), 2),
            "count": len(_exp_rows),
        }
        boxes = await db.cash_boxes.find({}, {"_id": 0, "id": 1, "name": 1, "balance": 1}).to_list(50)
        # p162: unified real-capital formula — stock value at cost + business boxes − unboxed today expenses
        boxes_total = round(sum(finite_or_zero(b.get("balance")) for b in boxes if b.get("id") != "personal"), 2)  # p581-001
        stock_val_agg2 = await db.products.aggregate([
            {"$match": {"purchase_price": dict(FINITE_BAND), "quantity": dict(FINITE_BAND)}},  # p581-001
            {"$group": {"_id": None, "total": {"$sum": {"$multiply": [
                {"$convert": {"input": "$purchase_price", "to": "double", "onError": 0, "onNull": 0}},
                {"$convert": {"input": "$quantity", "to": "double", "onError": 0, "onNull": 0}}
            ]}}}}
        ]).to_list(1)
        stock_value2 = round(stock_val_agg2[0]["total"], 2) if stock_val_agg2 else 0
        unboxed_exp2 = round(sum(
            finite_or_zero(e.get("amount")) for e in _exp_rows
            if e.get("payment_method") in (None, "") and e.get("currency") != "USD"
        ), 2)

        # p165: capital also counts the flexy/IPTV wallet and operator SIM balances
        flexy_wallet2 = 0.0
        try:
            if main_db is not None:
                _ent2 = admin.get("tenant_id") or admin.get("id", "")
                _w2 = await main_db.wallets.find_one({"entity_id": _ent2}, {"_id": 0, "balance": 1})
                # p614-005: same NaN-wallet doctrine as /stats
                flexy_wallet2 = round(finite_or_zero((_w2 or {}).get("balance")), 2)
        except Exception:
            flexy_wallet2 = 0.0
        sim_slots2 = await db.sim_slots.find({}, {"_id": 0}).to_list(20)
        # p593-002: same capital-reader doctrine on the daily-full copy
        sim_balance2 = round(sum(finite_or_zero(s.get("balance")) + finite_or_zero(s.get("bonus_balance")) for s in sim_slots2), 2)
        sim_stock2 = round(sum(finite_or_zero(s.get("empty_sims")) * finite_or_zero(s.get("sim_unit_cost")) for s in sim_slots2), 2)
        # p166: card stock at cost + prepaid IPTV panel balance count toward capital
        card_stock_list2 = await db.card_stock.find({}, {"_id": 0, "quantity": 1, "unit_cost": 1}).to_list(500)
        card_stock_value2 = round(sum(finite_or_zero(c.get("quantity")) * finite_or_zero(c.get("unit_cost")) for c in card_stock_list2), 2)  # p593-002
        _panel_doc2 = await db.digital_panel_balance.find_one({"id": "default"}, {"_id": 0, "balance": 1})
        iptv_panel2 = round(finite_or_zero((_panel_doc2 or {}).get("balance")), 2)  # p593-002
        capital = round(stock_value2 + boxes_total - unboxed_exp2 + flexy_wallet2 + sim_balance2 + sim_stock2 + card_stock_value2 + iptv_panel2, 2)

        total_revenue = round(pos["total"] + ecom["delivered_total"] + recharge["amount"] + digital["revenue"] + digital["subs_revenue"] + sim_activations["revenue"] + cards["revenue"] + repairs["revenue"], 2)

        _out = {
            "date": day,
            "pos": pos, "ecom": ecom, "recharge": recharge,
            "digital": digital, "repairs": repairs,
            "expenses": expenses, "capital": capital, "cash_boxes": boxes,
            "stock_value": stock_value2,
            "sim_activations": sim_activations,
            "cards": cards,
            "flexy_wallet_balance": flexy_wallet2,
            "sim_balance_total": sim_balance2,
            "sim_stock_value": sim_stock2,
            "card_stock_value": card_stock_value2,
            "iptv_panel_balance": iptv_panel2,
            "total_revenue": total_revenue,
        }
        _out = sanitize_finite_tree(_out)  # p581-001
        _is_today = day == (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%d")  # P654
        cache.set(_ck, _out, ttl=60 if _is_today else 3600)  # p273: past days are immutable
        return _out

    return router
