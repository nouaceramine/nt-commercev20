"""Phase-1 inventory consumption and actual food-cost engine.

The engine never reconstructs a historical recipe from its current components.
It consumes the sale-line ``recipe_consumption`` snapshots written by the sales
service and combines them with immutable inventory-count snapshots and the
confirmed-purchase event log.
"""
import hashlib
import json
import math
import uuid
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from models.schemas.cost_control import CostControlSettings


DEFAULT_SETTINGS = CostControlSettings().model_dump()


def _finite(value, default=0.0):
    try:
        number = float(value or 0)
        return number if math.isfinite(number) else default
    except (TypeError, ValueError):
        return default


def _q(value):
    return round(_finite(value), 6)


def _money(value):
    return round(_finite(value), 2)


def _iso(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError):
            return value
    return str(value or "")


def _utc_now():
    return datetime.now(timezone.utc)


def resolve_period(period_type, anchor_date, timezone_name="Africa/Algiers", now=None):
    """Return half-open UTC bounds [start, end) for a local calendar period."""
    tz = ZoneInfo(timezone_name)
    now = now or _utc_now()
    local_now = now.astimezone(tz)
    anchor = date.fromisoformat(anchor_date) if anchor_date else local_now.date()
    if period_type == "daily":
        start_local = datetime.combine(anchor, time.min, tzinfo=tz)
        end_local = start_local + timedelta(days=1)
    elif period_type == "weekly":
        start_local = datetime.combine(anchor - timedelta(days=anchor.weekday()), time.min, tzinfo=tz)
        end_local = start_local + timedelta(days=7)
    elif period_type == "monthly":
        start_local = datetime.combine(anchor.replace(day=1), time.min, tzinfo=tz)
        end_local = datetime.combine(
            date(anchor.year + (anchor.month == 12), 1 if anchor.month == 12 else anchor.month + 1, 1),
            time.min, tzinfo=tz,
        )
    else:
        raise ValueError("Unsupported period type")
    start = start_local.astimezone(timezone.utc)
    end = end_local.astimezone(timezone.utc)
    if start > now:
        raise ValueError("لا يمكن إنشاء تقرير لفترة مستقبلية")
    return start, end


def calculate_usage_row(opening_qty, purchases_qty, closing_qty, theoretical_qty):
    """Actual = opening + confirmed purchases - closing; gap = actual - theoretical."""
    opening = _finite(opening_qty)
    purchases = _finite(purchases_qty)
    closing = _finite(closing_qty)
    theoretical = _finite(theoretical_qty)
    actual = opening + purchases - closing
    gap = actual - theoretical
    flags = []
    gap_pct = None
    if abs(theoretical) > 1e-12:
        gap_pct = gap / abs(theoretical) * 100
    else:
        flags.append("no_theoretical_baseline")
    return {
        "opening_qty": _q(opening), "confirmed_purchases_qty": _q(purchases),
        "closing_qty": _q(closing), "theoretical_qty": _q(theoretical),
        "actual_qty": _q(actual), "gap_qty": _q(gap),
        "gap_pct": round(gap_pct, 2) if gap_pct is not None else None,
        "data_flags": flags,
    }


def calculate_food_cost(opening_value, purchases_value, closing_value, sales_total):
    opening = _finite(opening_value)
    purchases = _finite(purchases_value)
    closing = _finite(closing_value)
    sales = _finite(sales_total)
    actual_cost = opening + purchases - closing
    flags = []
    percentage = None
    if sales > 0:
        percentage = actual_cost / sales * 100
    else:
        flags.append("no_sales_baseline")
    return {
        "opening_value": _money(opening), "purchases_value": _money(purchases),
        "closing_value": _money(closing), "actual_cost": _money(actual_cost),
        "sales_total": _money(sales),
        "percentage": round(percentage, 2) if percentage is not None else None,
        "basis": "opening_value+confirmed_purchases_value-closing_value / net_sales",
        "data_flags": flags,
    }


def report_status(rows, opening_source, closing_source, global_flags=None):
    if not opening_source or not closing_source or any(
            "missing_opening_snapshot" in (r.get("data_flags") or [])
            or "missing_closing_snapshot" in (r.get("data_flags") or []) for r in rows):
        return "incomplete"
    flags = set(global_flags or [])
    for row in rows:
        flags.update(row.get("data_flags") or [])
    if opening_source != "physical" or closing_source != "physical":
        return "provisional"
    if flags.intersection({"legacy_sales_missing_consumption", "zero_purchase_price", "legacy_purchase_timestamps"}):
        return "provisional"
    return "measured"


def apply_sale_snapshot(theoretical, sale, sign, stockable_ids):
    """Apply one sale/return/delete event using only its stored item snapshots."""
    legacy = 0
    for item in sale.get("items") or []:
        if not isinstance(item, dict):
            continue
        product_id = item.get("product_id")
        quantity = _finite(item.get("quantity"))
        if product_id in stockable_ids and quantity:
            theoretical[product_id] += sign * quantity
        if item.get("recipe_id") and "recipe_consumption" not in item:
            legacy += 1
        for consumption in item.get("recipe_consumption") or []:
            pid = consumption.get("product_id")
            qty = _finite(consumption.get("quantity"))
            if pid and qty:
                theoretical[pid] += sign * qty
    return legacy


def purchase_events(purchase):
    """Yield signed stock events; legacy documents use their persisted timestamps."""
    events = purchase.get("stock_events")
    if events:
        for event in events:
            if event.get("type") in ("confirmed", "reversed") and event.get("at"):
                yield (1 if event["type"] == "confirmed" else -1, _iso(event["at"]), "event_log")
        return
    if purchase.get("stock_status") == "confirmed" or purchase.get("reopen_count"):
        at = _iso(purchase.get("stock_confirmed_at") or purchase.get("created_at"))
        if at:
            yield 1, at, "legacy_timestamp" if not purchase.get("stock_confirmed_at") else "timestamp"
    if purchase.get("stock_reversed_at") or purchase.get("reopen_count"):
        at = _iso(purchase.get("stock_reversed_at") or purchase.get("updated_at"))
        if at:
            yield -1, at, "legacy_timestamp" if not purchase.get("stock_reversed_at") else "timestamp"


def _group_snapshots(snapshot_docs):
    groups = {}
    for doc in snapshot_docs:
        key = (doc.get("session_id"), doc.get("source"))
        group = groups.setdefault(key, {
            "session_id": doc.get("session_id"), "source": doc.get("source"),
            "session_type": doc.get("session_type", "manual"),
            "counted_at": _iso(doc.get("counted_at")), "items": {}, "snapshot_ids": [],
        })
        group["items"][doc.get("product_id")] = doc
        group["snapshot_ids"].append(doc.get("id"))
        group["counted_at"] = max(group["counted_at"], _iso(doc.get("counted_at")))
    return [g for g in groups.values() if g["session_id"] and g["counted_at"]]


def select_boundary_groups(groups, period_start, period_end, now):
    """Select shared session-level boundaries so every row uses the same window.

    A past period never acquires fabricated current stock. For an open period the
    caller may append a freshly captured system group before calling this helper.
    """
    start_iso, end_iso, now_iso = _iso(period_start), _iso(period_end), _iso(now)
    eligible = [g for g in groups if g["counted_at"] <= now_iso]
    before = [g for g in eligible if g["counted_at"] <= start_iso]
    if before:
        opening = max(before, key=lambda g: (g["counted_at"], g["source"] == "physical"))
    else:
        after = [g for g in eligible if start_iso < g["counted_at"] <= min(end_iso, now_iso)]
        opening = min(after, key=lambda g: (g["counted_at"], g["source"] != "physical")) if after else None
    if not opening:
        return None, None
    closings = []
    for group in eligible:
        same_session_upgrade = (
            group["session_id"] == opening["session_id"]
            and opening["source"] == "system" and group["source"] == "physical"
            and group["counted_at"] >= opening["counted_at"]
        )
        later_session = group["session_id"] != opening["session_id"] and group["counted_at"] > opening["counted_at"]
        if group["counted_at"] > min(end_iso, now_iso):
            continue
        if same_session_upgrade or later_session:
            closings.append(group)
    closing = max(closings, key=lambda g: (g["counted_at"], g["source"] == "physical")) if closings else None
    return opening, closing


def canonical_input_hash(manifest):
    payload = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def ensure_cost_control_indexes(db):
    await db.inventory_stock_snapshots.create_index([("id", 1)], unique=True, name="p650_snapshot_id")
    await db.inventory_stock_snapshots.create_index(
        [("session_id", 1), ("product_id", 1), ("source", 1)],
        unique=True, name="p650_snapshot_session_product_source",
    )
    await db.inventory_stock_snapshots.create_index(
        [("product_id", 1), ("counted_at", -1)], name="p650_snapshot_product_time",
    )
    await db.inventory_stock_snapshots.create_index(
        [("session_id", 1), ("source", 1), ("counted_at", -1)], name="p650_snapshot_boundary",
    )
    await db.usage_variance_reports.create_index([("id", 1)], unique=True, name="p650_usage_report_id")
    await db.usage_variance_reports.create_index(
        [("period_type", 1), ("period_start", 1), ("period_end", 1)],
        unique=True, name="p650_usage_report_period",
    )
    await db.usage_variance_reports.create_index(
        [("created_at", -1)], name="p650_usage_report_created",
    )


async def get_cost_control_settings(db, session=None):
    stored = await db.settings.find_one({"id": "cost_control"}, session=session) or {}
    values = {**DEFAULT_SETTINGS, **{k: v for k, v in stored.items() if k in DEFAULT_SETTINGS}}
    return CostControlSettings(**values).model_dump()


async def _recipe_ingredient_ids(db, session=None):
    ids = set()
    cursor = db.recipes.find({}, {"_id": 0, "components.product_id": 1}, session=session)
    async for recipe in cursor:
        for component in recipe.get("components") or []:
            if component.get("product_id"):
                ids.add(component["product_id"])
    return ids


async def _tracked_product_ids(db, settings, session=None):
    explicit = set(settings.get("tracked_product_ids") or [])
    families = settings.get("tracked_family_ids") or []
    if families:
        cursor = db.products.find({"family_id": {"$in": families}}, {"_id": 0, "id": 1}, session=session)
        async for product in cursor:
            explicit.add(product["id"])
    return explicit


async def capture_system_snapshot_group(db, product_ids, admin, session=None):
    """Capture CURRENT stock only. This function is never called for a past close."""
    product_ids = sorted(set(product_ids))
    if not product_ids:
        return None
    products = await db.products.find({"id": {"$in": product_ids}}, {"_id": 0}, session=session).to_list(len(product_ids))
    if not products:
        return None
    now = _utc_now().isoformat()
    session_id = str(uuid.uuid4())
    main_warehouse = await db.warehouses.find_one({"is_main": True}, session=session)
    warehouse_id = (main_warehouse or {}).get("id", "")
    fallback_costs = {}
    cursor = db.recipes.find(
        {"components.product_id": {"$in": product_ids}}, {"_id": 0, "components": 1}, session=session,
    )
    async for recipe in cursor:
        for component in recipe.get("components") or []:
            pid = component.get("product_id")
            if pid not in fallback_costs:
                fallback_costs[pid] = _finite(component.get("unit_cost"))
    snapshots = []
    for product in products:
        quantity = _finite(product.get("quantity"))
        purchase_price = _finite(product.get("purchase_price"))
        unit_cost = purchase_price or fallback_costs.get(product["id"], 0)
        cost_source = "product_purchase_price" if purchase_price > 0 else ("recipe_fallback" if unit_cost > 0 else "zero")
        snapshots.append({
            "id": str(uuid.uuid4()), "session_id": session_id, "product_id": product["id"],
            "warehouse_id": warehouse_id, "session_type": "system_snapshot",
            "quantity": quantity, "unit_of_measure": product.get("unit_of_measure") or product.get("unit") or "",
            "unit_cost": unit_cost, "purchase_price": purchase_price,
            "cost_source": cost_source,
            "source": "system", "counted_at": now,
            "counted_by_id": admin.get("id", ""), "counted_by_name": admin.get("name", ""),
            "created_at": now,
        })
    await db.inventory_stock_snapshots.insert_many(snapshots, session=session)
    session_doc = {
        "id": session_id, "name": "لقطة نظامية للتقرير", "code": "",
        "family_filter": "all", "status": "completed", "session_type": "system_snapshot",
        "item_ids": [p["id"] for p in products],
        "started_at": now, "created_at": now, "completed_at": now,
        "applied_changes": False, "counted_items": {p["id"]: _finite(p.get("quantity")) for p in products},
        "count_timestamps": {"started_at": now, "last_saved_at": now, "completed_at": now},
        "created_by_id": admin.get("id", ""), "created_by_name": admin.get("name", ""),
        "approved_by_id": admin.get("id", ""), "approved_by_name": admin.get("name", ""),
        "approved_at": now, "system_snapshot_ids": [s["id"] for s in snapshots],
        "snapshot_ids": [], "version": 1,
    }
    await db.inventory_sessions.insert_one(session_doc, session=session)
    return {
        "session_id": session_id, "source": "system", "session_type": "system_snapshot",
        "counted_at": now, "items": {s["product_id"]: s for s in snapshots},
        "snapshot_ids": [s["id"] for s in snapshots],
    }


async def get_purchase_price_quality(db, session=None):
    """Zero is reported even when the recipe fallback supplies an effective cost."""
    ingredient_ids = await _recipe_ingredient_ids(db, session=session)
    settings = await get_cost_control_settings(db, session=session)
    ingredient_ids.update(await _tracked_product_ids(db, settings, session=session))
    if not ingredient_ids:
        return {"count": 0, "items": [], "checked_products": 0}
    products = await db.products.find(
        {"id": {"$in": sorted(ingredient_ids)}}, {"_id": 0}, session=session,
    ).to_list(len(ingredient_ids))
    product_map = {p["id"]: p for p in products}
    fallbacks = defaultdict(list)
    cursor = db.recipes.find({}, {"_id": 0, "id": 1, "name": 1, "components": 1}, session=session)
    async for recipe in cursor:
        for component in recipe.get("components") or []:
            if component.get("product_id") in ingredient_ids:
                fallbacks[component["product_id"]].append({
                    "recipe_id": recipe.get("id"), "recipe_name": recipe.get("name", ""),
                    "unit_cost": _finite(component.get("unit_cost")),
                })
    items = []
    for pid in sorted(ingredient_ids):
        product = product_map.get(pid)
        if not product:
            items.append({"product_id": pid, "product_name": pid, "issue": "missing_product", "effective_cost": 0})
            continue
        current = _finite(product.get("purchase_price"))
        if current > 0:
            continue
        recipe_fallback = max([f["unit_cost"] for f in fallbacks.get(pid, [])] or [0])
        items.append({
            "product_id": pid,
            "product_name": product.get("name_ar") or product.get("name_en") or product.get("name") or pid,
            "name": product.get("name") or product.get("name_en") or "",
            "unit_of_measure": product.get("unit_of_measure") or product.get("unit") or "",
            "purchase_price": current, "recipe_fallback_cost": recipe_fallback,
            "effective_cost": current if current > 0 else recipe_fallback,
            "cost_source": "product_purchase_price" if current > 0 else ("recipe_fallback" if recipe_fallback > 0 else "zero"),
            "used_in_recipes": fallbacks.get(pid, []), "issue": "zero_purchase_price",
        })
    return {"count": len(items), "items": items, "checked_products": len(product_map)}


async def build_usage_report(db, period_type, anchor_date, admin, session=None):
    settings = await get_cost_control_settings(db, session=session)
    now = _utc_now()
    try:
        period_start_dt, period_end_dt = resolve_period(
            period_type, anchor_date, settings["timezone"], now=now,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    period_start, period_end = _iso(period_start_dt), _iso(period_end_dt)
    now_iso = _iso(now)

    snapshot_docs = await db.inventory_stock_snapshots.find(
        {"counted_at": {"$lte": now_iso}}, {"_id": 0}, session=session,
    ).to_list(None)
    groups = _group_snapshots(snapshot_docs)
    opening, closing = select_boundary_groups(groups, period_start, period_end, now)
    tracked_ids = await _tracked_product_ids(db, settings, session=session)

    # Only an OPEN period may receive a fresh, clearly labelled system close.
    # A closed historical period remains incomplete when physical evidence is absent.
    if opening and not closing and period_end_dt > now:
        capture_ids = tracked_ids or set(opening["items"])
        captured = await capture_system_snapshot_group(db, capture_ids, admin, session=session)
        if captured:
            groups.append(captured)
            opening, closing = select_boundary_groups(groups, period_start, period_end, now)

    if opening:
        effective_start = opening["counted_at"]
    else:
        effective_start = period_start
    if closing:
        effective_end = closing["counted_at"]
    else:
        effective_end = min(period_end, now_iso)
    if effective_end < effective_start:
        effective_start, effective_end = period_start, min(period_end, now_iso)
        opening = closing = None

    if tracked_ids:
        scope_ids = set(tracked_ids)
    elif opening or closing:
        scope_ids = set((opening or {}).get("items") or {}) | set((closing or {}).get("items") or {})
    else:
        scope_ids = await _recipe_ingredient_ids(db, session=session)
    products = []
    if scope_ids:
        products = await db.products.find(
            {"id": {"$in": sorted(scope_ids)}}, {"_id": 0}, session=session,
        ).to_list(len(scope_ids))
    product_map = {p["id"]: p for p in products}
    stockable_ids = {p["id"] for p in products if not p.get("is_non_stockable")}

    sales = await db.sales.find({
        "$or": [
            {"created_at": {"$gte": effective_start, "$lt": effective_end}},
            {"returned_at": {"$gte": effective_start, "$lt": effective_end}},
        ],
    }, {"_id": 0}, session=session).to_list(None)
    deleted_audits = await db.audit_log.find({
        "action": "delete_sale",
        "$or": [
            {"created_at": {"$gte": effective_start, "$lt": effective_end}},
            {"snapshot.created_at": {"$gte": effective_start, "$lt": effective_end}},
        ],
    }, {"_id": 0}, session=session).to_list(None)

    theoretical = defaultdict(float)
    sales_total = 0.0
    legacy_lines = 0
    sale_refs = []

    def apply_sale(sale, ref):
        nonlocal sales_total, legacy_lines
        created_at = _iso(sale.get("created_at"))
        returned_at = _iso(sale.get("returned_at"))
        events = []
        if effective_start <= created_at < effective_end:
            events.append(1)
        if returned_at and effective_start <= returned_at < effective_end:
            events.append(-1)
        for sign in events:
            legacy_lines += apply_sale_snapshot(theoretical, sale, sign, stockable_ids)
            sales_total += sign * _finite(sale.get("total"))
        if events:
            sale_refs.append(ref)

    for sale in sales:
        apply_sale(sale, f"sale:{sale.get('id')}")
    for audit in deleted_audits:
        snapshot = audit.get("snapshot") or {}
        if not snapshot:
            continue
        created_at = _iso(snapshot.get("created_at"))
        deleted_at = _iso(audit.get("created_at"))
        events = []
        if effective_start <= created_at < effective_end:
            events.append(1)
        if effective_start <= deleted_at < effective_end:
            events.append(-1)
        for sign in events:
            legacy_lines += apply_sale_snapshot(theoretical, snapshot, sign, stockable_ids)
            sales_total += sign * _finite(snapshot.get("total"))
        if events:
            sale_refs.append(f"deleted_sale:{audit.get('id')}")

    purchases = await db.purchases.find({
        "created_at": {"$lt": effective_end},
        "$or": [
            {"created_at": {"$gte": effective_start, "$lt": effective_end}},
            {"stock_confirmed_at": {"$gte": effective_start, "$lt": effective_end}},
            {"stock_reversed_at": {"$gte": effective_start, "$lt": effective_end}},
            {"stock_events.at": {"$gte": effective_start, "$lt": effective_end}},
            {"reopen_count": {"$gt": 0}, "updated_at": {"$gte": effective_start, "$lt": effective_end}},
        ],
    }, {"_id": 0}, session=session).to_list(None)
    purchase_qty = defaultdict(float)
    purchase_value = defaultdict(float)
    purchase_refs = []
    global_flags = []
    for purchase in purchases:
        used = False
        for sign, event_at, source in purchase_events(purchase):
            if not (effective_start <= event_at < effective_end):
                continue
            if source == "legacy_timestamp" and "legacy_purchase_timestamps" not in global_flags:
                global_flags.append("legacy_purchase_timestamps")
            used = True
            for item in purchase.get("items") or []:
                pid = item.get("product_id")
                if not pid:
                    continue
                qty = _finite(item.get("quantity"))
                value = qty * _finite(item.get("unit_price"))
                purchase_qty[pid] += sign * qty
                purchase_value[pid] += sign * value
        if used:
            purchase_refs.append(purchase.get("id"))

    # Recorded waste is already part of actual stock consumption. It explains
    # the gap additively; it is never added to Food Cost a second time.
    waste_value = 0.0
    waste_refs = []
    waste_qty = defaultdict(float)
    waste_details = {}
    waste_docs = await db.waste_log.find(
        {"created_at": {"$gte": effective_start, "$lt": effective_end}}, {"_id": 0}, session=session,
    ).to_list(None)
    for waste in waste_docs:
        value = _finite(waste.get("total_cost"))
        waste_value += value
        waste_refs.append(waste.get("id"))
        pid = waste.get("product_id")
        if not pid:
            continue
        quantity = _finite(waste.get("quantity"))
        waste_qty[pid] += quantity
        detail = waste_details.setdefault(pid, {
            "product_id": pid, "product_name": waste.get("product_name") or pid,
            "name": "", "unit_of_measure": "", "waste_qty": 0.0,
            "waste_value": 0.0, "waste_ids": [], "entry_count": 0,
        })
        detail["waste_qty"] += quantity
        detail["waste_value"] += value
        detail["entry_count"] += 1
        if waste.get("id"):
            detail["waste_ids"].append(waste["id"])

    opening_items = (opening or {}).get("items") or {}
    closing_items = (closing or {}).get("items") or {}
    rows = []
    opening_value = closing_value = purchases_value_total = 0.0
    for pid in sorted(scope_ids):
        product = product_map.get(pid) or {}
        open_doc = opening_items.get(pid)
        close_doc = closing_items.get(pid)
        flags = []
        if not open_doc:
            flags.append("missing_opening_snapshot")
        if not close_doc:
            flags.append("missing_closing_snapshot")
        zero_price = any(
            doc and _finite(doc.get("purchase_price", doc.get("unit_cost"))) <= 0
            for doc in (open_doc, close_doc)
        ) or (product and _finite(product.get("purchase_price")) <= 0)
        if zero_price:
            flags.append("zero_purchase_price")
        if open_doc:
            opening_value += _finite(open_doc.get("quantity")) * _finite(open_doc.get("unit_cost"))
        if close_doc:
            closing_value += _finite(close_doc.get("quantity")) * _finite(close_doc.get("unit_cost"))
        purchases_value_total += purchase_value[pid]
        row = {
            "product_id": pid,
            "product_name": product.get("name_ar") or product.get("name_en") or product.get("name") or pid,
            "name": product.get("name") or product.get("name_en") or "",
            "unit_of_measure": (open_doc or close_doc or {}).get("unit_of_measure") or product.get("unit_of_measure") or product.get("unit") or "",
            "opening_qty": _q(open_doc.get("quantity")) if open_doc else None,
            "confirmed_purchases_qty": _q(purchase_qty[pid]),
            "closing_qty": _q(close_doc.get("quantity")) if close_doc else None,
            "theoretical_qty": _q(theoretical[pid]),
            "actual_qty": None, "gap_qty": None, "gap_pct": None,
            "gap_reason": "unclassified", "reason_note": "",
            "classified_by_id": "", "classified_by_name": "", "classified_at": None,
            "data_flags": flags,
            "opening_snapshot_id": (open_doc or {}).get("id"),
            "closing_snapshot_id": (close_doc or {}).get("id"),
            "opening_unit_cost": _money(open_doc.get("unit_cost")) if open_doc else None,
            "closing_unit_cost": _money(close_doc.get("unit_cost")) if close_doc else None,
            "purchases_value": _money(purchase_value[pid]),
            "waste_qty": _q(waste_qty[pid]),
            "waste_value": _money(waste_details.get(pid, {}).get("waste_value")),
            "waste_ids": sorted(waste_details.get(pid, {}).get("waste_ids") or []),
            "unexplained_gap_qty": None,
        }
        if open_doc and close_doc:
            calculated = calculate_usage_row(
                open_doc.get("quantity"), purchase_qty[pid], close_doc.get("quantity"), theoretical[pid],
            )
            for key in ("opening_qty", "confirmed_purchases_qty", "closing_qty", "theoretical_qty", "actual_qty", "gap_qty", "gap_pct"):
                row[key] = calculated[key]
            for flag in calculated["data_flags"]:
                if flag not in row["data_flags"]:
                    row["data_flags"].append(flag)
            gap_pct = row["gap_pct"]
            row["unexplained_gap_qty"] = _q(_finite(row["gap_qty"]) - waste_qty[pid])
            row["alert_level"] = (
                "critical" if gap_pct is not None and abs(gap_pct) >= settings["gap_critical_pct"]
                else "warning" if gap_pct is not None and abs(gap_pct) >= settings["gap_warning_pct"]
                else "normal"
            )
        else:
            row["alert_level"] = "incomplete"
        rows.append(row)

    if legacy_lines:
        global_flags.append("legacy_sales_missing_consumption")
    status = report_status(rows, (opening or {}).get("source"), (closing or {}).get("source"), global_flags)
    food_cost = calculate_food_cost(opening_value, purchases_value_total, closing_value, sales_total)
    if status == "incomplete":
        food_cost["actual_cost"] = None
        food_cost["percentage"] = None
        food_cost["data_flags"].append("missing_inventory_boundaries")
    food_cost["target_pct"] = settings["food_cost_target_pct"]
    food_cost["target_exceeded"] = (
        food_cost["percentage"] is not None and food_cost["percentage"] > settings["food_cost_target_pct"]
    )

    row_map = {row["product_id"]: row for row in rows}
    waste_by_product = []
    for pid, detail in waste_details.items():
        row = row_map.get(pid) or {}
        product = product_map.get(pid) or {}
        waste_by_product.append({
            **detail,
            "product_name": row.get("product_name") or product.get("name_ar") or detail["product_name"],
            "name": row.get("name") or product.get("name") or product.get("name_en") or "",
            "unit_of_measure": row.get("unit_of_measure") or product.get("unit_of_measure") or product.get("unit") or "",
            "waste_qty": _q(detail["waste_qty"]), "waste_value": _money(detail["waste_value"]),
            "waste_ids": sorted(detail["waste_ids"]),
            "unexplained_gap_qty": row.get("unexplained_gap_qty"),
        })
    waste_by_product.sort(key=lambda row: (-row["waste_value"], row["product_name"]))
    waste_pct = waste_value / sales_total * 100 if sales_total > 0 else None

    opening_snapshot_ids = sorted((opening or {}).get("snapshot_ids") or [])
    closing_snapshot_ids = sorted((closing or {}).get("snapshot_ids") or [])
    manifest = {
        "period_type": period_type, "period_start": period_start, "period_end": period_end,
        "effective_start": effective_start, "effective_end": effective_end,
        "settings": settings, "opening_snapshot_ids": opening_snapshot_ids,
        "closing_snapshot_ids": closing_snapshot_ids, "sale_refs": sorted(sale_refs),
        "purchase_ids": sorted(filter(None, purchase_refs)), "waste_ids": sorted(filter(None, waste_refs)),
    }
    report = {
        "period_type": period_type, "period_start": period_start, "period_end": period_end,
        "effective_start": effective_start, "effective_end": effective_end,
        "anchor_date": anchor_date or now.astimezone(ZoneInfo(settings["timezone"])).date().isoformat(),
        "status": status, "settings_snapshot": settings,
        "opening_session_id": (opening or {}).get("session_id"),
        "closing_session_id": (closing or {}).get("session_id"),
        "opening_source": (opening or {}).get("source"),
        "closing_source": (closing or {}).get("source"),
        "opening_snapshot_ids": opening_snapshot_ids, "closing_snapshot_ids": closing_snapshot_ids,
        "purchase_ids": sorted(filter(None, purchase_refs)), "sale_refs": sorted(sale_refs),
        "waste_ids": sorted(filter(None, waste_refs)), "input_hash": canonical_input_hash(manifest),
        "rows": rows, "food_cost": food_cost, "data_flags": global_flags,
        "legacy_line_count": legacy_lines,
        "waste": {
            "value": _money(waste_value), "percentage": round(waste_pct, 2) if waste_pct is not None else None,
            "entry_count": len(waste_docs), "by_product": waste_by_product,
            "target_pct": settings["waste_target_pct"],
            "target_exceeded": waste_pct is not None and waste_pct > settings["waste_target_pct"],
            "gap_basis": "unexplained_gap_qty = gap_qty - recorded_waste_qty",
        },
        "summary": {
            "warning_count": sum(r["alert_level"] == "warning" for r in rows),
            "critical_count": sum(r["alert_level"] == "critical" for r in rows),
            "incomplete_count": sum(r["alert_level"] == "incomplete" for r in rows),
            "unclassified_count": sum(
                r["alert_level"] in ("warning", "critical") and r.get("gap_reason", "unclassified") == "unclassified"
                for r in rows
            ),
        },
    }
    return report


async def save_usage_report(db, calculated, admin, session=None):
    now = _utc_now().isoformat()
    selector = {
        "period_type": calculated["period_type"],
        "period_start": calculated["period_start"], "period_end": calculated["period_end"],
    }
    existing = await db.usage_variance_reports.find_one(selector, session=session)
    classifications = {}
    if existing:
        classifications = {r.get("product_id"): r for r in existing.get("rows") or []}
    for row in calculated["rows"]:
        previous = classifications.get(row["product_id"])
        if previous:
            for field in ("gap_reason", "reason_note", "classified_by_id", "classified_by_name", "classified_at"):
                row[field] = previous.get(field, row.get(field))
    calculated["summary"]["unclassified_count"] = sum(
        r["alert_level"] in ("warning", "critical") and r.get("gap_reason", "unclassified") == "unclassified"
        for r in calculated["rows"]
    )
    report_id = (existing or {}).get("id") or str(uuid.uuid4())
    calculated.update({
        "id": report_id, "created_at": (existing or {}).get("created_at") or now,
        "created_by_id": (existing or {}).get("created_by_id") or admin.get("id", ""),
        "created_by_name": (existing or {}).get("created_by_name") or admin.get("name", ""),
        "updated_at": now, "updated_by_id": admin.get("id", ""),
        "updated_by_name": admin.get("name", ""), "version": int((existing or {}).get("version", 0) or 0) + 1,
    })
    await db.usage_variance_reports.update_one(selector, {"$set": calculated}, upsert=True, session=session)

    if calculated["status"] != "incomplete":
        for row in calculated["rows"]:
            if row.get("alert_level") not in ("warning", "critical"):
                continue
            reference_id = f"cost_gap:{report_id}:{row['product_id']}"
            if await db.notifications.find_one({"reference_id": reference_id}, {"_id": 1}, session=session):
                continue
            message = (
                f"فجوة {row['gap_qty']:+.4f} {row.get('unit_of_measure') or ''} "
                f"({row['gap_pct']:+.2f}%) في «{row['product_name']}». "
                "الاستهلاك الفعلي − النظري؛ صنّف السبب من شاشة ضبط التكاليف."
            )
            await db.notifications.insert_one({
                "id": str(uuid.uuid4()), "kind": "cost_gap", "type": "warning",
                "title": f"فجوة مخزون: {row['product_name']}", "message": message,
                "user_id": None, "read": False, "is_read": False,
                "reference_id": reference_id, "report_id": report_id,
                "product_id": row["product_id"], "gap_pct": row["gap_pct"],
                "alert_level": row["alert_level"], "link": "/cost-control",
                "created_by": admin.get("name", ""), "created_at": now,
            }, session=session)
        food_cost = calculated["food_cost"]
        if food_cost.get("target_exceeded"):
            reference_id = f"food_cost:{report_id}"
            if not await db.notifications.find_one({"reference_id": reference_id}, {"_id": 1}, session=session):
                await db.notifications.insert_one({
                    "id": str(uuid.uuid4()), "kind": "food_cost", "type": "warning",
                    "title": "Food Cost تجاوز الهدف",
                    "message": f"Food Cost الفعلي {food_cost['percentage']:.2f}% مقابل هدف {food_cost['target_pct']:.2f}%.",
                    "user_id": None, "read": False, "is_read": False,
                    "reference_id": reference_id, "report_id": report_id,
                    "link": "/cost-control", "created_by": admin.get("name", ""), "created_at": now,
                }, session=session)
    await db.audit_log.insert_one({
        "id": str(uuid.uuid4()), "action": "cost_control_report_generated",
        "entity_type": "usage_variance_report", "entity_id": report_id,
        "entity_ref": f"{period_label(calculated['period_type'])} {calculated['anchor_date']}",
        "performed_by_id": admin.get("id", ""), "performed_by": admin.get("name", ""),
        "input_hash": calculated["input_hash"], "status": calculated["status"],
        "version": calculated["version"], "created_at": now,
    }, session=session)
    calculated.pop("_id", None)
    return calculated


def period_label(period_type):
    return {"daily": "يومي", "weekly": "أسبوعي", "monthly": "شهري"}.get(period_type, period_type)
