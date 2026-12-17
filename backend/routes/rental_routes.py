"""
Rental Routes (p185 — المرحلة 2.2)
وحدة الكراء: أصول (سيارات/عقارات) + عقود + تمديد + إغلاق بغرامات التأخير + وديعة + دفعات مربوطة بالصناديق.
"""
from fastapi import APIRouter, HTTPException, Depends
from typing import Optional
from datetime import datetime, timezone, date
from pydantic import BaseModel
import asyncio
import math
import uuid

from pymongo.errors import PyMongoError


def _fnum(value, default=0.0):
    """p647: finite-safe numeric read for STORED values — legacy text and
    non-finite numbers (NaN/±inf) collapse to `default` (P635 doctrine)."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _is_transient(exc: Exception) -> bool:
    return isinstance(exc, PyMongoError) and exc.has_error_label(
        "TransientTransactionError")


def create_rental_routes(db, get_current_user, get_tenant_admin, require_tenant) -> APIRouter:
    from utils.permissions import create_permission_checker
    _require_permission = create_permission_checker(db, get_current_user)
    router = APIRouter(prefix="/rentals", tags=["rentals"])

    def _now():
        return datetime.now(timezone.utc).isoformat()

    def _rid(prefix):
        return f"{prefix}_{uuid.uuid4().hex[:10]}"

    def _parse_day(s: str) -> date:
        try:
            return date.fromisoformat((s or "")[:10])
        except Exception:
            raise HTTPException(status_code=400, detail=f"تاريخ غير صالح: {s}")

    def _periods(start: date, end: date, rate_type: str) -> int:
        days = (end - start).days
        if days < 0:
            raise HTTPException(status_code=400, detail="تاريخ النهاية قبل تاريخ البداية")
        if rate_type == "monthly":
            return max(1, math.ceil(max(days, 1) / 30))
        return max(1, days)

    async def _next_code():
        # p494d: atomic per-day counter (race-proof, seeds from legacy max) —
        # the old count_documents approach issued duplicate codes under
        # concurrency
        from services.code_generator import next_code
        today = datetime.now(timezone.utc).strftime("%Y%m%d")
        return await next_code(db, "rental_contracts", f"RNT-{today}-", 4, False)

    def _parse_day_safe(s):
        # p647-006: one malformed stored end_date used to blind the whole
        # contracts list (400 measured) and stats — tolerate it and keep the
        # stored status instead of raising through a READ surface
        try:
            return date.fromisoformat((s or "")[:10])
        except Exception:
            return None

    def _with_virtual_status(c: dict) -> dict:
        if c.get("status") == "active" and c.get("end_date"):
            day = _parse_day_safe(c["end_date"])
            if day and day < datetime.now(timezone.utc).date():
                c["status"] = "overdue"
        return c

    # ================= Assets =================

    class AssetCreate(BaseModel):
        type: str  # car | property
        name: str
        reference: Optional[str] = ""   # plate number / address
        daily_rate: float = 0
        monthly_rate: float = 0
        deposit_default: float = 0
        notes: Optional[str] = ""

    class AssetUpdate(BaseModel):
        name: Optional[str] = None
        reference: Optional[str] = None
        daily_rate: Optional[float] = None
        monthly_rate: Optional[float] = None
        deposit_default: Optional[float] = None
        status: Optional[str] = None   # available | maintenance
        notes: Optional[str] = None

    @router.get("/assets")
    async def list_assets(type: Optional[str] = None, status: Optional[str] = None,
                          user: dict = Depends(get_tenant_admin)):  # p647-007
        query = {}
        if type:
            query["type"] = type
        if status:
            query["status"] = status
        return await db.rental_assets.find(query, {"_id": 0}).sort("created_at", -1).to_list(5000)  # p647-011

    @router.post("/assets", status_code=201)
    async def create_asset(body: AssetCreate, admin: dict = Depends(get_tenant_admin)):
        if body.type not in ("car", "property"):
            raise HTTPException(status_code=400, detail="النوع يجب أن يكون car أو property")
        if not body.name.strip():
            raise HTTPException(status_code=400, detail="اسم الأصل مطلوب")
        # p494d: no negative rate/deposit may be stored
        # p647-014: NaN slips every ordering comparison and was STORED
        # (write-then-500 measured on the response)
        for _m in (body.daily_rate, body.monthly_rate, body.deposit_default):
            if not math.isfinite(_m):
                raise HTTPException(status_code=400,
                                    detail="قيمة مالية غير صالحة")
        if body.daily_rate < 0 or body.monthly_rate < 0 or body.deposit_default < 0:
            raise HTTPException(status_code=400, detail="الأسعار والوديعة لا يمكن أن تكون سالبة")
        if body.daily_rate <= 0 and body.monthly_rate <= 0:
            raise HTTPException(status_code=400, detail="حدد سعراً يومياً أو شهرياً على الأقل")
        now = _now()
        asset = {
            "id": _rid("ast"),
            "type": body.type,
            "name": body.name.strip(),
            "reference": body.reference or "",
            "daily_rate": float(body.daily_rate or 0),
            "monthly_rate": float(body.monthly_rate or 0),
            "deposit_default": float(body.deposit_default or 0),
            "status": "available",
            "notes": body.notes or "",
            "created_at": now,
            "updated_at": now,
        }
        await db.rental_assets.insert_one(dict(asset))
        asset.pop("_id", None)
        return asset

    @router.put("/assets/{asset_id}")
    async def update_asset(asset_id: str, body: AssetUpdate, admin: dict = Depends(get_tenant_admin)):
        asset = await db.rental_assets.find_one({"id": asset_id})
        if not asset:
            raise HTTPException(status_code=404, detail="الأصل غير موجود")
        updates = {k: v for k, v in body.model_dump().items() if v is not None}
        # p494d: same validation as create — no blank name, no negative money
        if "name" in updates and not str(updates["name"]).strip():
            raise HTTPException(status_code=400, detail="اسم الأصل مطلوب")
        if "name" in updates:
            updates["name"] = str(updates["name"]).strip()
        for money_key in ("daily_rate", "monthly_rate", "deposit_default"):
            # p647-014: NaN slips the <0 check and was stored
            if money_key in updates and not math.isfinite(float(updates[money_key])):
                raise HTTPException(status_code=400, detail="قيمة مالية غير صالحة")
            if money_key in updates and float(updates[money_key]) < 0:
                raise HTTPException(status_code=400, detail="الأسعار والوديعة لا يمكن أن تكون سالبة")
        if "status" in updates and updates["status"] not in ("available", "maintenance"):
            raise HTTPException(status_code=400, detail="الحالة اليدوية: available أو maintenance فقط")
        if asset.get("status") == "rented" and "status" in updates:
            raise HTTPException(status_code=400, detail="الأصل مؤجّر حالياً — أغلق العقد أولاً")
        updates["updated_at"] = _now()
        await db.rental_assets.update_one({"id": asset_id}, {"$set": updates})
        return {"success": True}

    @router.delete("/assets/{asset_id}")
    async def delete_asset(asset_id: str, admin: dict = Depends(get_tenant_admin)):
        asset = await db.rental_assets.find_one({"id": asset_id})
        if not asset:
            raise HTTPException(status_code=404, detail="الأصل غير موجود")
        if asset.get("status") == "rented":
            raise HTTPException(status_code=400, detail="لا يمكن حذف أصل مؤجّر")
        contracts = await db.rental_contracts.count_documents({"asset_id": asset_id})
        if contracts > 0:
            raise HTTPException(status_code=400, detail="للأصل عقود مسجلة — لا يمكن حذفه")
        await db.rental_assets.delete_one({"id": asset_id})
        return {"success": True}

    # ================= Contracts =================

    class ContractCreate(BaseModel):
        asset_id: str
        customer_id: Optional[str] = None
        customer_name: Optional[str] = ""
        start_date: str
        end_date: str
        rate_type: str = "daily"   # daily | monthly
        rate: Optional[float] = None
        deposit_amount: float = 0
        initial_payment: float = 0
        cash_box_id: Optional[str] = "cash"
        notes: Optional[str] = ""

    class ContractExtend(BaseModel):
        new_end_date: str

    class ContractPayment(BaseModel):
        amount: float
        cash_box_id: Optional[str] = "cash"
        notes: Optional[str] = ""

    class ContractClose(BaseModel):
        actual_return_date: Optional[str] = None
        deposit_action: str = "returned"   # returned | kept
        refund_cash_box_id: Optional[str] = "cash"
        notes: Optional[str] = ""

    async def _add_cash(cash_box_id: str, amount: float, category: str, reference_id: str,
                        description: str, user_name: str, session=None):
        box = await db.cash_boxes.find_one({"id": cash_box_id})
        if not box:
            raise HTTPException(status_code=404, detail="الصندوق غير موجود")
        # p647-013: parity with the bookings/P645-004 doctrine — store-wallet
        # (ecom) boxes are settlement surfaces, never rental tills (measured:
        # a payment landed in the ecom wallet, box +25)
        if box.get("type") == "ecom":
            raise HTTPException(status_code=400,
                                detail="صندوق غير صالح لحركات الكراء")
        await db.cash_boxes.update_one(
            {"id": cash_box_id},
            {"$inc": {"balance": amount}, "$set": {"updated_at": _now()}},
            session=session,
        )
        await db.transactions.insert_one({
            "id": str(uuid.uuid4()),
            "cash_box_id": cash_box_id,
            "type": "income" if amount >= 0 else "expense",
            "amount": abs(amount),
            "category": category,
            "reference_id": reference_id,
            "description": description,
            "created_at": _now(),
            "created_by": user_name,
        }, session=session)

    @router.get("/contracts")
    async def list_contracts(status: Optional[str] = None, asset_id: Optional[str] = None,
                             user: dict = Depends(get_tenant_admin)):  # p647-007
        query = {}
        if asset_id:
            query["asset_id"] = asset_id
        contracts = await db.rental_contracts.find(query, {"_id": 0}).sort("created_at", -1).to_list(5000)  # p647-011
        contracts = [_with_virtual_status(c) for c in contracts]
        if status:
            contracts = [c for c in contracts if c.get("status") == status]  # p647-006
        # p647-006: one stored non-finite number anywhere in a contract doc
        # (e.g. a NaN payment amount) used to blind the whole list via a
        # strict-JSON 500 on the response — clamp on output (p580-001)
        from utils.money import sanitize_finite_tree
        return [sanitize_finite_tree(c) for c in contracts]

    @router.post("/contracts", status_code=201)
    # p647-007: the module is hidden from cashiers in the UI yet they
    # could create a contract and move initial+deposit money (measured: 201,
    # box +150) — write parity with the admin-only assets CRUD
    async def create_contract(body: ContractCreate, user: dict = Depends(get_tenant_admin)):
        asset = await db.rental_assets.find_one({"id": body.asset_id})
        if not asset:
            raise HTTPException(status_code=404, detail="الأصل غير موجود")
        if asset.get("status") != "available":
            raise HTTPException(status_code=400, detail="الأصل غير متاح (مؤجّر أو في الصيانة)")
        if body.rate_type not in ("daily", "monthly"):
            raise HTTPException(status_code=400, detail="نوع التسعير: daily أو monthly")

        start = _parse_day(body.start_date)
        end = _parse_day(body.end_date)
        periods = _periods(start, end, body.rate_type)
        # p647-014: a NaN body rate is truthy and slips rate<=0 — it was
        # stored as a NaN expected_total AFTER the committed claim left the
        # asset "rented" (write-then-500 measured)
        rate = float(body.rate) if body.rate \
            else _fnum(asset.get(f"{body.rate_type}_rate"))
        if not math.isfinite(rate) or rate <= 0:
            raise HTTPException(status_code=400, detail="السعر غير محدد — حدده في العقد أو في الأصل")
        expected_total = round(rate * periods, 2)

        # p494d: a referenced customer must exist (no ghost debt at close)
        customer_name = body.customer_name or ""
        if body.customer_id:
            cust = await db.customers.find_one({"id": body.customer_id})
            if not cust:
                raise HTTPException(status_code=404, detail="الزبون غير موجود")
            customer_name = cust.get("name", customer_name)

        # p494d: money inputs validated before any write
        initial = round(float(body.initial_payment or 0), 2)
        deposit = round(float(body.deposit_amount or 0), 2)
        # p647-014: NaN is truthy and slips every ordering check below
        if not math.isfinite(initial) or not math.isfinite(deposit):
            raise HTTPException(status_code=400, detail="قيمة مالية غير صالحة")
        if initial < 0 or deposit < 0:
            raise HTTPException(status_code=400, detail="الدفعة والوديعة لا يمكن أن تكون سالبة")
        if initial > expected_total:
            raise HTTPException(status_code=400, detail="الدفعة الأولى تتجاوز إجمالي العقد")

        now = _now()
        contract = {
            "id": _rid("rnt"),
            "code": await _next_code(),
            "asset_id": asset["id"],
            "asset_name": asset.get("name", ""),  # p647-006: orphan asset doc
            "asset_type": asset.get("type", "other"),
            "asset_reference": asset.get("reference", ""),
            "customer_id": body.customer_id or None,
            "customer_name": customer_name or "زبون نقدي",
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "rate_type": body.rate_type,
            "rate": rate,
            "periods": periods,
            "expected_total": expected_total,
            "late_fee": 0.0,
            "total_due": expected_total,
            "paid_amount": 0.0,
            "deposit_amount": deposit,
            "deposit_status": "held" if deposit > 0 else "none",
            "payments": [],
            "status": "active",
            "notes": body.notes or "",
            "created_at": now,
            "updated_at": now,
            "created_by": user.get("name", ""),
        }

        if initial > 0:
            pay = {
                "id": _rid("pay"), "amount": initial, "kind": "rent",
                "cash_box_id": body.cash_box_id or "cash",
                "notes": "دفعة أولى", "created_at": now, "created_by": user.get("name", ""),
            }
            contract["payments"].append(pay)
            contract["paid_amount"] = initial

        # p206: atomic — contract + asset + initial payment + deposit + outbox
        # events commit or abort together (replica set, pattern p195/p202)
        # p494d: the asset is claimed atomically INSIDE the transaction (a
        # racing create finds the asset already "rented" → clean 400), and the
        # whole block retries on TransientTransactionError (no bare 500).
        from config.database import client as _client, main_db as _main_db
        from services.outbox import outbox_write
        _tid = user.get("tenant_id") or "platform"
        for _attempt in range(5):
            try:
                async with await _client.start_session() as _tx:
                    async with _tx.start_transaction():
                        claimed = await db.rental_assets.find_one_and_update(
                            {"id": asset["id"], "status": "available"},
                            {"$set": {"status": "rented", "updated_at": now}},
                            session=_tx,
                        )
                        if not claimed:
                            raise HTTPException(status_code=400, detail="الأصل غير متاح (مؤجّر أو في الصيانة)")
                        await db.rental_contracts.insert_one(dict(contract), session=_tx)
                        if initial > 0:
                            pay0 = contract["payments"][0]
                            await _add_cash(body.cash_box_id or "cash", initial, "rental_payment",
                                            contract["id"], f"دفعة أولى عقد كراء {contract['code']}", user.get("name", ""), session=_tx)
                            await outbox_write(
                                _main_db, "rental.payment_received",
                                {"payment_id": pay0["id"], "contract_id": contract["id"],
                                 "contract_code": contract["code"],
                                 "customer_name": contract.get("customer_name", ""),
                                 "amount": initial, "cash_box_id": body.cash_box_id or "cash"},
                                tenant_id=_tid, source="rental_routes", session=_tx,
                            )
                        if contract["deposit_amount"] > 0:
                            await _add_cash(body.cash_box_id or "cash", contract["deposit_amount"], "rental_deposit",
                                            contract["id"], f"وديعة عقد كراء {contract['code']}", user.get("name", ""), session=_tx)
                            # p206: held deposit is a liability (203), not revenue
                            await outbox_write(
                                _main_db, "rental.deposit_held",
                                {"payment_id": contract["id"] + "-deposit", "contract_id": contract["id"],
                                 "contract_code": contract["code"], "amount": contract["deposit_amount"],
                                 "cash_box_id": body.cash_box_id or "cash"},
                                tenant_id=_tid, source="rental_routes", session=_tx,
                            )
                break
            except PyMongoError as exc:
                if _attempt == 4 or not _is_transient(exc):
                    raise
                await asyncio.sleep(0.02 * (2 ** _attempt))
        contract.pop("_id", None)
        return contract

    @router.post("/contracts/{contract_id}/extend")
    async def extend_contract(contract_id: str, body: ContractExtend, user: dict = Depends(get_tenant_admin)):  # p647-007
        c = await db.rental_contracts.find_one({"id": contract_id})
        if not c:
            raise HTTPException(status_code=404, detail="العقد غير موجود")
        if c.get("status") != "active":
            raise HTTPException(status_code=400, detail="العقد مغلق")
        new_end = _parse_day(body.new_end_date)
        old_end = _parse_day(c["end_date"])
        if new_end <= old_end:
            raise HTTPException(status_code=400, detail="تاريخ التمديد يجب أن يكون بعد نهاية العقد الحالية")
        extra_periods = _periods(old_end, new_end, c.get("rate_type", "daily"))
        # p647-006: stored-poison numerics collapse to 0 instead of a bare
        # ValueError 500 (measured on a text rate)
        extra = round(extra_periods * _fnum(c.get("rate")), 2)
        new_expected = round(_fnum(c.get("expected_total")) + extra, 2)
        res = await db.rental_contracts.update_one(
            {"id": contract_id, "status": "active"},
            {"$set": {
                "end_date": new_end.isoformat(),
                "periods": c.get("periods", 0) + extra_periods,
                "expected_total": new_expected,
                "total_due": round(new_expected + _fnum(c.get("late_fee")), 2),  # p647-006
                "updated_at": _now(),
            }},
        )
        if res.matched_count == 0:
            raise HTTPException(status_code=400, detail="العقد مغلق")
        return {"success": True, "extra_periods": extra_periods, "extra_amount": extra, "expected_total": new_expected}

    @router.post("/contracts/{contract_id}/payment")
    async def contract_payment(contract_id: str, body: ContractPayment, user: dict = Depends(get_tenant_admin)):  # p647-007
        c = await db.rental_contracts.find_one({"id": contract_id})
        if not c:
            raise HTTPException(status_code=404, detail="العقد غير موجود")
        if c.get("status") != "active":
            raise HTTPException(status_code=400, detail="العقد مغلق")
        amount = round(float(body.amount or 0), 2)
        if amount <= 0:
            raise HTTPException(status_code=400, detail="المبلغ يجب أن يكون أكبر من صفر")
        pay = {
            "id": _rid("pay"), "amount": amount, "kind": "rent",
            "cash_box_id": body.cash_box_id or "cash",
            "notes": body.notes or "", "created_at": _now(), "created_by": user.get("name", ""),
        }
        # p202: atomic — contract payment + cash + outbox event commit or abort
        # together (replica set, same pattern as p195/p201)
        # p494d: the remaining-due bound is re-checked INSIDE the transaction
        # on a fresh read, and the block retries on TransientTransactionError —
        # a racing payment settles as a clean 400, never as an overpayment.
        from config.database import client as _client, main_db as _main_db
        from services.outbox import outbox_write
        for _attempt in range(5):
            try:
                async with await _client.start_session() as _tx:
                    async with _tx.start_transaction():
                        fresh = await db.rental_contracts.find_one(
                            {"id": contract_id}, session=_tx)
                        if not fresh:
                            raise HTTPException(status_code=404, detail="العقد غير موجود")
                        if fresh.get("status") != "active":
                            raise HTTPException(status_code=400, detail="العقد مغلق")
                        # p647-006: a legacy contract WITHOUT paid_amount
                        # used to die KeyError here (500 measured, tx aborted)
                        remaining = round(_fnum(fresh.get("total_due")) - _fnum(fresh.get("paid_amount")), 2)
                        if amount > remaining:
                            raise HTTPException(status_code=400, detail="الدفعة تتجاوز المتبقي من العقد")
                        await db.rental_contracts.update_one(
                            {"id": contract_id},
                            {"$push": {"payments": pay}, "$inc": {"paid_amount": amount}, "$set": {"updated_at": _now()}},
                            session=_tx,
                        )
                        await _add_cash(body.cash_box_id or "cash", amount, "rental_payment",
                                        contract_id, f"دفعة عقد كراء {c['code']}", user.get("name", ""), session=_tx)
                        # p202: outbox → auto journal entry (Dr box / Cr 701)
                        await outbox_write(
                            _main_db, "rental.payment_received",
                            {
                                "payment_id": pay["id"],
                                "contract_id": contract_id,
                                "contract_code": c["code"],
                                "customer_name": c.get("customer_name", ""),
                                "amount": amount,
                                "cash_box_id": body.cash_box_id or "cash",
                            },
                            tenant_id=user.get("tenant_id") or "platform",
                            source="rental_routes",
                            session=_tx,
                        )
                break
            except PyMongoError as exc:
                if _attempt == 4 or not _is_transient(exc):
                    raise
                await asyncio.sleep(0.02 * (2 ** _attempt))
        # p647-006: read back the COMMITTED value — the old response
        # indexed the pre-transaction doc (write-then-crash class on legacy
        # contracts)
        after = await db.rental_contracts.find_one(
            {"id": contract_id}, {"_id": 0, "paid_amount": 1})
        return {"success": True,
                "paid_amount": round(_fnum((after or {}).get("paid_amount")), 2)}

    @router.post("/contracts/{contract_id}/close")
    async def close_contract(contract_id: str, body: ContractClose, user: dict = Depends(get_tenant_admin)):  # p647-007
        c = await db.rental_contracts.find_one({"id": contract_id})
        if not c:
            raise HTTPException(status_code=404, detail="العقد غير موجود")
        if c.get("status") != "active":
            raise HTTPException(status_code=400, detail="العقد مغلق")
        ret = _parse_day(body.actual_return_date) if body.actual_return_date else datetime.now(timezone.utc).date()

        if body.deposit_action not in ("returned", "kept", "none"):
            raise HTTPException(status_code=400, detail="قرار الوديعة: returned أو kept")
        # p494d: a held deposit may never evaporate — "none" is only valid
        # when no deposit was collected
        deposit = float(c.get("deposit_amount") or 0)
        if body.deposit_action == "none" and deposit > 0 and c.get("deposit_status") == "held":
            raise HTTPException(status_code=400, detail="الوديعة محجوزة — قرر: returned أو kept")

        now = _now()
        # p647-005: compute BEFORE the claim — the old order claimed
        # "closing" first and THEN read stored values, so a poisoned
        # contract (text rate -> 500, malformed end_date -> 400 — both
        # measured) stayed stuck in "closing" forever (p494c claim class)
        end = _parse_day(c["end_date"])
        late_days = max(0, (ret - end).days)
        # p647-006: stored-poison numerics collapse to 0 instead of crashing
        daily_equiv = _fnum(c.get("rate")) if c.get("rate_type", "daily") == "daily" \
            else _fnum(c.get("rate")) / 30.0
        late_fee = round(late_days * daily_equiv, 2)
        total_due = round(_fnum(c.get("expected_total")) + late_fee, 2)
        paid = _fnum(c.get("paid_amount"))
        remaining = round(total_due - paid, 2)
        # p494d: atomic close claim — exactly one winner under concurrency
        # (pattern: daily-sessions close claim); losers get a clean 400.
        claimed = await db.rental_contracts.find_one_and_update(
            {"id": contract_id, "status": "active"},
            {"$set": {"status": "closing", "updated_at": now}},
            return_document=True,
        )
        if not claimed:
            raise HTTPException(status_code=400, detail="العقد مغلق")

        # p206: atomic close — deposit resolution + remainder debt + contract +
        # asset + outbox events commit or abort together (pattern p195)
        # p494d: retry on TransientTransactionError; any failure reverts the
        # claim so the contract returns to "active".
        from config.database import client as _client, main_db as _main_db
        from services.outbox import outbox_write
        _tid = user.get("tenant_id") or "platform"
        try:
            for _attempt in range(5):
                try:
                    async with await _client.start_session() as _tx:
                        async with _tx.start_transaction():
                            # deposit refund from the chosen box (allowed to drive it negative — أمانة مسترجعة)
                            if body.deposit_action == "returned" and deposit > 0 and c.get("deposit_status") == "held":
                                await _add_cash(body.refund_cash_box_id or "cash", -deposit, "rental_deposit_refund",
                                                contract_id, f"استرجاع وديعة عقد كراء {c['code']}", user.get("name", ""), session=_tx)
                                await outbox_write(
                                    _main_db, "rental.deposit_refunded",
                                    {"payment_id": contract_id + "-deposit-refund", "contract_id": contract_id,
                                     "contract_code": c["code"], "amount": deposit,
                                     "cash_box_id": body.refund_cash_box_id or "cash"},
                                    tenant_id=_tid, source="rental_routes", session=_tx,
                                )
                            # p206: kept deposit → forfeited, becomes rental revenue (203→701)
                            if body.deposit_action == "kept" and deposit > 0 and c.get("deposit_status") == "held":
                                await outbox_write(
                                    _main_db, "rental.deposit_kept",
                                    {"payment_id": contract_id + "-deposit-kept", "contract_id": contract_id,
                                     "contract_code": c["code"], "amount": deposit},
                                    tenant_id=_tid, source="rental_routes", session=_tx,
                                )

                            # unpaid remainder becomes a customer debt (mirror + journal 411/701)
                            if remaining > 0 and c.get("customer_id"):
                                # P632-002: through the guarded chokepoint —
                                # poisoned mirror => 409, the transaction and
                                # the close claim abort (probe: bare 500).
                                from services.balances import adjust_customer_mirror
                                await adjust_customer_mirror(
                                    db, c["customer_id"],
                                    balance=remaining, total_debt=remaining,
                                    session=_tx)
                                await outbox_write(
                                    _main_db, "rental.close_billed",
                                    {"payment_id": contract_id + "-close", "contract_id": contract_id,
                                     "contract_code": c["code"],
                                     "customer_name": c.get("customer_name", ""), "amount": remaining},
                                    tenant_id=_tid, source="rental_routes", session=_tx,
                                )

                            await db.rental_contracts.update_one(
                                {"id": contract_id},
                                {"$set": {
                                    "status": "closed",
                                    "closed_at": now,
                                    "actual_return_date": ret.isoformat(),
                                    "late_days": late_days,
                                    "late_fee": late_fee,
                                    "total_due": total_due,
                                    "remaining_at_close": remaining,
                                    "deposit_status": ("none" if deposit <= 0 else body.deposit_action),
                                    "close_notes": body.notes or "",
                                    "updated_at": now,
                                }},
                                session=_tx,
                            )
                            await db.rental_assets.update_one(
                                {"id": c["asset_id"]}, {"$set": {"status": "available", "updated_at": now}},
                                session=_tx,
                            )
                    break
                except PyMongoError as exc:
                    if _attempt == 4 or not _is_transient(exc):
                        raise
                    await asyncio.sleep(0.02 * (2 ** _attempt))
        except Exception:
            await db.rental_contracts.update_one(
                {"id": contract_id, "status": "closing"},
                {"$set": {"status": "active", "updated_at": _now()}},
            )
            raise
        return {
            "success": True,
            "late_days": late_days,
            "late_fee": late_fee,
            "total_due": total_due,
            "paid_amount": paid,
            "remaining": remaining,
        }

    # ================= Stats =================

    @router.get("/stats")
    async def rental_stats(user: dict = Depends(get_tenant_admin)):  # p647-007
        assets = await db.rental_assets.find({}, {"_id": 0, "status": 1, "type": 1}).to_list(5000)  # p647-011
        contracts = await db.rental_contracts.find({}, {"_id": 0}).to_list(5000)  # p647-011
        contracts = [_with_virtual_status(c) for c in contracts]
        active = [c for c in contracts if c.get("status") == "active"]  # p647-006
        overdue = [c for c in contracts if c.get("status") == "overdue"]  # p647-006
        month_start = datetime.now(timezone.utc).date().replace(day=1).isoformat()
        # p647-006: a payment WITHOUT amount (KeyError) or with a non-finite
        # amount (strict-JSON 500) used to blind the whole stats
        month_revenue = sum(
            _fnum(p.get("amount")) for c in contracts for p in c.get("payments", [])
            if p.get("created_at", "") >= month_start
        )
        return {
            "assets_total": len(assets),
            "assets_available": len([a for a in assets if a.get("status") == "available"]),
            "assets_rented": len([a for a in assets if a.get("status") == "rented"]),
            "assets_maintenance": len([a for a in assets if a.get("status") == "maintenance"]),
            "contracts_active": len(active),
            "contracts_overdue": len(overdue),
            "contracts_closed": len([c for c in contracts if c.get("status") == "closed"]),  # p647-006
            "month_revenue": round(month_revenue, 2),
        }

    return router
