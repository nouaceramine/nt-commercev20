"""COD settlement batches module (مصالحة الدفع عند الاستلام) — module pack M4.

The missing write side of COD reconciliation (p90 built the per-courier
view, p103 the statement paste-match): group a courier's delivered-but-unpaid
orders into a settlement batch, record the courier's actual payout, compute
the variance, move the money between boxes, and post a balanced journal
entry — all order flips to `paid` are tagged with the batch id.

Accounting (accounting_auto engine):
- expected = Σ(order total − shipping_fee) per batch
- receive: Dr target box / Cr 534 (ecom holding) — shortage Dr 618,
  excess Cr 765, so the entry is always balanced
- ecom courier holding box is decremented when it exists (p90 convention:
  its balance = what the courier owes us)
"""
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from utils.ids import new_id
from utils.money import finite_or_zero, sanitize_finite_tree
import math

COD_ACCOUNTS = [
    ("534", "المتجر الإلكتروني", "asset"),
    ("618", "فروقات تسوية COD", "expense"),
    ("765", "إيرادات متنوعة", "revenue"),
]


class BatchCreate(BaseModel):
    # p600-009: payload ceilings (P578-007 class)
    courier: str = Field(default="", max_length=120)
    notes: str = Field(default="", max_length=2000)


class ReceiveIn(BaseModel):
    received_amount: float = Field(ge=0, le=1e12, allow_inf_nan=False)
    target_box: str = Field(default="cash", max_length=60)
    notes: str = Field(default="", max_length=2000)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def create_cod_settlements_routes(db, get_current_user, get_tenant_admin, require_tenant):
    router = APIRouter(prefix="/cod-settlements", tags=["cod-settlements"])

    async def _ensure_accounts() -> dict:
        out = {}
        for code, name, atype in COD_ACCOUNTS:
            acc = await db.accounts.find_one({"code": code})
            if not acc:
                acc = {"id": new_id(), "code": code, "name": name, "name_ar": name,
                       "account_type": atype, "parent_id": None,
                       "description": "حساب مصالحة COD (نظام)", "balance": 0,
                       "is_active": True, "created_by": "system", "created_at": _now()}
                try:
                    await db.accounts.insert_one(acc)
                except Exception:
                    acc = await db.accounts.find_one({"code": code})
            out[code] = acc
        return out

    def _line(acc, debit=0.0, credit=0.0):
        return {"account_id": acc["id"], "account_code": acc["code"],
                "account_name": acc.get("name_ar") or acc.get("name"),
                "debit": round(float(debit), 2), "credit": round(float(credit), 2)}

    def _poisoned(v) -> bool:
        """p600-008: present-and-non-finite (None/missing is legitimate)."""
        if v is None:
            return False
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return True
        return not math.isfinite(v)

    # ── Create batch from delivered+unpaid orders ──
    @router.post("", status_code=201)
    async def create_batch(body: BatchCreate, user: dict = Depends(get_tenant_admin)):
        courier = (body.courier or "").strip()
        q = {"status": "delivered", "payment_status": {"$ne": "paid"},
             "settlement_id": {"$exists": False}}
        if courier:
            q["courier"] = courier
        else:
            q["$or"] = [{"courier": None}, {"courier": ""}]
        candidates = await db.ecom_orders.find(
            q, {"_id": 0, "id": 1, "total": 1, "shipping_fee": 1}).to_list(5000)
        if not candidates:
            raise HTTPException(status_code=400, detail="لا توجد طلبات مسلَّمة غير محصَّلة لهذا الناقل")
        # p600-008: fail CLOSED before claiming anything — a poisoned order
        # total used to be locked into a phantom batch whose stored
        # expected_amount=NaN then poisoned the receive path (write-then-500)
        _bad = [o["id"] for o in candidates
                if _poisoned(o.get("total")) or _poisoned(o.get("shipping_fee"))]
        if _bad:
            raise HTTPException(
                status_code=409,
                detail="طلبات بقيم موروثة غير صالحة — راجع الدعم لإصلاح البيانات")
        # p616-004: sign wall — an order whose shipping_fee exceeds its total
        # contributes a NEGATIVE share; the batch used to store a negative
        # expected_amount whose receive posted PHANTOM revenue (765) and
        # INFLATED the ecom holding box (measured: expected=-400, box +400).
        _neg = [o["id"] for o in candidates
                if finite_or_zero(o.get("total")) - finite_or_zero(o.get("shipping_fee")) < 0]
        if _neg:
            raise HTTPException(
                status_code=409,
                detail="طلبات رسوم شحنها تتجاوز قيمتها — عالجها فردياً قبل التسوية")
        # p502: atomic order claim — lock only orders still unassigned, with the
        # settlement_id-exists filter inside the update itself. The old code
        # found-then-locked without the filter, so two concurrent creates could
        # both read the same free orders and the loser's update_many silently
        # RE-locked them into its own batch (order in two batches).
        batch_id = new_id()
        await db.ecom_orders.update_many(
            {"id": {"$in": [o["id"] for o in candidates]}, "settlement_id": {"$exists": False}},
            {"$set": {"settlement_id": batch_id, "updated_at": _now()}})
        orders = await db.ecom_orders.find(
            {"settlement_id": batch_id},
            {"_id": 0, "id": 1, "order_code": 1, "total": 1, "shipping_fee": 1}).to_list(5000)
        if not orders:  # a concurrent batch claimed everything first
            raise HTTPException(status_code=400, detail="لا توجد طلبات مسلَّمة غير محصَّلة لهذا الناقل")
        expected = round(sum(finite_or_zero(o.get("total"))
                             - finite_or_zero(o.get("shipping_fee"))
                             for o in orders), 2)
        from services.code_generator import next_code
        doc = {
            "id": batch_id,
            "code": await next_code(db, "cod_settlements", "STL", 4, True),
            "courier": courier or "manual",
            "order_ids": [o["id"] for o in orders],
            "orders_count": len(orders),
            "expected_amount": expected,
            "received_amount": None,
            "variance": None,
            "status": "open",
            "notes": body.notes or "",
            "created_by": user.get("name", ""),
            "created_at": _now(), "updated_at": _now(), "settled_at": None,
        }
        await db.cod_settlements.insert_one(doc)
        doc.pop("_id", None)
        return doc

    # ── List ──
    @router.get("")
    async def list_batches(status: Optional[str] = None, user: dict = Depends(require_tenant)):
        q = {}
        if status and status != "all":
            q["status"] = status
        items = await db.cod_settlements.find(q, {"_id": 0}).sort("created_at", -1).to_list(300)
        items = [sanitize_finite_tree(b) for b in items]  # p600-008
        open_expected = round(sum(finite_or_zero(b.get("expected_amount"))
                                  for b in items if b["status"] == "open"), 2)
        return {"items": items, "open_expected": open_expected}

    # ── Detail with orders ──
    @router.get("/{batch_id}")
    async def get_batch(batch_id: str, user: dict = Depends(require_tenant)):
        b = await db.cod_settlements.find_one({"id": batch_id}, {"_id": 0})
        if not b:
            raise HTTPException(status_code=404, detail="الدفعة غير موجودة")
        orders = await db.ecom_orders.find(
            {"id": {"$in": b.get("order_ids", [])}},
            {"_id": 0, "id": 1, "order_code": 1, "customer_name": 1, "total": 1,
             "shipping_fee": 1, "tracking_number": 1, "payment_status": 1}).to_list(5000)
        # p600-008: never leak raw poison on the read surface
        orders = [{**o, "total": finite_or_zero(o.get("total")),
                   "shipping_fee": finite_or_zero(o.get("shipping_fee"))}
                  for o in orders]
        return {"batch": sanitize_finite_tree(b), "orders": orders}

    # ── Receive the courier payout (money move + journal + order flips) ──
    @router.post("/{batch_id}/receive")
    async def receive_batch(batch_id: str, body: ReceiveIn, user: dict = Depends(get_tenant_admin)):
        # p502: atomic claim open->receiving BEFORE moving money — the old
        # check-then-act let concurrent receives all pass and credit the target
        # box / post the journal once per request. Rollback to open on failure.
        b = await db.cod_settlements.find_one_and_update(
            {"id": batch_id, "status": "open"},
            {"$set": {"status": "receiving", "updated_at": _now()}})
        if not b:
            exists = await db.cod_settlements.find_one({"id": batch_id}, {"_id": 0, "status": 1})
            if not exists:
                raise HTTPException(status_code=404, detail="الدفعة غير موجودة")
            raise HTTPException(status_code=400, detail="الدفعة مسوّاة أو ملغاة مسبقاً")
        # p600-008: the STORED expected is the money rail — a poisoned one
        # used to $inc NaN into the box and post a NaN journal (write-then-
        # 500). Fail closed and roll the claim back BEFORE any money moves.
        _exp = b.get("expected_amount")
        if _exp is None or _poisoned(_exp) or _exp < 0:
            # p616-004: a legacy negative expected is the same money-rail
            # poison as NaN — receiving it posted phantom revenue (765).
            await db.cod_settlements.update_one(
                {"id": batch_id, "status": "receiving"},
                {"$set": {"status": "open", "updated_at": _now()}})
            raise HTTPException(
                status_code=409,
                detail="الدفعة تحمل قيمة موروثة غير صالحة — راجع الدعم لإصلاح البيانات")
        box = await db.cash_boxes.find_one({"id": body.target_box})
        if not box or box.get("type") == "ecom":
            await db.cod_settlements.update_one(
                {"id": batch_id, "status": "receiving"},
                {"$set": {"status": "open", "updated_at": _now()}})
            raise HTTPException(status_code=400, detail="اختر صندوق تحصيل حقيقياً (غير صناديق الناقلين)")
        accs = await _ensure_accounts()
        from services.accounting_auto import BOX_ACCOUNT, ensure_accounts, _insert_entry
        await ensure_accounts(db)
        target_acc = await db.accounts.find_one({"code": BOX_ACCOUNT.get(body.target_box, "530")})
        expected = round(b["expected_amount"], 2)
        received = round(body.received_amount, 2)
        variance = round(received - expected, 2)
        now = _now()

        lines = [_line(target_acc, debit=received), _line(accs["534"], credit=expected)]
        if variance < 0:
            lines.append(_line(accs["618"], debit=-variance))
        elif variance > 0:
            lines.append(_line(accs["765"], credit=variance))
        try:
            await _insert_entry(
                db, reference=f"تسوية COD {b['code']} — {b['courier']}",
                reference_id=batch_id, source_tag="cod_settlement",
                description=f"تحصيل {received} من {b['courier']} (متوقع {expected}، فرق {variance})",
                lines=lines, date=now[:10])

            # Money: courier holding box down, target box up
            ecom_box_id = f"ecom_store_{b['courier']}" if b["courier"] != "manual" else "ecom_store"
            ecom_box = await db.cash_boxes.find_one({"id": ecom_box_id})
            if not ecom_box:
                ecom_box = await db.cash_boxes.find_one({"id": "ecom_store"})
            if ecom_box:
                await db.cash_boxes.update_one({"id": ecom_box["id"]},
                                               {"$inc": {"balance": -expected}, "$set": {"updated_at": now}})
            await db.cash_boxes.update_one({"id": body.target_box},
                                           {"$inc": {"balance": received}, "$set": {"updated_at": now}})
            # Orders flip to paid inside the batch
            await db.ecom_orders.update_many(
                {"id": {"$in": b.get("order_ids", [])}},
                {"$set": {"payment_status": "paid", "updated_at": now}})
        except Exception:
            await db.cod_settlements.update_one(
                {"id": batch_id, "status": "receiving"},
                {"$set": {"status": "open", "updated_at": _now()}})
            raise
        status = "settled" if abs(variance) < 0.01 else "settled_with_variance"
        await db.cod_settlements.update_one({"id": batch_id}, {"$set": {
            "status": status, "received_amount": received, "variance": variance,
            "target_box": body.target_box, "receive_notes": body.notes or "",
            "settled_at": now, "settled_by": user.get("name", ""), "updated_at": now,
        }})
        return {"id": batch_id, "status": status, "expected": expected,
                "received": received, "variance": variance}

    # ── Cancel an open batch (releases the orders) ──
    @router.post("/{batch_id}/cancel")
    async def cancel_batch(batch_id: str, user: dict = Depends(get_tenant_admin)):
        # p616-003: atomic claim open->cancelling BEFORE releasing anything.
        # The old check-then-act read status=open, then a concurrent receive
        # claimed the batch and moved the money (journal + boxes + orders
        # paid) while the stale cancel still released the orders and marked
        # the batch cancelled — measured 25/48: both returned 200, orders
        # paid but unlinked, journal posted on a cancelled batch.
        b = await db.cod_settlements.find_one_and_update(
            {"id": batch_id, "status": "open"},
            {"$set": {"status": "cancelling", "updated_at": _now()}})
        if not b:
            exists = await db.cod_settlements.find_one({"id": batch_id}, {"_id": 0, "status": 1})
            if not exists:
                raise HTTPException(status_code=404, detail="الدفعة غير موجودة")
            raise HTTPException(status_code=400, detail="لا يمكن إلغاء إلا دفعة مفتوحة")
        try:
            await db.ecom_orders.update_many(
                {"id": {"$in": b.get("order_ids", [])}},
                {"$unset": {"settlement_id": ""}, "$set": {"updated_at": _now()}})
            await db.cod_settlements.update_one(
                {"id": batch_id, "status": "cancelling"},
                {"$set": {"status": "cancelled", "updated_at": _now()}})
        except Exception:
            await db.cod_settlements.update_one(
                {"id": batch_id, "status": "cancelling"},
                {"$set": {"status": "open", "updated_at": _now()}})
            raise
        return {"id": batch_id, "status": "cancelled"}

    return router
