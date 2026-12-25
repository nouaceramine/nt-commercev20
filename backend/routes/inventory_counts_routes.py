# -*- coding: utf-8 -*-
"""p655/F2: الجرد الدوري — جلسة عدّ فعلي ومطابقة الفروقات.

التدفق:
1. POST /inventory-counts        → فتح جلسة جرد بلقطة رصيد لحظية (system_qty).
2. PUT  /inventory-counts/{id}/lines → إدخال المعدود فعليًا (counted_qty).
3. POST /inventory-counts/{id}/close → ترحيل الفروقات: تصحيح الرصيد + حركة
   adjust في دفتر المخزون (p654) + قيد محاسبي للفرق — معاملة واحدة، وبلا
   ترحيل مزدوج (الجلسة المغلقة لا تُغلق مرة أخرى).
"""
import math
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from typing import Optional, List
from pymongo.errors import PyMongoError

from utils.money import finite_or_zero as _fz


class CountLineIn(BaseModel):
    product_id: str
    counted_qty: float = Field(ge=0, le=1e12, allow_inf_nan=False)


class CountCreateIn(BaseModel):
    note: Optional[str] = ""
    # بلا قائمة = جرد كل المنتجات القابلة للتخزين
    product_ids: Optional[List[str]] = None


class LinesUpdateIn(BaseModel):
    lines: List[CountLineIn]


# p655: منطق نقي — حساب فرق السطر (قابل للاختبار)
def _line_variance(system_qty, counted_qty, unit_cost):
    """يرجع (variance, variance_cost): موجب = فائض، سالب = عجز."""
    var = round(float(counted_qty) - float(system_qty), 4)
    return var, round(var * float(unit_cost or 0), 2)


def create_inventory_counts_routes(db, get_current_user, get_tenant_admin,
                                   require_tenant) -> dict:
    router = APIRouter(prefix="/inventory-counts", tags=["inventory-counts"])

    async def _product(pid):
        return await db.products.find_one(
            {"id": pid},
            {"_id": 0, "id": 1, "name_ar": 1, "name_en": 1, "quantity": 1,
             "purchase_price": 1, "avg_cost": 1, "use_average_price": 1,
             "is_non_stockable": 1})

    def _cost(p):
        from services.application.sales_service import _cost_basis  # p650
        return _cost_basis(p) or 0

    @router.post("")
    async def create_count(data: CountCreateIn,
                           admin: dict = Depends(get_tenant_admin)):
        """فتح جلسة جرد — يلتقط الرصيد اللحظي لكل منتج مستهدف."""
        now = datetime.now(timezone.utc).isoformat()
        if data.product_ids:
            ids = list(dict.fromkeys(data.product_ids))[:2000]
            cursor = db.products.find(
                {"id": {"$in": ids}, "is_non_stockable": {"$ne": True}},
                {"_id": 0, "id": 1, "name_ar": 1, "name_en": 1, "quantity": 1,
                 "purchase_price": 1, "avg_cost": 1, "use_average_price": 1})
        else:
            cursor = db.products.find(
                {"is_non_stockable": {"$ne": True}},
                {"_id": 0, "id": 1, "name_ar": 1, "name_en": 1, "quantity": 1,
                 "purchase_price": 1, "avg_cost": 1, "use_average_price": 1})
        lines = []
        async for p in cursor.limit(5000):
            lines.append({
                "product_id": p["id"],
                "product_name": p.get("name_ar") or p.get("name_en") or "",
                "system_qty": _fz(p.get("quantity")),
                "unit_cost": _cost(p),
                "counted_qty": None,  # يُدخله المستخدم
            })
        if not lines:
            raise HTTPException(status_code=400, detail="لا منتجات قابلة للجرد")
        cid = "cnt_" + uuid.uuid4().hex[:12]
        doc = {
            "id": cid, "status": "open",
            "note": (data.note or "").strip(),
            "lines": lines,
            "created_by": admin.get("name") or admin.get("email"),
            "created_at": now, "closed_at": None,
            "total_variance_cost": None,
        }
        await db.inventory_counts.insert_one(dict(doc))
        doc.pop("_id", None)
        return doc

    @router.get("")
    async def list_counts(admin: dict = Depends(get_tenant_admin)):
        rows = await db.inventory_counts.find(
            {}, {"_id": 0, "lines": 0}).sort("created_at", -1).to_list(200)
        return {"counts": rows}

    @router.get("/{count_id}")
    async def get_count(count_id: str,
                        admin: dict = Depends(get_tenant_admin)):
        doc = await db.inventory_counts.find_one(
            {"id": count_id}, {"_id": 0})
        if not doc:
            raise HTTPException(status_code=404, detail="جلسة الجرد غير موجودة")
        return doc

    @router.put("/{count_id}/lines")
    async def update_lines(count_id: str, data: LinesUpdateIn,
                           admin: dict = Depends(get_tenant_admin)):
        """إدخال المعدود فعليًا — سطرًا بسطر أو دفعة (تحديث جزئي مسموح)."""
        doc = await db.inventory_counts.find_one({"id": count_id}, {"_id": 0})
        if not doc:
            raise HTTPException(status_code=404, detail="جلسة الجرد غير موجودة")
        if doc.get("status") != "open":
            raise HTTPException(status_code=409, detail="جلسة الجرد مغلقة")
        known = {l["product_id"]: i for i, l in enumerate(doc["lines"])}
        ops = {}
        for line in data.lines:
            if line.product_id not in known:
                raise HTTPException(
                    status_code=400,
                    detail=f"منتج غير موجود في الجلسة: {line.product_id}")
            ops[f"lines.{known[line.product_id]}.counted_qty"] = line.counted_qty
        await db.inventory_counts.update_one(
            {"id": count_id}, {"$set": ops})
        return {"ok": True, "updated": len(ops)}

    @router.post("/{count_id}/close")
    async def close_count(count_id: str,
                          admin: dict = Depends(get_tenant_admin)):
        """ترحيل الجرد: تصحيح الأرصدة بالفروقات + حركات adjust + قيد — ذرّيًا."""
        from config.database import client as _client
        from services.stock_ledger import record_movement as _rec_mv
        posted = None
        for _attempt in range(5):
            try:
                async with await _client.start_session() as _tx:
                    async with _tx.start_transaction():
                        # المطالبة الذرية: المغلقة لا تُغلق مرتين
                        doc = await db.inventory_counts.find_one_and_update(
                            {"id": count_id, "status": "open"},
                            {"$set": {"status": "closing"}},
                            session=_tx)
                        if not doc:
                            raise HTTPException(
                                status_code=409,
                                detail="الجلسة مغلقة أو غير موجودة")
                        pending = [l for l in doc["lines"]
                                   if l.get("counted_qty") is None]
                        if pending:
                            raise HTTPException(
                                status_code=400,
                                detail=f"لم يُدخل المعدود لـ {len(pending)} منتجًا — أكمل الإدخال أولًا")
                        total_var_cost = 0.0
                        new_lines = []
                        for l in doc["lines"]:
                            # الرصيد يُقرأ لحظة الترحيل (لا لقطة الفتح) —
                            # الفرق يقاس على آخر رصيد فعلي
                            cur = await db.products.find_one(
                                {"id": l["product_id"]},
                                {"_id": 0, "quantity": 1}, session=_tx)
                            sys_qty = _fz((cur or {}).get("quantity"))
                            var, var_cost = _line_variance(
                                sys_qty, l["counted_qty"], l.get("unit_cost"))
                            if var:
                                await db.products.update_one(
                                    {"id": l["product_id"]},
                                    {"$inc": {"quantity": var}}, session=_tx)
                                await _rec_mv(
                                    db, product_id=l["product_id"],
                                    change=var, source="adjust",
                                    reference_id=count_id,
                                    unit_cost=l.get("unit_cost"),
                                    created_by=doc.get("created_by"),
                                    note="جرد دوري", session=_tx)
                            total_var_cost = round(total_var_cost + var_cost, 2)
                            nl = dict(l)
                            nl["system_qty"] = sys_qty
                            nl["variance"] = var
                            nl["variance_cost"] = var_cost
                            new_lines.append(nl)
                        # قيد الفرق: عجز → Dr 610 / Cr 380 ؛ فائض → Dr 380 / Cr 759
                        if abs(total_var_cost) > 0.01:
                            from services.accounting_auto import (
                                ensure_accounts, _insert_entry, _line,
                                already_posted)
                            if not await already_posted(
                                    db, count_id, "inventory_count"):
                                accounts = await ensure_accounts(db)
                                amt = abs(total_var_cost)
                                if total_var_cost < 0:
                                    lines_je = [_line(accounts["610"], debit=amt),
                                                _line(accounts["380"], credit=amt)]
                                    desc = "عجز جرد دوري " + count_id
                                else:
                                    lines_je = [_line(accounts["380"], debit=amt),
                                                _line(accounts["759"], credit=amt)]
                                    desc = "فائض جرد دوري " + count_id
                                await _insert_entry(
                                    db, reference="جرد-" + count_id,
                                    reference_id=count_id,
                                    source_tag="inventory_count",
                                    description=desc, lines=lines_je)
                        now = datetime.now(timezone.utc).isoformat()
                        await db.inventory_counts.update_one(
                            {"id": count_id},
                            {"$set": {"status": "closed", "closed_at": now,
                                      "lines": new_lines,
                                      "total_variance_cost": total_var_cost}},
                            session=_tx)
                        posted = {"id": count_id, "status": "closed",
                                  "total_variance_cost": total_var_cost,
                                  "closed_at": now}
                break
            except HTTPException:
                raise
            except PyMongoError:
                if _attempt == 4:
                    raise HTTPException(
                        status_code=500, detail="خطأ في قاعدة البيانات")
                continue
        return posted

    return {"inventory_counts_router": router}
