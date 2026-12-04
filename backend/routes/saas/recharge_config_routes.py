"""Recharge Config Routes — Admin manages operator commissions + monitors all-tenant recharges."""
import math

from fastapi import APIRouter, Depends, HTTPException
from datetime import datetime, timezone

from config.database import db, main_db
from utils.money import finite_or_zero, sanitize_finite_tree
from .helpers import get_super_admin

router = APIRouter(tags=["Recharge Config"])


def _clean_commission(v):
    """P591-004: write-wall — NaN/negative/>100 commissions were upserted
    (response 500 AFTER the write) and blinded both the admin config and every
    tenant's /recharge/config."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="النسبة غير صالحة")
    if not math.isfinite(f) or f < 0 or f > 100:
        raise HTTPException(status_code=400, detail="النسبة غير صالحة")
    return f


def _finite_or_default(v, default):
    """Read-side fallback for legacy poisoned overrides (P591-004)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default

DEFAULT_OPERATORS = {
    "mobilis": {"name": "موبيليس", "name_en": "Mobilis", "commission": 3, "platform_commission": 3, "amounts": [100, 200, 500, 1000, 2000, 5000]},
    "djezzy":  {"name": "جازي",    "name_en": "Djezzy",  "commission": 3, "platform_commission": 3, "amounts": [100, 200, 500, 1000, 2000, 5000]},
    "ooredoo": {"name": "أوريدو",  "name_en": "Ooredoo", "commission": 3, "platform_commission": 3, "amounts": [100, 200, 500, 1000, 2000, 5000]},
    "idoom":   {"name": "إيدوم",   "name_en": "Idoom",   "commission": 2, "platform_commission": 2, "amounts": [1000, 1500, 2000, 2500, 3000, 4000, 5000]},
}


async def _get_operator_doc(operator_key: str) -> dict:
    doc = await db.recharge_operator_config.find_one({"operator": operator_key}, {"_id": 0})
    if not doc:
        d = DEFAULT_OPERATORS.get(operator_key, {})
        return {"operator": operator_key, **d}
    return doc


@router.get("/saas/recharge-config")
async def get_recharge_config(admin: dict = Depends(get_super_admin)):
    """Get all operator configs (DB overrides merged with defaults)."""
    result = []
    for key, defaults in DEFAULT_OPERATORS.items():
        doc = await db.recharge_operator_config.find_one({"operator": key}, {"_id": 0})
        if doc:
            merged = {**defaults, **doc}
            # P591-004: legacy poisoned override falls back to the default
            for k in ("commission", "platform_commission"):
                if k in doc:
                    merged[k] = _finite_or_default(doc.get(k), defaults.get(k, 0))
        else:
            merged = {"operator": key, **defaults}
        result.append(merged)
    return result


@router.put("/saas/recharge-config/{operator_key}")
async def update_operator_config(operator_key: str, body: dict, admin: dict = Depends(get_super_admin)):
    """Admin: update commission rate and/or available amounts for an operator."""
    if operator_key not in DEFAULT_OPERATORS:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="شركة الاتصالات غير موجودة")

    update = {"updated_at": datetime.now(timezone.utc).isoformat(), "updated_by": admin.get("email", "")}
    if "commission" in body:
        update["commission"] = _clean_commission(body["commission"])
    if "platform_commission" in body:
        update["platform_commission"] = _clean_commission(body["platform_commission"])
    if "amounts" in body and isinstance(body["amounts"], list):
        update["amounts"] = [int(a) for a in body["amounts"] if str(a).isdigit()]

    await db.recharge_operator_config.update_one(
        {"operator": operator_key},
        {"$set": {"operator": operator_key, **update}},
        upsert=True,
    )
    return await _get_operator_doc(operator_key)


@router.get("/saas/recharge-transactions")
async def get_all_recharge_transactions(
    limit: int = 100,
    admin: dict = Depends(get_super_admin)
):
    """Admin: get recent recharge wallet transactions across all tenants."""
    # P591-005: clamp — limit=-5 crashed pymongo, and an unbounded one read
    # the whole ledger (the P572/P574 skip-limit doctrine).
    limit = max(1, min(limit, 500))
    txns = await main_db.wallet_transactions.find(
        {"reference_type": "recharge"},
        {"_id": 0}
    ).sort("created_at", -1).limit(limit).to_list(limit)

    total_count = await main_db.wallet_transactions.count_documents({"reference_type": "recharge"})
    total_amount = 0.0
    async for t in main_db.wallet_transactions.find({"reference_type": "recharge"}, {"amount": 1, "_id": 0}):
        # P591-005: float() crashed on legacy TEXT rows and NaN blinded the
        # whole endpoint (strict-JSON 500) — sanitize both.
        total_amount += finite_or_zero(t.get("amount", 0))

    return {
        "transactions": sanitize_finite_tree(txns),
        "total_count": total_count,
        "total_amount": round(total_amount, 2),
    }
