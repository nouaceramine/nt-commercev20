"""
Installment Sales Routes
GET  /installments              — list all installment payments (with filters)
GET  /installments/summary      — dashboard stats
GET  /installments/sale/{id}    — get plan for a specific sale
POST /installments/{id}/pay     — mark an installment as paid
"""
from fastapi import APIRouter, HTTPException, Depends, Query
from typing import Optional
from datetime import datetime, timezone
import math
import uuid

from utils.sale_sanitize import sanitize_installment_numbers  # P577


def create_installments_routes(db, get_current_user, require_tenant) -> APIRouter:
    router = APIRouter(prefix="/installments", tags=["installments"])

    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    # ── Summary ──
    @router.get("/summary")
    async def get_summary(user: dict = Depends(require_tenant)):
        today = datetime.now(timezone.utc).date().isoformat()
        all_inst = await db.installment_payments.find({}, {"_id": 0}).to_list(length=10000)
        all_inst = [sanitize_installment_numbers(i) for i in all_inst]  # P577
        total_owed       = sum(i["amount"] for i in all_inst if i["status"] != "paid")
        total_collected  = sum(i["amount"] for i in all_inst if i["status"] == "paid")
        overdue_count    = sum(1 for i in all_inst if i["status"] == "overdue" or (i["status"] == "pending" and i.get("due_date", "") < today))
        pending_count    = sum(1 for i in all_inst if i["status"] == "pending")
        paid_count       = sum(1 for i in all_inst if i["status"] == "paid")
        interest_earned  = sum(i.get("interest_share", 0) for i in all_inst if i["status"] == "paid")
        return {
            "total_owed": round(total_owed, 2),
            "total_collected": round(total_collected, 2),
            "overdue_count": overdue_count,
            "pending_count": pending_count,
            "paid_count": paid_count,
            "interest_earned": round(interest_earned, 2),
        }

    # ── List all installments ──
    @router.get("")
    async def list_installments(
        status: Optional[str] = Query(None),
        customer_id: Optional[str] = Query(None),
        user: dict = Depends(require_tenant),
    ):
        query = {}
        if status:
            today = datetime.now(timezone.utc).date().isoformat()
            if status == "overdue":
                query = {"status": {"$in": ["pending", "overdue"]}, "due_date": {"$lt": today}}
            else:
                query["status"] = status
        if customer_id:
            query["customer_id"] = customer_id

        items = await db.installment_payments.find(query, {"_id": 0}).sort("due_date", 1).to_list(length=10000)
        items = [sanitize_installment_numbers(i) for i in items]  # P577

        today = datetime.now(timezone.utc).date().isoformat()
        for item in items:
            if item["status"] == "pending" and item.get("due_date", "") < today:
                item["status"] = "overdue"
                await db.installment_payments.update_one({"id": item["id"]}, {"$set": {"status": "overdue"}})

        return items

    # ── Get installments for a sale ──
    @router.get("/sale/{sale_id}")
    async def get_sale_installments(sale_id: str, user: dict = Depends(require_tenant)):
        items = await db.installment_payments.find(
            {"sale_id": sale_id}, {"_id": 0}
        ).sort("installment_number", 1).to_list(length=100)
        items = [sanitize_installment_numbers(i) for i in items]  # P577
        return items

    # ── Pay an installment ──
    class _AlreadyPaid(Exception):
        pass

    async def _pay_once(installment_id: str, data: dict, user: dict):
        inst = await db.installment_payments.find_one({"id": installment_id}, {"_id": 0})
        if not inst:
            raise HTTPException(status_code=404, detail="Installment not found")

        # P577-003: a legacy-poisoned row (NaN amount) must never cross the
        # money rails — it used to $inc nan straight into the cash box
        def _bad_number(v):
            if v is None:
                return False
            try:
                return not math.isfinite(float(v))
            except (TypeError, ValueError):
                return True
        if any(_bad_number(inst.get(k))
               for k in ("amount", "principal_share", "interest_share")):
            raise HTTPException(status_code=400,
                                detail="قسط موروث بقيمة غير صالحة — راجع الإدارة")

        now = _now()
        payment_method = data.get("payment_method", "cash")
        paid_amount = inst["amount"]
        # p494c: the box receives the FULL amount, but the customer mirror and
        # the sale's remaining/debt move by the PRINCIPAL share only — the
        # interest share is revenue (Cr 761), not receivable. Legacy rows
        # without principal_share fall back to amount minus interest_share.
        principal = inst.get("principal_share")
        if principal is None:
            principal = round(inst["amount"] - (inst.get("interest_share") or 0), 2)
        interest = round(paid_amount - principal, 2)

        # p204: atomic — installment + cash box + customer + sale + outbox
        # event commit or abort together (replica set, pattern p195)
        from config.database import client as _client, main_db as _main_db
        from services.outbox import outbox_write
        async with await _client.start_session() as _tx:
            async with _tx.start_transaction():
                # p494c: the destination must be a REAL cash box — a free-text
                # method used to write a phantom ledger row into thin air
                if payment_method and payment_method not in ["credit", "none"]:
                    _box = await db.cash_boxes.find_one(
                        {"id": payment_method}, session=_tx)
                    if not _box:
                        raise HTTPException(
                            status_code=400,
                            detail="صندوق غير موجود — اختر صندوقاً من الصناديق المتوفرة")
                # P577-003: the parent sale must be alive and not returned —
                # paying into a returned/deleted sale booked money against
                # reversed or vanished goods (orphan rows stayed payable)
                _parent = await db.sales.find_one(
                    {"id": inst["sale_id"]},
                    {"_id": 0, "status": 1, "remaining": 1, "paid_amount": 1},
                    session=_tx)
                if not _parent:
                    raise HTTPException(status_code=404,
                                        detail="الفاتورة المرتبطة غير موجودة")
                if _parent.get("status") == "returned":
                    raise HTTPException(status_code=409,
                                        detail="الفاتورة مُرجعة — لا تُسدَّد أقساطها")
                # P594-006: a poisoned PARENT sale (legacy TEXT/NaN remaining
                # or paid_amount) took the money, then max(0, nan)=0 ERASED
                # the whole debt to "paid" — and TEXT raised a bare 500 in
                # the $inc. Fail closed before the claim.
                for _f in ("remaining", "paid_amount"):
                    _v = _parent.get(_f)
                    if (not isinstance(_v, (int, float)) or isinstance(_v, bool)
                            or not math.isfinite(_v)):
                        raise HTTPException(
                            status_code=409,
                            detail="الفاتورة المرتبطة بقيم مالية تالفة موروثة — راجع الدعم لإصلاح البيانات")
                # p494c: atomic claim — the old check-then-act let two
                # concurrent pays both pass and double-credit the box
                claimed = await db.installment_payments.find_one_and_update(
                    {"id": installment_id, "status": {"$ne": "paid"}},
                    {"$set": {"status": "paid", "paid_date": now, "paid_by": user.get("name", "")}},
                    session=_tx,
                )
                if claimed is None:
                    raise _AlreadyPaid()

                if payment_method and payment_method not in ["credit", "none"]:
                    await db.cash_boxes.update_one(
                        {"id": payment_method},
                        {"$inc": {"balance": paid_amount}, "$set": {"updated_at": now}},
                        session=_tx,
                    )
                    await db.transactions.insert_one({
                        "id": str(uuid.uuid4()), "cash_box_id": payment_method,
                        "type": "income", "amount": paid_amount,
                        "description": f"قسط #{inst['installment_number']} - {inst.get('customer_name', '')}",
                        "reference_type": "installment", "reference_id": installment_id,
                        "created_at": now, "created_by": user.get("name", ""),
                    }, session=_tx)
                    # p204: outbox → auto journal entry
                    # (Dr box full / Cr 411 principal / Cr 761 interest)
                    await outbox_write(
                        _main_db, "installment.paid",
                        {
                            "payment_id": installment_id,
                            "installment_number": inst.get("installment_number"),
                            "sale_id": inst.get("sale_id"),
                            "invoice_number": inst.get("invoice_number", ""),
                            "customer_name": inst.get("customer_name", ""),
                            "amount": paid_amount,
                            "principal_share": principal,
                            "interest_share": interest,
                            "payment_method": payment_method,
                        },
                        tenant_id=user.get("tenant_id") or "platform",
                        source="installments_routes",
                        session=_tx,
                    )

                if inst.get("customer_id"):
                    await db.customers.update_one(
                        {"id": inst["customer_id"]},
                        {"$inc": {"balance": -principal}},
                        session=_tx,
                    )

                await db.sales.update_one(
                    {"id": inst["sale_id"]},
                    {"$inc": {"paid_amount": paid_amount, "remaining": -principal}},
                    session=_tx,
                )
                sale = await db.sales.find_one({"id": inst["sale_id"]}, {"_id": 0, "remaining": 1, "paid_amount": 1, "total": 1}, session=_tx)
                if sale:
                    # p494c: round float dust — 1.4e-14 of accumulated
                    # principal arithmetic kept a fully paid plan "partial"
                    new_remaining = round(max(0, sale.get("remaining", 0)), 2)
                    new_status = "paid" if new_remaining <= 0 else "partial"
                    # p494c: keep debt_amount coherent too — a fully paid
                    # installment sale used to stay "in debt" for the FIFO
                    # allocator which reads max(remaining, debt_amount)
                    await db.sales.update_one({"id": inst["sale_id"]}, {"$set": {"remaining": new_remaining, "debt_amount": new_remaining, "status": new_status}}, session=_tx)

        return {"ok": True, "message": "تم تسجيل الدفع بنجاح"}

    @router.post("/{installment_id}/pay")
    async def pay_installment(
        installment_id: str,
        data: dict,
        user: dict = Depends(require_tenant),
    ):
        # p494c: retry transient transaction conflicts — a concurrent pay used
        # to surface as a bare 500 instead of a clean 400 "already paid"
        import asyncio as _asyncio
        from pymongo.errors import PyMongoError
        for _attempt in range(5):
            try:
                return await _pay_once(installment_id, data, user)
            except _AlreadyPaid:
                raise HTTPException(status_code=400, detail="Already paid")
            except PyMongoError as exc:
                if _attempt == 4 or not exc.has_error_label("TransientTransactionError"):
                    raise
                await _asyncio.sleep(0.2 * (_attempt + 1))

    # ── Get cash boxes (for pay dialog) ──
    @router.get("/cash-boxes")
    async def get_cash_boxes(user: dict = Depends(require_tenant)):
        boxes = await db.cash_boxes.find({}, {"_id": 0, "id": 1, "name": 1, "balance": 1}).to_list(length=100)
        return boxes

    return router
