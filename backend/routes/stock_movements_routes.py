# -*- coding: utf-8 -*-
"""p654/F1: واجهة قراءة دفتر حركات المخزون (stock_movements)."""
from fastapi import APIRouter, Depends, Query

from services.stock_ledger import SOURCES
from utils.money import finite_or_zero as _fz

_index_ready = False


def create_stock_movements_routes(db, get_current_user, get_tenant_admin,
                                  require_tenant) -> dict:
    router = APIRouter(prefix="/stock-movements", tags=["stock-movements"])

    async def _ensure_index():
        # p654: فهارس القراءة — كسولة وذات محاولة واحدة، الفشل لا يكسر القراءة
        global _index_ready
        if _index_ready:
            return
        _index_ready = True
        try:
            await db.stock_movements.create_index(
                [("product_id", 1), ("created_at", -1)])
            await db.stock_movements.create_index(
                [("source", 1), ("created_at", -1)])
        except Exception:
            pass

    @router.get("")
    async def list_movements(
        product_id: str = None,
        source: str = None,
        days: int = Query(30, ge=1, le=365),
        limit: int = Query(100, ge=1, le=500),
        admin: dict = Depends(get_tenant_admin),
    ):
        """حركات المخزون — الأحدث أولاً، مع اسم المنتج ومجاميع الدخول/الخروج."""
        await _ensure_index()
        from datetime import datetime, timezone, timedelta
        since = (datetime.now(timezone.utc)
                 - timedelta(days=days)).isoformat()
        q = {"created_at": {"$gte": since}}
        if product_id:
            q["product_id"] = product_id
        if source and source in SOURCES:
            q["source"] = source
        rows = await db.stock_movements.find(
            q, {"_id": 0}).sort("created_at", -1).to_list(limit)
        pids = list({r.get("product_id") for r in rows if r.get("product_id")})
        names = {}
        if pids:
            async for p in db.products.find(
                    {"id": {"$in": pids}},
                    {"_id": 0, "id": 1, "name_ar": 1, "name_en": 1}):
                names[p["id"]] = p.get("name_ar") or p.get("name_en") or ""
        tin = tout = 0.0
        for r in rows:
            r["product_name"] = names.get(r.get("product_id"), "")
            ch = _fz(r.get("change"))
            if ch > 0:
                tin += ch
            else:
                tout += -ch
        return {
            "days": days, "count": len(rows),
            "total_in": round(tin, 4), "total_out": round(tout, 4),
            "movements": rows,
        }

    return {"stock_movements_router": router}
