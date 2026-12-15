"""Unified balances service (Phase D).

Single knowledge point for HOW customer/supplier debt mirrors are stored and
maintained. The authoritative customer debt is derived from sales.debt_amount;
customers.balance / customers.total_debt / suppliers.balance /
suppliers.total_purchases are stored mirrors kept in sync via the adjust_*
helpers below. All call sites were rewired here without changing any update
semantics (same $inc ops, same fields, same values).
"""
import math
from typing import Optional

from fastapi import HTTPException


async def customer_debt_aggregates(db, limit: int = 1000):
    """Per-customer open debt derived from sales (authoritative source)."""
    pipeline = [
        # p64: sales store open debt in `remaining` (legacy docs used `debt_amount`)
        # P594-004: legacy TEXT/NaN rows used to HIDE debt — a text remaining
        # WON the $max (BSON string > number) then $sum ignored it (probe: a
        # 700 debt showed 0), and a NaN row failed the $match entirely (an
        # 800 debt absent from summary AND export). Convert with
        # onError/onNull -> 0 INSIDE the $max so the finite legacy field
        # still counts, and clamp the group sum at the exit (poison -> 0,
        # surface alive — the P581 display doctrine).
        # P609-006: a RETURNED sale reversed every effect (mirror
        # decremented) — counting it again was a phantom debt that could be
        # COLLECTED (real cash, negative mirror, sale resurrected to "paid")
        {"$match": {"status": {"$ne": "returned"},
                    "$or": [{"remaining": {"$gt": 0}}, {"debt_amount": {"$gt": 0}},
                            {"remaining": {"$type": "string"}},
                            {"debt_amount": {"$type": "string"}}]}},
        {"$group": {"_id": "$customer_id",
                    "total_debt": {"$sum": {"$max": [
                        {"$convert": {"input": {"$ifNull": ["$remaining", 0]},
                                      "to": "double", "onError": 0, "onNull": 0}},
                        {"$convert": {"input": {"$ifNull": ["$debt_amount", 0]},
                                      "to": "double", "onError": 0, "onNull": 0}}]}},
                    "sales_count": {"$sum": 1}}},
    ]
    rows = await db.sales.aggregate(pipeline).to_list(limit)
    from utils.sale_sanitize import finite_or_zero as _fz
    for row in rows:
        row["total_debt"] = _fz(row.get("total_debt"))
    return rows


async def adjust_customer_mirror(db, customer_id: str, *,
                                 balance: Optional[float] = None,
                                 total_debt: Optional[float] = None,
                                 total_purchases: Optional[float] = None,
                                 session=None):
    """$inc the stored customer mirror fields. None = leave field untouched.

    P632-001: fail-closed chokepoint — the customer twin of P631-001. A legacy
    TEXT/NaN/bool mirror field aborted EVERY money path through here with a
    bare Mongo error (500): debt collection (both route shapes), virt-debt
    pay, sale additional payment, sale reassignment (proven on staging: 500 x5
    with zero effect). Worse, $inc on a stored NaN does NOT error — it
    committed the whole settlement (sale settled, cash collected, payment row
    written) while the mirror stayed NaN: silent corruption with a 200
    (probe-measured). Verify the targeted stored fields are numeric and finite
    BEFORE the write; poison -> 409 with a clear detail, the transaction
    aborts, nothing moves.
    """
    inc = {}
    if balance is not None:
        inc["balance"] = balance
    if total_debt is not None:
        inc["total_debt"] = total_debt
    if total_purchases is not None:
        inc["total_purchases"] = total_purchases
    if not inc:
        return
    for _delta in inc.values():
        try:
            _d = float(_delta)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=409,
                detail="قيمة تسوية غير صالحة على مرآة الزبون — أوقفنا العملية")
        if not math.isfinite(_d):
            raise HTTPException(
                status_code=409,
                detail="قيمة تسوية غير منتهية على مرآة الزبون — أوقفنا العملية")
    doc = await db.customers.find_one(
        {"id": customer_id}, {"_id": 0, **{k: 1 for k in inc}}, session=session)
    if doc is None:
        return  # preserve the legacy no-op on a missing customer
    for _field in inc:
        _stored = doc.get(_field)
        if _stored is None:
            continue  # $inc creates a missing field — sound
        if (isinstance(_stored, bool)
                or not isinstance(_stored, (int, float))
                or not math.isfinite(_stored)):
            raise HTTPException(
                status_code=409,
                detail="رصيد الزبون تالف (قيمة موروثة غير رقمية أو غير منتهية) — "
                       "أوقفنا العملية لمنع انتشار التلف؛ راجع الدعم لإصلاح البيانات")
    await db.customers.update_one({"id": customer_id}, {"$inc": inc}, session=session)


async def adjust_supplier_mirror(db, supplier_id: str, *,
                                 balance: Optional[float] = None,
                                 total_purchases: Optional[float] = None,
                                 session=None):
    """$inc the stored supplier mirror fields. None = leave field untouched.

    P631-001: fail-closed chokepoint. A legacy TEXT/NaN mirror field
    (production-observed: `$inc` on a text suppliers.balance) aborted EVERY
    money path with a bare Mongo error (500) — create/confirm/update/delta/
    reopen/delete all wedged on one poisoned document (proven on staging:
    500 x6 with zero effect). Verify the targeted stored fields are numeric
    and finite BEFORE the write; poison -> 409 with a clear detail, the
    invoice/box untouched.
    """
    inc = {}
    if balance is not None:
        inc["balance"] = balance
    if total_purchases is not None:
        inc["total_purchases"] = total_purchases
    if not inc:
        return
    for _delta in inc.values():
        try:
            _d = float(_delta)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=409,
                detail="قيمة تسوية غير صالحة على مرآة المورد — أوقفنا العملية")
        if not math.isfinite(_d):
            raise HTTPException(
                status_code=409,
                detail="قيمة تسوية غير منتهية على مرآة المورد — أوقفنا العملية")
    doc = await db.suppliers.find_one(
        {"id": supplier_id}, {"_id": 0, **{k: 1 for k in inc}}, session=session)
    if doc is None:
        return  # preserve the legacy no-op on a missing supplier
    for _field in inc:
        _stored = doc.get(_field)
        if _stored is None:
            continue  # $inc creates a missing field — sound
        if (isinstance(_stored, bool)
                or not isinstance(_stored, (int, float))
                or not math.isfinite(_stored)):
            raise HTTPException(
                status_code=409,
                detail="رصيد المورد تالف (قيمة موروثة غير رقمية أو غير منتهية) — "
                       "أوقفنا العملية لمنع انتشار التلف؛ راجع الدعم لإصلاح البيانات")
    await db.suppliers.update_one({"id": supplier_id}, {"$inc": inc}, session=session)


async def allocate_customer_payment(db, customer_id: str, amount: float, method: str = None, session=None):
    """p64: FIFO-allocate a customer debt payment across open sales.

    Sales may store open debt in `remaining` (current) or `debt_amount` (legacy);
    both are synced to the same value after allocation. Oldest sale first.
    Returns (applied_amount, sales_updated).
    """
    # P594-001: legacy-poisoned rows (TEXT/NaN/Inf remaining or debt_amount)
    # are INVISIBLE to the $gt-0 find below — Mongo comparison queries do not
    # match across BSON types and NaN is the smallest number (probe-measured).
    # The virt debt path used to collect REAL money with applied=0 (box and
    # mirror moved, a payment row committed) while the poisoned invoice
    # stayed open — double-collection risk; the customers path answered a
    # misleading "no debt" while the mirror said otherwise. Fail CLOSED
    # before any movement (p587-002 fail-closed doctrine).
    _poisoned = await db.sales.count_documents({
        "customer_id": customer_id,
        "status": {"$ne": "returned"},  # P609-006: dead rows block nothing
        "$or": [
            {"remaining": {"$in": [float("nan"), float("inf"), float("-inf")]}},
            {"debt_amount": {"$in": [float("nan"), float("inf"), float("-inf")]}},
            {"remaining": {"$type": "string"}},
            {"debt_amount": {"$type": "string"}},
            {"remaining": {"$type": "object"}},
            {"debt_amount": {"$type": "object"}},
            {"remaining": {"$type": "array"}},
            {"debt_amount": {"$type": "array"}},
        ]}, session=session)
    if _poisoned:
        raise HTTPException(
            status_code=409,
            detail="صف بيع تالف بقيمة غير صالحة (موروثة) — راجع الدعم لإصلاح البيانات")
    # P609-006: never settle a RETURNED sale — its remaining is a phantom
    # (the return already reversed it); the old finder resurrected returned
    # sales to "paid" while collecting real cash against them
    sales = await db.sales.find(
        {"customer_id": customer_id, "status": {"$ne": "returned"},
         "$or": [{"remaining": {"$gt": 0}}, {"debt_amount": {"$gt": 0}}]},
        session=session,
    ).sort("created_at", 1).to_list(100)
    remaining_payment = float(amount)
    sales_updated = []
    for sale in sales:
        if remaining_payment <= 0:
            break
        open_debt = max(float(sale.get("remaining") or 0), float(sale.get("debt_amount") or 0))
        if open_debt <= 0:
            continue
        applied = min(remaining_payment, open_debt)
        new_debt = round(open_debt - applied, 2)
        new_paid = float(sale.get("paid_amount", 0)) + applied
        _upd = {"$set": {
            "remaining": new_debt, "debt_amount": new_debt, "paid_amount": new_paid,
            "payment_status": "paid" if new_debt <= 0.01 else "partial",
            # p494: keep the canonical `status` in sync — the UI and the
            # return guard read `status`, not `payment_status`
            "status": "paid" if new_debt <= 0.01 else "partial",
        }}
        if method:  # p67: track which box this payment used
            from datetime import datetime as _dt, timezone as _tz
            _upd["$push"] = {"payments": {"amount": applied, "method": method, "at": _dt.now(_tz.utc).isoformat()}}
        await db.sales.update_one({"id": sale["id"]}, _upd, session=session)
        remaining_payment -= applied
        sales_updated.append({"sale_id": sale["id"], "payment_applied": applied, "remaining_debt": new_debt})
    return round(float(amount) - remaining_payment, 2), sales_updated


async def allocate_supplier_payment(db, supplier_id: str, amount: float, method: str = None, session=None):
    """p64: FIFO-allocate a supplier debt payment across open purchases (`remaining`).

    Oldest purchase first. Returns (applied_amount, purchases_updated).
    """
    # P609-004: the supplier half of the shared settlement service never
    # got the P594-001 guard — poisoned purchase rows (TEXT/NaN/Inf remaining
    # or paid_amount) are INVISIBLE to the $gt-0 find below, so the virt-debt
    # path moved REAL money (box + mirror committed, probe: -900 on a 900
    # balance with only 100 settled) while the poisoned row stayed open for
    # a second collection. Fail CLOSED before any movement.
    _poisoned = await db.purchases.count_documents({
        "supplier_id": supplier_id,
        "$or": [
            {"remaining": {"$in": [float("nan"), float("inf"), float("-inf")]}},
            {"paid_amount": {"$in": [float("nan"), float("inf"), float("-inf")]}},
            {"remaining": {"$type": "string"}},
            {"paid_amount": {"$type": "string"}},
            {"remaining": {"$type": "object"}},
            {"paid_amount": {"$type": "object"}},
            {"remaining": {"$type": "array"}},
            {"paid_amount": {"$type": "array"}},
        ]}, session=session)
    if _poisoned:
        raise HTTPException(
            status_code=409,
            detail="صف شراء تالف بقيمة غير صالحة (موروثة) — راجع الدعم لإصلاح البيانات")
    purchases = await db.purchases.find({"supplier_id": supplier_id, "remaining": {"$gt": 0}}, session=session).sort("created_at", 1).to_list(100)
    remaining_payment = float(amount)
    purchases_updated = []
    for purchase in purchases:
        if remaining_payment <= 0:
            break
        open_debt = float(purchase.get("remaining") or 0)
        if open_debt <= 0:
            continue
        applied = min(remaining_payment, open_debt)
        new_debt = round(open_debt - applied, 2)
        new_paid = float(purchase.get("paid_amount", 0)) + applied
        from datetime import datetime, timezone
        _upd = {"$set": {
            "paid_amount": new_paid, "remaining": new_debt,
            "status": "paid" if new_debt <= 0 else "partial",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }}
        if method:  # p67: track which box this payment used
            _upd["$push"] = {"payments": {"amount": applied, "method": method, "at": datetime.now(timezone.utc).isoformat()}}
        await db.purchases.update_one({"id": purchase["id"]}, _upd, session=session)
        remaining_payment -= applied
        purchases_updated.append({"purchase_id": purchase["id"], "paid": applied, "payment_applied": applied, "remaining_debt": new_debt})
    return round(float(amount) - remaining_payment, 2), purchases_updated
