"""Phase-3 procurement, demand forecast and daily operations engines.

All planning outputs are analytical. Only explicitly requested purchase drafts
are persisted; they remain stock/financial inactive until the existing purchase
confirmation workflow is used.
"""
import math
import uuid
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from models.schemas.operations import OperationsSettings
from models.schemas.trading import PurchaseCreate
from services.cost_control import (
    _finite, _iso, _money, _q, _utc_now, canonical_input_hash,
    get_cost_control_settings, get_purchase_price_quality,
)
from services.profitability import (
    allocate_fixed_costs, allocate_labor, build_profitability_report,
    get_profitability_settings,
)

DEFAULT_OPERATIONS_SETTINGS = OperationsSettings().model_dump()


def _dt(value):
    parsed = datetime.fromisoformat(_iso(value).replace("Z", "+00:00"))
    return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc)


def local_day_bounds(day, timezone_name):
    tz = ZoneInfo(timezone_name)
    start = datetime.combine(day, time.min, tzinfo=tz)
    return start.astimezone(timezone.utc), (start + timedelta(days=1)).astimezone(timezone.utc)


def calculate_purchase_recommendation(
    actual_qty, measurement_days, current_stock_qty, on_order_qty,
    coverage_days, safety_pct,
):
    """Actual-usage target less available stock and existing draft quantities."""
    actual = _finite(actual_qty)
    days = _finite(measurement_days)
    stock = _finite(current_stock_qty)
    on_order = _finite(on_order_qty)
    coverage = _finite(coverage_days)
    safety = _finite(safety_pct)
    base = {
        "current_stock_qty": _q(stock), "on_order_qty": _q(on_order),
        "coverage_days": int(coverage), "safety_pct": round(safety, 2),
        "daily_usage_qty": None, "coverage_target_qty": None,
        "suggested_qty": None, "status": "invalid_measurement",
    }
    if days <= 0:
        return base
    rate = actual / days
    base["daily_usage_qty"] = _q(rate)
    if rate <= 0:
        base["status"] = "no_usage_baseline"
        return base
    target = rate * coverage * (1 + safety / 100)
    suggested = max(target - stock - on_order, 0)
    base.update({
        "coverage_target_qty": _q(target), "suggested_qty": _q(suggested),
        "status": "recommended" if suggested > 0 else "covered",
    })
    return base


def calculate_unexplained_gap(gap_qty, waste_qty):
    return _q(_finite(gap_qty) - _finite(waste_qty))


def calculate_staff_schedule(forecast_revenue, target_revenue_per_labor_hour, shift_hours, min_staff, max_staff):
    revenue = max(_finite(forecast_revenue), 0)
    target = _finite(target_revenue_per_labor_hour)
    shift = _finite(shift_hours)
    if target <= 0 or shift <= 0:
        return {"status": "not_configured", "required_labor_hours": None, "suggested_staff": None}
    required = revenue / target
    staff = max(int(min_staff), math.ceil(required / shift)) if revenue > 0 else int(min_staff)
    staff = min(max(staff, 0), int(max_staff))
    return {
        "status": "suggested", "required_labor_hours": round(required, 2),
        "suggested_staff": staff, "shift_hours": _q(shift),
        "scheduled_labor_hours": _q(staff * shift),
        "capacity_capped": staff == int(max_staff) and required > staff * shift,
    }


def weekday_average(weekday_totals, weekday_counts, weekday):
    count = weekday_counts[weekday]
    return _finite(weekday_totals[weekday]) / count if count else 0.0


def calculate_forecast_factor(weather_impact_pct, event_impact_pct):
    """Independent manual adjustments compose multiplicatively."""
    return (1 + _finite(weather_impact_pct) / 100) * (1 + _finite(event_impact_pct) / 100)


def validate_purchase_draft_group(supplier_id, items, total, notes):
    """Apply the official purchase model before persisting a generated draft."""
    try:
        return PurchaseCreate(
            supplier_id=supplier_id, items=items, total=total, paid_amount=0,
            payment_method="cash", notes=notes,
        ).model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"مسودة الشراء لا تطابق العقد الرسمي: {exc}")


async def get_operations_settings(db, session=None):
    stored = await db.settings.find_one({"id": "operations"}, session=session) or {}
    values = {**DEFAULT_OPERATIONS_SETTINGS, **{
        key: value for key, value in stored.items() if key in DEFAULT_OPERATIONS_SETTINGS
    }}
    return OperationsSettings(**values).model_dump()


async def ensure_operations_indexes(db):
    await db.purchase_recommendations.create_index([("id", 1)], unique=True, name="p652_recommendation_id")
    await db.purchase_recommendations.create_index([("created_at", -1)], name="p652_recommendation_created")
    await db.purchase_recommendation_drafts.create_index(
        [("recommendation_id", 1), ("product_id", 1)], unique=True, name="p652_recommendation_product_draft",
    )
    await db.purchase_recommendation_drafts.create_index(
        [("purchase_id", 1)], name="p652_draft_purchase_link",
    )
    await db.demand_forecasts.create_index([("id", 1)], unique=True, name="p652_forecast_id")
    await db.demand_forecasts.create_index([("created_at", -1)], name="p652_forecast_created")


async def _price_alerts(db, threshold, session=None):
    history = await db.price_history.find(
        {"price_type": "purchase_price"}, {"_id": 0}, session=session,
    ).sort("created_at", -1).to_list(2000)
    references = sorted({str(row.get("reference") or "") for row in history if row.get("reference")})
    purchases = await db.purchases.find(
        {"invoice_number": {"$in": references}}, {"_id": 0, "invoice_number": 1, "supplier_id": 1, "supplier_name": 1},
        session=session,
    ).to_list(len(references)) if references else []
    suppliers = {row["invoice_number"]: row for row in purchases}
    alerts = []
    for row in history:
        change = _finite(row.get("change_percent"))
        if change < threshold:
            continue
        supplier = suppliers.get(str(row.get("reference") or "")) or {}
        alerts.append({
            "product_id": row.get("product_id"), "product_name": row.get("product_name") or "",
            "old_price": _money(row.get("old_price")), "new_price": _money(row.get("new_price")),
            "change_percent": round(change, 2), "reference": row.get("reference"),
            "supplier_id": supplier.get("supplier_id"), "supplier_name": supplier.get("supplier_name"),
            "created_at": _iso(row.get("created_at")),
        })
        if len(alerts) == 50:
            break
    return alerts


async def build_purchase_recommendations(db, source_report_id=None, admin=None, session=None):
    settings = await get_operations_settings(db, session=session)
    query = {"status": {"$ne": "incomplete"}}
    if source_report_id:
        query["id"] = source_report_id
    else:
        query["period_type"] = settings["usage_report_period"]
    source = await db.usage_variance_reports.find_one(
        query, {"_id": 0}, sort=[("effective_end", -1)], session=session,
    )
    if not source:
        raise HTTPException(status_code=409, detail="لا يوجد تقرير استهلاك مكتمل للفترة المطلوبة")
    measurement_start, measurement_end = _dt(source["effective_start"]), _dt(source["effective_end"])
    measurement_days = (measurement_end - measurement_start).total_seconds() / 86400
    source_rows = source.get("rows") or []
    product_ids = sorted({row.get("product_id") for row in source_rows if row.get("product_id")})
    products = await db.products.find(
        {"id": {"$in": product_ids}}, {"_id": 0}, session=session,
    ).to_list(len(product_ids)) if product_ids else []
    product_map = {product["id"]: product for product in products}
    drafts = await db.purchases.find(
        {"stock_status": "draft", "financial_status": "inactive"}, {"_id": 0}, session=session,
    ).to_list(5000)
    on_order = defaultdict(float)
    for purchase in drafts:
        for item in purchase.get("items") or []:
            if item.get("product_id"):
                on_order[item["product_id"]] += _finite(item.get("quantity"))
    confirmed = await db.purchases.find(
        {"stock_events.type": "confirmed"}, {"_id": 0}, session=session,
    ).sort("created_at", -1).to_list(5000)
    latest_supplier = {}
    for purchase in confirmed:
        for item in purchase.get("items") or []:
            pid = item.get("product_id")
            if pid and pid not in latest_supplier:
                latest_supplier[pid] = {
                    "supplier_id": purchase.get("supplier_id"), "supplier_name": purchase.get("supplier_name"),
                    "unit_price": _finite(item.get("unit_price")), "purchase_id": purchase.get("id"),
                    "purchased_at": _iso(purchase.get("created_at")),
                }
    price_alerts = await _price_alerts(db, settings["price_increase_alert_pct"], session=session)
    alerts_by_product = defaultdict(list)
    for alert in price_alerts:
        alerts_by_product[alert["product_id"]].append(alert)
    rows = []
    for source_row in source_rows:
        pid = source_row.get("product_id")
        if not pid:
            continue
        product = product_map.get(pid) or {}
        supplier = latest_supplier.get(pid) or {}
        calculated = calculate_purchase_recommendation(
            source_row.get("actual_qty"), measurement_days, product.get("quantity"), on_order[pid],
            settings["purchase_coverage_days"], settings["purchase_safety_pct"],
        )
        unit_price = supplier.get("unit_price") or _finite(product.get("purchase_price"))
        flags = []
        if not supplier.get("supplier_id"):
            flags.append("missing_supplier")
        if unit_price <= 0:
            flags.append("zero_purchase_price")
        if source_row.get("actual_qty") is None:
            flags.append("missing_actual_usage")
        rows.append({
            "product_id": pid, "name": product.get("name") or product.get("name_en") or source_row.get("name") or "",
            "name_ar": product.get("name_ar") or source_row.get("product_name") or pid,
            "unit_of_measure": source_row.get("unit_of_measure") or product.get("unit_of_measure") or product.get("unit") or "",
            "source_actual_qty": _q(source_row.get("actual_qty")) if source_row.get("actual_qty") is not None else None,
            **calculated, **supplier, "estimated_unit_cost": _money(unit_price),
            "estimated_total": _money((calculated["suggested_qty"] or 0) * unit_price),
            "price_alerts": alerts_by_product.get(pid, []), "data_flags": flags,
            "draft_purchase_id": None,
        })
    rows.sort(key=lambda row: (row["status"] != "recommended", -(row["estimated_total"] or 0), row["name_ar"]))
    return {
        "source_report_id": source["id"], "source_report_hash": source.get("input_hash"),
        "source_period_type": source["period_type"], "source_effective_start": source["effective_start"],
        "source_effective_end": source["effective_end"], "measurement_days": round(measurement_days, 6),
        "settings_snapshot": settings, "rows": rows, "price_alerts": price_alerts,
        "summary": {
            "recommended_count": sum(row["status"] == "recommended" for row in rows),
            "covered_count": sum(row["status"] == "covered" for row in rows),
            "missing_supplier_count": sum("missing_supplier" in row["data_flags"] for row in rows),
            "estimated_total": _money(sum(row["estimated_total"] for row in rows if row["status"] == "recommended")),
        },
        "status": "ready" if rows else "incomplete",
    }


async def save_purchase_recommendations(db, calculated, admin, session=None):
    now = _utc_now().isoformat()
    calculated.update({
        "id": str(uuid.uuid4()), "created_at": now, "created_by_id": admin.get("id", ""),
        "created_by_name": admin.get("name", ""), "version": 1,
    })
    manifest = {
        "source_report_id": calculated["source_report_id"], "source_report_hash": calculated["source_report_hash"],
        "settings": calculated["settings_snapshot"],
        "rows": [{key: row.get(key) for key in (
            "product_id", "source_actual_qty", "current_stock_qty", "on_order_qty", "daily_usage_qty",
            "coverage_days", "safety_pct", "coverage_target_qty", "suggested_qty", "estimated_unit_cost",
        )} for row in calculated["rows"]],
    }
    calculated["input_hash"] = canonical_input_hash(manifest)
    await db.purchase_recommendations.insert_one(calculated, session=session)
    await db.audit_log.insert_one({
        "id": str(uuid.uuid4()), "action": "purchase_recommendations_generated",
        "entity_type": "purchase_recommendations", "entity_id": calculated["id"],
        "performed_by_id": admin.get("id", ""), "performed_by": admin.get("name", ""),
        "source_report_id": calculated["source_report_id"], "input_hash": calculated["input_hash"],
        "created_at": now,
    }, session=session)
    calculated.pop("_id", None)
    return calculated


async def create_purchase_drafts(db, recommendation_id, data, admin, session=None):
    recommendation = await db.purchase_recommendations.find_one(
        {"id": recommendation_id}, {"_id": 0}, session=session,
    )
    if not recommendation:
        raise HTTPException(status_code=404, detail="تقرير توصيات الشراء غير موجود")
    row_map = {row["product_id"]: row for row in recommendation.get("rows") or []}
    missing = [pid for pid in data.row_ids if pid not in row_map]
    if missing:
        raise HTTPException(status_code=404, detail="بعض المكونات غير موجودة في التقرير")
    existing_links = await db.purchase_recommendation_drafts.find(
        {"recommendation_id": recommendation_id, "product_id": {"$in": data.row_ids}},
        {"_id": 0}, session=session,
    ).to_list(len(data.row_ids))
    already = {link["product_id"]: link["purchase_id"] for link in existing_links}
    selected = []
    for pid in data.row_ids:
        if pid in already:
            continue
        row = row_map[pid]
        if row.get("status") != "recommended" or _finite(row.get("suggested_qty")) <= 0:
            raise HTTPException(status_code=409, detail=f"لا توجد كمية مقترحة للمكوّن {row.get('name_ar') or pid}")
        supplier_id = data.supplier_overrides.get(pid) or row.get("supplier_id")
        if not supplier_id:
            raise HTTPException(status_code=409, detail=f"اختر موردًا للمكوّن {row.get('name_ar') or pid}")
        unit_price = _finite(row.get("estimated_unit_cost"))
        if unit_price <= 0:
            raise HTTPException(status_code=409, detail=f"أدخل سعر شراء صحيحًا قبل إنشاء المسودة: {row.get('name_ar') or pid}")
        selected.append((pid, row, supplier_id, unit_price))
    supplier_ids = sorted({item[2] for item in selected})
    suppliers = await db.suppliers.find(
        {"id": {"$in": supplier_ids}}, {"_id": 0}, session=session,
    ).to_list(len(supplier_ids)) if supplier_ids else []
    supplier_map = {supplier["id"]: supplier for supplier in suppliers}
    if len(supplier_map) != len(supplier_ids):
        raise HTTPException(status_code=404, detail="أحد الموردين غير موجود")
    grouped = defaultdict(list)
    for pid, row, supplier_id, unit_price in selected:
        quantity = _q(row["suggested_qty"])
        grouped[supplier_id].append({
            "product_id": pid, "product_name": row.get("name_ar") or row.get("name") or pid,
            "quantity": quantity, "unit_price": _money(unit_price),
            "total": _money(quantity * unit_price), "update_product_prices": True,
            "retail_price": None, "expiry_date": "", "alert_days": 30,
        })
    now = _utc_now().isoformat()
    created = []
    for supplier_id, items in grouped.items():
        total = _money(sum(item["total"] for item in items))
        notes = f"مسودة آلية من توصية {recommendation_id} — لا أثر مخزوني أو مالي قبل التأكيد"
        validated = validate_purchase_draft_group(supplier_id, items, total, notes)
        items, total = validated["items"], validated["total"]
        counter = await db.counters.find_one_and_update(
            {"_id": "PUR_" + now[:10].replace("-", "")}, {"$inc": {"seq": 1}},
            upsert=True, return_document=True, session=session,
        )
        invoice_number = f"PUR-{now[:10].replace('-', '')}-{counter['seq']:04d}"
        purchase_id = str(uuid.uuid4())
        purchase = {
            "id": purchase_id, "invoice_number": invoice_number, "code": "",
            "supplier_id": supplier_id, "supplier_name": supplier_map[supplier_id].get("name") or "",
            "items": items, "total": total, "paid_amount": 0.0, "remaining": total,
            "payment_method": "cash", "payments": [], "status": "unpaid",
            "notes": notes,
            "created_at": now, "created_by": admin.get("name", ""),
            "created_by_id": admin.get("id", ""), "warehouse_id": "", "warehouse_name": "",
            "stock_status": "draft", "financial_status": "inactive",
            "stock_confirmed_at": None, "stock_reversed_at": None, "stock_events": [],
            "source": "p652_purchase_recommendation", "recommendation_id": recommendation_id,
        }
        await db.purchases.insert_one(purchase, session=session)
        for item in items:
            await db.purchase_recommendation_drafts.insert_one({
                "id": str(uuid.uuid4()), "recommendation_id": recommendation_id,
                "product_id": item["product_id"], "purchase_id": purchase_id, "created_at": now,
            }, session=session)
        await db.audit_log.insert_one({
            "id": str(uuid.uuid4()), "action": "purchase_recommendation_draft_created",
            "entity_type": "purchase", "entity_id": purchase_id, "entity_ref": invoice_number,
            "performed_by_id": admin.get("id", ""), "performed_by": admin.get("name", ""),
            "recommendation_id": recommendation_id, "supplier_id": supplier_id,
            "product_ids": [item["product_id"] for item in items], "total": total,
            "stock_status": "draft", "financial_status": "inactive", "created_at": now,
        }, session=session)
        purchase.pop("_id", None)
        created.append(purchase)
    existing_ids = sorted(set(already.values()))
    existing = await db.purchases.find(
        {"id": {"$in": existing_ids}}, {"_id": 0}, session=session,
    ).to_list(len(existing_ids)) if existing_ids else []
    return {"created": created, "existing": existing, "created_count": len(created), "idempotent_replays": len(already)}


async def _forecast_sale_events(db, start, end, session=None):
    start_iso, end_iso = _iso(start), _iso(end)
    sales = await db.sales.find({
        "$or": [
            {"created_at": {"$gte": start_iso, "$lt": end_iso}},
            {"returned_at": {"$gte": start_iso, "$lt": end_iso}},
        ],
    }, {"_id": 0}, session=session).to_list(None)
    for sale in sales:
        created, returned = _iso(sale.get("created_at")), _iso(sale.get("returned_at"))
        if start_iso <= created < end_iso:
            yield 1, sale, created, f"sale:{sale.get('id')}:created"
        if returned and start_iso <= returned < end_iso:
            yield -1, sale, returned, f"sale:{sale.get('id')}:returned"
    audits = await db.audit_log.find({
        "action": "delete_sale",
        "$or": [
            {"created_at": {"$gte": start_iso, "$lt": end_iso}},
            {"snapshot.created_at": {"$gte": start_iso, "$lt": end_iso}},
        ],
    }, {"_id": 0}, session=session).to_list(None)
    for audit in audits:
        sale = audit.get("snapshot") or {}
        if not sale:
            continue
        created, deleted = _iso(sale.get("created_at")), _iso(audit.get("created_at"))
        if start_iso <= created < end_iso:
            yield 1, sale, created, f"deleted_sale:{audit.get('id')}:created"
        if start_iso <= deleted < end_iso:
            yield -1, sale, deleted, f"deleted_sale:{audit.get('id')}:deleted"


def _forecast_bucket():
    return {"weekday_qty": [0.0] * 7, "weekday_revenue": [0.0] * 7, "stored_name": ""}


async def build_demand_forecast(db, request, admin=None, session=None):
    settings = await get_operations_settings(db, session=session)
    cost_settings = await get_cost_control_settings(db, session=session)
    profitability_settings = await get_profitability_settings(db, session=session)
    tz = ZoneInfo(cost_settings["timezone"])
    now = _utc_now()
    today = now.astimezone(tz).date()
    history_end, _ = local_day_bounds(today, cost_settings["timezone"])
    history_start = history_end - timedelta(days=settings["forecast_lookback_days"])
    start_day = date.fromisoformat(request.start_date) if request.start_date else today + timedelta(days=1)
    if start_day <= today:
        raise HTTPException(status_code=400, detail="بداية التنبؤ يجب أن تكون يومًا مستقبليًا")
    forecast_dates = [start_day + timedelta(days=index) for index in range(request.days)]
    adjustment_map = {item.date: item.model_dump() for item in request.adjustments}
    outside = sorted(set(adjustment_map) - {day.isoformat() for day in forecast_dates})
    if outside:
        raise HTTPException(status_code=422, detail="توجد تعديلات خارج أيام التنبؤ")

    dishes = defaultdict(_forecast_bucket)
    ingredients = defaultdict(_forecast_bucket)
    cash_weekday_revenue = [0.0] * 7
    sale_refs = []
    sales_dates = set()
    legacy_lines = 0
    async for sign, sale, event_at, ref in _forecast_sale_events(db, history_start, history_end, session=session):
        sale_refs.append(ref)
        local_day = _dt(event_at).astimezone(tz).date()
        weekday = local_day.weekday()
        sales_dates.add(local_day.isoformat())
        cash_weekday_revenue[weekday] += sign * _finite(sale.get("total"))
        for item in sale.get("items") or []:
            if not isinstance(item, dict) or not item.get("product_id"):
                continue
            pid = item["product_id"]
            dish = dishes[pid]
            dish["stored_name"] = dish["stored_name"] or item.get("product_name") or ""
            quantity = _finite(item.get("quantity"))
            revenue = _finite(item.get("total")) if item.get("total") is not None else quantity * _finite(item.get("unit_price")) - _finite(item.get("discount"))
            dish["weekday_qty"][weekday] += sign * quantity
            dish["weekday_revenue"][weekday] += sign * revenue
            if item.get("recipe_id") and "recipe_consumption" not in item:
                legacy_lines += 1
            for consumption in item.get("recipe_consumption") or []:
                component_id = consumption.get("product_id")
                if component_id:
                    ingredients[component_id]["weekday_qty"][weekday] += sign * _finite(consumption.get("quantity"))
    weekday_counts = [0] * 7
    for offset in range(settings["forecast_lookback_days"]):
        weekday = (today - timedelta(days=offset + 1)).weekday()
        weekday_counts[weekday] += 1
    product_ids = sorted(set(dishes) | set(ingredients))
    products = await db.products.find(
        {"id": {"$in": product_ids}}, {"_id": 0, "id": 1, "name": 1, "name_ar": 1, "name_en": 1},
        session=session,
    ).to_list(len(product_ids)) if product_ids else []
    product_map = {product["id"]: product for product in products}

    day_payloads = []
    factors = []
    for forecast_day in forecast_dates:
        adjustment = adjustment_map.get(forecast_day.isoformat()) or {
            "date": forecast_day.isoformat(), "weather": "clear", "weather_impact_pct": 0.0,
            "event_label": "", "event_impact_pct": 0.0,
        }
        factor = calculate_forecast_factor(adjustment["weather_impact_pct"], adjustment["event_impact_pct"])
        factors.append(factor)
        day_payloads.append({
            "date": forecast_day.isoformat(), "weekday": forecast_day.weekday(),
            "predicted_revenue": 0.0, "predicted_dish_quantity": 0.0,
            "adjustment": adjustment, "adjustment_factor": round(factor, 6),
        })
    dish_rows = []
    for pid, aggregate in dishes.items():
        product = product_map.get(pid) or {}
        quantities, revenues = [], []
        for index, forecast_day in enumerate(forecast_dates):
            qty = max(weekday_average(aggregate["weekday_qty"], weekday_counts, forecast_day.weekday()), 0) * factors[index]
            revenue = max(weekday_average(aggregate["weekday_revenue"], weekday_counts, forecast_day.weekday()), 0) * factors[index]
            quantities.append(_q(qty))
            revenues.append(_money(revenue))
            day_payloads[index]["predicted_dish_quantity"] += qty
            day_payloads[index]["predicted_revenue"] += revenue
        dish_rows.append({
            "product_id": pid, "name": product.get("name") or product.get("name_en") or aggregate["stored_name"],
            "name_ar": product.get("name_ar") or aggregate["stored_name"] or pid,
            "daily_quantities": quantities, "daily_revenues": revenues,
            "total_predicted_qty": _q(sum(quantities)), "total_predicted_revenue": _money(sum(revenues)),
        })
    ingredient_rows = []
    for pid, aggregate in ingredients.items():
        product = product_map.get(pid) or {}
        quantities = [
            _q(max(weekday_average(aggregate["weekday_qty"], weekday_counts, forecast_day.weekday()), 0) * factors[index])
            for index, forecast_day in enumerate(forecast_dates)
        ]
        ingredient_rows.append({
            "product_id": pid, "name": product.get("name") or product.get("name_en") or "",
            "name_ar": product.get("name_ar") or aggregate["stored_name"] or pid,
            "daily_quantities": quantities, "total_predicted_qty": _q(sum(quantities)),
        })
    for day in day_payloads:
        day["predicted_revenue"] = _money(day["predicted_revenue"])
        day["predicted_dish_quantity"] = _q(day["predicted_dish_quantity"])
        day["schedule"] = calculate_staff_schedule(
            day["predicted_revenue"], settings["target_revenue_per_labor_hour"], settings["shift_hours"],
            settings["min_staff"], settings["max_staff"],
        )
    dish_rows.sort(key=lambda row: (-row["total_predicted_revenue"], row["name_ar"]))
    ingredient_rows.sort(key=lambda row: (-row["total_predicted_qty"], row["name_ar"]))

    fixed_entries = await db.cost_fixed_entries.find(
        {"is_active": {"$ne": False}}, {"_id": 0}, session=session,
    ).to_list(10000)
    employees = await db.employees.find({}, {"_id": 0}, session=session).to_list(5000)
    draft_purchases = await db.purchases.find(
        {"stock_status": "draft", "financial_status": "inactive"}, {"_id": 0}, session=session,
    ).to_list(5000)
    draft_total = _money(sum(_finite(purchase.get("total")) for purchase in draft_purchases))
    cash_boxes = await db.cash_boxes.find({}, {"_id": 0, "id": 1, "balance": 1}, session=session).to_list(1000)
    opening_cash = _money(sum(_finite(box.get("balance")) for box in cash_boxes))
    running_cash = opening_cash
    cash_days = []
    for index in range(14):
        cash_day = start_day + timedelta(days=index)
        day_start, day_end = local_day_bounds(cash_day, cost_settings["timezone"])
        adjustment = adjustment_map.get(cash_day.isoformat())
        factor = calculate_forecast_factor(adjustment["weather_impact_pct"], adjustment["event_impact_pct"]) if adjustment else 1.0
        inflow = _money(max(weekday_average(cash_weekday_revenue, weekday_counts, cash_day.weekday()), 0) * factor)
        fixed = allocate_fixed_costs(fixed_entries, day_start, day_end, cost_settings["timezone"])
        labor = allocate_labor(employees, profitability_settings, day_start, day_end, cost_settings["timezone"])
        purchase_outflow = draft_total if index == 0 else 0.0
        net = _money(inflow - fixed["total"] - labor["total"] - purchase_outflow)
        running_cash = _money(running_cash + net)
        cash_days.append({
            "date": cash_day.isoformat(), "forecast_inflow": inflow,
            "draft_purchase_outflow": purchase_outflow, "fixed_cost_accrual": fixed["total"],
            "labor_accrual": labor["total"], "estimated_net_cash": net,
            "estimated_closing_cash": running_cash, "negative_cash": running_cash < 0,
        })
    flags = []
    if not sale_refs:
        flags.append("no_sales")
    if len(sales_dates) < min(7, settings["forecast_lookback_days"]):
        flags.append("sparse_sales_history")
    if legacy_lines:
        flags.append("legacy_sales_missing_consumption")
    if any(day["adjustment"]["weather"] != "clear" or day["adjustment"]["event_label"] for day in day_payloads):
        flags.append("manual_weather_event_adjustments")
    return {
        "status": "estimated" if sale_refs else "incomplete", "start_date": start_day.isoformat(),
        "days": day_payloads, "forecast_day_count": request.days,
        "history_start": _iso(history_start), "history_end": _iso(history_end),
        "history_days": settings["forecast_lookback_days"], "history_days_with_sales": len(sales_dates),
        "settings_snapshot": settings, "dish_forecasts": dish_rows, "ingredient_forecasts": ingredient_rows,
        "cash_forecast": {
            "basis": "weekday_pos_average_less_draft_purchases_and_fixed_labor_accruals",
            "opening_cash": opening_cash, "draft_purchase_ids": sorted(p["id"] for p in draft_purchases),
            "days": cash_days,
        },
        "fixed_cost_snapshots": [{
            "id": entry.get("id"), "version": int(entry.get("version", 1) or 1),
            "name": entry.get("name") or "", "name_ar": entry.get("name_ar") or "",
            "category": entry.get("category") or "other", "amount": _money(entry.get("amount")),
            "frequency": entry.get("frequency"), "start_date": entry.get("start_date"),
            "end_date": entry.get("end_date"),
        } for entry in fixed_entries],
        "employee_snapshots": [
            {"id": employee.get("id"), "name": employee.get("name"), "salary": _money(employee.get("salary")),
             "hire_date": employee.get("hire_date"), "termination_date": employee.get("termination_date"),
             "is_active": employee.get("is_active"), "status": employee.get("status")}
            for employee in employees
        ],
        "sale_refs": sorted(sale_refs), "data_flags": flags,
    }


async def save_demand_forecast(db, calculated, admin, session=None):
    now = _utc_now().isoformat()
    calculated.update({
        "id": str(uuid.uuid4()), "created_at": now, "created_by_id": admin.get("id", ""),
        "created_by_name": admin.get("name", ""), "version": 1,
    })
    manifest = {
        "history_start": calculated["history_start"], "history_end": calculated["history_end"],
        "start_date": calculated["start_date"], "days": calculated["days"],
        "settings": calculated["settings_snapshot"], "sale_refs": calculated["sale_refs"],
        "fixed_costs": calculated["fixed_cost_snapshots"], "employees": calculated["employee_snapshots"],
        "cash_opening": calculated["cash_forecast"]["opening_cash"],
        "draft_purchase_ids": calculated["cash_forecast"]["draft_purchase_ids"],
    }
    calculated["input_hash"] = canonical_input_hash(manifest)
    await db.demand_forecasts.insert_one(calculated, session=session)
    await db.audit_log.insert_one({
        "id": str(uuid.uuid4()), "action": "demand_forecast_generated", "entity_type": "demand_forecast",
        "entity_id": calculated["id"], "performed_by_id": admin.get("id", ""),
        "performed_by": admin.get("name", ""), "input_hash": calculated["input_hash"],
        "sale_ref_count": len(calculated["sale_refs"]), "created_at": now,
    }, session=session)
    calculated.pop("_id", None)
    return calculated


async def build_daily_dashboard(db, session=None):
    """Read-only daily command center; never captures stock or saves a report."""
    operations_settings = await get_operations_settings(db, session=session)
    cost_settings = await get_cost_control_settings(db, session=session)
    now = _utc_now()
    tz = ZoneInfo(cost_settings["timezone"])
    today = now.astimezone(tz).date()
    start_dt, end_dt = local_day_bounds(today, cost_settings["timezone"])
    analysis_end_dt = min(end_dt, now)
    start, end, analysis_end = _iso(start_dt), _iso(end_dt), _iso(analysis_end_dt)

    # Unlike build_usage_report, the profitability builder has no snapshot capture.
    profitability = await build_profitability_report(
        db, "daily", today.isoformat(), admin=None, session=session,
    )
    usage = await db.usage_variance_reports.find_one(
        {"period_type": "daily", "period_start": start, "period_end": end},
        {"_id": 0}, sort=[("updated_at", -1)], session=session,
    )
    usage_complete = bool(usage and usage.get("status") != "incomplete")
    top_gaps = []
    if usage_complete:
        top_gaps = sorted(
            [row for row in usage.get("rows") or [] if row.get("gap_qty") is not None],
            key=lambda row: (-abs(_finite(row.get("gap_qty"))), row.get("product_name") or ""),
        )[:5]
        top_gaps = [{
            key: row.get(key) for key in (
                "product_id", "product_name", "name", "unit_of_measure", "actual_qty",
                "theoretical_qty", "gap_qty", "gap_pct", "waste_qty", "waste_value",
                "unexplained_gap_qty", "alert_level", "gap_reason",
            )
        } for row in top_gaps]

    waste_docs = await db.waste_log.find(
        {"created_at": {"$gte": start, "$lt": analysis_end}}, {"_id": 0}, session=session,
    ).to_list(None)
    waste_value = _money(sum(_finite(row.get("total_cost")) for row in waste_docs))
    net_sales = _finite(profitability["sales"]["invoice_net_sales"])
    waste_pct = waste_value / net_sales * 100 if net_sales > 0 else None

    low_stock_source = await db.usage_variance_reports.find_one(
        {
            "period_type": operations_settings["usage_report_period"],
            "status": {"$ne": "incomplete"},
        },
        {"_id": 0}, sort=[("effective_end", -1)], session=session,
    )
    low_stock = []
    low_stock_days = operations_settings["low_stock_days"]
    if low_stock_source:
        measurement_days = (
            _dt(low_stock_source["effective_end"]) - _dt(low_stock_source["effective_start"])
        ).total_seconds() / 86400
        source_rows = low_stock_source.get("rows") or []
        product_ids = sorted({row.get("product_id") for row in source_rows if row.get("product_id")})
        products = await db.products.find(
            {"id": {"$in": product_ids}},
            {"_id": 0, "id": 1, "name": 1, "name_ar": 1, "name_en": 1, "quantity": 1},
            session=session,
        ).to_list(len(product_ids)) if product_ids else []
        product_map = {row["id"]: row for row in products}
        drafts = await db.purchases.find(
            {"stock_status": "draft", "financial_status": "inactive"},
            {"_id": 0, "id": 1, "items": 1}, session=session,
        ).to_list(5000)
        on_order = defaultdict(float)
        for purchase in drafts:
            for item in purchase.get("items") or []:
                if item.get("product_id"):
                    on_order[item["product_id"]] += _finite(item.get("quantity"))
        if measurement_days > 0:
            for source_row in source_rows:
                actual = _finite(source_row.get("actual_qty"))
                rate = actual / measurement_days
                if rate <= 0:
                    continue
                product = product_map.get(source_row.get("product_id")) or {}
                stock = _finite(product.get("quantity"))
                days_remaining = max(stock, 0) / rate
                if stock > 0 and days_remaining >= low_stock_days:
                    continue
                low_stock.append({
                    "product_id": source_row.get("product_id"),
                    "name": product.get("name") or product.get("name_en") or source_row.get("name") or "",
                    "name_ar": product.get("name_ar") or source_row.get("product_name") or source_row.get("product_id"),
                    "unit_of_measure": source_row.get("unit_of_measure") or "",
                    "current_stock_qty": _q(stock), "daily_usage_qty": _q(rate),
                    "days_remaining": round(days_remaining, 2),
                    "on_order_qty": _q(on_order[source_row.get("product_id")]),
                    "coverage_with_drafts_days": round((max(stock, 0) + on_order[source_row.get("product_id")]) / rate, 2),
                    "status": "out_of_stock" if stock <= 0 else "low_stock",
                })
        low_stock.sort(key=lambda row: (row["days_remaining"], row["name_ar"] or ""))
        low_stock = low_stock[:50]

    quality = await get_purchase_price_quality(db, session=session)
    price_alerts = await _price_alerts(
        db, operations_settings["price_increase_alert_pct"], session=session,
    )
    labor_cost = _finite(profitability["labor"]["accrued"]["total"])
    labor_pct = labor_cost / net_sales * 100 if net_sales > 0 else None
    negative_dishes = sorted(
        [row for row in profitability["dishes"] if _finite(row.get("contribution_margin")) < 0],
        key=lambda row: (_finite(row.get("contribution_margin")), row.get("name_ar") or ""),
    )
    flags = []
    if not usage:
        flags.append("daily_usage_report_missing")
    elif not usage_complete:
        flags.append("daily_usage_report_incomplete")
    if not low_stock_source:
        flags.append("low_stock_baseline_missing")
    if net_sales <= 0:
        flags.append("no_sales_baseline")
    food_cost = dict((usage or {}).get("food_cost") or {
        "actual_cost": None, "percentage": None, "sales_total": None,
        "opening_value": None, "purchases_value": None, "closing_value": None,
    })
    food_cost.update({
        "target_pct": cost_settings["food_cost_target_pct"],
        "source": "saved_daily_usage_report" if usage else "unavailable",
        "as_of": (usage or {}).get("updated_at") or (usage or {}).get("created_at"),
    })
    return {
        "date": today.isoformat(), "generated_at": _iso(now), "read_only": True,
        "period": {"start": start, "end": end, "analysis_end": analysis_end},
        "net_sales": _money(net_sales), "profitability_status": profitability["status"],
        "contribution_margin": profitability["contribution"]["contribution_margin"],
        "contribution_margin_pct": profitability["contribution"]["margin_pct"],
        "food_cost": food_cost,
        "labor": {
            "accrued_cost": _money(labor_cost),
            "percentage": round(labor_pct, 2) if labor_pct is not None else None,
            "basis": "accrued_base_labor / invoice_net_sales",
        },
        "top_gaps": top_gaps,
        "waste": {
            "value": waste_value, "percentage": round(waste_pct, 2) if waste_pct is not None else None,
            "entry_count": len(waste_docs), "target_pct": cost_settings["waste_target_pct"],
            "target_exceeded": waste_pct is not None and waste_pct > cost_settings["waste_target_pct"],
        },
        "zero_purchase_prices": quality,
        "low_stock": low_stock, "negative_margin_dishes": negative_dishes,
        "price_increase_alerts": price_alerts,
        "source_refs": {
            "daily_usage_report_id": (usage or {}).get("id"),
            "daily_usage_report_hash": (usage or {}).get("input_hash"),
            "low_stock_source_report_id": (low_stock_source or {}).get("id"),
            "profitability_sale_refs": profitability["sale_refs"],
            "waste_ids": sorted(filter(None, (row.get("id") for row in waste_docs))),
        },
        "data_flags": flags,
    }
