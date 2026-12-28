"""
Sales Routes — thin HTTP layer. Business logic lives in
services/application/sales_service.py
"""
from fastapi import APIRouter, HTTPException, Depends
from services.balances import adjust_customer_mirror
from utils.sale_sanitize import sanitize_sale_numbers  # P577
from typing import Optional


def create_sales_routes(db, get_current_user, get_tenant_admin, require_tenant) -> dict:
    from utils.permissions import create_permission_checker
    from services.application.sales_service import create_sale_op, delete_sale_op, return_sale_op
    require_permission = create_permission_checker(db, get_current_user)
    router = APIRouter(prefix="/sales", tags=["sales"])

    # ── Create Sale ──
    @router.post("", status_code=201)
    async def create_sale(sale: dict, user: dict = Depends(require_permission("sales.add"))):
        from models.schemas import SaleCreate
        s = SaleCreate(**sale)
        return await create_sale_op(db, s, user)

    # ── Get Sales ──
    @router.get("")
    async def get_sales(
        start_date: Optional[str] = None, end_date: Optional[str] = None,
        customer_id: Optional[str] = None, limit: Optional[int] = None,
        user: dict = Depends(require_tenant)
    ):
        query = {}
        if customer_id:
            query["customer_id"] = customer_id
        if start_date:
            query["created_at"] = {"$gte": start_date}
        if end_date:
            if "created_at" in query:
                query["created_at"]["$lte"] = end_date
            else:
                query["created_at"] = {"$lte": end_date}
        # P577: legacy-poisoned numbers must not blind the whole list
        # p674: احترام limit عند تمريره ورفع السقف الصامت من 1000 إلى 10000
        cur = db.sales.find(query, {"_id": 0}).sort("created_at", -1)
        if limit is not None and int(limit) > 0:
            _lim = min(int(limit), 10000)
            sales = await cur.limit(_lim).to_list(_lim)
        else:
            sales = await cur.to_list(10000)
        return [sanitize_sale_numbers(s) for s in sales]

    # ── Paginated Sales ──
    @router.get("/paginated")
    async def get_sales_paginated(
        start_date: Optional[str] = None, end_date: Optional[str] = None,
        customer_id: Optional[str] = None, page: int = 1, page_size: int = 20,
        user: dict = Depends(require_tenant)
    ):
        query = {}
        if customer_id:
            query["customer_id"] = customer_id
        if start_date:
            query["created_at"] = {"$gte": start_date}
        if end_date:
            if "created_at" in query:
                query["created_at"]["$lte"] = end_date
            else:
                query["created_at"] = {"$lte": end_date}

        total = await db.sales.count_documents(query)
        total_pages = (total + page_size - 1) // page_size if page_size > 0 else 1
        skip = (page - 1) * page_size
        sales = await db.sales.find(query, {"_id": 0}).sort("created_at", -1).skip(skip).limit(page_size).to_list(page_size)
        return {"items": [sanitize_sale_numbers(s) for s in sales], "total": total, "page": page, "page_size": page_size, "total_pages": total_pages}

    # ── Generate Sale Code ──
    @router.get("/generate-code")
    async def generate_sale_code(user: dict = Depends(require_tenant)):
        # p257: atomic counter — race-proof, sequence continues from existing max
        from services.code_generator import next_code
        return {"code": await next_code(db, "sales", "BV", 4, True)}

    # ── Get Single Sale ──
    # ── p361: اقتراحات ذكية — «من اشترى هذا اشترى معه» (co-occurrence من المبيعات) ──
    @router.get("/suggestions")
    async def sale_suggestions(product_ids: str = "", limit: int = 6, user: dict = Depends(require_tenant)):
        ids = [x for x in (product_ids or "").split(",") if x][:20]
        if not ids:
            return {"suggestions": []}
        limit = max(1, min(int(limit or 6), 10))
        pipeline = [
            {"$match": {"status": {"$ne": "returned"}, "items.product_id": {"$in": ids}}},
            {"$sort": {"created_at": -1}},
            {"$limit": 2000},  # نافذة حديثة — الأذواق تتغيّر
            {"$unwind": "$items"},
            {"$match": {"items.product_id": {"$nin": ids}}},
            {"$group": {"_id": "$items.product_id", "n": {"$sum": 1}}},
            {"$sort": {"n": -1}},
            {"$limit": limit},
        ]
        rows = await db.sales.aggregate(pipeline).to_list(limit)
        out = []
        for r in rows:
            p = await db.products.find_one(
                {"id": r["_id"], "is_active": {"$ne": False}},
                {"_id": 0, "id": 1, "name": 1, "name_ar": 1, "name_en": 1, "retail_price": 1, "quantity": 1})
            if not p:
                continue
            out.append({"product_id": p["id"],
                        "name": p.get("name_ar") or p.get("name") or p.get("name_en"),
                        "price": p.get("retail_price") or 0,
                        "stock": p.get("quantity"),
                        "count": r["n"]})
        return {"suggestions": out}

    @router.get("/{sale_id}")
    async def get_sale(sale_id: str, user: dict = Depends(require_permission("sales.view"))):
        sale = await db.sales.find_one({"id": sale_id}, {"_id": 0})
        if not sale:
            raise HTTPException(status_code=404, detail="Sale not found")
        return sanitize_sale_numbers(sale)  # P577

    # ── Update Sale (notes, customer, record payment) ──
    @router.put("/{sale_id}")
    async def update_sale(sale_id: str, data: dict, user: dict = Depends(require_permission("sales.edit"))):
        # p494: the whole edit is ONE transaction — the old code adjusted the
        # customer mirror, pushed payment rows and bumped boxes in separate
        # unguarded writes (ghost reassignment drained the old customer's
        # mirror; unbounded payments inflated boxes; phantom boxes logged
        # transactions against nothing)
        # p508: the amount is validated BEFORE the transaction (a garbage or
        # non-finite payment_amount used to explode as a bare 500 mid-flight),
        # and the whole read-modify-write retries on transient conflicts —
        # concurrent additional payments used to surface as 500s and the
        # losing payment's money was never booked.
        from datetime import datetime, timezone
        import uuid
        import asyncio
        import math as _math
        from config.database import client as _client
        from pymongo.errors import PyMongoError

        try:
            payment_amount = float(data.get("payment_amount") or 0)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="مبلغ الدفعة غير صالح")
        if not _math.isfinite(payment_amount):
            raise HTTPException(status_code=400, detail="مبلغ الدفعة غير صالح")

        for _attempt in range(5):
            try:
                async with await _client.start_session() as _tx:
                    async with _tx.start_transaction():
                        sale = await db.sales.find_one({"id": sale_id}, session=_tx)
                        if not sale:
                            raise HTTPException(status_code=404, detail="Sale not found")
                        # P577-002: a returned sale has already reversed every
                        # effect once — a payment or reassignment here used to
                        # RESURRECT it (status flipped back, mirrors and boxes
                        # moved) and make it deletable again, reopening the
                        # P569-001 double-reversal class through the back door
                        if sale.get("status") == "returned":
                            raise HTTPException(
                                status_code=409,
                                detail="الفاتورة مُرجعة وأُعيدت آثارها كاملة — لا تُعدَّل")
                        # P594-002/003: legacy-poisoned stored money fields
                        # (TEXT/NaN remaining/paid_amount/total) DISABLED the
                        # p494 overpayment wall — nan comparisons are all
                        # False, so a 9999 payment on a 500 invoice was
                        # ACCEPTED (box +9999, paid>total, status "paid") —
                        # and reassignment $inc'd NaN into BOTH customer
                        # mirrors (committed). Fail closed (p587-002 class).
                        _reassign = ("customer_id" in data
                                     and data["customer_id"] != sale.get("customer_id"))
                        if payment_amount > 0 or _reassign:
                            for _f in ("total", "paid_amount", "remaining"):
                                _v = sale.get(_f)
                                if (not isinstance(_v, (int, float))
                                        or isinstance(_v, bool)
                                        or not _math.isfinite(_v)):
                                    raise HTTPException(
                                        status_code=409,
                                        detail="فاتورة بقيم مالية تالفة موروثة — راجع الدعم لإصلاح البيانات")
                        now = datetime.now(timezone.utc).isoformat()
                        updates = {"updated_at": now}

                        if "notes" in data:
                            updates["notes"] = data.get("notes", "")

                        # Customer reassignment
                        if "customer_id" in data:
                            new_cid = data["customer_id"]
                            old_cid = sale.get("customer_id")
                            if new_cid != old_cid:
                                cust = None
                                if new_cid:
                                    # p494: reject the ghost BEFORE touching any mirror
                                    cust = await db.customers.find_one({"id": new_cid}, {"_id": 0}, session=_tx)
                                    if not cust:
                                        raise HTTPException(status_code=404, detail="الزبون غير موجود")
                                if old_cid:
                                    await adjust_customer_mirror(db, old_cid,
                                        total_purchases=-sale.get("total", 0), balance=-sale.get("remaining", 0), session=_tx)
                                if new_cid:
                                    await adjust_customer_mirror(db, new_cid,
                                        total_purchases=sale.get("total", 0), balance=sale.get("remaining", 0), session=_tx)
                                    updates["customer_id"] = new_cid
                                    updates["customer_name"] = cust.get("name", "")
                                else:
                                    updates["customer_id"] = None
                                    updates["customer_name"] = ""

                        # Record additional payment
                        if payment_amount > 0:
                            # p494: never accept more than the sale still owes
                            current_remaining = float(sale.get("remaining", 0) or 0)
                            if payment_amount > current_remaining + 0.01:
                                raise HTTPException(status_code=400,
                                                    detail=f"المبلغ يتجاوز المتبقي على الفاتورة ({current_remaining})")
                            # P586-001: a payment without a REAL destination box
                            # moved paid/remaining and the customer mirror but
                            # credited NOTHING — the money vanished from every
                            # ledger (the UI sends no cash_box_id when no box is
                            # picked). p216 doctrine reaches this path too.
                            cash_box_id = data.get("cash_box_id")
                            if not cash_box_id:
                                raise HTTPException(status_code=400,
                                                    detail="يجب اختيار صندوق حقيقي لإيداع الدفعة")
                            # p216 parity: the destination must be a REAL cash box
                            box = await db.cash_boxes.find_one({"id": cash_box_id}, {"_id": 0, "id": 1}, session=_tx)
                            if not box:
                                raise HTTPException(status_code=400, detail="صندوق غير موجود — اختر صندوقاً من الصناديق المتوفرة")
                            new_paid = float(sale.get("paid_amount", 0)) + payment_amount
                            new_remaining = max(0.0, float(sale.get("total", 0)) - new_paid)
                            updates["paid_amount"] = new_paid
                            updates["remaining"] = new_remaining
                            # p494: keep ALL status/debt fields coherent — the debt
                            # allocator reads debt_amount and the UI reads status
                            updates["debt_amount"] = new_remaining
                            updates["payment_status"] = "paid" if new_remaining <= 0.01 else "partial"
                            updates["status"] = updates["payment_status"]

                            cust_id = updates.get("customer_id", sale.get("customer_id"))
                            if cust_id:
                                await adjust_customer_mirror(db, cust_id, balance=-payment_amount, total_debt=-payment_amount, session=_tx)  # p58

                            # P586-002: every payment row carries a unique id and
                            # emits customer.payment_received in the SAME
                            # transaction — the auto journal (Dr box / Cr 411)
                            # used to stay blind to additional payments while
                            # the box balance moved (books/drawer divergence)
                            _pay_id = str(uuid.uuid4())
                            await db.sales.update_one({"id": sale_id}, {"$push": {"payments": {"id": _pay_id, "amount": payment_amount, "method": cash_box_id, "cash_box_id": cash_box_id, "at": now}}}, session=_tx)
                            await db.cash_boxes.update_one(
                                {"id": cash_box_id},
                                {"$inc": {"balance": payment_amount}, "$set": {"updated_at": now}},
                                session=_tx
                            )
                            await db.transactions.insert_one({
                                "id": str(uuid.uuid4()), "cash_box_id": cash_box_id,
                                "type": "income", "amount": payment_amount,
                                "description": f"دفعة إضافية - فاتورة {sale.get('invoice_number', '')}",
                                "reference_type": "sale_payment", "reference_id": sale_id,
                                "created_at": now, "created_by": user.get("name", "")
                            }, session=_tx)
                            from services.outbox import outbox_write as _outbox_write
                            from config.database import main_db as _main_db
                            await _outbox_write(
                                _main_db, "customer.payment_received",
                                {"payment_id": _pay_id,
                                 "customer_id": cust_id,
                                 "customer_name": sale.get("customer_name", ""),
                                 "amount": payment_amount,
                                 "payment_method": cash_box_id,
                                 "sale_id": sale_id,
                                 "invoice_number": sale.get("invoice_number", "")},
                                tenant_id=user.get("tenant_id") or "platform",
                                source="sales_routes", session=_tx)

                        if updates:
                            await db.sales.update_one({"id": sale_id}, {"$set": updates}, session=_tx)
                break  # committed
            except PyMongoError as exc:
                if _attempt == 4 or not exc.has_error_label("TransientTransactionError"):
                    raise
                await asyncio.sleep(0.02 * (2 ** _attempt))
        updated = await db.sales.find_one({"id": sale_id}, {"_id": 0})
        # P586-006: the mutation response is a READ surface too — a legacy
        # NaN row used to 500 a notes-only update AFTER the write committed
        return sanitize_sale_numbers(updated)

    # ── Delete Sale (permission-gated, with audit log) ──
    @router.delete("/{sale_id}")
    async def delete_sale(sale_id: str, data: dict, user: dict = Depends(require_permission("sales.delete"))):
        sale = await db.sales.find_one({"id": sale_id}, {"_id": 0, "source": 1})
        if sale and sale.get("source") == "webstore":  # p87: stock is managed by the ecom state machine
            raise HTTPException(status_code=400, detail="طلبات المتجر الإلكتروني تُدار من مركز التجارة الإلكترونية")
        reason = (data.get("reason") or "").strip()
        await delete_sale_op(db, sale_id, reason, user)
        return {"message": "Sale deleted successfully"}

    # ── Return Sale ──
    @router.post("/{sale_id}/return")
    async def return_sale(sale_id: str, data: Optional[dict] = None, user: dict = Depends(require_permission("sales.refund"))):
        sale = await db.sales.find_one({"id": sale_id}, {"_id": 0, "source": 1})
        if sale and sale.get("source") == "webstore":  # p87
            raise HTTPException(status_code=400, detail="طلبات المتجر الإلكتروني تُدار من مركز التجارة الإلكترونية — استخدم حالة الطلب هناك")
        # p494b: optional free-text reason stored on the sale for returns-report
        reason = (data or {}).get("reason", "") if isinstance(data, dict) else ""
        await return_sale_op(db, sale_id, user, reason)
        return {"message": "Sale returned successfully"}

    return router
