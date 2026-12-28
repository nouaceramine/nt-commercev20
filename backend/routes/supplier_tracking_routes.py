"""
Supplier Tracking Routes
Collections: supplier_goods, supplier_goods_orders

p493 hardening:
- goods: ghost supplier/product rejected (404), price/rating validated (400),
  blind delete now 404 on ghost
- orders: ghost supplier rejected (404), items validated (qty>0, price>=0),
  order_number from the atomic counter (no count+1 race), PUT is whitelisted
  (status/notes/expected_delivery/items — total_amount and status_history are
  server-owned), receive claims the transition atomically inside a
  transaction so stock is incremented exactly once, received orders cannot be
  cancelled or deleted (stock/history integrity)
"""
import asyncio
import math
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, Field
from typing import Optional, List
from datetime import datetime, timezone
import uuid

from pymongo.errors import PyMongoError

from utils.money import sanitize_finite_tree  # p580-001


def create_supplier_tracking_routes(db, get_current_user, get_tenant_admin) -> dict:
    router = APIRouter(prefix="/supplier-tracking", tags=["supplier-tracking"])

    class SupplierGoodsCreate(BaseModel):
        supplier_id: str
        product_id: str
        # p572-005: NaN bypassed `< 0` and was stored (500 on the response
        # after commit); Inf likewise. Finite walls at the schema.
        # p601-006: ceiling — 1e308 was stored 201 (P600-001 doctrine).
        purchase_price: float = Field(default=0, le=1e12, allow_inf_nan=False)
        quality_rating: float = Field(default=5.0, allow_inf_nan=False)
        is_preferred: bool = False

    class SupplierOrderCreate(BaseModel):
        supplier_id: str
        # p580-004: unbounded items/notes (P577-009 class)
        items: List[dict] = Field(default=[], max_length=500)
        expected_delivery: Optional[str] = None
        notes: str = Field(default="", max_length=1000)

    def _validate_items(items):
        # p572-005: NaN quantity/price passed the comparisons (False) and
        # poisoned total_amount → on receive the NaN $inc would poison product
        # stock; a non-numeric string ("abc") raised ValueError → 500.
        for it in items:
            if not isinstance(it, dict):
                # P631-004: a raw non-dict entry (the update path accepts a raw
                # dict body) crashed with a bare AttributeError (500, proven).
                raise HTTPException(status_code=400, detail="بنود الطلبية غير صالحة")
            try:
                qty = float(it.get("quantity", 0) or 0)
                price = float(it.get("unit_price", 0) or 0)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="قيم غير صالحة في البنود")
            if not math.isfinite(qty) or qty <= 0:
                raise HTTPException(status_code=400, detail="الكمية يجب أن تكون أكبر من صفر")
            if not math.isfinite(price) or price < 0:
                raise HTTPException(status_code=400, detail="السعر غير صالح")
            # p601-003: per-field finiteness is not enough — qty=1e308 passed
            # and the LINE PRODUCT overflowed to inf: total_amount=inf stored
            # (create: write-then-500; update: silent inf — both proven).
            if qty > 1_000_000_000:
                raise HTTPException(status_code=400, detail="الكمية تتجاوز الحد الأقصى المسموح")
            if price > 1_000_000_000_000:
                raise HTTPException(status_code=400, detail="السعر يتجاوز الحد الأقصى المسموح")
            if not math.isfinite(qty * price) or qty * price > 1e15:
                raise HTTPException(status_code=400, detail="إجمالي البند يفيض عن النطاق الآمن")

    def _validate_delivery_date(v):
        # p572-008: regex-shaped but impossible calendar dates (2026-13-45)
        # were stored verbatim. Require a real calendar date when provided.
        if v is None or str(v).strip() == "":
            return
        try:
            datetime.strptime(str(v).strip(), "%Y-%m-%d")
        except (TypeError, ValueError):
            raise HTTPException(status_code=400,
                                detail="تاريخ التسليم المتوقع غير صالح (YYYY-MM-DD)")

    # ── Supplier Goods ──
    @router.post("/goods")
    async def add_supplier_goods(data: SupplierGoodsCreate, admin: dict = Depends(get_tenant_admin)):
        if not await db.suppliers.find_one({"id": data.supplier_id}, {"_id": 0, "id": 1}):
            raise HTTPException(status_code=404, detail="المورد غير موجود")
        if not await db.products.find_one({"id": data.product_id}, {"_id": 0, "id": 1}):
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        if data.purchase_price < 0:
            raise HTTPException(status_code=400, detail="السعر غير صالح")
        if not 0 <= data.quality_rating <= 5:
            raise HTTPException(status_code=400, detail="التقييم يجب أن يكون بين 0 و 5")
        existing = await db.supplier_goods.find_one(
            {"supplier_id": data.supplier_id, "product_id": data.product_id}, {"_id": 0}
        )
        if existing:
            await db.supplier_goods.update_one(
                {"id": existing["id"]},
                {"$set": {**data.dict(), "updated_at": datetime.now(timezone.utc).isoformat()}}
            )
            return await db.supplier_goods.find_one({"id": existing["id"]}, {"_id": 0})
        entry = {
            "id": str(uuid.uuid4()),
            **data.dict(),
            "last_purchase_date": None,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        await db.supplier_goods.insert_one(entry)
        entry.pop("_id", None)
        return entry

    @router.get("/goods")
    async def get_supplier_goods(
        supplier_id: Optional[str] = None,
        product_id: Optional[str] = None,
        user: dict = Depends(get_current_user)
    ):
        query = {}
        if supplier_id:
            query["supplier_id"] = supplier_id
        if product_id:
            query["product_id"] = product_id
        # P640-006: silent row loss beyond the cap (proven: 505 real -> 500).
        rows = await db.supplier_goods.find(query, {"_id": 0}).to_list(2000)
        return sanitize_finite_tree(rows)  # p580-001

    @router.get("/goods/best-price/{product_id}")
    async def get_best_price(product_id: str, user: dict = Depends(get_current_user)):
        suppliers = await db.supplier_goods.find(
            {"product_id": product_id}, {"_id": 0}
        ).sort("purchase_price", 1).to_list(20)
        return {"product_id": product_id, "suppliers": sanitize_finite_tree(suppliers)}  # p580-001

    @router.delete("/goods/{item_id}")
    async def delete_supplier_goods(item_id: str, admin: dict = Depends(get_tenant_admin)):
        result = await db.supplier_goods.delete_one({"id": item_id})
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="العنصر غير موجود")
        return {"message": "تم الحذف"}

    async def _resolve_missing_product_ids(items):
        """P681: fill product_id on lines that carry only product_name via exact
        catalog match (name / name_ar / name_en). Leaves non-matching name-only
        lines unchanged at create so they can be edited, but receive will refuse
        to mark an order received with an unlinked line (no more silent stock skip)."""
        out = []
        for it in items:
            if not isinstance(it, dict):
                out.append(it)
                continue
            d = dict(it)
            if not d.get("product_id"):
                nm = str(d.get("product_name") or "").strip()
                if nm:
                    p = await db.products.find_one(
                        {"$or": [{"name": nm}, {"name_ar": nm}, {"name_en": nm}]},
                        {"_id": 0, "id": 1},
                    )
                    if p:
                        d["product_id"] = p["id"]
            out.append(d)
        return out

    # ── Supplier Orders ──
    @router.post("/orders")
    async def create_order(data: SupplierOrderCreate, admin: dict = Depends(get_tenant_admin)):
        supplier = await db.suppliers.find_one({"id": data.supplier_id}, {"_id": 0, "name": 1})
        if not supplier:
            raise HTTPException(status_code=404, detail="المورد غير موجود")
        _validate_items(data.items)
        _validate_delivery_date(data.expected_delivery)
        # p588-008: a ghost product_id used to be accepted here and then
        # silently SKIPPED at receive — the order went "received" with zero
        # stock moved. Refuse it at the door.
        for _it in data.items:
            _pid = _it.get("product_id") if isinstance(_it, dict) else None
            if _pid and not await db.products.find_one({"id": _pid}, {"_id": 0, "id": 1}):
                raise HTTPException(status_code=404, detail=f"المنتج غير موجود: {_pid}")
        # p493: atomic counter — count+1 raced concurrent creates and collided
        # after deletions
        from services.code_generator import next_code
        order_number = await next_code(
            db, "supplier_goods_orders", "SPO-", 5, False, field="order_number")
        total = sum(float(i.get("quantity", 0)) * float(i.get("unit_price", 0)) for i in data.items)
        if not math.isfinite(total) or total > 1e18:
            # p601-003: defense in depth — never store a non-finite total.
            raise HTTPException(status_code=422, detail="إجمالي الطلبية يفيض عن النطاق الآمن")
        _resolved_order_items = await _resolve_missing_product_ids(data.items)
        order = {
            "id": str(uuid.uuid4()),
            "order_number": order_number,
            **data.dict(),
            "items": _resolved_order_items,
            "status": "pending",
            "total_amount": total,
            "created_by": admin.get("name", admin.get("email", "")),
            "status_history": [{"status": "pending", "at": datetime.now(timezone.utc).isoformat(), "by": admin.get("name", "")}],
            "created_at": datetime.now(timezone.utc).isoformat(),
            "supplier_name": supplier.get("name", ""),
        }
        await db.supplier_goods_orders.insert_one(order)
        order.pop("_id", None)
        return order

    @router.get("/orders")
    async def get_orders(
        status: Optional[str] = None,
        supplier_id: Optional[str] = None,
        user: dict = Depends(get_current_user)
    ):
        query = {}
        if status:
            query["status"] = status
        if supplier_id:
            query["supplier_id"] = supplier_id
        # P640-006: silent row loss beyond the cap (proven: 205 real -> 200).
        rows = await db.supplier_goods_orders.find(query, {"_id": 0}).sort("created_at", -1).to_list(1000)
        return sanitize_finite_tree(rows)  # p580-001

    ORDER_FLOW = ["pending", "confirmed", "shipped", "received", "cancelled"]
    UPDATABLE_FIELDS = {"status", "expected_delivery", "notes", "items"}

    class _AlreadyReceived(Exception):
        pass

    @router.put("/orders/{order_id}")
    async def update_order(order_id: str, data: dict, admin: dict = Depends(get_tenant_admin)):
        now = datetime.now(timezone.utc).isoformat()
        current = await db.supplier_goods_orders.find_one({"id": order_id}, {"_id": 0})
        if not current:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        # server-owned fields (id, order_number, total_amount, status_history,
        # created_*) can never arrive from the client
        updates = {k: v for k, v in data.items() if k in UPDATABLE_FIELDS}
        # p580-004: notes/items accepted unbounded payloads (1MB strings)
        if isinstance(updates.get("notes"), str) and len(updates["notes"]) > 1000:
            raise HTTPException(status_code=400, detail="الملاحظة أطول من الحد المسموح (1000)")
        if isinstance(updates.get("items"), list) and len(updates["items"]) > 500:
            raise HTTPException(status_code=400, detail="عدد البنود يتجاوز الحد المسموح (500)")
        if "items" in updates and not isinstance(updates["items"], list):
            # P631-004: a dict body ({"quantity": 1}) iterated its KEYS into
            # _validate_items and crashed with a bare AttributeError (500).
            raise HTTPException(status_code=400, detail="بنود الطلبية يجب أن تكون قائمة")
        if "notes" in updates and not isinstance(updates["notes"], str):
            # P631-008: an object notes ({"خام": 1}) was stored verbatim — a
            # silent type confusion in the whitelist (proven on staging).
            raise HTTPException(status_code=400, detail="الملاحظة يجب أن تكون نصاً")
        new_status = updates.get("status")
        if new_status and new_status != current.get("status"):
            if new_status not in ORDER_FLOW:
                raise HTTPException(status_code=400, detail="حالة غير صالحة")
            # p572-003: only cancel-after-receive was blocked — rolling a
            # received order back to pending re-armed the receive claim and
            # the next receive DOUBLED the stock (proven: qty 18 → 23).
            if current.get("status") == "received":
                raise HTTPException(status_code=400,
                                    detail="طلبية مستلمة لا يمكن تغيير حالتها — أجرِ مرتجع شراء")
        # p572-004: a single PUT {status: received, items: new} claimed the
        # receive transition with the NEW items stored while stock was applied
        # from the OLD ones (proven: stock +5, stored qty 99). Update items
        # first, then receive in a separate call.
        if new_status == "received" and current.get("status") != "received" \
                and "items" in updates:
            raise HTTPException(status_code=400,
                                detail="عدّل البنود أولاً ثم أكّد الاستلام في خطوة منفصلة")
        if "expected_delivery" in updates:
            _validate_delivery_date(updates["expected_delivery"])
        if "items" in updates:
            if current.get("status") == "received":
                raise HTTPException(status_code=400, detail="لا يمكن تعديل بنود طلبية مستلمة")
            _validate_items(updates["items"])
            updates["items"] = await _resolve_missing_product_ids(updates["items"])
            updates["total_amount"] = sum(
                float(i.get("quantity", 0)) * float(i.get("unit_price", 0))
                for i in updates["items"])
            if not math.isfinite(updates["total_amount"]) or updates["total_amount"] > 1e18:
                # p601-003: defense in depth — never store a non-finite total.
                raise HTTPException(status_code=400, detail="إجمالي الطلبية يفيض عن النطاق الآمن")
        updates["updated_at"] = now

        if new_status == "received" and current.get("status") != "received":
            # claim the transition atomically, then apply stock inside the same
            # transaction — concurrent receives increment exactly once
            from config.database import client as _client
            history_entry = {"status": "received", "at": now, "by": admin.get("name", "")}
            for attempt in range(5):
                try:
                    async with await _client.start_session() as _tx:
                        async with _tx.start_transaction():
                            claim = await db.supplier_goods_orders.find_one_and_update(
                                {"id": order_id, "status": {"$ne": "received"}},
                                {"$set": updates,
                                 "$push": {"status_history": history_entry}},
                                session=_tx)
                            if not claim:
                                raise _AlreadyReceived()
                            # p588-005: apply stock from the CLAIMED snapshot
                            # (transaction-consistent), never from the stale
                            # pre-transaction read.
                            for it in claim.get("items", []):
                                if not isinstance(it, dict):
                                    continue
                                pid = it.get("product_id")
                                # p588-001: a legacy-poisoned line (NaN slips
                                # past `qty <= 0` — NaN comparisons are False)
                                # $inc'd the product stock to NaN and a truthy
                                # NaN unit_price $set purchase_price to NaN.
                                # Fail closed; raising aborts the claim too.
                                try:
                                    qty = float(it.get("quantity", 0) or 0)
                                    uprice = float(it.get("unit_price", 0) or 0)
                                except (TypeError, ValueError):
                                    raise HTTPException(
                                        status_code=400,
                                        detail="بنود الطلبية تحمل قيماً غير صالحة (بيانات موروثة تالفة) — يلزم إصلاح البيانات")
                                if not (math.isfinite(qty) and math.isfinite(uprice)):
                                    raise HTTPException(
                                        status_code=400,
                                        detail="بنود الطلبية تحمل قيماً غير منتهية (بيانات موروثة تالفة) — يلزم إصلاح البيانات")
                                if qty > 1_000_000_000 or uprice > 1_000_000_000_000:
                                    # p601-003: a legacy absurd-but-finite
                                    # line used to be applied to stock
                                    # verbatim (proven: qty 100 -> 1e308).
                                    raise HTTPException(
                                        status_code=400,
                                        detail="بنود الطلبية تحمل قيماً خارج النطاق الآمن (بيانات موروثة تالفة) — يلزم إصلاح البيانات")
                                if qty <= 0:
                                    continue
                                if not pid and str(it.get("product_name") or "").strip():
                                    # P681: legacy name-only lines (or lines whose link was
                                    # lost) resolve by exact name at receive instead of
                                    # being silently skipped.
                                    _pnm = str(it.get("product_name")).strip()
                                    _pm = await db.products.find_one(
                                        {"$or": [{"name": _pnm}, {"name_ar": _pnm}, {"name_en": _pnm}]},
                                        {"_id": 0, "id": 1}, session=_tx)
                                    if _pm:
                                        pid = _pm["id"]
                                if not pid:
                                    # P681: abort transaction — never mark received with
                                    # skipped stock. User fixes order items and retries.
                                    raise HTTPException(
                                        status_code=400,
                                        detail="بند الطلبية بلا منتج مطابق في الكتالوج — حدّث البنود بمعرف المنتج قبل تأكيد الاستلام")
                                product = await db.products.find_one({"id": pid}, {"_id": 0}, session=_tx)
                                if not product:
                                    # p588-008: the silent skip used to mark
                                    # the order received with zero stock.
                                    raise HTTPException(
                                        status_code=400,
                                        detail=f"منتج الطلبية غير موجود: {pid} — يلزم إصلاح البيانات")
                                field = "quantity" if "quantity" in product else "stock"
                                upd = {"$inc": {field: qty}}
                                if uprice > 0:
                                    upd["$set"] = {"purchase_price": uprice}
                                await db.products.update_one({"id": pid}, upd, session=_tx)
                    break
                except _AlreadyReceived:
                    # idempotent: another request already received this order
                    return sanitize_finite_tree(await db.supplier_goods_orders.find_one({"id": order_id}, {"_id": 0}))  # p580-001
                except PyMongoError:
                    if attempt == 4:
                        raise
                    await asyncio.sleep(0.2 * (attempt + 1))
        else:
            if new_status and new_status != current.get("status"):
                updates["status_history"] = (current.get("status_history") or []) + [
                    {"status": new_status, "at": now, "by": admin.get("name", "")}
                ]
            if "items" in updates:
                # p588-005: claim the still-unreceived state atomically — a
                # receive committing between the read above and this write
                # used to leave stored items != applied stock (TOCTOU).
                claimed = await db.supplier_goods_orders.find_one_and_update(
                    {"id": order_id, "status": {"$ne": "received"}},
                    {"$set": updates})
                if not claimed:
                    raise HTTPException(
                        status_code=400,
                        detail="طلبية مستلمة لا يمكن تعديل بنودها")
            else:
                await db.supplier_goods_orders.update_one({"id": order_id}, {"$set": updates})
        return sanitize_finite_tree(await db.supplier_goods_orders.find_one({"id": order_id}, {"_id": 0}))  # p580-001

    @router.delete("/orders/{order_id}")
    async def delete_order(order_id: str, admin: dict = Depends(get_tenant_admin)):
        order = await db.supplier_goods_orders.find_one({"id": order_id}, {"_id": 0, "status": 1})
        if not order:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        if order.get("status") == "received":
            raise HTTPException(status_code=400, detail="لا يمكن حذف طلبية مستلمة — أثرها دخل المخزون")
        await db.supplier_goods_orders.delete_one({"id": order_id})
        return {"message": "تم حذف الطلب"}

    # ── Stats ──
    @router.get("/stats")
    async def get_supplier_stats(user: dict = Depends(get_current_user)):
        total_goods = await db.supplier_goods.count_documents({})
        total_orders = await db.supplier_goods_orders.count_documents({})
        pending_orders = await db.supplier_goods_orders.count_documents({"status": "pending"})
        preferred = await db.supplier_goods.count_documents({"is_preferred": True})
        return {
            "total_goods": total_goods,
            "total_orders": total_orders,
            "pending_orders": pending_orders,
            "preferred_suppliers": preferred,
        }

    return router
