"""Platform Catalog Routes — Admin manages IPTV/digital packages for tenants to buy."""
from fastapi import APIRouter, HTTPException, Depends
from datetime import datetime, timezone
import math
import uuid

from config.database import db
from utils.money import sanitize_finite_tree
from .helpers import get_super_admin

router = APIRouter(tags=["Platform Catalog"])

# P591-001: write-wall — the admin API itself manufactured legacy poison
# (NaN/Inf stored, then every read surface 500ed). Prices are finite,
# non-negative and ceilinged (the P589-001 ceiling doctrine).
_PRICE_CEILING = 1e12


def _clean_price(v, field):
    if v is None:
        return 0.0
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"السعر غير صالح ({field})")
    if not math.isfinite(f):
        raise HTTPException(status_code=400, detail=f"السعر غير صالح ({field})")
    if f < 0:
        raise HTTPException(status_code=400, detail="السعر يجب ألا يكون سالباً")
    if f > _PRICE_CEILING:
        raise HTTPException(status_code=400, detail="السعر يتجاوز الحد المسموح")
    return f


@router.get("/saas/platform-catalog")
async def list_platform_catalog(admin: dict = Depends(get_super_admin)):
    """List all platform catalog items (admin view — includes inactive)."""
    items = await db.platform_digital_catalog.find({}, {"_id": 0}).sort("created_at", -1).to_list(1000)
    # P591-003: legacy-poison read defense — one pre-write-wall NaN price
    # blinded this list (strict-JSON 500) for the whole platform.
    return sanitize_finite_tree(items)


@router.post("/saas/platform-catalog", status_code=201)
async def create_platform_catalog_item(payload: dict, admin: dict = Depends(get_super_admin)):
    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="اسم الباقة مطلوب")
    now = datetime.now(timezone.utc).isoformat()
    doc = {
        "id": str(uuid.uuid4()),
        "name": name,
        "category": payload.get("category") or "iptv",
        "server_name": payload.get("server_name") or "",
        "supplier_name": payload.get("supplier_name") or "",
        "duration_months": payload.get("duration_months"),
        "cost_price": _clean_price(payload.get("cost_price"), "cost_price"),
        "sell_price": _clean_price(payload.get("sell_price"), "sell_price"),
        "description": payload.get("description") or "",
        "active": payload.get("active", True),
        "created_by": admin.get("email", ""),
        "created_at": now,
        "updated_at": now,
    }
    await db.platform_digital_catalog.insert_one(dict(doc))
    doc.pop("_id", None)
    return doc


@router.put("/saas/platform-catalog/{item_id}")
async def update_platform_catalog_item(item_id: str, payload: dict, admin: dict = Depends(get_super_admin)):
    item = await db.platform_digital_catalog.find_one({"id": item_id})
    if not item:
        raise HTTPException(status_code=404, detail="الباقة غير موجودة")
    update = {k: v for k, v in payload.items() if k not in ("id", "_id", "created_at", "created_by")}
    for fld in ("cost_price", "sell_price"):
        if fld in update:
            update[fld] = _clean_price(update[fld], fld)
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    await db.platform_digital_catalog.update_one({"id": item_id}, {"$set": update})
    return await db.platform_digital_catalog.find_one({"id": item_id}, {"_id": 0})


@router.delete("/saas/platform-catalog/{item_id}")
async def delete_platform_catalog_item(item_id: str, admin: dict = Depends(get_super_admin)):
    res = await db.platform_digital_catalog.delete_one({"id": item_id})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="الباقة غير موجودة")
    return {"ok": True}
