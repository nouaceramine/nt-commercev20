"""SIM slot management — slots, balances, balance logs."""
from fastapi import APIRouter, Depends, HTTPException
import logging

logger = logging.getLogger(__name__)
from pydantic import BaseModel
from typing import Optional
from datetime import datetime, timezone
import math
import uuid


def build_sim_router(db, main_db=None, require_tenant=None, get_tenant_admin=None):
    router = APIRouter()

    # ============ SIM BALANCE MANAGEMENT ============

    class SimSlotBalance(BaseModel):
        slot_id: int  # 1 أو 2
        operator: str  # موبيليس، جازي، أوريدو
        phone: str
        balance: float = 0
        last_updated: str = ""

    class SimBalanceUpdate(BaseModel):
        balance: float
        notes: Optional[str] = ""

    async def _seed_default_slots():
        """Idempotent lazy seeding of the 3 operator slots (shared by both readers)."""
        slots = await db.sim_slots.find({}, {"_id": 0}).to_list(10)
        if not slots:
            default_slots = [
                {"slot_id": 1, "operator": "موبيليس", "phone": "", "balance": 0, "bonus_balance": 0, "empty_sims": 0, "sim_unit_cost": 100, "last_updated": "", "prefix": "06"},
                {"slot_id": 2, "operator": "جازي", "phone": "", "balance": 0, "bonus_balance": 0, "empty_sims": 0, "sim_unit_cost": 100, "last_updated": "", "prefix": "07"},
                {"slot_id": 3, "operator": "أوريدو", "phone": "", "balance": 0, "bonus_balance": 0, "empty_sims": 0, "sim_unit_cost": 100, "last_updated": "", "prefix": "05"}
            ]
            await db.sim_slots.insert_many(default_slots)
            slots = await db.sim_slots.find({}, {"_id": 0}).to_list(10)
        return slots

    @router.get("/sim/slots")
    async def get_sim_slots(admin: dict = Depends(get_tenant_admin)):
        """Get all SIM slots with their balances"""
        from utils.money import sanitize_finite_tree as _sft  # p589-004
        return _sft(await _seed_default_slots())

    @router.put("/sim/slots/{slot_id}")
    async def update_sim_slot(slot_id: int, slot_data: dict, admin: dict = Depends(get_tenant_admin)):
        """Update SIM slot info"""
        now = datetime.now(timezone.utc).isoformat()
        update_data = {**slot_data, "last_updated": now}
        # p555-001: free-dict update — wall the numeric fields against NaN/Inf
        for _nf in ("balance", "bonus_balance", "empty_sims", "sim_unit_cost"):
            if _nf in update_data:
                try:
                    _fv = float(update_data[_nf])
                except (TypeError, ValueError):
                    raise HTTPException(status_code=400, detail="قيمة رقمية غير صالحة")
                if not math.isfinite(_fv):
                    raise HTTPException(status_code=400, detail="القيم الرقمية غير المنتهية غير مقبولة")
                # p596-008: sign wall on stock/cost/bonus fields (measured:
                # empty_sims=-5, sim_unit_cost=-100, bonus_balance=-50 all
                # stored). The operator balance itself stays free — a negative
                # balance is a REAL operator debt the admin may need to record.
                if _nf in ("bonus_balance", "empty_sims", "sim_unit_cost") and _fv < 0:
                    raise HTTPException(status_code=400, detail="القيم السالبة غير مقبولة")
                update_data[_nf] = _fv

        await db.sim_slots.update_one(
            {"slot_id": slot_id},
            {"$set": update_data},
            upsert=True
        )
        return {"message": "تم تحديث الشريحة بنجاح"}

    @router.put("/sim/slots/{slot_id}/balance")
    async def update_sim_balance(slot_id: int, balance_data: SimBalanceUpdate, admin: dict = Depends(get_tenant_admin)):
        """Update SIM slot balance"""
        now = datetime.now(timezone.utc).isoformat()
        if not math.isfinite(balance_data.balance):  # p555-001: NaN/Inf wall
            raise HTTPException(status_code=400, detail="الرصيد غير صالح")

        # Get current slot — p589-011: a missing slot used to return 200 and
        # write a GHOST balance-log line for a slot that never changed
        slot = await db.sim_slots.find_one({"slot_id": slot_id})
        if not slot:
            raise HTTPException(status_code=404, detail="الشريحة غير موجودة")
        old_balance = slot.get("balance", 0)
        if not isinstance(old_balance, (int, float)) or isinstance(old_balance, bool) or not math.isfinite(old_balance):
            # p589-003: refuse to derive a NaN change row from a poisoned balance
            raise HTTPException(status_code=409, detail="رصيد الشريحة الحالي تالف — راجع الدعم")

        await db.sim_slots.update_one(
            {"slot_id": slot_id},
            {"$set": {"balance": balance_data.balance, "last_updated": now}}
        )

        # Log the balance change
        log_entry = {
            "id": str(uuid.uuid4()),
            "slot_id": slot_id,
            "old_balance": old_balance,
            "new_balance": balance_data.balance,
            "change": balance_data.balance - old_balance,
            "notes": balance_data.notes or "",
            "created_at": now,
            "created_by": admin.get("name", "")
        }
        await db.sim_balance_logs.insert_one(log_entry)

        return {"message": "تم تحديث الرصيد بنجاح"}

    @router.get("/sim/slots/{slot_id}/logs")
    async def get_sim_balance_logs(slot_id: int, admin: dict = Depends(get_tenant_admin)):
        """Get balance change history for a SIM slot"""
        logs = await db.sim_balance_logs.find({"slot_id": slot_id}, {"_id": 0}).sort("created_at", -1).to_list(50)
        from utils.money import sanitize_finite_tree as _sft  # p589-004
        return _sft(logs)

    # ============ p165: POS balances (flexy wallet + SIM slots) ============

    @router.get("/sim/balances")
    async def get_sim_balances(user: dict = Depends(require_tenant)):
        """POS display: platform recharge/IPTV wallet + all operator SIM balances.

        p492: /telecom-stock renders its SIM tabs from THIS endpoint, but lazy
        seeding lived only in GET /sim/slots — a fresh tenant saw an empty SIM
        tab. Seed here too (idempotent)."""
        slots = await _seed_default_slots()
        # p589-004: sanitize legacy poison on read instead of NaN-ing the sums
        from utils.money import finite_or_zero as _fz, sanitize_finite_tree as _sft
        slots = [_sft(s) for s in slots]
        sim_total = round(sum(_fz(s.get("balance")) for s in slots), 2)
        bonus_total = round(sum(_fz(s.get("bonus_balance")) for s in slots), 2)
        wallet_balance = 0.0
        try:
            if main_db is not None:
                entity_id = user.get("tenant_id") or user.get("id", "")
                w = await main_db.wallets.find_one({"entity_id": entity_id}, {"_id": 0, "balance": 1})
                wallet_balance = round(_fz((w or {}).get("balance")), 2)
        except Exception:
            wallet_balance = 0.0
        return {
            "wallet_balance": wallet_balance,
            "sim_slots": slots,
            "sim_total": sim_total,
            "bonus_total": bonus_total,
            "sim_grand_total": round(sim_total + bonus_total, 2),
        }

    # ============ p166: empty-SIM purchase (تموين), balance transfer, topup ============

    class SimPurchaseIn(BaseModel):
        slot_id: int
        quantity: int
        unit_cost: float = 100
        payment_method: str = "cash"  # cash box id
        notes: Optional[str] = ""

    class SimTopupIn(BaseModel):
        amount: float
        payment_method: str = "cash"  # cash box id
        notes: Optional[str] = ""

    class SimTransferIn(BaseModel):
        from_kind: str  # "slot" | "wallet"
        from_slot_id: Optional[int] = None
        to_kind: str    # "slot" | "wallet"
        to_slot_id: Optional[int] = None
        amount: float
        notes: Optional[str] = ""

    @router.post("/sim/purchase")
    async def purchase_empty_sims(payload: SimPurchaseIn, admin: dict = Depends(get_tenant_admin)):
        """Buy empty SIMs from the operator: slot stock += qty (weighted-avg cost), cash box −= total.

        p492: same defects as card purchases — ghost payment_method recorded stock
        with NO cash movement, and read-then-$set weighted average lost quantity
        under concurrency. Now one MongoDB transaction: slot re-read inside the
        tx, cash box validated (404 «الصندوق غير موجود»), all-or-nothing.
        """
        qty_raw = float(payload.quantity or 0)
        cost = float(payload.unit_cost or 0)
        if not math.isfinite(qty_raw) or not math.isfinite(cost):  # p555-001 (int(NaN) 500'd first)
            raise HTTPException(status_code=400, detail="قيم رقمية غير صالحة")
        qty = int(qty_raw)
        if qty <= 0:
            raise HTTPException(status_code=400, detail="الكمية يجب أن تكون أكبر من صفر")
        if qty > 100000:
            raise HTTPException(status_code=400, detail="الكمية تتجاوز الحد المسموح")
        if cost < 0:
            raise HTTPException(status_code=400, detail="سعر الشراء غير صالح")
        if cost > 1e9:
            raise HTTPException(status_code=400, detail="سعر الشراء يتجاوز الحد المسموح")

        now = datetime.now(timezone.utc).isoformat()
        total = round(qty * cost, 2)
        if not math.isfinite(total):  # p589-001: overflow guard
            raise HTTPException(status_code=400, detail="الإجمالي خارج النطاق المسموح")
        result = None

        from config.database import client as _client
        from pymongo.errors import PyMongoError
        for _attempt in range(5):
            try:
                async with await _client.start_session() as _tx:
                    async with _tx.start_transaction():
                        slot = await db.sim_slots.find_one({"slot_id": payload.slot_id}, {"_id": 0}, session=_tx)
                        if not slot:
                            raise HTTPException(status_code=404, detail="الشريحة غير موجودة")
                        if total > 0 and not await db.cash_boxes.find_one({"id": payload.payment_method}, {"_id": 1}, session=_tx):
                            raise HTTPException(status_code=404, detail="الصندوق غير موجود")

                        # p605-003: fail closed BEFORE the weighted average when
                        # the STORED stock/cost is legacy poison (P596-006 parity
                        # — it never reached this surface). NaN empty_sims used
                        # to debit the cash box REAL money (-100 measured) while
                        # the stock stayed NaN: commit-then-500 inside a tx.
                        for _v, _lbl in ((slot.get("empty_sims", 0), "مخزون الشرائح الفارغة المخزن"),
                                         (slot.get("sim_unit_cost", 0), "تكلفة الشريحة المخزنة")):
                            if (isinstance(_v, bool) or not isinstance(_v, (int, float))
                                    or not math.isfinite(float(_v))):
                                raise HTTPException(
                                    status_code=409,
                                    detail=_lbl + " تالف — راجع الدعم لإصلاح البيانات")
                        old_qty = float(slot.get("empty_sims", 0) or 0)
                        old_cost = float(slot.get("sim_unit_cost", 0) or 0)
                        new_qty = old_qty + qty
                        new_avg = round(((old_qty * old_cost) + total) / new_qty, 2) if new_qty > 0 else cost

                        await db.sim_slots.update_one(
                            {"slot_id": payload.slot_id},
                            {"$set": {"empty_sims": new_qty, "sim_unit_cost": new_avg, "last_updated": now}},
                            session=_tx,
                        )
                        if total > 0:
                            await db.cash_boxes.update_one(
                                {"id": payload.payment_method},
                                {"$inc": {"balance": -total}, "$set": {"updated_at": now}},
                                session=_tx,
                            )
                            await db.transactions.insert_one({
                                "id": str(uuid.uuid4()),
                                "cash_box_id": payload.payment_method,
                                "type": "expense",
                                "amount": total,
                                "description": f"شراء شرائح فارغة {slot.get('operator', '')} × {qty}",
                                "reference_type": "sim_purchase",
                                "reference_id": str(uuid.uuid4()),
                                "created_at": now,
                                "created_by": admin.get("name", ""),
                            }, session=_tx)
                        result = {"slot_id": payload.slot_id, "quantity": qty, "unit_cost": cost,
                                  "total_cost": total, "new_quantity": new_qty, "avg_cost": new_avg}
                break
            except HTTPException:
                raise
            except PyMongoError:
                if _attempt == 4:
                    logger.exception("sim purchase failed after retries: %s", payload.slot_id)
                    raise HTTPException(status_code=500, detail="فشل تسجيل شراء الشرائح")
                continue
        # p549-011: restock moves cash → SIM stock — bust the cached reports
        try:
            from services.cache_service import bust_stats_caches
            bust_stats_caches(admin.get("tenant_id"))
        except Exception:
            pass
        return result

    @router.post("/sim/slots/{slot_id}/topup")
    async def topup_sim_slot(slot_id: int, payload: SimTopupIn, admin: dict = Depends(get_tenant_admin)):
        """Charge the owner's own operator SIM with balance paid from a cash box."""
        amount = float(payload.amount or 0)
        if not math.isfinite(amount) or amount <= 0:  # p555-001: NaN/Inf wall
            raise HTTPException(status_code=400, detail="المبلغ يجب أن يكون أكبر من صفر")
        if amount > 1e8:  # p589-005: ceiling (overflow class)
            raise HTTPException(status_code=400, detail="المبلغ يتجاوز الحد المسموح")
        slot = await db.sim_slots.find_one({"slot_id": slot_id}, {"_id": 0})
        if not slot:
            raise HTTPException(status_code=404, detail="الشريحة غير موجودة")
        # p589-003: fail closed on a legacy-poisoned balance — the old flow took
        # the money (cash box debited) while the slot stayed NaN forever
        _cur = slot.get("balance", 0)
        if isinstance(_cur, float) and not math.isfinite(_cur):
            raise HTTPException(status_code=409, detail="رصيد الشريحة الحالي تالف — راجع الدعم")

        now = datetime.now(timezone.utc).isoformat()
        # p492: the money leg never validated the cash box — a ghost
        # payment_method topped up SIM balance with NO cash movement.
        if not await db.cash_boxes.find_one({"id": payload.payment_method}, {"_id": 1}):
            raise HTTPException(status_code=404, detail="الصندوق غير موجود")
        old_balance = float(slot.get("balance", 0) or 0)
        slot_updated = _cash_done = False
        try:
            await db.sim_slots.update_one(
                {"slot_id": slot_id},
                {"$inc": {"balance": amount}, "$set": {"last_updated": now}},
            )
            slot_updated = True
            await db.sim_balance_logs.insert_one({
                "id": str(uuid.uuid4()), "slot_id": slot_id,
                "old_balance": old_balance, "new_balance": round(old_balance + amount, 2),
                "change": amount,
                "notes": payload.notes or "شحن رصيد الشريحة من الصندوق",
                "created_at": now, "created_by": admin.get("name", ""),
            })
            await db.cash_boxes.update_one(
                {"id": payload.payment_method},
                {"$inc": {"balance": -amount}, "$set": {"updated_at": now}},
            )
            await db.transactions.insert_one({
                "id": str(uuid.uuid4()),
                "cash_box_id": payload.payment_method,
                "type": "expense",
                "amount": amount,
                "description": f"شحن رصيد شريحة {slot.get('operator', '')}",
                "reference_type": "sim_topup",
                "reference_id": str(uuid.uuid4()),
                "created_at": now,
                "created_by": admin.get("name", ""),
            })
            _cash_done = True
        except Exception as e:
            if slot_updated:
                try:
                    await db.sim_slots.update_one({"slot_id": slot_id}, {"$inc": {"balance": -amount}})
                except Exception:
                    pass
            logger.exception("sim topup failed: %s", e)
            raise HTTPException(status_code=500, detail="فشل شحن رصيد الشريحة") from e

        # p549-011: cash → SIM balance — bust the cached reports
        try:
            from services.cache_service import bust_stats_caches
            bust_stats_caches(admin.get("tenant_id"))
        except Exception:
            pass
        return {"slot_id": slot_id, "amount": amount, "new_balance": round(old_balance + amount, 2)}

    @router.post("/sim/transfer")
    async def transfer_sim_balance(payload: SimTransferIn, admin: dict = Depends(get_tenant_admin)):
        """1:1 balance transfer between operator SIMs, or SIM ↔ platform wallet."""
        from pymongo import ReturnDocument as _RD
        amount = float(payload.amount or 0)
        if not math.isfinite(amount) or amount <= 0:  # p555-001: NaN/Inf wall
            raise HTTPException(status_code=400, detail="المبلغ يجب أن يكون أكبر من صفر")
        if amount > 1e8:  # p589-005: ceiling
            raise HTTPException(status_code=400, detail="المبلغ يتجاوز الحد المسموح")
        if payload.from_kind not in ("slot", "wallet") or payload.to_kind not in ("slot", "wallet"):
            raise HTTPException(status_code=400, detail="نوع الطرف غير صالح")
        # p589-003: fail closed BEFORE any money moves when a slot side carries
        # a legacy-poisoned balance — the old flow debited the source and the
        # NaN destination absorbed the credit into nothing (measured: 1200->900)
        if payload.from_kind == "slot":
            _src = await db.sim_slots.find_one({"slot_id": payload.from_slot_id}, {"_id": 0, "balance": 1})
            if not _src:
                raise HTTPException(status_code=404, detail="الشريحة المصدر غير موجودة")
            if isinstance(_src.get("balance"), float) and not math.isfinite(_src["balance"]):
                raise HTTPException(status_code=409, detail="رصيد الشريحة المصدر تالف — راجع الدعم")
        if payload.to_kind == "slot":
            _dst = await db.sim_slots.find_one({"slot_id": payload.to_slot_id}, {"_id": 0, "balance": 1})
            if not _dst:
                raise HTTPException(status_code=404, detail="الشريحة الوجهة غير موجودة")
            if isinstance(_dst.get("balance"), float) and not math.isfinite(_dst["balance"]):
                raise HTTPException(status_code=409, detail="رصيد الشريحة الوجهة تالف — راجع الدعم")
        if payload.from_kind == payload.to_kind == "wallet":
            raise HTTPException(status_code=400, detail="لا يمكن التحويل من المحفظة إلى نفسها")
        if payload.from_kind == "slot" and payload.to_kind == "slot" and payload.from_slot_id == payload.to_slot_id:
            raise HTTPException(status_code=400, detail="لا يمكن التحويل إلى نفس الشريحة")

        now = datetime.now(timezone.utc).isoformat()
        entity_id = admin.get("tenant_id") or admin.get("id", "")
        transfer_id = str(uuid.uuid4())

        # ── debit source ──
        _source_done = False
        src_slot = None
        try:
            if payload.from_kind == "slot":
                src_slot = await db.sim_slots.find_one_and_update(
                    {"slot_id": payload.from_slot_id, "balance": {"$gte": amount}},
                    {"$inc": {"balance": -amount}, "$set": {"last_updated": now}},
                    return_document=_RD.BEFORE, projection={"_id": 0},
                )
                if not src_slot:
                    raise HTTPException(status_code=400, detail="رصيد الشريحة المصدر غير كافٍ")
            else:
                from services.wallet_service import debit_wallet
                await debit_wallet(main_db, entity_id, amount, "sim_transfer_out", transfer_id,
                                   "تحويل رصيد من المحفظة إلى شريحة", admin.get("name", ""))
            _source_done = True
        except HTTPException:
            raise
        except Exception as e:
            logger.exception("sim transfer source debit failed: %s", e)
            raise HTTPException(status_code=400, detail="فشل الخصم من المصدر — تحقق من الرصيد") from e

        # ── credit destination ──
        try:
            if payload.to_kind == "slot":
                dest_slot = await db.sim_slots.find_one_and_update(
                    {"slot_id": payload.to_slot_id},
                    {"$inc": {"balance": amount}, "$set": {"last_updated": now}},
                    return_document=_RD.BEFORE, projection={"_id": 0},
                )
                if not dest_slot:
                    raise HTTPException(status_code=404, detail="الشريحة الوجهة غير موجودة")
            else:
                from services.wallet_service import credit_wallet
                await credit_wallet(main_db, entity_id, amount, "sim_transfer_in", transfer_id,
                                    "تحويل رصيد من شريحة إلى المحفظة", admin.get("name", ""))
        except Exception as e:
            # compensate source
            try:
                if payload.from_kind == "slot":
                    await db.sim_slots.update_one({"slot_id": payload.from_slot_id}, {"$inc": {"balance": amount}})
                else:
                    from services.wallet_service import credit_wallet
                    await credit_wallet(main_db, entity_id, amount, "sim_transfer_refund", transfer_id,
                                        "استرجاع تحويل فاشل", admin.get("name", ""))
            except Exception:
                logger.exception("sim transfer compensation failed for %s", transfer_id)
            if isinstance(e, HTTPException):
                raise
            logger.exception("sim transfer destination credit failed: %s", e)
            raise HTTPException(status_code=500, detail="فشل إيداع الوجهة") from e

        # ── audit logs (non-fatal) ──
        try:
            if payload.from_kind == "slot" and src_slot is not None:
                await db.sim_balance_logs.insert_one({
                    "id": str(uuid.uuid4()), "slot_id": payload.from_slot_id,
                    "old_balance": float(src_slot.get("balance", 0) or 0),
                    "new_balance": round(float(src_slot.get("balance", 0) or 0) - amount, 2),
                    "change": -amount,
                    "notes": payload.notes or f"تحويل رصيد إلى {'شريحة ' + str(payload.to_slot_id) if payload.to_kind == 'slot' else 'المحفظة'}",
                    "created_at": now, "created_by": admin.get("name", ""),
                })
            if payload.to_kind == "slot":
                dest = await db.sim_slots.find_one({"slot_id": payload.to_slot_id}, {"_id": 0, "balance": 1})
                await db.sim_balance_logs.insert_one({
                    "id": str(uuid.uuid4()), "slot_id": payload.to_slot_id,
                    "old_balance": round(float((dest or {}).get("balance", 0) or 0) - amount, 2),
                    "new_balance": float((dest or {}).get("balance", 0) or 0),
                    "change": amount,
                    "notes": payload.notes or f"تحويل رصيد من {'شريحة ' + str(payload.from_slot_id) if payload.from_kind == 'slot' else 'المحفظة'}",
                    "created_at": now, "created_by": admin.get("name", ""),
                })
        except Exception:
            logger.exception("sim transfer audit log failed for %s", transfer_id)

        # p549-011: the transfer moved balances — bust the cached reports
        try:
            from services.cache_service import bust_stats_caches
            bust_stats_caches(admin.get("tenant_id"))
        except Exception:
            pass
        return {"ok": True, "transfer_id": transfer_id, "amount": amount}

    return router
