"""Gift cards module (بطاقات الهدايا) — module pack M2.

Issue prepaid gift cards, top them up, and redeem them against sales.
Every balance mutation is an atomic find_one_and_update with a balance
guard, so two concurrent redemptions can never overdraw a card.

Design decisions (documented):
- Codes: GC-XXXXXXXX (8 random hex, unique index, retry on collision).
- A card is a stored-value ledger: balance only moves through
  gift_card_transactions (issue/topup/redeem/adjust) — auditable.
- Redeem is amount-checked server-side and idempotent per sale_id.
- v1: redemption via API/POS custom flow; native POS payment-method
  wiring is a follow-up (documented in the module registry).
"""
from datetime import datetime, timezone
from typing import Optional
import math
import re
import secrets

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from utils.ids import new_id
from utils.sale_sanitize import sanitize_gift_card_numbers, finite_or_zero  # P586
from utils.money import sanitize_finite_tree  # p600-010

CARD_STATUSES = ("active", "depleted", "disabled", "expired")
TX_TYPES = ("issue", "topup", "redeem", "adjust")


class IssueIn(BaseModel):
    balance: float = Field(gt=0, le=10_000_000)
    customer_id: Optional[str] = Field(default=None, max_length=64)
    # P586-008: bounded payloads (P585-005 class)
    customer_name: str = Field("", max_length=200)
    expires_at: Optional[str] = Field(default=None, max_length=40)  # ISO date
    notes: str = Field("", max_length=2000)


class TopupIn(BaseModel):
    amount: float = Field(gt=0, le=10_000_000)
    notes: str = Field("", max_length=2000)  # P586-008


class RedeemIn(BaseModel):
    # p600-010: payload ceilings (P585-005 class)
    code: str = Field(max_length=40)
    amount: float = Field(gt=0, le=10_000_000)
    sale_id: Optional[str] = Field(default=None, max_length=64)


class AdjustIn(BaseModel):
    # p600-010: explicit NaN/±inf wall — the bare abs() check caught ±inf
    # but let NaN slip into a misleading "out of range" 400
    amount: float = Field(allow_inf_nan=False)  # signed; result in [0, 10M]
    reason: str = Field(min_length=2, max_length=300)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fresh_status(card: dict) -> str:
    if card.get("status") == "disabled":
        return "disabled"
    exp = card.get("expires_at")
    if exp and exp < _now():
        return "expired"
    if (card.get("balance") or 0) <= 0:
        return "depleted"
    return "active"


def create_gift_cards_routes(db, get_current_user, get_tenant_admin, require_tenant):
    from utils.permissions import create_permission_checker
    _perm = create_permission_checker(db, get_current_user)
    router = APIRouter(prefix="/gift-cards", tags=["gift-cards"])

    async def _ensure_index():
        try:
            await db.gift_cards.create_index("code", unique=True)
        except Exception:
            pass
        # p502: one redeem per (sale_id, card_code) at the DATABASE level — the
        # check-then-act dup probe raced (two concurrent redemptions for the
        # same sale both passed and both debited the card).
        try:
            await db.gift_card_transactions.create_index(
                [("sale_id", 1), ("card_code", 1)],
                unique=True, name="redeem_sale_unique",
                partialFilterExpression={"type": "redeem", "sale_id": {"$type": "string"}},
            )
        except Exception:
            pass

    async def _tx(card: dict, tx_type: str, amount: float, balance_after: float,
                  user: dict, notes: str = "", sale_id: str = None, session=None):
        await db.gift_card_transactions.insert_one({
            "id": new_id(), "card_id": card["id"], "card_code": card["code"],
            "type": tx_type, "amount": round(amount, 2),
            "balance_after": round(balance_after, 2),
            "sale_id": sale_id, "notes": notes,
            "created_by": user.get("name", ""), "created_at": _now(),
        }, session=session)

    # ── Issue ──
    @router.post("", status_code=201)
    async def issue_card(body: IssueIn, user: dict = Depends(get_tenant_admin)):
        await _ensure_index()
        # p605-001: strict expiry wall (P596-003 write-side doctrine) — a
        # free-string expires_at ("not-a-date") was stored verbatim and the
        # lexicographic compare in _fresh_status made the card IMMORTAL
        # (measured: 201 stored, /check returns status=active forever).
        if body.expires_at:
            try:
                datetime.fromisoformat(body.expires_at.replace("Z", "+00:00"))
            except ValueError:
                raise HTTPException(status_code=400,
                                    detail="تاريخ انتهاء غير صالح — استخدم صيغة ISO")
        if body.customer_id:
            cust = await db.customers.find_one({"id": body.customer_id}, {"_id": 0, "id": 1, "name": 1})
            if not cust:
                raise HTTPException(status_code=404, detail="الزبون غير موجود")
            body.customer_name = cust.get("name") or body.customer_name
        from pymongo.errors import DuplicateKeyError
        doc = None
        for _ in range(5):  # code collision retry
            doc = {
                "id": new_id(), "code": f"GC-{secrets.token_hex(4).upper()}",
                "initial_balance": round(body.balance, 2), "balance": round(body.balance, 2),
                "customer_id": body.customer_id, "customer_name": body.customer_name or "",
                "status": "active", "expires_at": body.expires_at,
                "notes": body.notes or "",
                "issued_by": user.get("name", ""), "created_at": _now(), "updated_at": _now(),
            }
            try:
                await db.gift_cards.insert_one(doc)
                break
            except DuplicateKeyError:
                doc = None
        if doc is None:
            raise HTTPException(status_code=500, detail="تعذر توليد كود فريد — أعد المحاولة")
        await _tx(doc, "issue", body.balance, body.balance, user, notes=body.notes)
        doc.pop("_id", None)
        return doc

    # ── List ──
    @router.get("")
    async def list_cards(status: Optional[str] = None, search: str = "",
                         page: int = 1, page_size: int = 50,
                         user: dict = Depends(require_tenant)):
        query = {}
        if status and status != "all":
            if status not in CARD_STATUSES:
                raise HTTPException(status_code=400, detail="حالة غير معروفة")
            query["status"] = status
        if search:
            # P586-005: escape the needle — a raw "[" was a MongoServerError
            safe = re.escape(search)
            query["$or"] = [{"code": {"$regex": safe, "$options": "i"}},
                            {"customer_name": {"$regex": safe, "$options": "i"}}]
        page = max(1, page)
        page_size = max(1, min(page_size, 200))
        total = await db.gift_cards.count_documents(query)
        items = await db.gift_cards.find(query, {"_id": 0}) \
            .sort("created_at", -1).skip((page - 1) * page_size).limit(page_size).to_list(page_size)
        # P586-007: a legacy NaN balance must not blind the list
        items = [sanitize_gift_card_numbers(i) for i in items]
        return {"items": items, "total": total, "page": page, "page_size": page_size}

    # ── Stats ──
    @router.get("/stats")
    async def card_stats(user: dict = Depends(require_tenant)):
        rows = await db.gift_cards.aggregate([
            {"$group": {"_id": "$status", "n": {"$sum": 1},
                        "balance": {"$sum": "$balance"}, "issued": {"$sum": "$initial_balance"}}},
        ]).to_list(10000)
        # P586-007: one legacy NaN balance poisons the whole group sum —
        # clamp the aggregate (reads 0, never NaN -> strict-JSON 500)
        by_status = {r["_id"]: {"count": r["n"], "balance": round(finite_or_zero(r["balance"]), 2),
                                "issued": round(finite_or_zero(r["issued"]), 2)} for r in rows}
        outstanding = round(sum(v["balance"] for k, v in by_status.items()
                                if k in ("active",)), 2)
        return {"by_status": by_status, "outstanding_liability": outstanding,
                "total_cards": sum(v["count"] for v in by_status.values())}

    # ── Balance check by code (POS flow) ──
    @router.get("/check/{code}")
    async def check_balance(code: str, user: dict = Depends(require_tenant)):
        card = await db.gift_cards.find_one({"code": code.strip().upper()}, {"_id": 0})
        if not card:
            raise HTTPException(status_code=404, detail="البطاقة غير موجودة")
        card = sanitize_gift_card_numbers(card)  # P586-007
        card["status"] = _fresh_status(card)
        return {"code": card["code"], "balance": card["balance"], "status": card["status"],
                "customer_name": card.get("customer_name", ""), "expires_at": card.get("expires_at")}

    # ── Card transactions ──
    @router.get("/{card_id}/transactions")
    async def card_transactions(card_id: str, user: dict = Depends(require_tenant)):
        txs = await db.gift_card_transactions.find({"card_id": card_id}, {"_id": 0}) \
            .sort("created_at", -1).to_list(5000)  # p647-011
        # p600-010: clamp legacy non-finite amounts on the read surface too
        return {"items": [sanitize_finite_tree(t) for t in txs]}

    # ── Top up ──
    @router.post("/{card_id}/topup")
    async def topup_card(card_id: str, body: TopupIn, user: dict = Depends(get_tenant_admin)):
        # p544: expiry must gate topup too — check/redeem compute the fresh
        # status from expires_at, but the stored status lags, so an expired card
        # still matched the claim filter and accepted money it can never spend.
        # p605-001: fail CLOSED on a legacy-poisoned stored balance — a NaN
        # balance used to absorb the $inc (staying NaN), commit a topup ledger
        # row with balance_after=NaN, and then crash the response (money
        # accepted against a poisoned ledger — write-then-500 measured).
        _pre = await db.gift_cards.find_one({"id": card_id}, {"_id": 0, "balance": 1})
        if _pre is not None:
            _bal = _pre.get("balance", 0)
            if (isinstance(_bal, bool) or not isinstance(_bal, (int, float))
                    or not math.isfinite(float(_bal))):
                raise HTTPException(status_code=409,
                                    detail="رصيد البطاقة المخزن تالف — راجع الدعم لإصلاح البيانات")
        card = await db.gift_cards.find_one_and_update(
            {"id": card_id, "status": {"$in": ["active", "depleted"]},
             "$or": [{"expires_at": None}, {"expires_at": {"$exists": False}},
                     {"expires_at": {"$gt": _now()}}]},
            {"$inc": {"balance": round(body.amount, 2)}, "$set": {"updated_at": _now(), "status": "active"}},
            return_document=True)
        if not card:
            raise HTTPException(status_code=400, detail="البطاقة غير موجودة أو معطلة أو منتهية")
        await _tx(card, "topup", body.amount, card["balance"], user, notes=body.notes)
        card.pop("_id", None)
        return card

    # ── Redeem (atomic balance guard; idempotent per sale_id) ──
    @router.post("/redeem")
    async def redeem(body: RedeemIn, user: dict = Depends(_perm("sales.add"))):
        await _ensure_index()
        code = body.code.strip().upper()
        if body.sale_id:
            dup = await db.gift_card_transactions.find_one(
                {"type": "redeem", "sale_id": body.sale_id, "card_code": code}, {"_id": 1})
            if dup:
                raise HTTPException(status_code=400, detail="هذه البطاقة استُخدمت مسبقاً في هذه الفاتورة")
        card = await db.gift_cards.find_one({"code": code})
        if not card:
            raise HTTPException(status_code=404, detail="البطاقة غير موجودة")
        if _fresh_status(card) != "active":
            raise HTTPException(status_code=400, detail="البطاقة غير صالحة (معطلة/منتهية/مرهونة)")
        updated = await db.gift_cards.find_one_and_update(
            {"code": code, "balance": {"$gte": round(body.amount, 2)}, "status": "active"},
            {"$inc": {"balance": -round(body.amount, 2)}, "$set": {"updated_at": _now()}},
            return_document=True)
        if not updated:
            raise HTTPException(status_code=400, detail="الرصيد غير كافٍ")
        # Reflect depletion in the stored status
        if updated["balance"] <= 0:
            await db.gift_cards.update_one({"id": updated["id"]}, {"$set": {"status": "depleted"}})
            updated["status"] = "depleted"
        # p502: the redeem tx insert is the atomic idempotency gate (unique
        # partial index redeem_sale_unique). On a concurrent duplicate the
        # insert loses the race — refund the debited amount, then 400.
        from pymongo.errors import DuplicateKeyError
        try:
            await _tx(updated, "redeem", -body.amount, updated["balance"], user, sale_id=body.sale_id)
        except DuplicateKeyError:
            await db.gift_cards.find_one_and_update(
                {"id": updated["id"]},
                {"$inc": {"balance": round(body.amount, 2)},
                 "$set": {"status": "active", "updated_at": _now()}})
            raise HTTPException(status_code=400, detail="هذه البطاقة استُخدمت مسبقاً في هذه الفاتورة")
        return {"code": code, "redeemed": round(body.amount, 2),
                "remaining_balance": round(updated["balance"], 2), "status": updated["status"]}

    # ── Enable / disable ──
    @router.post("/{card_id}/toggle")
    async def toggle_card(card_id: str, user: dict = Depends(get_tenant_admin)):
        card = await db.gift_cards.find_one({"id": card_id})
        if not card:
            raise HTTPException(status_code=404, detail="البطاقة غير موجودة")
        new_status = "disabled" if card.get("status") != "disabled" else (
            "depleted" if (card.get("balance") or 0) <= 0 else "active")
        await db.gift_cards.update_one({"id": card_id},
                                       {"$set": {"status": new_status, "updated_at": _now()}})
        return {"id": card_id, "status": new_status}

    # ── Admin adjust (signed, reason mandatory) ──
    @router.post("/{card_id}/adjust")
    async def adjust_card(card_id: str, body: AdjustIn, user: dict = Depends(get_tenant_admin)):
        amount = round(body.amount, 2)
        if amount == 0 or abs(amount) > 10_000_000:
            raise HTTPException(status_code=400, detail="مبلغ غير صالح")
        # p544: atomic guarded $inc — the old read-compute-SET lost concurrent
        # adjustments (proven: 4 concurrent +25 left balance 150 with a ledger
        # showing 200). Bounds live inside the claim filter itself.
        filt = {"id": card_id}
        if amount < 0:
            filt["balance"] = {"$gte": -amount}
        else:
            filt["balance"] = {"$lte": 10_000_000 - amount}
        card = await db.gift_cards.find_one_and_update(
            filt, {"$inc": {"balance": amount}, "$set": {"updated_at": _now()}},
            return_document=True)
        if not card:
            exists = await db.gift_cards.find_one({"id": card_id}, {"_id": 0, "balance": 1})
            if not exists:
                raise HTTPException(status_code=404, detail="البطاقة غير موجودة")
            raise HTTPException(status_code=400, detail="التسوية تخرج الرصيد عن النطاق المسموح")
        new_balance = card["balance"]
        new_status = ("disabled" if card.get("status") == "disabled"
                      else ("depleted" if new_balance <= 0 else "active"))
        if new_status != card.get("status"):
            await db.gift_cards.update_one({"id": card_id},
                                           {"$set": {"status": new_status, "updated_at": _now()}})
            card["status"] = new_status
        await _tx(card, "adjust", amount, new_balance, user, notes=body.reason)
        return {"id": card_id, "balance": new_balance}

    return router
