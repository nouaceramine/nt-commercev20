"""
Cash Box & Transactions Routes - Extracted from server.py
Cash box management, transfers, adjustments, transactions
"""
from fastapi import APIRouter, HTTPException, Depends
from typing import Optional
from datetime import datetime, timezone
from pydantic import BaseModel
import asyncio
import math
import uuid

from pymongo.errors import PyMongoError

# P641-007: money ceiling (P603-005/P624 doctrine — finite is not a cap) for
# the cash-box money surfaces the doctrine never reached.
_MONEY_CEILING = 1e12


def create_cashbox_routes(db, get_current_user, get_tenant_admin, require_tenant, init_cash_boxes) -> dict:
    from utils.permissions import create_permission_checker
    require_permission = create_permission_checker(db, get_current_user)
    router = APIRouter(tags=["cash-boxes"])

    @router.get("/cash-boxes")
    async def get_cash_boxes(admin: dict = Depends(require_permission("pos"))):
        from utils.money import sanitize_finite_tree as _sft
        await init_cash_boxes()
        # P641-010: P640-006 parity — CashManagementPage consumes the plain
        # list; 106 real boxes used to return 100 silently
        boxes = await db.cash_boxes.find({}, {"_id": 0}).to_list(500)
        return _sft(boxes)  # p587-007: one legacy NaN balance blinded the page

    # ============ p167: custom cash boxes linked to workers ============

    class CashBoxCreate(BaseModel):
        name: str
        name_fr: Optional[str] = ""
        assigned_user_id: Optional[str] = ""   # worker whose cash sales land here
        opening_balance: float = 0

    class CashBoxAssign(BaseModel):
        assigned_user_id: Optional[str] = ""

    def _validate_worker_ref(assigned_user_id: Optional[str]) -> str:
        return (assigned_user_id or "").strip()

    @router.post("/cash-boxes", status_code=201)
    async def create_cash_box(body: CashBoxCreate, admin: dict = Depends(get_tenant_admin)):
        """Create an extra cash box, optionally linked to a worker (مبيعاته النقدية تدخل صندوقه)."""
        name = (body.name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="اسم الصندوق مطلوب")
        # P641-008: P600-004 doctrine — a 100KB name used to be stored 201
        if len(name) > 200:
            raise HTTPException(status_code=400, detail="اسم الصندوق طويل جداً")
        if len(body.name_fr or "") > 200:
            raise HTTPException(status_code=400, detail="الاسم الفرنسي طويل جداً")
        opening = float(body.opening_balance or 0)
        # P641-007: ceiling — a finite 1e308 opening used to be stored
        if not math.isfinite(opening) or opening < 0 or opening > _MONEY_CEILING:
            raise HTTPException(status_code=400, detail="الرصيد الافتتاحي غير صالح")
        assigned_user_id = _validate_worker_ref(body.assigned_user_id)
        if assigned_user_id:
            if not await db.users.find_one({"id": assigned_user_id}, {"_id": 0, "id": 1}):
                raise HTTPException(status_code=404, detail="العامل غير موجود")
            existing = await db.cash_boxes.find_one({"assigned_user_id": assigned_user_id})
            if existing:
                raise HTTPException(status_code=400, detail=f"هذا العامل مرتبط مسبقاً بصندوق «{existing.get('name')}»")
        now = datetime.now(timezone.utc).isoformat()
        box = {
            "id": f"box_{uuid.uuid4().hex[:8]}",
            "name": name,
            "name_fr": (body.name_fr or name).strip(),
            "type": "cash",
            "custom": True,
            "assigned_user_id": assigned_user_id,
            "balance": opening,
            "created_at": now,
            "updated_at": now,
            "created_by": admin.get("name", ""),
        }
        await db.cash_boxes.insert_one(dict(box))
        box.pop("_id", None)
        return box

    @router.put("/cash-boxes/{box_id}/assign")
    async def assign_cash_box(box_id: str, body: CashBoxAssign, admin: dict = Depends(get_tenant_admin)):
        """Link/unlink a worker to a cash box."""
        box = await db.cash_boxes.find_one({"id": box_id})
        if not box:
            raise HTTPException(status_code=404, detail="صندوق غير موجود")
        assigned_user_id = _validate_worker_ref(body.assigned_user_id)
        if assigned_user_id:
            if not await db.users.find_one({"id": assigned_user_id}, {"_id": 0, "id": 1}):
                raise HTTPException(status_code=404, detail="العامل غير موجود")
            existing = await db.cash_boxes.find_one({"assigned_user_id": assigned_user_id, "id": {"$ne": box_id}})
            if existing:
                raise HTTPException(status_code=400, detail=f"هذا العامل مرتبط مسبقاً بصندوق «{existing.get('name')}»")
        await db.cash_boxes.update_one(
            {"id": box_id},
            {"$set": {"assigned_user_id": assigned_user_id, "updated_at": datetime.now(timezone.utc).isoformat()}},
        )
        return {"message": "تم تحديث ربط الصندوق"}

    @router.delete("/cash-boxes/{box_id}")
    async def delete_cash_box(box_id: str, admin: dict = Depends(get_tenant_admin)):
        """Delete a custom box only (built-ins are protected); balance must be zero."""
        # Atomic claim: concurrent deletes get exactly one winner, and a balance
        # changing between read/delete can no longer make the box disappear.
        deleted = await db.cash_boxes.find_one_and_delete(
            {"id": box_id, "custom": True, "balance": 0})
        if deleted:
            return {"success": True}
        box = await db.cash_boxes.find_one({"id": box_id}, {"_id": 0})
        if not box:
            raise HTTPException(status_code=404, detail="صندوق غير موجود")
        if not box.get("custom"):
            raise HTTPException(status_code=400, detail="لا يمكن حذف الصناديق الأساسية للنظام")
        raise HTTPException(status_code=400, detail="لا يمكن حذف صندوق فيه رصيد — حوّل الرصيد أولاً")

    class TransferBody(BaseModel):
        from_box: str
        to_box: str
        amount: float

    @router.post("/cash-boxes/transfer")
    async def transfer_between_boxes(body: TransferBody, admin: dict = Depends(require_permission("pos"))):
        from_box, to_box = (body.from_box or "").strip(), (body.to_box or "").strip()
        amount = float(body.amount or 0)
        # P641-007: ceiling — a 1e308 transfer from `personal` (no balance
        # claim on it) committed -1e308/+1e308 plus a 1e308 journal event
        if not math.isfinite(amount) or amount <= 0 or amount > _MONEY_CEILING:
            raise HTTPException(status_code=400, detail="Amount must be positive")
        if not from_box or not to_box or from_box == to_box:
            raise HTTPException(status_code=400, detail="صناديق التحويل غير صالحة")
        if not await db.cash_boxes.find_one({"id": from_box}, {"_id": 0, "id": 1}):
            raise HTTPException(status_code=404, detail="الصندوق المصدر غير موجود")
        if not await db.cash_boxes.find_one({"id": to_box}, {"_id": 0, "id": 1}):
            raise HTTPException(status_code=404, detail="الصندوق الوجهة غير موجود")
        now = datetime.now(timezone.utc).isoformat()
        transfer_id = str(uuid.uuid4())
        from config.database import client as _client, main_db as _main_db
        from services.outbox import outbox_write
        for _attempt in range(5):
            try:
                async with await _client.start_session() as _tx:
                    async with _tx.start_transaction():
                        # p180: personal may go negative; every other box is debited by
                        # an atomic balance-conditioned claim so concurrent transfers
                        # cannot overdraw it.
                        claim_filter = {"id": from_box}
                        if from_box != "personal":
                            claim_filter["balance"] = {"$gte": amount}
                        claimed = await db.cash_boxes.find_one_and_update(
                            claim_filter,
                            {"$inc": {"balance": -amount}, "$set": {"updated_at": now}},
                            session=_tx,
                        )
                        if not claimed:
                            raise HTTPException(status_code=400, detail="Insufficient balance")
                        credited = await db.cash_boxes.update_one(
                            {"id": to_box},
                            {"$inc": {"balance": amount}, "$set": {"updated_at": now}},
                            session=_tx,
                        )
                        if credited.matched_count != 1:
                            raise HTTPException(status_code=404, detail="الصندوق الوجهة غير موجود")
                        await db.transactions.insert_many([
                            {"id": str(uuid.uuid4()), "cash_box_id": from_box, "type": "expense", "amount": amount, "description": f"تحويل إلى {to_box}", "reference_type": "transfer", "reference_id": transfer_id, "created_at": now, "created_by": admin["name"]},
                            {"id": str(uuid.uuid4()), "cash_box_id": to_box, "type": "income", "amount": amount, "description": f"تحويل من {from_box}", "reference_type": "transfer", "reference_id": transfer_id, "created_at": now, "created_by": admin["name"]}
                        ], session=_tx)
                        # p567-003: the books must see physical cash movements —
                        # Dr destination box account / Cr source box account
                        await outbox_write(
                            _main_db, "cashbox.transfer",
                            {"transfer_id": transfer_id, "from_box": from_box,
                             "to_box": to_box, "amount": amount,
                             "created_by": admin.get("name", "")},
                            tenant_id=admin.get("tenant_id") or "platform",
                            source="cashbox_routes", session=_tx)
                break
            except PyMongoError as exc:
                if not exc.has_error_label("TransientTransactionError") or _attempt == 4:
                    raise
                await asyncio.sleep(0.15 * (_attempt + 1))
        return {"message": "Transfer completed successfully"}

    # ── p663/F14: إيداع صريح في الخزنة — نفس ذرّية التحويل العام لكن
    # الوجهة مقفلة على صندوق safe (لا خطأ وجهة ممكنًا)، مع وصف محاسبي واضح.
    class SafeDepositBody(BaseModel):
        from_box: str
        amount: float
        note: Optional[str] = None

    @router.post("/cash-boxes/deposit-safe")
    async def deposit_to_safe(body: SafeDepositBody, admin: dict = Depends(require_permission("pos"))):
        from_box = (body.from_box or "").strip()
        amount = float(body.amount or 0)
        if not math.isfinite(amount) or amount <= 0 or amount > _MONEY_CEILING:
            raise HTTPException(status_code=400, detail="المبلغ غير صالح")
        if not from_box or from_box == "safe":
            raise HTTPException(status_code=400, detail="صندوق المصدر غير صالح")
        if not await db.cash_boxes.find_one({"id": from_box}, {"_id": 0, "id": 1}):
            raise HTTPException(status_code=404, detail="الصندوق المصدر غير موجود")
        await init_cash_boxes()  # يضمن وجود الخزنة للمستأجرين القدماء
        note = (body.note or "").strip()[:300]
        desc_out = f"إيداع في الخزنة{f' — {note}' if note else ''}"
        desc_in = f"إيداع من {from_box}{f' — {note}' if note else ''}"
        now = datetime.now(timezone.utc).isoformat()
        deposit_id = str(uuid.uuid4())
        from config.database import client as _client, main_db as _main_db
        from services.outbox import outbox_write
        for _attempt in range(5):
            try:
                async with await _client.start_session() as _tx:
                    async with _tx.start_transaction():
                        claim_filter = {"id": from_box}
                        if from_box != "personal":
                            claim_filter["balance"] = {"$gte": amount}
                        claimed = await db.cash_boxes.find_one_and_update(
                            claim_filter,
                            {"$inc": {"balance": -amount}, "$set": {"updated_at": now}},
                            session=_tx,
                        )
                        if not claimed:
                            raise HTTPException(status_code=400, detail="الرصيد غير كافٍ")
                        credited = await db.cash_boxes.update_one(
                            {"id": "safe"},
                            {"$inc": {"balance": amount}, "$set": {"updated_at": now}},
                            session=_tx,
                        )
                        if credited.matched_count != 1:
                            raise HTTPException(status_code=404, detail="الخزنة غير موجودة")
                        await db.transactions.insert_many([
                            {"id": str(uuid.uuid4()), "cash_box_id": from_box,
                             "type": "expense", "amount": amount, "description": desc_out,
                             "reference_type": "safe_deposit", "reference_id": deposit_id,
                             "created_at": now, "created_by": admin["name"]},
                            {"id": str(uuid.uuid4()), "cash_box_id": "safe",
                             "type": "income", "amount": amount, "description": desc_in,
                             "reference_type": "safe_deposit", "reference_id": deposit_id,
                             "created_at": now, "created_by": admin["name"]},
                        ], session=_tx)
                        await outbox_write(
                            _main_db, "cashbox.transfer",
                            {"transfer_id": deposit_id, "from_box": from_box,
                             "to_box": "safe", "amount": amount, "kind": "safe_deposit",
                             "created_by": admin.get("name", "")},
                            tenant_id=admin.get("tenant_id") or "platform",
                            source="cashbox_routes", session=_tx)
                break
            except PyMongoError as exc:
                if not exc.has_error_label("TransientTransactionError") or _attempt == 4:
                    raise
                await asyncio.sleep(0.15 * (_attempt + 1))
        return {"message": "تم الإيداع في الخزنة", "deposit_id": deposit_id,
                "from_box": from_box, "to_box": "safe", "amount": amount}

    @router.put("/cash-boxes/{box_id}/adjust")
    async def adjust_cash_box(box_id: str, new_balance: float, reason: str = "تعديل يدوي", admin: dict = Depends(require_permission("pos"))):
        # P641-007: ceiling — adjust used to store a finite 1e308 outright
        if not math.isfinite(float(new_balance)) or abs(float(new_balance)) > _MONEY_CEILING:
            raise HTTPException(status_code=400, detail="الرصيد الجديد غير صالح")
        # p567-005: p180 restricted negative balances to `personal` (transfers
        # enforce it with a balance-conditioned claim) — adjust bypassed the
        # doctrine and could push ANY box negative.
        if float(new_balance) < 0 and box_id != "personal":
            raise HTTPException(status_code=400, detail="الرصيد لا يمكن أن يكون سالباً")
        if len(reason or "") > 300:
            raise HTTPException(status_code=400, detail="السبب طويل جداً")
        reason = (reason or "").strip() or "تعديل يدوي"
        now = datetime.now(timezone.utc).isoformat()
        adjustment_id = str(uuid.uuid4())
        from config.database import client as _client, main_db as _main_db
        from services.outbox import outbox_write
        # p575-002: the box read + difference computation move INSIDE the
        # transaction and the unit retries on transient conflicts — two
        # concurrent adjusts (4 uvicorn workers) used to WriteConflict into
        # a bare 500 for the loser, and the outbox difference was computed
        # from a stale pre-tx read (the P567-002 class on the adjust path).
        old_balance = None
        for _attempt in range(5):
            try:
                async with await _client.start_session() as _tx:
                    async with _tx.start_transaction():
                        box = await db.cash_boxes.find_one(
                            {"id": box_id}, {"_id": 0, "id": 1, "balance": 1}, session=_tx)
                        if not box:
                            raise HTTPException(status_code=404, detail="صندوق غير موجود")
                        old_balance = box.get("balance", 0)
                        # p587-007: a legacy NaN balance committed the new
                        # balance, stored a NaN ledger row and THEN 500'd the
                        # response (write-then-crash) — fail closed first
                        if not isinstance(old_balance, (int, float)) or not math.isfinite(old_balance):
                            raise HTTPException(status_code=409, detail="رصيد الصندوق تالف (قيمة غير منتهية موروثة) — راجع الدعم لإصلاح البيانات")
                        await db.cash_boxes.update_one(
                            {"id": box_id},
                            {"$set": {"balance": new_balance, "updated_at": now}},
                            session=_tx,
                        )
                        await db.transactions.insert_one(
                            {"id": str(uuid.uuid4()), "cash_box_id": box_id, "type": "adjustment",
                             "amount": abs(new_balance - old_balance),
                             "description": f"{reason} (من {old_balance} إلى {new_balance})",
                             "reference_type": "manual_adjustment", "reference_id": adjustment_id,
                             "created_at": now,
                             "created_by": admin["name"]},
                            session=_tx,
                        )
                        # p567-003: the books must see the correction — surplus
                        # goes to 759 (revenue), deficit to 659 (expense)
                        await outbox_write(
                            _main_db, "cashbox.adjusted",
                            {"adjustment_id": adjustment_id, "box_id": box_id,
                             "old_balance": float(old_balance or 0),
                             "new_balance": float(new_balance),
                             "difference": round(float(new_balance) - float(old_balance or 0), 2),
                             "reason": reason},
                            tenant_id=admin.get("tenant_id") or "platform",
                            source="cashbox_routes", session=_tx)
                break
            except PyMongoError as exc:
                if not exc.has_error_label("TransientTransactionError") or _attempt == 4:
                    raise
                adjustment_id = str(uuid.uuid4())  # fresh id per retried unit
                await asyncio.sleep(0.15 * (_attempt + 1))
        return {"message": "تم تعديل الرصيد بنجاح", "old_balance": old_balance, "new_balance": new_balance, "difference": new_balance - old_balance}

    @router.post("/cash-boxes/reset-all")
    async def reset_all(admin: dict = Depends(get_tenant_admin)):
        # p521-001: admin-only — the UI hides this destructive reset behind
        # isAdmin, but the API guard was require_permission("pos"), so any
        # seller/cashier token could zero EVERY cash box. Balances and their
        # audit rows now commit/abort in one transaction (p521): a crash or a
        # concurrent transfer mid-reset can no longer leave zeroed boxes
        # without their adjustment log.
        now = datetime.now(timezone.utc).isoformat()
        from config.database import client as _client, main_db as _main_db
        from services.outbox import outbox_write
        for _attempt in range(5):
            try:
                async with await _client.start_session() as _tx:
                    async with _tx.start_transaction():
                        # P641-009: the update_many below zeroes EVERY box
                        # (no cap) but only the first 100 used to get their
                        # adjustment row + journal event — boxes beyond 100
                        # were zeroed with NO audit. Read them all.
                        boxes = await db.cash_boxes.find({}, {"_id": 0}, session=_tx).to_list(None)
                        await db.cash_boxes.update_many(
                            {}, {"$set": {"balance": 0, "updated_at": now}}, session=_tx)
                        for box in boxes:
                            if box.get("balance", 0) != 0:
                                await db.transactions.insert_one(
                                    {"id": str(uuid.uuid4()), "cash_box_id": box["id"],
                                     "type": "adjustment", "amount": abs(box.get("balance", 0)),
                                     "description": f"إعادة تعيين الرصيد (كان {box.get('balance', 0)})",
                                     "reference_type": "reset", "created_at": now,
                                     "created_by": admin["name"]},
                                    session=_tx)
                                # p575-003: the mass zeroing moves real cash —
                                # the books must see it (P567-003 doctrine:
                                # no box movement without a journal event).
                                # Surplus/deficit posts to 759/659 per box.
                                await outbox_write(
                                    _main_db, "cashbox.adjusted",
                                    {"adjustment_id": str(uuid.uuid4()),
                                     "box_id": box["id"],
                                     "old_balance": float(box.get("balance") or 0),
                                     "new_balance": 0.0,
                                     "difference": round(-float(box.get("balance") or 0), 2),
                                     "reason": "إعادة تعيين الرصيد"},
                                    tenant_id=admin.get("tenant_id") or "platform",
                                    source="cashbox_routes", session=_tx)
                break
            except PyMongoError as exc:
                if not exc.has_error_label("TransientTransactionError") or _attempt == 4:
                    raise
                await asyncio.sleep(0.15 * (_attempt + 1))
        return {"message": "تم إعادة تعيين جميع الصناديق إلى صفر"}

    @router.get("/transactions")
    @router.get("/cash/transactions")  # p643: بديل يتجاوز تعارض مسار المحفظة /transactions (feature_disabled)
    async def get_transactions(cash_box_id: Optional[str] = None, type: Optional[str] = None, admin: dict = Depends(require_permission("pos"))):
        query = {}
        if cash_box_id:
            query["cash_box_id"] = cash_box_id
        if type:
            query["type"] = type
        from utils.money import sanitize_finite_tree as _sft
        # P641-010: P640-006 parity — CashManagementPage consumes the plain
        # list; 1005 real rows used to return 1000 silently
        transactions = await db.transactions.find(query, {"_id": 0}).sort("created_at", -1).to_list(5000)
        transactions = _sft(transactions)  # p587-007
        cash_boxes = {b["id"]: b["name"] for b in await db.cash_boxes.find({}, {"_id": 0}).to_list(500)}  # P641-010
        for t in transactions:
            t["cash_box_name"] = cash_boxes.get(t.get("cash_box_id"), t.get("cash_box_id", ""))
            t["balance_after"] = 0
        return transactions

    @router.get("/transactions/paginated")
    async def get_transactions_paginated(
        cash_box_id: Optional[str] = None, type: Optional[str] = None,
        page: int = 1, page_size: int = 20,
        admin: dict = Depends(require_permission("pos"))
    ):
        from utils.pagination import paginate
        query = {}
        if cash_box_id:
            query["cash_box_id"] = cash_box_id
        if type:
            query["type"] = type
        from utils.money import sanitize_finite_tree as _sft
        result = await paginate(db.transactions, query, page, page_size)
        result["items"] = _sft(result["items"])  # p587-007
        cash_boxes = {b["id"]: b["name"] for b in await db.cash_boxes.find({}, {"_id": 0}).to_list(500)}  # P641-010
        for t in result["items"]:
            t["cash_box_name"] = cash_boxes.get(t.get("cash_box_id"), t.get("cash_box_id", ""))
            t["balance_after"] = 0
        return result

    return router
