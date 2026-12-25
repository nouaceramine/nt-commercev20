
from fastapi import APIRouter, Depends, HTTPException
import math
import re
from repositories.base_repository import BaseRepository
import logging

logger = logging.getLogger(__name__)

# p492: fields a client may never write — identity and timestamps are
# server-owned (mass-assignment guard for the raw-dict payloads below).
_PROTECTED_FIELDS = {"id", "_id", "created_at", "updated_at"}

# p615-001: the raw-dict surface stored NaN/Inf/1e308/text in numeric promo
# fields silently — create even crashed strict-JSON AFTER the commit
# (write-then-500). Wall every known numeric field finite+capped BEFORE any
# write (P604-001 class ceilings on a schema-less surface).
_PROMO_NUMERIC_FIELDS = ("discount_value", "discount_percent", "value",
                         "min_purchase", "max_discount", "usage_limit",
                         "usage_count")
_PROMO_NUMERIC_CAP = 1e12


def _wall_promo_numbers(payload: dict) -> None:
    """Reject non-numeric / non-finite / over-cap values with 400."""
    for f in _PROMO_NUMERIC_FIELDS:
        if f not in payload or payload[f] is None:
            continue
        v = payload[f]
        bad = (isinstance(v, bool) or not isinstance(v, (int, float))
               or (isinstance(v, float) and not math.isfinite(v))
               or abs(v) > _PROMO_NUMERIC_CAP)
        if bad:
            raise HTTPException(status_code=400,
                                detail=f"قيمة الحقل الرقمي «{f}» غير صالحة")


def _sanitize_promo_numbers(doc: dict) -> dict:
    """p615-002: legacy NaN/Inf in numeric promo fields display as 0 — one
    poisoned document must not blind the whole list (strict-JSON 500)."""
    for f in _PROMO_NUMERIC_FIELDS:
        v = doc.get(f)
        if isinstance(v, float) and not math.isfinite(v):
            doc[f] = 0.0
    return doc


def create_promotions_routes(db, require_tenant, get_tenant_admin):
    repo = BaseRepository(lambda: db["promotions"])  # lazy: resolve per-request (tenant-aware)
    router = APIRouter(prefix="/promotions", tags=["Promotions"], deprecated=True)

    async def _assert_code_available(code: str, exclude_id: str = ""):
        """p565: coupon codes are unique case-insensitively — the restaurant
        consumer matches case-insensitively, so two codes differing only by
        case would collide at lookup time."""
        query = {"code": {"$regex": f"^{re.escape(code)}$", "$options": "i"}}
        if exclude_id:
            query["id"] = {"$ne": exclude_id}
        clash = await db["promotions"].find_one(query, {"_id": 0, "id": 1})
        if clash:
            raise HTTPException(status_code=409, detail="رمز الكوبون مستعمل مسبقاً")

    @router.get("")
    async def list_items(skip: int = 0, limit: int = 100, user=Depends(require_tenant)):
        items = await repo.find_all(skip=skip, limit=limit, sort_field="created_at")
        return {"items": [_sanitize_promo_numbers(i) for i in items]}

    @router.post("")
    async def create_item(data: dict, admin=Depends(get_tenant_admin)):
        # p492: writes are admin-only; identity/timestamps are server-owned.
        payload = {k: v for k, v in (data or {}).items() if k not in _PROTECTED_FIELDS}
        if not payload:
            raise HTTPException(status_code=400, detail="بيانات العرض الترويجي فارغة")
        _wall_promo_numbers(payload)  # p615-001
        if isinstance(payload.get("code"), str) and payload["code"].strip():
            payload["code"] = payload["code"].strip()
            await _assert_code_available(payload["code"])
        return await repo.create(payload)

    @router.patch("/{id}")
    async def update_item(id: str, data: dict, admin=Depends(get_tenant_admin)):
        # p492: 404 only when the document is truly absent — previously a
        # no-op PATCH returned 404 because modified_count was 0.
        existing = await repo.find_by_id(id)
        if not existing:
            raise HTTPException(status_code=404, detail="Not found")
        payload = {k: v for k, v in (data or {}).items() if k not in _PROTECTED_FIELDS}
        if not payload:
            raise HTTPException(status_code=400, detail="لا توجد حقول قابلة للتحديث")
        _wall_promo_numbers(payload)  # p615-001
        if isinstance(payload.get("code"), str) and payload["code"].strip():
            payload["code"] = payload["code"].strip()
            await _assert_code_available(payload["code"], exclude_id=id)
        await repo.update(id, payload)
        return {"success": True}

    @router.delete("/{id}")
    async def delete_item(id: str, admin=Depends(get_tenant_admin)):
        success = await repo.delete(id)
        if not success:
            raise HTTPException(status_code=404, detail="Not found")
        return {"success": True}

    return router
