"""Phase-2 contribution-margin, fixed-cost, labour and break-even engine.

Sales are costed exclusively from their stored per-line purchase-price snapshots.
Fixed-cost rules are analytical accruals: they never create expenses, cash moves,
payroll entries or stock movements.
"""
import calendar
import math
import uuid
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from models.schemas.profitability import ProfitabilitySettings
from services.cost_control import (
    _finite, _iso, _money, _q, _utc_now, canonical_input_hash,
    get_cost_control_settings, resolve_period,
)

DEFAULT_PROFITABILITY_SETTINGS = ProfitabilitySettings().model_dump()


def calculate_contribution_margin(revenue, variable_cost):
    revenue = _finite(revenue)
    variable = _finite(variable_cost)
    margin = revenue - variable
    pct = margin / revenue * 100 if abs(revenue) > 1e-12 else None
    return {
        "net_revenue": _money(revenue), "variable_cost": _money(variable),
        "contribution_margin": _money(margin),
        "margin_pct": round(pct, 2) if pct is not None else None,
    }


def calculate_break_even(fixed_cost, labor_cost, margin_ratio):
    fixed = _finite(fixed_cost)
    labor = _finite(labor_cost)
    total = fixed + labor
    ratio = _finite(margin_ratio)
    result = {
        "fixed_and_labor": _money(total), "margin_ratio": round(ratio, 6),
        "revenue": None, "status": "not_configured",
    }
    if total <= 0:
        return result
    if ratio <= 0:
        result["status"] = "unreachable"
        return result
    result.update({"revenue": _money(total / ratio), "status": "calculated"})
    return result


def _entry_active_on(entry, day):
    try:
        if entry.get("start_date") and day < date.fromisoformat(entry["start_date"]):
            return False
        if entry.get("end_date") and day > date.fromisoformat(entry["end_date"]):
            return False
    except (TypeError, ValueError):
        return False
    return True


def prorate_cost_entry(entry, period_start, period_end, timezone_name="Africa/Algiers"):
    """Allocate a recurring amount by the exact local-calendar overlap."""
    if period_end <= period_start or entry.get("is_active") is False:
        return {"allocated_amount": 0.0, "allocation_days": 0.0}
    amount = _finite(entry.get("amount"))
    if amount <= 0:
        return {"allocated_amount": 0.0, "allocation_days": 0.0}
    tz = ZoneInfo(timezone_name)
    local_start = period_start.astimezone(tz)
    local_end = period_end.astimezone(tz)
    day = local_start.date()
    total = 0.0
    equivalent_days = 0.0
    while day <= local_end.date():
        if _entry_active_on(entry, day):
            day_start = datetime.combine(day, time.min, tzinfo=tz)
            day_end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz)
            overlap_start = max(period_start, day_start.astimezone(timezone.utc))
            overlap_end = min(period_end, day_end.astimezone(timezone.utc))
            if overlap_end > overlap_start:
                day_seconds = (day_end.astimezone(timezone.utc) - day_start.astimezone(timezone.utc)).total_seconds()
                fraction = (overlap_end - overlap_start).total_seconds() / day_seconds
                frequency = entry.get("frequency")
                if frequency == "daily":
                    divisor = 1
                elif frequency == "weekly":
                    divisor = 7
                elif frequency == "monthly":
                    divisor = calendar.monthrange(day.year, day.month)[1]
                elif frequency == "yearly":
                    divisor = 366 if calendar.isleap(day.year) else 365
                else:
                    day += timedelta(days=1)
                    continue
                total += amount / divisor * fraction
                equivalent_days += fraction
        day += timedelta(days=1)
    return {"allocated_amount": _money(total), "allocation_days": round(equivalent_days, 6)}


def allocate_fixed_costs(entries, period_start, period_end, timezone_name):
    rows = []
    for entry in entries:
        allocated = prorate_cost_entry(entry, period_start, period_end, timezone_name)
        if allocated["allocated_amount"] == 0 and allocated["allocation_days"] == 0:
            continue
        rows.append({
            "id": entry.get("id"), "version": entry.get("version", 1),
            "name": entry.get("name") or "", "name_ar": entry.get("name_ar") or "",
            "category": entry.get("category") or "other",
            "amount": _money(entry.get("amount")), "frequency": entry.get("frequency"),
            "start_date": entry.get("start_date"), "end_date": entry.get("end_date"),
            **allocated,
        })
    return {
        "total": _money(sum(row["allocated_amount"] for row in rows)),
        "entries": sorted(rows, key=lambda row: (row["name_ar"], row["id"] or "")),
    }


def _active_employee(employee):
    return employee.get("is_active") is not False and employee.get("status") not in {
        "inactive", "terminated", "deleted",
    }


def _worker_monthly_salary(worker: dict) -> float:
    period = worker.get("wage_period") or "daily"
    divisor = {"daily": 1.0, "weekly": 6.0, "monthly": 30.0}.get(period, 1.0)
    amount = worker.get("wage_amount")
    if not _sound_number_local(amount):
        amount = worker.get("daily_wage")
    base = _finite(amount)
    return base / divisor * 30.0 if base > 0 and divisor > 0 else 0.0


def _sound_number_local(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def allocate_labor(employees, settings, period_start, period_end, timezone_name, workers=None):
    mode = settings.get("labor_cost_mode", "employee_salaries")
    if mode == "excluded":
        return {"mode": mode, "total": 0.0, "employees": [], "basis": "excluded"}
    if mode == "manual_monthly":
        entry = {
            "id": "manual-labor", "amount": settings.get("manual_monthly_labor_cost"),
            "frequency": "monthly", "is_active": True,
        }
        allocated = prorate_cost_entry(entry, period_start, period_end, timezone_name)
        return {
            "mode": mode, "total": allocated["allocated_amount"], "employees": [],
            "allocation_days": allocated["allocation_days"],
            "monthly_amount": _money(settings.get("manual_monthly_labor_cost")),
            "basis": "manual_monthly_prorated",
        }
    source_rows = []
    if mode == "workers_payroll":
        for w in (workers or []):
            if w.get("active") is False:
                continue
            monthly = _worker_monthly_salary(w)
            if monthly <= 0:
                continue
            source_rows.append({
                "id": w.get("id"), "name": w.get("name") or "", "salary": monthly,
                "hire_date": None, "termination_date": None,
            })
    else:
        for e in (employees or []):
            if _active_employee(e):
                source_rows.append(e)
    rows = []
    for employee in source_rows:
        entry = {
            "amount": employee.get("salary"), "frequency": "monthly", "is_active": True,
            "start_date": employee.get("hire_date") or None,
            "end_date": employee.get("termination_date") or None,
        }
        allocated = prorate_cost_entry(entry, period_start, period_end, timezone_name)
        if allocated["allocated_amount"] == 0 and allocated["allocation_days"] == 0:
            continue
        rows.append({
            "employee_id": employee.get("id"), "name": employee.get("name") or "",
            "base_monthly_salary": _money(employee.get("salary")),
            "hire_date": employee.get("hire_date"), **allocated,
        })
    return {
        "mode": mode, "total": _money(sum(row["allocated_amount"] for row in rows)),
        "employees": sorted(rows, key=lambda row: (row["name"], row["employee_id"] or "")),
        "basis": "workers_wage_period_prorated" if mode == "workers_payroll" else "current_base_salaries_prorated",
        "commissions_included": False, "advances_included": False,
    }


async def get_profitability_settings(db, session=None):
    stored = await db.settings.find_one({"id": "profitability"}, session=session) or {}
    values = {**DEFAULT_PROFITABILITY_SETTINGS, **{
        key: value for key, value in stored.items() if key in DEFAULT_PROFITABILITY_SETTINGS
    }}
    return ProfitabilitySettings(**values).model_dump()


async def ensure_profitability_indexes(db):
    await db.cost_fixed_entries.create_index([("id", 1)], unique=True, name="p651_fixed_cost_id")
    await db.cost_fixed_entries.create_index([("is_active", 1), ("start_date", 1)], name="p651_fixed_cost_active")
    await db.profitability_reports.create_index([("id", 1)], unique=True, name="p651_profitability_id")
    await db.profitability_reports.create_index(
        [("period_type", 1), ("period_start", 1), ("period_end", 1)],
        unique=True, name="p651_profitability_period",
    )
    await db.profitability_reports.create_index([("created_at", -1)], name="p651_profitability_created")


async def _sale_events(db, start, end, session=None):
    sales = await db.sales.find({
        "$or": [
            {"created_at": {"$gte": start, "$lt": end}},
            {"returned_at": {"$gte": start, "$lt": end}},
        ],
    }, {"_id": 0}, session=session).to_list(None)
    for sale in sales:
        created = _iso(sale.get("created_at"))
        returned = _iso(sale.get("returned_at"))
        if start <= created < end:
            yield 1, sale, f"sale:{sale.get('id')}:created"
        if returned and start <= returned < end:
            yield -1, sale, f"sale:{sale.get('id')}:returned"
    audits = await db.audit_log.find({
        "action": "delete_sale",
        "$or": [
            {"created_at": {"$gte": start, "$lt": end}},
            {"snapshot.created_at": {"$gte": start, "$lt": end}},
        ],
    }, {"_id": 0}, session=session).to_list(None)
    for audit in audits:
        snapshot = audit.get("snapshot") or {}
        if not snapshot:
            continue
        created = _iso(snapshot.get("created_at"))
        deleted = _iso(audit.get("created_at"))
        if start <= created < end:
            yield 1, snapshot, f"deleted_sale:{audit.get('id')}:created"
        if start <= deleted < end:
            yield -1, snapshot, f"deleted_sale:{audit.get('id')}:deleted"


def _line_revenue(item):
    if item.get("total") is not None:
        return _finite(item.get("total"))
    return _finite(item.get("quantity")) * _finite(item.get("unit_price")) - _finite(item.get("discount"))


async def build_profitability_report(db, period_type, anchor_date, admin, session=None):
    cost_settings = await get_cost_control_settings(db, session=session)
    settings = await get_profitability_settings(db, session=session)
    now = _utc_now()
    try:
        period_start_dt, period_end_dt = resolve_period(
            period_type, anchor_date, cost_settings["timezone"], now=now,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    analysis_end_dt = min(period_end_dt, now)
    period_start, period_end = _iso(period_start_dt), _iso(period_end_dt)
    analysis_end = _iso(analysis_end_dt)
    is_open = period_end_dt > now

    aggregates = {}
    sale_refs = []
    invoice_net_sales = 0.0
    global_flags = []
    async for sign, sale, ref in _sale_events(db, period_start, analysis_end, session=session):
        sale_refs.append(ref)
        invoice_net_sales += sign * _finite(sale.get("total"))
        for item in sale.get("items") or []:
            if not isinstance(item, dict) or not item.get("product_id"):
                continue
            product_id = item["product_id"]
            row = aggregates.setdefault(product_id, {
                "product_id": product_id, "stored_name": "", "quantity": 0.0,
                "net_revenue": 0.0, "variable_cost": 0.0, "data_flags": set(),
            })
            row["stored_name"] = row["stored_name"] or item.get("product_name") or ""
            quantity = _finite(item.get("quantity"))
            revenue = _line_revenue(item)
            if "purchase_price" not in item:
                row["data_flags"].add("missing_sale_cost_snapshot")
                unit_cost = 0.0
            else:
                unit_cost = _finite(item.get("purchase_price"))
                if unit_cost == 0 and quantity:
                    row["data_flags"].add("zero_sale_cost_snapshot")
            row["quantity"] += sign * quantity
            row["net_revenue"] += sign * revenue
            row["variable_cost"] += sign * quantity * unit_cost

    product_ids = sorted(aggregates)
    products = await db.products.find(
        {"id": {"$in": product_ids}}, {"_id": 0, "id": 1, "name": 1, "name_ar": 1, "name_en": 1},
        session=session,
    ).to_list(len(product_ids)) if product_ids else []
    product_map = {product["id"]: product for product in products}
    dishes = []
    for product_id in product_ids:
        aggregate = aggregates[product_id]
        product = product_map.get(product_id) or {}
        values = calculate_contribution_margin(aggregate["net_revenue"], aggregate["variable_cost"])
        flags = sorted(aggregate["data_flags"])
        for flag in flags:
            if flag not in global_flags:
                global_flags.append(flag)
        quantity = _q(aggregate["quantity"])
        dishes.append({
            "product_id": product_id,
            "name": product.get("name") or product.get("name_en") or aggregate["stored_name"],
            "name_ar": product.get("name_ar") or aggregate["stored_name"],
            "quantity": quantity,
            **values,
            "average_selling_price": _money(values["net_revenue"] / quantity) if quantity else None,
            "average_variable_cost": _money(values["variable_cost"] / quantity) if quantity else None,
            "data_flags": flags,
        })
    dishes.sort(key=lambda row: (-row["net_revenue"], row["name_ar"], row["product_id"]))

    dish_revenue = _money(sum(row["net_revenue"] for row in dishes))
    variable_cost = _money(sum(row["variable_cost"] for row in dishes))
    contribution = calculate_contribution_margin(dish_revenue, variable_cost)
    margin_ratio = contribution["contribution_margin"] / dish_revenue if dish_revenue > 0 else 0.0
    invoice_net_sales = _money(invoice_net_sales)
    invoice_line_delta = _money(invoice_net_sales - dish_revenue)

    fixed_entries = await db.cost_fixed_entries.find(
        {"is_active": {"$ne": False}}, {"_id": 0}, session=session,
    ).to_list(10000)
    fixed_accrued = allocate_fixed_costs(
        fixed_entries, period_start_dt, analysis_end_dt, cost_settings["timezone"],
    )
    fixed_full = allocate_fixed_costs(
        fixed_entries, period_start_dt, period_end_dt, cost_settings["timezone"],
    )
    employees = await db.employees.find({}, {"_id": 0}, session=session).to_list(5000)
    workers = await db.workers.find({"active": {"$ne": False}}, {"_id": 0}, session=session).to_list(5000)
    labor_settings = dict(settings)
    has_employee_salaries = any(_active_employee(e) and _finite(e.get("salary")) > 0 for e in employees)
    if labor_settings.get("labor_cost_mode") == "employee_salaries" and not has_employee_salaries and workers:
        # Never silently return zero labor when the restaurant payroll lives in `workers`.
        labor_settings["labor_cost_mode"] = "workers_payroll"
    labor_accrued = allocate_labor(
        employees, labor_settings, period_start_dt, analysis_end_dt, cost_settings["timezone"], workers=workers,
    )
    labor_full = allocate_labor(
        employees, labor_settings, period_start_dt, period_end_dt, cost_settings["timezone"], workers=workers,
    )
    accrued_break_even = calculate_break_even(fixed_accrued["total"], labor_accrued["total"], margin_ratio)
    full_break_even = calculate_break_even(fixed_full["total"], labor_full["total"], margin_ratio)
    for target in (accrued_break_even, full_break_even):
        revenue = target.get("revenue")
        target["actual_dish_revenue"] = dish_revenue
        target["remaining_revenue"] = _money(max(revenue - dish_revenue, 0)) if revenue is not None else None
        target["progress_pct"] = round(dish_revenue / revenue * 100, 2) if revenue else None

    operating_profit = _money(
        contribution["contribution_margin"] - fixed_accrued["total"] - labor_accrued["total"],
    )
    if not dishes and "no_sales" not in global_flags:
        global_flags.append("no_sales")
    if fixed_full["total"] + labor_full["total"] <= 0:
        global_flags.append("fixed_and_labor_not_configured")
    if dish_revenue > 0 and margin_ratio <= 0:
        global_flags.append("non_positive_contribution_margin")
    if is_open:
        global_flags.append("open_period")
    if not dishes or fixed_full["total"] + labor_full["total"] <= 0:
        status = "incomplete"
    elif is_open or any(flag in global_flags for flag in ("missing_sale_cost_snapshot", "zero_sale_cost_snapshot")):
        status = "provisional"
    else:
        status = "measured"

    fixed_snapshots = fixed_full["entries"]
    employee_snapshots = labor_full["employees"]
    manifest = {
        "period_type": period_type, "period_start": period_start, "period_end": period_end,
        "analysis_end": analysis_end, "settings": settings,
        "sale_refs": sorted(sale_refs),
        "fixed_costs": fixed_snapshots, "employees": employee_snapshots,
        "manual_labor": labor_full if settings["labor_cost_mode"] == "manual_monthly" else None,
    }
    local_anchor = anchor_date or now.astimezone(ZoneInfo(cost_settings["timezone"])).date().isoformat()
    return {
        "period_type": period_type, "period_start": period_start, "period_end": period_end,
        "analysis_end": analysis_end, "anchor_date": local_anchor, "is_open": is_open,
        "status": status, "settings_snapshot": settings,
        "sales": {
            "invoice_net_sales": invoice_net_sales, "dish_net_revenue": dish_revenue,
            "invoice_line_delta": invoice_line_delta,
            "basis": "stored_sale_lines_created_returned_deleted",
        },
        "dishes": dishes, "contribution": {**contribution, "margin_ratio": round(margin_ratio, 6)},
        "fixed_costs": {"accrued": fixed_accrued, "full_period": fixed_full},
        "labor": {"accrued": labor_accrued, "full_period": labor_full},
        "break_even": {"accrued": accrued_break_even, "full_period": full_break_even},
        "operating_profit_after_fixed_labor": operating_profit,
        "sale_refs": sorted(sale_refs), "fixed_cost_snapshots": fixed_snapshots,
        "employee_snapshots": employee_snapshots,
        "input_hash": canonical_input_hash(manifest), "data_flags": global_flags,
        "summary": {
            "dish_count": len(dishes), "positive_margin_count": sum(row["contribution_margin"] > 0 for row in dishes),
            "negative_margin_count": sum(row["contribution_margin"] < 0 for row in dishes),
            "cost_quality_issue_count": sum(bool(row["data_flags"]) for row in dishes),
        },
    }


async def save_profitability_report(db, calculated, admin, session=None):
    now = _utc_now().isoformat()
    selector = {
        "period_type": calculated["period_type"], "period_start": calculated["period_start"],
        "period_end": calculated["period_end"],
    }
    existing = await db.profitability_reports.find_one(selector, session=session)
    report_id = (existing or {}).get("id") or str(uuid.uuid4())
    calculated.update({
        "id": report_id, "created_at": (existing or {}).get("created_at") or now,
        "created_by_id": (existing or {}).get("created_by_id") or admin.get("id", ""),
        "created_by_name": (existing or {}).get("created_by_name") or admin.get("name", ""),
        "updated_at": now, "updated_by_id": admin.get("id", ""),
        "updated_by_name": admin.get("name", ""),
        "version": int((existing or {}).get("version", 0) or 0) + 1,
    })
    await db.profitability_reports.update_one(selector, {"$set": calculated}, upsert=True, session=session)
    await db.audit_log.insert_one({
        "id": str(uuid.uuid4()), "action": "profitability_report_generated",
        "entity_type": "profitability_report", "entity_id": report_id,
        "entity_ref": f"{calculated['period_type']}:{calculated['anchor_date']}",
        "performed_by_id": admin.get("id", ""), "performed_by": admin.get("name", ""),
        "input_hash": calculated["input_hash"], "status": calculated["status"],
        "version": calculated["version"], "created_at": now,
    }, session=session)
    calculated.pop("_id", None)
    return calculated
