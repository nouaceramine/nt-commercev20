"""E-Commerce Hub: referral program (p245).

Competitor parity (EcoManager affiliates): the merchant hands referral codes
to partners/customers; orders created with a code attach to the referrer
(reward terms snapshotted on the order), the reward is booked automatically
when the order is delivered (event consumer handle_referral_outcome), and the
merchant settles with a payout that marks due rewards as paid.

  POST   /api/ecom/referrals                 — create code
  GET    /api/ecom/referrals                 — list + live stats
  PUT    /api/ecom/referrals/{id}            — edit / toggle active
  DELETE /api/ecom/referrals/{id}            — only if never used
  GET    /api/ecom/referrals/{id}/rewards    — reward ledger
  POST   /api/ecom/referrals/{id}/payout     — pay out all due rewards
"""
from datetime import datetime, timezone
from typing import Optional
import logging
import math
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from pymongo.errors import DuplicateKeyError, PyMongoError

from config.database import db
from utils.auth import require_tenant
from utils.money import FINITE_BAND as _FINITE_BAND

from utils.permissions import create_cashier_block


# p528: UI shows AccessDenied to cashier for every ecom-hub page — the
# backing tenant APIs must enforce the same boundary (defense in depth).
block_cashier = create_cashier_block(require_tenant)
from routes.ecom.constants import require_ecom_feature

logger = logging.getLogger(__name__)
router = APIRouter(tags=["E-Commerce Referrals"])

REWARD_TYPES = ("fixed", "percent")

# P642-001: money ceiling (P603-005/P624 doctrine — finite is not a cap):
# a fixed reward of 1e308 was stored and saturated every payout sum to inf.
_MONEY_CEILING = 1e12


def _bounded_text(value, label, max_len):
    """P642-012: bounded texts (P600-004 doctrine) — 100KB names were stored."""
    if value and len(value) > max_len:
        raise HTTPException(status_code=400,
                            detail=f"{label}: الحد الأقصى {max_len} حرف")

_code_idx_ready = set()  # p561: lazy unique code index — PER DB (tenant dbs
# are dropped/recreated; a process-global flag would skip every later tenant)


async def _ensure_code_index():
    """p561: the startup index run only covers DBs existing at boot — tenants
    created later raced duplicate codes (proven: 2-3 docs from one x6 burst);
    on older DBs the startup index turns the loser into a 500. Lazy, idempotent,
    never fatal: with legacy duplicates the read-check below still applies."""
    name = getattr(db, "name", "?")
    if name in _code_idx_ready:
        return
    try:
        await db.ecom_referrals.create_index("code", unique=True, name="p561_referral_code")
    except PyMongoError as exc:
        logger.warning("referral code index: %s", exc)
    _code_idx_ready.add(name)


class ReferralIn(BaseModel):
    name: str
    phone: Optional[str] = ""
    code: Optional[str] = ""
    reward_type: str = "fixed"
    reward_value: float = 0
    notes: Optional[str] = ""


class ReferralUpdate(BaseModel):
    name: Optional[str] = None
    phone: Optional[str] = None
    reward_type: Optional[str] = None
    reward_value: Optional[float] = None
    active: Optional[bool] = None
    notes: Optional[str] = None


async def resolve_referral(code: str) -> Optional[dict]:
    """Active referral by code (case-insensitive) — used by order creation paths."""
    code = (code or "").strip().upper()
    if not code:
        return None
    return await db.ecom_referrals.find_one(
        {"code": code, "active": {"$ne": False}}, {"_id": 0})


def _validate_reward(reward_type: str, reward_value: float):
    if reward_type not in REWARD_TYPES:
        raise HTTPException(status_code=400, detail="نوع المكافأة fixed أو percent فقط")
    # p507-005: NaN slipped past `reward_value < 0` (NaN compares False) and was
    # stored, poisoning every reward/payout computation downstream.
    if not math.isfinite(float(reward_value)):
        raise HTTPException(status_code=400, detail="قيمة المكافأة غير صالحة")
    if reward_value < 0:
        raise HTTPException(status_code=400, detail="قيمة المكافأة سالبة")
    if reward_type == "percent" and reward_value > 100:
        raise HTTPException(status_code=400, detail="النسبة لا تتجاوز 100%")
    if reward_value > _MONEY_CEILING:
        raise HTTPException(status_code=400, detail="قيمة المكافأة غير صالحة")


@router.post("/ecom/referrals")
async def create_referral(body: ReferralIn, user: dict = Depends(block_cashier)):
    await require_ecom_feature(user)
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="اسم المُحيل مطلوب")
    _validate_reward(body.reward_type, body.reward_value)
    code = (body.code or "").strip().upper()
    if not code:
        code = f"REF-{uuid.uuid4().hex[:6].upper()}"
    _bounded_text(name, "الاسم", 200)
    _bounded_text((body.phone or "").strip(), "الهاتف", 50)
    _bounded_text((body.notes or "").strip(), "الملاحظات", 1000)
    _bounded_text(code, "رمز الإحالة", 50)
    await _ensure_code_index()
    if await db.ecom_referrals.find_one({"code": code}):
        raise HTTPException(status_code=409, detail="رمز الإحالة مستخدم من قبل")
    now = datetime.now(timezone.utc).isoformat()
    doc = {
        "id": str(uuid.uuid4()),
        "code": code,
        "name": name,
        "phone": (body.phone or "").strip(),
        "reward_type": body.reward_type,
        "reward_value": round(float(body.reward_value), 2),
        "active": True,
        "notes": (body.notes or "").strip(),
        "created_by": user.get("id"),
        "created_at": now,
        "updated_at": now,
    }
    try:
        await db.ecom_referrals.insert_one(doc)
    except DuplicateKeyError:
        # p561: lost the concurrent-create race at the index — clean 409, no 500
        raise HTTPException(status_code=409, detail="رمز الإحالة مستخدم من قبل")
    doc.pop("_id", None)
    return {"ok": True, "referral": doc}


@router.get("/ecom/referrals")
async def list_referrals(user: dict = Depends(block_cashier)):
    await require_ecom_feature(user)
    # P642-013: cap-blindness parity (p492/P640-006) — 505 real referrals
    # were silently truncated to 500.
    refs = await db.ecom_referrals.find({}, {"_id": 0}).sort("created_at", -1).to_list(2500)
    for r in refs:
        rid = r["id"]
        r["orders_count"] = await db.ecom_orders.count_documents({"referral_id": rid})
        r["delivered_count"] = await db.ecom_orders.count_documents(
            {"referral_id": rid, "status": "delivered"})
        agg = db.ecom_referral_rewards.aggregate([
            # P642-005: FINITE_BAND before $sum (P581-001/P641-004 doctrine) —
            # one NaN-poisoned amount NaN'd the whole aggregate and crashed
            # the merchant list page with a strict-JSON 500.
            {"$match": {"referral_id": rid, "amount": _FINITE_BAND}},
            {"$group": {"_id": "$status", "total": {"$sum": "$amount"}}},
        ])
        sums = {row["_id"]: row["total"] async for row in agg}
        r["reward_due"] = round(sums.get("due", 0.0), 2)
        r["reward_paid"] = round(sums.get("paid", 0.0), 2)
        r["reward_cancelled"] = round(sums.get("cancelled", 0.0), 2)
    return {"items": refs}


@router.put("/ecom/referrals/{rid}")
async def update_referral(rid: str, body: ReferralUpdate, user: dict = Depends(block_cashier)):
    await require_ecom_feature(user)
    ref = await db.ecom_referrals.find_one({"id": rid})
    if not ref:
        raise HTTPException(status_code=404, detail="الإحالة غير موجودة")
    updates = {}
    if body.name is not None:
        if not body.name.strip():
            raise HTTPException(status_code=400, detail="الاسم فارغ")
        _bounded_text(body.name.strip(), "الاسم", 200)
        updates["name"] = body.name.strip()
    if body.phone is not None:
        _bounded_text(body.phone.strip(), "الهاتف", 50)
        updates["phone"] = body.phone.strip()
    if body.notes is not None:
        _bounded_text(body.notes.strip(), "الملاحظات", 1000)
        updates["notes"] = body.notes.strip()
    if body.active is not None:
        updates["active"] = bool(body.active)
    rt = body.reward_type if body.reward_type is not None else ref.get("reward_type", "fixed")
    # P642-004: a legacy text-poisoned stored value used to ValueError => 500
    # even when the edit only toggled `active` (fail-closed 400 doctrine,
    # p587-004/P641-003). Passing reward_value explicitly repairs the doc.
    if body.reward_value is not None:
        rv = float(body.reward_value)
    else:
        try:
            rv = float(ref.get("reward_value") or 0)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="قيمة المكافأة المخزنة تالفة — مرّر reward_value لتصحيحها")
    _validate_reward(rt, float(rv))
    updates["reward_type"] = rt
    updates["reward_value"] = round(float(rv), 2)
    updates["updated_at"] = datetime.now(timezone.utc).isoformat()
    await db.ecom_referrals.update_one({"id": rid}, {"$set": updates})
    return {"ok": True}


@router.delete("/ecom/referrals/{rid}")
async def delete_referral(rid: str, user: dict = Depends(block_cashier)):
    await require_ecom_feature(user)
    if await db.ecom_orders.count_documents({"referral_id": rid}):
        raise HTTPException(status_code=409, detail="الإحالة مرتبطة بطلبات — عطّلوها بدل الحذف")
    res = await db.ecom_referrals.delete_one({"id": rid})
    if not res.deleted_count:
        raise HTTPException(status_code=404, detail="الإحالة غير موجودة")
    return {"ok": True}


@router.get("/ecom/referrals/{rid}/rewards")
async def referral_rewards(rid: str, user: dict = Depends(block_cashier)):
    await require_ecom_feature(user)
    if not await db.ecom_referrals.find_one({"id": rid}):
        raise HTTPException(status_code=404, detail="الإحالة غير موجودة")
    rewards = await db.ecom_referral_rewards.find(
        {"referral_id": rid}, {"_id": 0}).sort("created_at", -1).to_list(2500)
    payouts = await db.ecom_referral_payouts.find(
        {"referral_id": rid}, {"_id": 0}).sort("created_at", -1).to_list(1000)
    return {"rewards": rewards, "payouts": payouts}


@router.post("/ecom/referrals/{rid}/payout")
async def payout_referral(rid: str, user: dict = Depends(block_cashier)):
    await require_ecom_feature(user)
    ref = await db.ecom_referrals.find_one({"id": rid}, {"_id": 0})
    if not ref:
        raise HTTPException(status_code=404, detail="الإحالة غير موجودة")
    now = datetime.now(timezone.utc).isoformat()
    # p507-009: atomically claim the due rewards BEFORE writing the payout doc.
    # The old find-then-write let 6 concurrent payouts all read the same due
    # set and insert 6 payout docs (double payment risk).
    claim_id = str(uuid.uuid4())
    claimed = await db.ecom_referral_rewards.update_many(
        {"referral_id": rid, "status": "due"},
        {"$set": {"status": "paying", "payout_claim_id": claim_id}})
    if claimed.modified_count == 0:
        raise HTTPException(status_code=400, detail="لا مكافآت مستحقة")
    # P642-003: fetch EVERY claimed reward — the old to_list(1000) stamped
    # rewards #1001+ as paid without counting them in the payout total nor
    # listing them in reward_ids (silent money loss, P641-009 family).
    due = await db.ecom_referral_rewards.find(
        {"payout_claim_id": claim_id}, {"_id": 0, "id": 1, "amount": 1}
    ).to_list(max(claimed.modified_count, 1))
    try:
        total = round(sum(float(r["amount"]) for r in due), 2)
        if not math.isfinite(total):
            raise ValueError("non-finite reward amount")
    except (TypeError, ValueError, KeyError):
        # P642-002: fail closed AND release the claim — the old code 500ed
        # here, leaving the rewards stuck "paying" forever (referral claims
        # have no stale recovery): every later payout lied "لا مكافآت مستحقة".
        await db.ecom_referral_rewards.update_many(
            {"payout_claim_id": claim_id},
            {"$set": {"status": "due"}, "$unset": {"payout_claim_id": ""}})
        raise HTTPException(status_code=400, detail="مكافأة تالفة القيمة — راجع الدعم لإصلاح البيانات")
    payout = {
        "id": str(uuid.uuid4()),
        "referral_id": rid,
        "amount": total,
        "reward_ids": [r["id"] for r in due],
        "created_by": user.get("id"),
        "created_at": now,
    }
    try:
        await db.ecom_referral_payouts.insert_one(payout)
        await db.ecom_referral_rewards.update_many(
            {"payout_claim_id": claim_id},
            {"$set": {"status": "paid", "paid_at": now, "payout_id": payout["id"]},
             "$unset": {"payout_claim_id": ""}})
    except Exception:
        # release the claim so rewards never get stuck in "paying"
        await db.ecom_referral_rewards.update_many(
            {"payout_claim_id": claim_id},
            {"$set": {"status": "due"}, "$unset": {"payout_claim_id": ""}})
        raise
    payout.pop("_id", None)
    return {"ok": True, "payout": payout}
