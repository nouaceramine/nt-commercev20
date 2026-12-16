"""
Supplier Routes - Extracted from server.py
CRUD, advance payments, debt payment
"""
import math
import re
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from utils.money import sanitize_finite_tree  # p580-001


def create_suppliers_routes(db, get_current_user, get_tenant_admin, require_tenant) -> dict:
    from utils.permissions import create_permission_checker
    require_permission = create_permission_checker(db, get_current_user)
    router = APIRouter(prefix="/suppliers", tags=["suppliers"])

    class SupplierAdvancePayment(BaseModel):
        # p572-001: NaN/Inf bypassed `amount <= 0` (comparisons False) and the
        # $inc poisoned the CASH BOX balance itself to NaN (proven on staging:
        # safe=nan, advance_balance=nan) — the response then 500'd on strict
        # JSON AFTER the commit, and every later advance on that supplier
        # inherited the poison (nan + 100 = nan).
        # p601-006: no ceiling — 1e308 debited the box and inflated the
        # advance mirror (proven on staging: cash 100000 -> -1e308).
        amount: float = Field(allow_inf_nan=False, le=1e12)
        payment_method: str = "cash"
        notes: str = Field(default="", max_length=1000)  # p580-004

    @router.get("/paginated")
    async def get_suppliers_paginated(
        search: str | None = None, family_id: str | None = None,
        page: int = 1, page_size: int = 20,
        admin: dict = Depends(require_permission("suppliers.edit"))
    ):
        from utils.pagination import paginate
        query = {}
        if search:
            # p580-003: raw search crashed the driver on invalid regex ("[")
            esc = re.escape(search)
            query["$or"] = [{"name": {"$regex": esc, "$options": "i"}}, {"phone": {"$regex": esc, "$options": "i"}}, {"code": {"$regex": esc, "$options": "i"}}]
        if family_id:
            query["family_id"] = family_id
        result = await paginate(db.suppliers, query, page, page_size)
        result["items"] = sanitize_finite_tree(result.get("items") or [])  # p580-001

        # Batch fetch families
        fam_ids = list(set(s.get("family_id") for s in result["items"] if s.get("family_id") and not s.get("family_name")))
        fam_map = {}
        if fam_ids:
            fams = await db.supplier_families.find({"id": {"$in": fam_ids}}, {"_id": 0, "id": 1, "name": 1}).to_list(len(fam_ids))
            fam_map = {f["id"]: f.get("name", "") for f in fams}
        for s in result["items"]:
            if s.get("family_id") and not s.get("family_name"):
                s["family_name"] = fam_map.get(s["family_id"], "")
            for field in ["family_name", "family_id", "code"]:
                if not s.get(field):
                    s[field] = ""
        return result

    @router.get("/{supplier_id}")
    async def get_supplier(supplier_id: str, admin: dict = Depends(require_permission("suppliers.edit"))):
        s = await db.suppliers.find_one({"id": supplier_id}, {"_id": 0})
        if not s:
            raise HTTPException(status_code=404, detail="Supplier not found")
        s = sanitize_finite_tree(s)  # p580-001: legacy-poison read defense
        for field in ["family_name", "family_id"]:
            if not s.get(field):
                s[field] = ""
        return s

    # p552: edit whitelist. Mirror/financial fields (balance, advance_balance,
    # total_purchases), the derived family_name, and system fields are
    # server-owned — a raw dict PUT previously rewrote them directly with zero
    # financial movement (proven on staging: balance=999999 stuck).
    SUPPLIER_EDITABLE = {"name", "name_fr", "phone", "email", "address",
                         "notes", "family_id", "code", "rc"}

    @router.put("/{supplier_id}")
    async def update_supplier(supplier_id: str, updates: dict, admin: dict = Depends(require_permission("suppliers.edit"))):
        s = await db.suppliers.find_one({"id": supplier_id})
        if not s:
            raise HTTPException(status_code=404, detail="Supplier not found")
        update_data = {k: v for k, v in updates.items()
                       if v is not None and k in SUPPLIER_EDITABLE}
        # p580-004: the whitelist accepted 1MB strings (P577-009 class)
        _LIMITS = {"name_fr": 255, "phone": 40, "email": 120, "address": 500,
                   "notes": 1000, "code": 40, "rc": 60}
        for _k, _lim in _LIMITS.items():
            if _k in update_data and isinstance(update_data[_k], str) and len(update_data[_k]) > _lim:
                raise HTTPException(status_code=400, detail=f"الحقل {_k} أطول من الحد المسموح ({_lim})")
        if "name" in update_data:
            import re
            nm = re.sub(r"<[^>]+>", "", str(update_data["name"])).strip()
            if not nm:
                raise HTTPException(status_code=400, detail="اسم المورد مطلوب")
            update_data["name"] = nm[:255]
        if "family_id" in update_data:
            # p588-007: a dict/list family_id ({"$ne": ""}) matched an
            # arbitrary family and the DICT itself was stored as family_id.
            if not isinstance(update_data["family_id"], str):
                raise HTTPException(status_code=400, detail="معرّف عائلة الموردين غير صالح")
            if update_data["family_id"]:
                family = await db.supplier_families.find_one({"id": update_data["family_id"]}, {"_id": 0, "name": 1})
                if not family:
                    # p492: ghost family_id was silently accepted (family_name="") — reject it
                    raise HTTPException(status_code=404, detail="عائلة الموردين غير موجودة")
                update_data["family_name"] = family["name"]
            else:
                update_data["family_name"] = ""
        if update_data:
            await db.suppliers.update_one({"id": supplier_id}, {"$set": update_data})
        updated = await db.suppliers.find_one({"id": supplier_id}, {"_id": 0})
        return sanitize_finite_tree(updated)  # p580-001

    @router.post("/{supplier_id}/advance-payment")
    async def add_supplier_advance_payment(supplier_id: str, payment: SupplierAdvancePayment, user: dict = Depends(require_permission("suppliers.edit"))):
    # P631-007: the advance DEBITS a cash box — it ran on suppliers.view (a
    # READ permission), so a view-only seller moved real money (proven on
    # staging: 200, cash -75). p492 parity doctrine: money writes need edit.
        supplier = await db.suppliers.find_one({"id": supplier_id})
        if not supplier:
            raise HTTPException(status_code=404, detail="Supplier not found")
        # p580-002: a legacy-poisoned advance_balance (NaN) debited the cash
        # box, stored the row, then 500'd AFTER COMMIT (the reported
        # new_advance_balance was NaN). Fail closed BEFORE any mutation.
        _raw_adv = supplier.get("advance_balance")
        if _raw_adv is not None and (
                isinstance(_raw_adv, bool)
                or not isinstance(_raw_adv, (int, float))
                or not math.isfinite(_raw_adv)):
            # P631-002: a TEXT legacy advance_balance crashed the $inc with a
            # bare Mongo error AFTER the box was debited inside the retry loop
            # (500 — same production-observed class as the text balance, P628).
            raise HTTPException(status_code=409, detail="رصيد الدفعات المسبقة تالف (قيمة موروثة غير رقمية أو غير منتهية) — راجع الدعم لإصلاح البيانات")
        amount = round(float(payment.amount or 0), 2)
        if amount <= 0:
            raise HTTPException(status_code=400, detail="المبلغ يجب أن يكون أكبر من صفر")
        method = payment.payment_method or "cash"
        if not await db.cash_boxes.find_one({"id": method}):
            raise HTTPException(status_code=404, detail="الصندوق غير موجود")
        now = datetime.now(UTC).isoformat()
        advance_record = {"id": str(uuid.uuid4()), "supplier_id": supplier_id, "supplier_name": supplier["name"], "amount": amount, "payment_method": method, "notes": payment.notes, "user_id": user["id"], "user_name": user.get("name", ""), "created_at": now}
        # p203: the advance actually leaves the chosen cash box (it never did
        # before), and everything commits or aborts together (pattern p195)
        # p543: retry the transaction on transient write conflict — with 4
        # uvicorn workers, concurrent advances raced and the loser took a 500
        # (WriteConflict) so the advance was lost (proven on staging:
        # [500, 500, 200] of 3 concurrent writes, balance/box short by 2x).
        import asyncio as _asyncio

        from pymongo.errors import DuplicateKeyError as _DKE
        from pymongo.errors import PyMongoError as _PME

        from config.database import client as _client
        from config.database import main_db as _main_db
        from services.outbox import outbox_write
        for _attempt in range(5):
            try:
                async with await _client.start_session() as _tx:
                    async with _tx.start_transaction():
                        await db.cash_boxes.update_one({"id": method}, {"$inc": {"balance": -amount}, "$set": {"updated_at": now}}, session=_tx)
                        await db.transactions.insert_one({"id": str(uuid.uuid4()), "cash_box_id": method, "type": "expense", "amount": amount, "description": f"دفعة مسبقة للمورد - {supplier['name']}", "reference_type": "supplier_advance", "reference_id": advance_record["id"], "created_at": now, "created_by": user.get("name", "")}, session=_tx)
                        await db.suppliers.update_one({"id": supplier_id}, {"$inc": {"advance_balance": amount}, "$set": {"updated_at": now}}, session=_tx)
                        # fresh copy per attempt — insert_one mutates the doc with _id
                        await db.supplier_advance_payments.insert_one(
                            {k: v for k, v in advance_record.items() if k != "_id"}, session=_tx)
                        # p203: outbox → auto journal entry (Dr 402 / Cr box)
                        await outbox_write(
                            _main_db, "supplier.advance_paid",
                            {
                                "payment_id": advance_record["id"],
                                "supplier_id": supplier_id,
                                "supplier_name": supplier["name"],
                                "amount": amount,
                                "payment_method": method,
                            },
                            tenant_id=user.get("tenant_id") or "platform",
                            source="suppliers_core_routes",
                            session=_tx,
                        )
                break
            except (_DKE, _PME) as _exc:
                if _attempt == 4 or (
                    not isinstance(_exc, _DKE)
                    and not _exc.has_error_label("TransientTransactionError")
                ):
                    raise
                await _asyncio.sleep(0.02 * (2 ** _attempt))
        advance_record.pop("_id", None)
        return {"message": "Advance payment recorded", "new_advance_balance": round(float(supplier.get("advance_balance", 0)) + amount, 2)}

    @router.get("/{supplier_id}/advance-payments")
    async def get_supplier_advance_payments(supplier_id: str, user: dict = Depends(require_permission("suppliers.view"))):
        # P640-006: silent row loss beyond the cap (proven: 105 real -> 100).
        rows = await db.supplier_advance_payments.find({"supplier_id": supplier_id}, {"_id": 0}).sort("created_at", -1).to_list(500)
        return sanitize_finite_tree(rows)  # p580-001

    return router
