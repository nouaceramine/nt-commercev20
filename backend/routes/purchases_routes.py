"""
Purchase Routes - Extracted from server.py
Full CRUD with supplier balance, cash box updates
"""
from fastapi import APIRouter, Body, HTTPException, Depends
from services.balances import adjust_supplier_mirror
from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime, timezone
import uuid
import math  # p580
from utils.money import sanitize_finite_tree  # p580-001

# p580-002: fail-closed detail for legacy-poisoned money documents
NON_FINITE_DOC_DETAIL = ("السجل يحمل قيماً مالية غير منتهية (بيانات موروثة تالفة) — "
                         "أوقفنا العملية لمنع انتشار التلف؛ راجع الدعم لإصلاح البيانات")
# P631-003: same doctrine for poisoned PRODUCT money/stock fields
NON_FINITE_PRODUCT_DETAIL = ("المنتج يحمل قيمة مخزون أو سعر تالفة (بيانات موروثة) — "
                             "أوقفنا العملية لمنع انتشار التلف؛ راجع الدعم لإصلاح البيانات")
# P631-006: same doctrine for poisoned payment-method fields
POISONED_METHOD_DETAIL = ("وسيلة الدفع في السجل تالفة (قيمة موروثة غير نصية) — "
                          "أوقفنا العملية لمنع تحويل المال إلى صندوق خاطئ؛ راجع الدعم")


def _weighted_avg_cost(old_qty: float, old_avg: float, qty: float, unit_cost: float) -> float:
    """p650/F3: متوسط مرجح = (رصيد قديم × متوسطه + وارد × تكلفته) ÷ الرصيد الجديد.
    الرصيد القديم السالب (وضع مرن بلا شراء مسجَّل — استُهلك بلا تكلفة موثقة)
    يجعل المتوسط بلا معنى حسابي، فنعتمد تكلفة الوارد للرصيد الجديد."""
    if qty <= 0:
        return round(old_avg, 4)
    if old_qty < 0 or (old_qty + qty) <= 0:
        return round(unit_cost, 4)
    return round((old_qty * old_avg + qty * unit_cost) / (old_qty + qty), 4)


def _conversion_factor(product: dict) -> float:
    """p661/F11: معامل تحويل وحدة الشراء إلى الأساسية.
    الغياب أو التلوث → 1 (السلوك القديم حرفيًا — فشل آمن لا كسر)."""
    try:
        f = float((product or {}).get("conversion_factor") or 1)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(f) or f <= 0 or f > 1e6:
        return 1.0
    return f


def _to_base_units(qty: float, unit_price: float, product: dict):
    """p661/F11: (كمية المخزون، تكلفة الوحدة) بالوحدة الأساسية —
    الكمية ×factor والتكلفة ÷factor. factor=1 يعيد المدخل كما هو.
    نتيجة غير منتهية (فيض ضرب) → 409 على غرار P604."""
    f = _conversion_factor(product)
    if f == 1:
        return qty, unit_price
    q = qty * f
    p = (unit_price / f) if unit_price else 0.0
    if not (math.isfinite(q) and math.isfinite(p)):
        raise HTTPException(status_code=409, detail=NON_FINITE_PRODUCT_DETAIL)
    return round(q, 4), round(p, 4)


def create_purchases_routes(db, get_current_user, get_tenant_admin, require_tenant) -> dict:
    from utils.permissions import create_permission_checker
    require_permission = create_permission_checker(db, get_current_user)
    router = APIRouter(prefix="/purchases", tags=["purchases"])
    _PUR_MANAGER_ROLES = ("admin", "tenant_admin", "super_admin", "manager", "owner")

    def _is_purchase_manager(user: dict) -> bool:
        return str((user or {}).get("role") or "") in _PUR_MANAGER_ROLES

    def _require_purchase_manager(user: dict):
        if not _is_purchase_manager(user):
            raise HTTPException(
                status_code=403,
                detail="إلغاء المشتريات خاص بالمدير فقط — لا يمكن للعامل إلغاء فاتورة إلا بإرسال طلب إلغاء للمدير",
            )

    async def _generate_invoice_number(prefix: str, session=None) -> str:
        today = datetime.now(timezone.utc).strftime("%Y%m%d")
        count = await db.counters.find_one_and_update(
            {"_id": f"{prefix}_{today}"},
            {"$inc": {"seq": 1}},
            upsert=True,
            return_document=True,
            session=session,
        )
        return f"{prefix}-{today}-{count['seq']:04d}"

    def _finite_money(*vals) -> bool:
        # p580-002: fail closed on legacy-poisoned money fields BEFORE any
        # effect — NaN comparisons are always False, so a poisoned document
        # slipped past every range guard and $inc'd the poison into cash
        # boxes and supplier mirrors (proven on staging: box=nan, mirror=nan).
        try:
            return all(math.isfinite(float(v or 0)) for v in vals)
        except (TypeError, ValueError):
            return False

    def _doc_money_finite(doc: dict) -> bool:
        pays = doc.get("payments") or []
        if any(not isinstance(x, dict) for x in pays):
            # P631-006: a non-dict legacy payment entry crashed the reversal
            # with a bare AttributeError (500 deadlock, proven on staging).
            return False
        return _finite_money(
            doc.get("total"), doc.get("paid_amount"), doc.get("remaining"),
            *[x.get("amount") for x in pays if isinstance(x, dict)])

    def _doc_methods_sane(doc: dict) -> bool:
        # P631-006: a legacy poisoned payment_method / payments[].method
        # (dict like {"$ne": ""}) matched an ARBITRARY cash box via operator
        # injection and debited it on the update path (proven: cash -50),
        # and wedged reopen/delete with an unhashable TypeError (500).
        def _ok(v):
            return isinstance(v, str) and 0 < len(v) <= 40
        pm = doc.get("payment_method")
        if pm is not None and not _ok(pm):
            return False
        for p in doc.get("payments") or []:
            if isinstance(p, dict) and p.get("method") is not None and not _ok(p.get("method")):
                return False
        return True

    class PurchasePaymentCreate(BaseModel):
        # p620: دفعة دلتا على فاتورة — المدير يسجّل ما يسلّمه للمورد الآن من الصندوق الذي يختاره
        amount: float = Field(gt=0, le=1e12, allow_inf_nan=False)
        payment_method: str = "cash"

    class PurchaseUpdate(BaseModel):
        # p572-002: no finite wall — NaN bypassed every range check
        # (nan < 0 and nan > total are both False), stored paid_amount=nan,
        # forced new_remaining=max(0, total-nan)=0 → status "paid" with ZERO
        # cash movement (phantom debt write-off), then strict-JSON 500'd the
        # response and cascaded 500 on the purchases LIST for every user.
        paid_amount: Optional[float] = Field(default=None, allow_inf_nan=False)
        # p580-004: unbounded notes stored 1MB strings (P577-009 class)
        notes: Optional[str] = Field(default=None, max_length=1000)
        # p672: full purchase edit (items, quantities, unit prices, supplier, method, code)
        items: Optional[list] = None
        supplier_id: Optional[str] = Field(default=None, max_length=100)
        payment_method: Optional[str] = Field(default=None, max_length=40)
        code: Optional[str] = Field(default=None, max_length=60)

    # ── Create Purchase ──
    async def _sync_item_extras(product, item: dict, ref: str, now: str, admin_name: str, item_index: int = 0, base_qty=None, session=None):
        # p168: sale price entered on the purchase → canonical retail_price + price_history;
        #        expiry date → auto-create a product lot (feeds expiry notifications).
        pid = product.get("id")
        # p171: canonical price field is retail_price; legacy selling_price payloads map onto it
        rp = item.get("retail_price") if item.get("retail_price") else item.get("selling_price")
        # p588-002: a legacy draft may carry retail_price=+Inf — `inf > 0` is
        # True and used to write Inf onto the PRODUCT's sale price (plus an
        # Inf price_history row). Only finite prices sync.
        try:
            rp_f = float(rp) if rp is not None else None
        except (TypeError, ValueError):
            rp_f = None
        if rp_f is not None and not math.isfinite(rp_f):
            rp_f = None
        if rp_f is not None and rp_f > 0:
            # P631-003: a legacy TEXT retail price crashed here with a bare
            # ValueError — the same persistent 500 deadlock on confirm.
            try:
                old_rp = float(product.get("retail_price") or 0)
            except (TypeError, ValueError):
                raise HTTPException(status_code=409, detail=NON_FINITE_PRODUCT_DETAIL)
            if not math.isfinite(old_rp):
                raise HTTPException(status_code=409, detail=NON_FINITE_PRODUCT_DETAIL)
            new_rp = rp_f
            if new_rp != old_rp:
                await db.products.update_one(
                    {"id": pid}, {"$set": {"retail_price": new_rp, "updated_at": now}}, session=session
                )
                await db.price_history.insert_one({
                    "id": str(uuid.uuid4()),
                    "product_id": pid,
                    "product_name": product.get("name_ar") or product.get("name_en") or "",
                    "old_price": old_rp,
                    "new_price": new_rp,
                    "price_type": "retail_price",
                    "change_percent": round(((new_rp - old_rp) / old_rp) * 100, 2) if old_rp else 0.0,
                    "changed_by": admin_name,
                    "changed_by_name": admin_name,
                    "source": "purchase",
                    "reference": ref,
                    "created_at": now,
                }, session=session)
        # p588-002: a non-string legacy expiry (e.g. int) crashed .strip()
        # AFTER the claim and dead-locked the confirm in a persistent 500.
        _exp_raw = item.get("expiry_date")
        exp = _exp_raw.strip() if isinstance(_exp_raw, str) else ""
        if exp:
            # A purchase lot is part of the purchase effect, not an independent
            # notification. A stable id makes reconfirmation exactly once.
            lot_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"purchase-lot:{ref}:{pid}:{item_index}"))
            await db.product_lots.delete_many({
                "product_id": pid, "lot_number": ref, "id": {"$ne": lot_id},
                "$or": [{"source": {"$exists": False}}, {"source": "purchase"}],
            }, session=session)
            # p588-002: a non-numeric legacy alert_days ("abc") crashed
            # int() into the same persistent 500 — fall back to the default.
            try:
                alert_days = int(item.get("alert_days")) if item.get("alert_days") is not None else 30
            except (TypeError, ValueError):
                alert_days = 30
            if not 0 <= alert_days <= 36500:
                alert_days = 30
            await db.product_lots.update_one(
                {"id": lot_id},
                {
                    "$set": {
                        "product_id": pid, "lot_number": ref, "expiry_date": exp,
                        # p661/F11: الدفعة بالوحدة الأساسية مثل المخزون —
                        # وإلا كسر إسقاط FEFO (p565) وحدةً ضد وحدة.
                        "quantity": float(base_qty if base_qty is not None
                                          else item.get("quantity", 0) or 0),
                        "alert_days": int(alert_days), "source": "purchase",
                        "purchase_ref": ref, "purchase_item_index": item_index,
                    },
                    "$setOnInsert": {"created_at": now},
                },
                upsert=True, session=session,
            )

    async def _reverse_item_extras(product, item: dict, ref: str, item_index: int = 0, session=None):
        """Reverse only purchase-created lots, preserving independent manual lots."""
        # p588-002: same non-string guard as _sync_item_extras — a poisoned
        # expiry used to dead-lock reopen/delete in a persistent 500.
        _exp_raw = item.get("expiry_date")
        exp = _exp_raw.strip() if isinstance(_exp_raw, str) else ""
        if not exp:
            return
        pid = product.get("id")
        lot_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"purchase-lot:{ref}:{pid}:{item_index}"))
        await db.product_lots.delete_many({
            "product_id": pid, "lot_number": ref,
            "$or": [
                {"id": lot_id},
                {"source": "purchase"},
                {"source": {"$exists": False}},  # legacy purchase lots
            ],
        }, session=session)

    async def _apply_purchase_stock(items, sign: int, now: str, sync_prices: bool = True, ref: str = "",
                                    admin_name: str = "", warehouse_id: str = "", session=None):
        # Shared by direct creation and draft confirmation so every stock
        # activation applies the same price, history, lot and alert semantics.
        price_changes = []
        for item_index, item in enumerate(items):
            pid = item.get("product_id")
            qty = item.get("quantity", 0)
            if not pid or not qty:
                continue
            product = await db.products.find_one({"id": pid}, session=session)
            if not product:
                raise HTTPException(status_code=404, detail=f"المنتج المرتبط بالشراء غير موجود: {pid}")
            # P631-003: a legacy TEXT/NaN product quantity crashed the
            # confirm with a bare ValueError AFTER the claim — a persistent
            # 500 deadlock (proven on staging). Fail closed BEFORE any write.
            try:
                old_quantity = float(product.get("quantity", 0) or 0)
            except (TypeError, ValueError):
                raise HTTPException(status_code=409, detail=NON_FINITE_PRODUCT_DETAIL)
            if not math.isfinite(old_quantity):
                raise HTTPException(status_code=409, detail=NON_FINITE_PRODUCT_DETAIL)
            updates = {"$inc": {"quantity": sign * qty}}
            sync_item_price = sync_prices and item.get("update_product_prices") is not False
            # P631-003: same wall for a poisoned stored purchase price.
            try:
                old_pp = float(product.get("purchase_price") or 0)
            except (TypeError, ValueError):
                raise HTTPException(status_code=409, detail=NON_FINITE_PRODUCT_DETAIL)
            if not math.isfinite(old_pp):
                raise HTTPException(status_code=409, detail=NON_FINITE_PRODUCT_DETAIL)
            new_pp = float(item.get("unit_price", 0) or 0)
            # p661/F11: وحدة الشراء → الأساسية (كرتون 12 → كمية ×12، تكلفة ÷12).
            # factor=1 (الافتراضي/الملوث) يعيد المدخلات كما هي — بلا تغيير قديم.
            qty, new_pp = _to_base_units(qty, new_pp, product)
            if qty == 0:
                continue  # تحويل أدنى من دقة التخزين — لا حركة
            updates["$inc"]["quantity"] = sign * qty  # يستبدل الكمية الخام أعلاه
            if sign > 0:
                # p650/F3: متوسط التكلفة المرجح — يُحدَّث مع كل شراء وارد بغض
                # النظر عن مزامنة سعر الشراء المعروض (purchase_price يبقى كما هو).
                try:
                    _old_avg = float(product.get("avg_cost") or 0)
                except (TypeError, ValueError):
                    raise HTTPException(status_code=409, detail=NON_FINITE_PRODUCT_DETAIL)
                if not math.isfinite(_old_avg):
                    raise HTTPException(status_code=409, detail=NON_FINITE_PRODUCT_DETAIL)
                updates.setdefault("$set", {})["avg_cost"] = _weighted_avg_cost(
                    old_quantity, _old_avg, qty, new_pp)
            if sign > 0 and sync_item_price:
                updates["$set"] = {"purchase_price": new_pp, "updated_at": now}
                if old_pp > 0 and abs(new_pp - old_pp) > 1e-9:
                    price_changes.append({"product_id": pid, "name": product.get("name_ar") or product.get("name_en") or pid,
                                          "old_price": old_pp, "new_price": new_pp})
            if sign > 0:
                # p530: stamp last_purchase_date at write time — the products
                # list previously recomputed it via a per-read $unwind
                # aggregation over purchases (O(purchases) every list call).
                updates.setdefault("$set", {})["last_purchase_date"] = now
            await db.products.update_one({"id": pid}, updates, session=session)
            # p654/F1: دفتر حركات المخزون — حركة شراء داخل نفس المعاملة
            from services.stock_ledger import record_movement as _rec_mv
            await _rec_mv(
                db, product_id=pid, change=sign * qty, source="purchase",
                reference_id=ref or None, unit_cost=new_pp,
                created_by=admin_name or None, session=session)
            if warehouse_id:
                from services.warehouse_stock import adjust_warehouse_stock
                await adjust_warehouse_stock(
                    db, pid, warehouse_id, sign * qty,
                    product_quantity_before=old_quantity, session=session,
                    initialize_from_product=True,
                    allow_negative=sign < 0,  # p501: reversal must not be blocked by consumed stock
                )
            if sign > 0:
                if sync_item_price and abs(new_pp - old_pp) > 1e-9:
                    await db.price_history.insert_one({
                        "id": str(uuid.uuid4()),
                        "product_id": pid,
                        "product_name": product.get("name_ar") or product.get("name_en") or "",
                        "old_price": old_pp,
                        "new_price": new_pp,
                        "price_type": "purchase_price",
                        "change_percent": round(((new_pp - old_pp) / old_pp) * 100, 2) if old_pp else 0.0,
                        "changed_by": admin_name,
                        "changed_by_name": admin_name,
                        "source": "purchase",
                        "reference": ref,
                        "created_at": now,
                    }, session=session)
                await _sync_item_extras(product, item, ref, now, admin_name, item_index=item_index, base_qty=qty, session=session)  # p661/F11: qty محوَّلة
                if old_quantity == 0 and qty > 0:
                    # p588-004: insert_one died on uniq_unread_type_ref when a
                    # purchase was confirmed, reopened (the unread notification
                    # survives) and re-confirmed — DuplicateKeyError, 5
                    # retries, then a persistent 500 with the purchase stuck
                    # unconfirmable. Upsert on the unique key instead: the
                    # unread notification is kept and the re-confirm succeeds.
                    await db.notifications.update_one(
                        {"type": "restock", "reference_id": f"restock:{ref}:{pid}",
                         "read": False},
                        {"$setOnInsert": {
                            "id": str(uuid.uuid4()), "type": "restock",
                            "reference_id": f"restock:{ref}:{pid}",
                            "message_en": f"Product '{product.get('name_en')}' is back in stock!",
                            "message_ar": f"المنتج '{product.get('name_ar')}' متوفر مرة أخرى!",
                            "product_id": pid, "read": False, "created_at": now,
                        }},
                        upsert=True, session=session)
            else:
                await _reverse_item_extras(product, item, ref, item_index=item_index, session=session)
        if price_changes:
            from services.cost_drift import check_cost_drift
            await check_cost_drift(db, price_changes, ref_label=ref, user_name=admin_name, session=session)

    async def _activate_purchase_financials(
        purchase_doc: dict, admin: dict, session=None,
        event_type: str = "purchase.recorded", activation_id: str = "",
    ):
        # Financial activation is separate from stock activation: an
        # unconfirmed draft remains inert, while confirmation activates both.
        # P631-006: a poisoned legacy payment_method would match an ARBITRARY
        # cash box (operator injection) — fail closed before any movement.
        if not _doc_methods_sane(purchase_doc):
            raise HTTPException(status_code=409, detail=POISONED_METHOD_DETAIL)
        await adjust_supplier_mirror(
            db, purchase_doc["supplier_id"],
            total_purchases=purchase_doc.get("total", 0),
            balance=purchase_doc.get("remaining", 0),
            session=session,
        )
        paid = float(purchase_doc.get("paid_amount", 0) or 0)
        if paid > 0:
            method = purchase_doc.get("payment_method", "cash")
            # p588-003: tenants provisioned before p68/p86 have no
            # "personal"/"ecom_store" box — a paid purchase used to commit
            # (201) with the mirror updated, a ghost transaction row and the
            # accounting event, and ZERO money movement (P586-E2 doctrine:
            # refuse — the money would vanish). Raising aborts the create /
            # confirm transaction with every effect.
            if not await db.cash_boxes.find_one({"id": method}, {"_id": 0, "id": 1}, session=session):
                raise HTTPException(
                    status_code=404,
                    detail=f"الصندوق '{method}' غير موجود لدى هذا المستأجر — راجع الدعم لتهيئة الصناديق")
            await db.cash_boxes.update_one(
                {"id": method},
                {"$inc": {"balance": -paid}, "$set": {"updated_at": purchase_doc.get("updated_at") or purchase_doc.get("created_at")}},
                session=session,
            )
            await db.transactions.insert_one({
                "id": str(uuid.uuid4()), "cash_box_id": method,
                "type": "expense", "amount": paid,
                "description": f"مشتريات - فاتورة {purchase_doc.get('invoice_number', '')}",
                "reference_type": "purchase", "reference_id": purchase_doc["id"],
                "created_at": purchase_doc.get("updated_at") or purchase_doc.get("created_at"),
                "created_by": admin.get("name", ""),
            }, session=session)
        from services.outbox import outbox_write
        from config.database import main_db as _main_db
        event_payload = {
            "purchase_id": purchase_doc["id"],
            "invoice_number": purchase_doc.get("invoice_number", ""),
            "total": purchase_doc.get("total", 0),
            "paid_amount": paid,
            "remaining": purchase_doc.get("remaining", 0),
            "payment_method": purchase_doc.get("payment_method", "cash"),
            "supplier_id": purchase_doc.get("supplier_id"),
        }
        if activation_id:
            event_payload["activation_id"] = activation_id
        await outbox_write(
            _main_db, event_type, event_payload,
            tenant_id=admin.get("tenant_id") or "platform",
            source="purchases_routes",
            session=session,
        )

    @router.post("", status_code=201)
    async def create_purchase(purchase: dict, admin: dict = Depends(require_permission("purchases.add"))):
        from models.schemas import PurchaseCreate
        p = PurchaseCreate(**purchase)
        purchase_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()

        # The invoice, stock, prices, supplier, cash, accounting rows and outbox
        # event are one atomic operation. Drafts only persist the inert invoice.
        import asyncio
        from config.database import client
        from pymongo.errors import DuplicateKeyError, PyMongoError
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        invoice_number = await _generate_invoice_number("PUR", session=tx_session)
                        supplier = await db.suppliers.find_one({"id": p.supplier_id}, session=tx_session)
                        if not supplier:
                            raise HTTPException(status_code=404, detail="Supplier not found")

                        remaining = p.total - p.paid_amount
                        status = "paid" if remaining <= 0 else ("partial" if p.paid_amount > 0 else "unpaid")
                        purchase_doc = {
                            "id": purchase_id, "invoice_number": invoice_number,
                            "code": p.code or "",
                            "supplier_id": p.supplier_id, "supplier_name": supplier["name"],
                            "items": [item.model_dump() for item in p.items],
                            "total": p.total, "paid_amount": p.paid_amount,
                            "remaining": max(0, remaining), "payment_method": p.payment_method,
                            "payments": ([{"amount": p.paid_amount, "method": p.payment_method, "at": now}] if p.paid_amount > 0 else []),
                            "status": status, "notes": p.notes or "",
                            "created_at": now, "created_by": admin["name"]
                        }
                        # p649/F4: ربط الشراء بالحصة المفتوحة لصاحبه (بالـ id ثم
                        # بالاسم احتياطياً) كي يُخصم نقدُه من متوقع صندوقها.
                        _open_sess = await db.daily_sessions.find_one(
                            {"user_id": admin.get("id"), "status": "open"},
                            {"_id": 0, "id": 1}, session=tx_session)
                        if not _open_sess:
                            _open_sess = await db.daily_sessions.find_one(
                                {"user_name": admin.get("name"), "status": "open"},
                                {"_id": 0, "id": 1}, session=tx_session)
                        if _open_sess:
                            purchase_doc["session_id"] = _open_sess["id"]
                        wid = purchase.get("warehouse_id") or ""
                        if wid and (not isinstance(wid, str) or len(wid) > 120):
                            # P631-005: a dict warehouse_id ({"$ne": ""}) matched an
                            # ARBITRARY warehouse (operator injection), stamped its
                            # name on the invoice and wrote a phantom
                            # warehouse_stock row (proven on staging: 201 + leak).
                            raise HTTPException(status_code=400, detail="معرّف المخزن غير صالح")
                        purchase_doc["warehouse_id"] = wid
                        raw_wn = purchase.get("warehouse_name") or ""
                        if not isinstance(raw_wn, str) or len(raw_wn) > 200:
                            # p580-004: raw dict field bypasses the schema
                            raise HTTPException(status_code=400, detail="اسم المخزن غير صالح أو أطول من الحد")
                        purchase_doc["warehouse_name"] = raw_wn
                        if wid:
                            wh = await db.warehouses.find_one({"id": wid}, session=tx_session)
                            if not wh:
                                raise HTTPException(status_code=404, detail="Warehouse not found")
                            purchase_doc["warehouse_name"] = wh.get("name", purchase_doc["warehouse_name"])
                        cs = purchase.get("confirm_stock", True)
                        if not isinstance(cs, bool):
                            # p580-004: raw dict field — the string "false" is
                            # truthy and CONFIRMED stock the caller asked to
                            # keep as draft.
                            raise HTTPException(status_code=400, detail="confirm_stock يجب أن يكون قيمة منطقية (true/false)")
                        confirm_stock = cs
                        purchase_doc["stock_status"] = "confirmed" if confirm_stock else "draft"
                        purchase_doc["financial_status"] = "active" if confirm_stock else "inactive"
                        purchase_doc["stock_confirmed_at"] = now if confirm_stock else None
                        purchase_doc["stock_reversed_at"] = None
                        purchase_doc["stock_events"] = ([{
                            "type": "confirmed", "at": now,
                            "by_id": admin.get("id", ""), "by_name": admin.get("name", ""),
                        }] if confirm_stock else [])
                        await db.purchases.insert_one(purchase_doc, session=tx_session)

                        if confirm_stock:
                            await _apply_purchase_stock(
                                [item.model_dump() for item in p.items], +1, now,
                                ref=invoice_number, admin_name=admin.get("name", ""),
                                warehouse_id=purchase_doc.get("warehouse_id", ""), session=tx_session,
                            )
                            await _activate_purchase_financials(purchase_doc, admin, session=tx_session)

                        purchase_doc.pop("_id", None)
                        return purchase_doc
            except (DuplicateKeyError, PyMongoError) as exc:
                if attempt == 4 or (
                    not isinstance(exc, DuplicateKeyError)
                    and not exc.has_error_label("TransientTransactionError")
                ):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    # ── Get Purchases ──
    @router.get("")
    async def get_purchases(supplier_id: Optional[str] = None,
                            start_date: Optional[str] = None, end_date: Optional[str] = None,
                            admin: dict = Depends(require_permission("purchases.view"))):
        query = {"supplier_id": supplier_id} if supplier_id else {}
        if start_date:
            query["created_at"] = {"$gte": start_date}
        if end_date:
            if "created_at" in query:
                query["created_at"]["$lte"] = end_date
            else:
                query["created_at"] = {"$lte": end_date}
        # P640-006: the 1000-row cap silently dropped older invoices for any
        # tenant beyond it (proven on staging: 1005 real -> 1000 served;
        # PurchasesPage consumes this plain list). p492 parity raise.
        docs = await db.purchases.find(query, {"_id": 0}).sort("created_at", -1).to_list(5000)
        # p580-001: one legacy-poisoned row used to 500 the whole list
        return sanitize_finite_tree(docs)

    # ── Paginated Purchases ──
    @router.get("/paginated")
    async def get_purchases_paginated(
        supplier_id: Optional[str] = None,
        start_date: Optional[str] = None, end_date: Optional[str] = None,
        page: int = 1, page_size: int = 20,
        admin: dict = Depends(require_permission("purchases.view"))
    ):
        from utils.pagination import paginate
        query = {}
        if supplier_id:
            query["supplier_id"] = supplier_id
        if start_date:
            query["created_at"] = {"$gte": start_date}
        if end_date:
            if "created_at" in query:
                query["created_at"]["$lte"] = end_date
            else:
                query["created_at"] = {"$lte": end_date}
        result = await paginate(db.purchases, query, page, page_size)
        result["items"] = sanitize_finite_tree(result.get("items") or [])  # p580-001
        return result

    # ── Generate Purchase Code ──

    # ── p150: OCR scan of a supplier invoice photo (Gemini vision) ──
    @router.post("/scan-invoice")
    async def scan_purchase_invoice(data: dict, user: dict = Depends(require_permission("purchases.add"))):
        """p150: صورة فاتورة شراء من كاميرا الهاتف → Gemini vision يستخرج مسودة + مطابقة تلقائية مع المنتجات والموردين"""
        import base64 as _b64
        import json as _j
        import re as _re2
        b64 = (data.get("image_base64") or "").strip()
        if not b64:
            raise HTTPException(status_code=400, detail="الصورة مطلوبة")
        if "," in b64[:40]:
            b64 = b64.split(",", 1)[1]
        try:
            img_bytes = _b64.b64decode(b64)
        except Exception:
            raise HTTPException(status_code=400, detail="صورة غير صالحة")
        if len(img_bytes) > 8 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="الصورة أكبر من 8MB")
        if len(img_bytes) < 2000:
            raise HTTPException(status_code=400, detail="الصورة صغيرة جداً أو فارغة")

        mime = "image/jpeg"
        if img_bytes[:4] == b"\x89PNG":
            mime = "image/png"
        elif img_bytes[:4] == b"RIFF" and img_bytes[8:12] == b"WEBP":
            mime = "image/webp"

        from services.ai_service import AIService
        if not AIService.is_configured():
            raise HTTPException(status_code=503, detail="ميزة المسح غير مفعّلة — مفتاح Gemini غير مهيأ")

        prompt = (
            'You are reading a supplier PURCHASE INVOICE photo (Arabic/French/English, printed or handwritten). '
            'Extract and reply with ONLY valid JSON (no markdown fences, no explanation) in exactly this shape: '
            '{"supplier_name": str, "invoice_number": str, "invoice_date": "YYYY-MM-DD or empty", '
            '"items": [{"name": str, "quantity": number, "unit_price": number}], "total": number}. '
            'List every purchased line with name, quantity and unit price (unit, not line total). '
            'Unreadable values become empty string or 0. Plain numbers only, no currency symbols.'
        )
        try:
            from google.genai import types
            resp = await AIService.generate_content([
                prompt,
                types.Part.from_bytes(data=img_bytes, mime_type=mime),
            ])
            text = (resp.text or "").strip()
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"فشل تحليل الصورة: {str(e)[:120]}")

        m = _re2.search(r"\{.*\}", text, _re2.S)
        draft = None
        if m:
            try:
                draft = _j.loads(m.group(0))
            except Exception:
                draft = None
        if not isinstance(draft, dict):
            raise HTTPException(status_code=422, detail="لم يتمكن النظام من قراءة الفاتورة — جرّب صورة أوضح بإضاءة أفضل")

        def _safe_total(v):
            # P640-007: Gemini's total may arrive as formatted text
            # ("12,500 دج") — a raw float() raised ValueError (500) on an
            # otherwise good draft. Coerce; only finite values pass.
            try:
                res = float(v or 0)
                return res if math.isfinite(res) else 0.0
            except (TypeError, ValueError):
                pass
            try:
                cleaned = _re2.sub(r"[^\d.\-]", "", str(v))
                res = float(cleaned) if cleaned else 0.0
                return res if math.isfinite(res) else 0.0
            except (TypeError, ValueError):
                return 0.0
        items_out = []
        _raw_items = draft.get("items")
        if not isinstance(_raw_items, list):
            # P640-007: a scalar/string items field iterated CHARACTERS into
            # it.get — bare AttributeError (500). Malformed shape = no items.
            _raw_items = []
        for it in _raw_items[:60]:
            if not isinstance(it, dict):
                # P640-007: string entries crashed it.get (500) — skip them.
                continue
            name = str(it.get("name") or "").strip()[:120]
            try:
                qty = float(it.get("quantity") or 0) or 1
            except Exception:
                qty = 1
            try:
                price = float(it.get("unit_price") or 0)
            except Exception:
                price = 0
            match = None
            if name:
                rx = {"$regex": f"^{_re2.escape(name)}$", "$options": "i"}
                match = await db.products.find_one(
                    {"$or": [{"name_ar": rx}, {"name_en": rx}, {"barcode": name}]},
                    {"_id": 0, "id": 1, "name_ar": 1, "name_en": 1, "purchase_price": 1, "retail_price": 1})
                if not match and len(name) >= 6:
                    rx2 = {"$regex": _re2.escape(name[:25]), "$options": "i"}
                    match = await db.products.find_one(
                        {"$or": [{"name_ar": rx2}, {"name_en": rx2}]},
                        {"_id": 0, "id": 1, "name_ar": 1, "name_en": 1, "purchase_price": 1, "retail_price": 1})
            items_out.append({
                "raw_name": name, "quantity": qty, "unit_price": price,
                "product_id": match.get("id") if match else None,
                "product_name": (match.get("name_ar") or match.get("name_en")) if match else None,
            })

        supplier_id = None
        supplier_name_found = None
        sname = str(draft.get("supplier_name") or "").strip()[:120]
        if sname:
            rxs = {"$regex": _re2.escape(sname[:25]), "$options": "i"}
            sup = await db.suppliers.find_one({"name": rxs}, {"_id": 0, "id": 1, "name": 1})
            if sup:
                supplier_id, supplier_name_found = sup["id"], sup.get("name")

        return {
            "success": True,
            "draft": {
                "supplier_name": sname,
                "invoice_number": str(draft.get("invoice_number") or "")[:60],
                "invoice_date": str(draft.get("invoice_date") or "")[:20],
                "total": _safe_total(draft.get("total")),
                "items": items_out,
            },
            "matched_supplier_id": supplier_id,
            "matched_supplier_name": supplier_name_found,
        }

    @router.get("/generate-code")
    async def generate_purchase_code(user: dict = Depends(require_tenant)):
        # p257: atomic counter
        from services.code_generator import next_code
        return {"code": await next_code(db, "purchases", "AC", 4, True)}

    # ── Get Single Purchase ──
    @router.post("/{purchase_id}/confirm-stock")
    async def confirm_purchase_stock(purchase_id: str, admin: dict = Depends(require_permission("purchases.edit"))):
        # Claim and activate in one transaction. Concurrent confirmations retry
        # the write conflict, then observe the committed state without applying
        # stock, supplier, cash, price-history or accounting effects twice.
        import asyncio
        from config.database import client
        from pymongo.errors import DuplicateKeyError, PyMongoError
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        now = datetime.now(timezone.utc).isoformat()
                        purchase_doc = await db.purchases.find_one_and_update(
                            {"id": purchase_id, "stock_status": {"$ne": "confirmed"}},
                            {"$set": {
                                "stock_status": "confirmed", "updated_at": now,
                                "stock_confirmed_at": now, "stock_reversed_at": None,
                            }, "$push": {"stock_events": {
                                "type": "confirmed", "at": now,
                                "by_id": admin.get("id", ""), "by_name": admin.get("name", ""),
                            }}},
                            session=tx_session,
                        )
                        if purchase_doc is None:
                            existing = await db.purchases.find_one(
                                {"id": purchase_id}, {"_id": 0, "stock_status": 1, "financial_status": 1},
                                session=tx_session,
                            )
                            if not existing:
                                raise HTTPException(status_code=404, detail="Purchase not found")
                            return {
                                "message": "المخزون مؤكد مسبقاً", "stock_status": "confirmed",
                                "financial_status": existing.get("financial_status"),
                            }
                        # p580-002: a draft predating the write walls may
                        # hold NaN items/totals — confirming it would $inc the
                        # poison into product stock, supplier mirror and cash.
                        if not _doc_money_finite(purchase_doc) or not _finite_money(
                                *[it.get("quantity") for it in purchase_doc.get("items", []) if isinstance(it, dict)],
                                *[it.get("unit_price") for it in purchase_doc.get("items", []) if isinstance(it, dict)]):
                            raise HTTPException(status_code=409, detail=NON_FINITE_DOC_DETAIL)
                        if not _doc_methods_sane(purchase_doc):
                            # P631-006: poisoned legacy payment method
                            raise HTTPException(status_code=409, detail=POISONED_METHOD_DETAIL)
                        await _apply_purchase_stock(
                            purchase_doc.get("items", []), +1, now,
                            ref=purchase_doc.get("invoice_number", ""), admin_name=admin.get("name", ""),
                            warehouse_id=purchase_doc.get("warehouse_id", ""), session=tx_session,
                        )
                        financial_status = purchase_doc.get("financial_status", "inactive")
                        if financial_status == "inactive":
                            financial_doc = {**purchase_doc, "updated_at": now}
                            is_reactivation = int(purchase_doc.get("reopen_count", 0) or 0) > 0
                            await _activate_purchase_financials(
                                financial_doc, admin, session=tx_session,
                                event_type="purchase.reactivated" if is_reactivation else "purchase.recorded",
                                activation_id=str(uuid.uuid4()) if is_reactivation else "",
                            )
                            financial_status = "active"
                            await db.purchases.update_one(
                                {"id": purchase_id}, {"$set": {"financial_status": "active"}}, session=tx_session
                            )
                        return {
                            "message": "تم تأكيد المخزون", "stock_status": "confirmed",
                            "financial_status": financial_status,
                        }
            except (DuplicateKeyError, PyMongoError) as exc:
                if attempt == 4 or (
                    not isinstance(exc, DuplicateKeyError)
                    and not exc.has_error_label("TransientTransactionError")
                ):
                    raise
                existing = await db.purchases.find_one(
                    {"id": purchase_id}, {"_id": 0, "stock_status": 1, "financial_status": 1}
                )
                if existing and existing.get("stock_status") == "confirmed":
                    return {
                        "message": "المخزون مؤكد مسبقاً", "stock_status": "confirmed",
                        "financial_status": existing.get("financial_status"),
                    }
                await asyncio.sleep(0.02 * (2 ** attempt))

    async def _reopen_purchase_impl(purchase_id: str, admin: dict, session):
        # Claim the confirmed document before reversing anything. Stock and all
        # active financial effects share the transaction, so retries and
        # concurrent requests cannot reverse the same purchase twice.
        now = datetime.now(timezone.utc).isoformat()
        purchase_doc = await db.purchases.find_one_and_update(
            {"id": purchase_id, "stock_status": "confirmed"},
            {"$set": {
                "stock_status": "draft", "updated_at": now, "stock_reversed_at": now,
            }, "$inc": {"reopen_count": 1}, "$push": {"stock_events": {
                "type": "reversed", "at": now,
                "by_id": admin.get("id", ""), "by_name": admin.get("name", ""),
            }}},
            session=session,
        )
        if purchase_doc is None:
            existing = await db.purchases.find_one(
                {"id": purchase_id}, {"_id": 0, "stock_status": 1, "financial_status": 1}, session=session
            )
            if not existing:
                raise HTTPException(status_code=404, detail="Purchase not found")
            return {
                "message": "الفاتورة غير مؤكدة",
                "stock_status": existing.get("stock_status", "draft"),
                "financial_status": existing.get("financial_status", "inactive"),
            }
        # p580-002: poisoned payments[] $inc'd the CASH BOX to NaN on
        # reopen (proven on staging: cash=nan). Fail closed before any
        # reversal — raising aborts the transaction and restores the claim.
        if not _doc_money_finite(purchase_doc):
            raise HTTPException(status_code=409, detail=NON_FINITE_DOC_DETAIL)
        if not _doc_methods_sane(purchase_doc):
            # P631-006: poisoned method dict wedged reopen with a TypeError
            # (500) and could target an arbitrary box — fail closed.
            raise HTTPException(status_code=409, detail=POISONED_METHOD_DETAIL)
        # p601-001: the p580-002 wall guarded the CONFIRM path's items only —
        # the reversal paths $inc'd raw legacy item quantities into product
        # stock (proven on staging: NaN quantity -> qty=nan, sc=200).
        if not _finite_money(*[it.get("quantity") for it in purchase_doc.get("items", []) if isinstance(it, dict)]):
            raise HTTPException(status_code=409, detail=NON_FINITE_DOC_DETAIL)
        await _apply_purchase_stock(
            purchase_doc.get("items", []), -1, now, sync_prices=False,
            ref=purchase_doc.get("invoice_number", ""), admin_name=admin["name"],
            warehouse_id=purchase_doc.get("warehouse_id", ""), session=session,
        )
        financial_active = purchase_doc.get("financial_status") == "active" or (
            "financial_status" not in purchase_doc
        )
        if financial_active:
            reversal_id = str(uuid.uuid4())
            await adjust_supplier_mirror(
                db, purchase_doc["supplier_id"],
                total_purchases=-purchase_doc.get("total", 0),
                balance=-purchase_doc.get("remaining", 0), session=session,
            )
            payments_by_method = {}
            for pay in purchase_doc.get("payments") or []:
                method = pay.get("method", "cash")
                payments_by_method[method] = payments_by_method.get(method, 0.0) + float(pay.get("amount", 0) or 0)
            if not payments_by_method and float(purchase_doc.get("paid_amount", 0) or 0) != 0:
                payments_by_method[purchase_doc.get("payment_method", "cash")] = float(purchase_doc.get("paid_amount", 0) or 0)
            for method, net_paid in payments_by_method.items():
                if not method or abs(net_paid) < 1e-9:
                    continue
                await db.cash_boxes.update_one(
                    {"id": method}, {"$inc": {"balance": net_paid}, "$set": {"updated_at": now}}, session=session
                )
                await db.transactions.insert_one({
                    "id": str(uuid.uuid4()), "cash_box_id": method,
                    "type": "income" if net_paid > 0 else "expense", "amount": abs(net_paid),
                    "description": f"إعادة فتح مشتريات - فاتورة {purchase_doc.get('invoice_number', '')}",
                    "reference_type": "purchase_reopen", "reference_id": purchase_id,
                    "created_at": now, "created_by": admin["name"],
                }, session=session)
            from services.outbox import outbox_write
            from config.database import main_db as _main_db
            await outbox_write(
                _main_db, "purchase.reopened",
                {
                    "reversal_id": reversal_id, "purchase_id": purchase_id,
                    "invoice_number": purchase_doc.get("invoice_number", ""),
                    "total": purchase_doc.get("total", 0),
                    "paid_amount": purchase_doc.get("paid_amount", 0),
                    "remaining": purchase_doc.get("remaining", 0),
                    "payment_method": purchase_doc.get("payment_method", "cash"),
                    "supplier_id": purchase_doc.get("supplier_id"),
                },
                tenant_id=admin.get("tenant_id") or "platform",
                source="purchases_routes", session=session,
            )
            await db.purchases.update_one(
                {"id": purchase_id}, {"$set": {"financial_status": "inactive"}}, session=session
            )
        return {"message": "تمت إعادة فتح الفاتورة", "stock_status": "draft", "financial_status": "inactive"}

    @router.post("/{purchase_id}/reopen")
    async def reopen_purchase(purchase_id: str, admin: dict = Depends(require_permission("purchases.edit"))):
        _require_purchase_manager(admin)  # p672: worker cannot reopen/cancel purchases directly
        import asyncio
        from config.database import client
        from pymongo.errors import DuplicateKeyError, PyMongoError
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        return await _reopen_purchase_impl(purchase_id, admin, tx_session)
            except (DuplicateKeyError, PyMongoError) as exc:
                if attempt == 4 or (
                    not isinstance(exc, DuplicateKeyError)
                    and not exc.has_error_label("TransientTransactionError")
                ):
                    raise
                existing = await db.purchases.find_one(
                    {"id": purchase_id}, {"_id": 0, "stock_status": 1, "financial_status": 1}
                )
                if existing and existing.get("stock_status") != "confirmed":
                    return {
                        "message": "الفاتورة غير مؤكدة",
                        "stock_status": existing.get("stock_status", "draft"),
                        "financial_status": existing.get("financial_status", "inactive"),
                    }
                await asyncio.sleep(0.02 * (2 ** attempt))

    @router.get("/{purchase_id}")
    async def get_purchase(purchase_id: str, admin: dict = Depends(require_permission("purchases.view"))):
        purchase = await db.purchases.find_one({"id": purchase_id}, {"_id": 0})
        if not purchase:
            raise HTTPException(status_code=404, detail="Purchase not found")
        return sanitize_finite_tree(purchase)  # p580-001

    # ── Update Purchase ──
    async def _apply_full_purchase_edit(old_p: dict, update_data, admin: dict, session):
        """p672: full atomic purchase edit — items/qty/prices/supplier/method/paid/notes/code.
        Adjusts stock deltas with ledger entries, weighted cost, supplier mirror, cash boxes
        and outbox accounting event inside ONE Mongo transaction. Money integrity preserved."""
        if not _doc_money_finite(old_p):
            raise HTTPException(status_code=409, detail=NON_FINITE_DOC_DETAIL)
        if not _doc_methods_sane(old_p):
            raise HTTPException(status_code=409, detail=POISONED_METHOD_DETAIL)
        now = datetime.now(timezone.utc).isoformat()
        old_total = round(float(old_p.get("total") or 0.0), 2)
        old_paid = round(float(old_p.get("paid_amount") or 0.0), 2)
        old_remaining = round(float(old_p.get("remaining") if old_p.get("remaining") is not None else max(0.0, old_total - old_paid)), 2)
        stock_confirmed = (old_p.get("stock_status", "confirmed") == "confirmed")
        financial_active = old_p.get("financial_status") == "active" or (
            "financial_status" not in old_p and stock_confirmed)

        supplier_id = (update_data.supplier_id or old_p.get("supplier_id") or "").strip()
        if not supplier_id:
            raise HTTPException(status_code=400, detail="المورد مطلوب")
        supplier = await db.suppliers.find_one({"id": supplier_id}, session=session)
        if not supplier:
            raise HTTPException(status_code=404, detail="المورد غير موجود")
        payment_method = (update_data.payment_method or old_p.get("payment_method") or "cash").strip()
        if not payment_method or len(payment_method) > 40 or not isinstance(payment_method, str):
            raise HTTPException(status_code=400, detail="وسيلة الدفع غير صالحة")

        raw_items = update_data.items if update_data.items is not None else (old_p.get("items") or [])
        if not isinstance(raw_items, list) or not raw_items or len(raw_items) > 500:
            raise HTTPException(status_code=400, detail="فاتورة المشتريات يجب أن تحتوي صنفًا واحدًا على الأقل")

        new_items = []
        new_base_qty = {}
        new_line_prices = {}
        for raw in raw_items:
            if not isinstance(raw, dict):
                raise HTTPException(status_code=400, detail="بند فاتورة غير صالح")
            pid = str(raw.get("product_id") or "").strip()
            if not pid or len(pid) > 100:
                raise HTTPException(status_code=400, detail="معرّف منتج غير صالح")
            prod = await db.products.find_one({"id": pid}, session=session)
            if not prod:
                raise HTTPException(status_code=400, detail="منتج غير موجود — أعد اختياره من القائمة")
            if not _finite_money(raw.get("quantity"), raw.get("unit_price")):
                raise HTTPException(status_code=400, detail="كمية أو سعر غير صالح")
            qty = float(raw.get("quantity") or 0)
            up = float(raw.get("unit_price") or 0)
            if qty <= 0 or qty > 1e9 or up < 0 or up > 1e9:
                raise HTTPException(status_code=400, detail="الكمية يجب أن تكون أكبر من صفر والسعر صفر أو أكثر")
            rp = raw.get("retail_price")
            rp_val = None
            if rp is not None and rp != "":
                if not _finite_money(rp) or float(rp) < 0:
                    raise HTTPException(status_code=400, detail="سعر البيع غير صالح")
                rp_val = round(float(rp), 2)
            bq, bup = _to_base_units(qty, up, prod)
            pname = raw.get("product_name")
            if not isinstance(pname, str) or not pname.strip():
                pname = prod.get("name_ar") or prod.get("name") or prod.get("name_en") or pid
            line_total = round(qty * up, 2)
            new_items.append({
                "product_id": pid,
                "product_name": pname[:300],
                "quantity": round(qty, 4),
                "unit_price": round(up, 4),
                "total": line_total,
                "update_product_prices": bool(raw.get("update_product_prices", True)),
                "retail_price": rp_val,
                "expiry_date": raw.get("expiry_date") or "",
                "alert_days": raw.get("alert_days") if isinstance(raw.get("alert_days"), int) else 30,
                "_bup": bup, "_bp_price_weight": bq * bup, "_bq": bq,
            })
            new_base_qty[pid] = round(new_base_qty.get(pid, 0.0) + bq, 6)
            w, sq = new_line_prices.get(pid, (0.0, 0.0))
            new_line_prices[pid] = (w + bq * bup, sq + bq)

        clean_items = [{k: v for k, v in it.items() if not k.startswith("_")} for it in new_items]
        new_total = round(sum(it["total"] for it in new_items), 2)
        new_paid = old_paid if update_data.paid_amount is None else float(update_data.paid_amount)
        if not math.isfinite(new_paid) or new_paid < -0.001:
            raise HTTPException(status_code=400, detail="المبلغ المدفوع غير صالح")
        if new_paid > new_total + 0.01:
            raise HTTPException(status_code=400, detail=f"المبلغ المدفوع ({new_paid:.2f}) يتجاوز إجمالي الفاتورة الجديد ({new_total:.2f})")
        new_paid = round(min(max(0.0, new_paid), new_total), 2)
        new_remaining = round(max(0.0, new_total - new_paid), 2)
        new_status = "paid" if new_remaining <= 0.009 else ("partial" if new_paid > 0 else "unpaid")

        # Old base quantities
        old_base_qty = {}
        for it in (old_p.get("items") or []):
            pid = it.get("product_id")
            if not pid:
                continue
            prod_old = await db.products.find_one({"id": pid}, session=session)
            bq, _ = _to_base_units(float(it.get("quantity") or 0), float(it.get("unit_price") or 0), prod_old or {})
            old_base_qty[pid] = round(old_base_qty.get(pid, 0.0) + bq, 6)

        # Apply stock deltas
        if stock_confirmed:
            from services.stock_ledger import record_movement as _rec_mv
            for pid in sorted(set(old_base_qty) | set(new_base_qty)):
                dq = round(new_base_qty.get(pid, 0.0) - old_base_qty.get(pid, 0.0), 4)
                prod = await db.products.find_one({"id": pid}, session=session)
                if not prod:
                    raise HTTPException(status_code=400, detail="منتج في الفاتورة القديمة غير موجود")
                old_q = float(prod.get("quantity") or 0)
                old_avg = float(prod.get("avg_cost") or prod.get("purchase_price") or 0)
                inc = {}
                set_u = {"updated_at": now}
                new_pp = None
                if pid in new_line_prices:
                    wsum, qsum = new_line_prices[pid]
                    cand_pp = round(wsum / qsum, 4) if qsum > 0 else 0.0
                    # Do not overwrite FINAL menu dish cost from a purchase line
                    is_final_dish = float(prod.get("retail_price") or 0) > 0
                    old_pp = float(prod.get("purchase_price") or 0)
                    if not is_final_dish and abs(cand_pp - old_pp) > 1e-6:
                        set_u["purchase_price"] = cand_pp
                        new_pp = cand_pp
                        await db.price_history.insert_one({
                            "id": str(uuid.uuid4()), "product_id": pid,
                            "product_name": prod.get("name_ar") or prod.get("name") or pid,
                            "old_price": old_pp, "new_price": cand_pp,
                            "price_type": "purchase_price",
                            "change_percent": round(((cand_pp - old_pp) / old_pp) * 100, 2) if old_pp else 0.0,
                            "changed_by": admin.get("name", ""), "changed_by_name": admin.get("name", ""),
                            "source": "purchase_edit", "reference": old_p.get("invoice_number", ""),
                            "created_at": now,
                        }, session=session)
                    else:
                        new_pp = cand_pp
                    if dq > 0:
                        set_u["avg_cost"] = _weighted_avg_cost(old_q, old_avg, dq, cand_pp)
                        set_u["last_purchase_date"] = now
                    elif old_avg <= 0 and cand_pp > 0:
                        set_u["avg_cost"] = cand_pp
                if abs(dq) > 1e-9:
                    inc["quantity"] = dq
                    if old_p.get("warehouse_id"):
                        from services.warehouse_stock import adjust_warehouse_stock
                        await adjust_warehouse_stock(
                            db, pid, old_p["warehouse_id"], dq,
                            product_quantity_before=old_q, session=session,
                            initialize_from_product=True, allow_negative=True,
                        )
                if inc or len(set_u) > 1:
                    upd = {}
                    if inc:
                        upd["$inc"] = inc
                    if set_u:
                        upd["$set"] = set_u
                    await db.products.update_one({"id": pid}, upd, session=session)
                if abs(dq) > 1e-9:
                    await _rec_mv(
                        db, product_id=pid, change=dq, source="purchase",
                        reference_id=old_p.get("invoice_number") or old_p.get("id"),
                        unit_cost=(new_pp if new_pp is not None else prod.get("purchase_price")),
                        created_by=admin.get("name") or None,
                        note="تعديل كميات فاتورة مشتريات", session=session)

        # Financials: supplier mirror + cash boxes + transactions + payments list
        box_deltas = {}
        if financial_active:
            old_sup = old_p.get("supplier_id")
            if old_sup == supplier_id:
                await adjust_supplier_mirror(
                    db, supplier_id,
                    total_purchases=round(new_total - old_total, 2),
                    balance=round(new_remaining - old_remaining, 2),
                    session=session)
            else:
                await adjust_supplier_mirror(
                    db, old_sup,
                    total_purchases=-old_total, balance=-old_remaining, session=session)
                await adjust_supplier_mirror(
                    db, supplier_id,
                    total_purchases=new_total, balance=new_remaining, session=session)

            old_net_by_m = {}
            for pay in (old_p.get("payments") or []):
                if isinstance(pay, dict):
                    m = pay.get("method") or old_p.get("payment_method") or "cash"
                    old_net_by_m[m] = old_net_by_m.get(m, 0.0) + float(pay.get("amount") or 0)
            if not old_net_by_m and abs(old_paid) > 1e-9:
                old_net_by_m[old_p.get("payment_method") or "cash"] = old_paid
            new_net_by_m = {payment_method: new_paid} if new_paid > 0 else {}
            for m in sorted(set(old_net_by_m) | set(new_net_by_m)):
                if not isinstance(m, str) or not m or len(m) > 40:
                    raise HTTPException(status_code=409, detail=POISONED_METHOD_DETAIL)
                d_paid = round(new_net_by_m.get(m, 0.0) - old_net_by_m.get(m, 0.0), 2)
                box_deltas[m] = d_paid  # positive = extra cash paid out of box now
                if abs(d_paid) > 1e-9:
                    if not await db.cash_boxes.find_one({"id": m}, {"_id": 0, "id": 1}, session=session):
                        raise HTTPException(status_code=404, detail=f"الصندوق '{m}' غير موجود")
                    await db.cash_boxes.update_one(
                        {"id": m}, {"$inc": {"balance": -d_paid}, "$set": {"updated_at": now}},
                        session=session)
                    await db.transactions.insert_one({
                        "id": str(uuid.uuid4()), "cash_box_id": m,
                        "type": "expense" if d_paid > 0 else "income", "amount": abs(d_paid),
                        "description": f"تعديل فاتورة المشتريات - {old_p.get('invoice_number', '')}",
                        "reference_type": "purchase", "reference_id": old_p["id"],
                        "created_at": now, "created_by": admin["name"],
                    }, session=session)

        new_payments = ([{"amount": new_paid, "method": payment_method, "at": now}] if new_paid > 0 else [])
        edit_id = str(uuid.uuid4())
        hist = list(old_p.get("edit_history") or [])[-19:]
        hist.append({
            "at": now, "by": admin.get("name", ""),
            "old_total": old_total, "new_total": new_total,
            "old_paid": old_paid, "new_paid": new_paid,
            "old_items_count": len(old_p.get("items") or []), "new_items_count": len(new_items),
        })
        set_fields = {
            "supplier_id": supplier_id, "supplier_name": supplier.get("name") or old_p.get("supplier_name") or "",
            "items": clean_items, "total": new_total, "paid_amount": new_paid,
            "remaining": new_remaining, "status": new_status, "payment_method": payment_method,
            "payments": new_payments, "updated_at": now, "updated_by": admin.get("name", ""),
            "edit_history": hist,
        }
        if update_data.notes is not None:
            set_fields["notes"] = update_data.notes
        if update_data.code is not None:
            set_fields["code"] = update_data.code
        # Editing a confirmed purchase keeps it confirmed; editing a draft updates items only
        await db.purchases.update_one({"id": old_p["id"]}, {"$set": set_fields}, session=session)
        updated = await db.purchases.find_one({"id": old_p["id"]}, {"_id": 0}, session=session)

        if financial_active:
            from services.outbox import outbox_write
            from config.database import main_db as _main_db
            await outbox_write(
                _main_db, "purchase.updated",
                {
                    "purchase_id": old_p["id"], "edit_id": edit_id,
                    "invoice_number": old_p.get("invoice_number", ""),
                    "delta_total": round(new_total - old_total, 2),
                    "delta_remaining": round(new_remaining - old_remaining, 2),
                    "box_deltas": box_deltas,
                    "total": new_total, "paid_amount": new_paid, "remaining": new_remaining,
                    "payment_method": payment_method, "supplier_id": supplier_id,
                },
                tenant_id=admin.get("tenant_id") or "platform",
                source="purchases_routes", session=session)
        return {"message": "تم تحديث المشتريات بنجاح", "purchase": updated}

    async def _update_purchase_impl(purchase_id: str, update_data: PurchaseUpdate, admin: dict, session):
        # Read and adjust inside one transaction. A concurrent absolute-payment
        # update retries against the committed value instead of applying the
        # same delta twice to supplier, cash, transactions and accounting.
        purchase = await db.purchases.find_one({"id": purchase_id}, session=session)
        if not purchase:
            raise HTTPException(status_code=404, detail="Purchase not found")
        # p580-002: NaN paid/remaining made payment_diff NaN and rewrote the
        # supplier mirror to NaN while storing a "repaired" document — a
        # phantom debt rewrite (proven on staging: mirror 0 -> nan).
        if not _doc_money_finite(purchase):
            raise HTTPException(status_code=409, detail=NON_FINITE_DOC_DETAIL)
        if not _doc_methods_sane(purchase):
            # P631-006: payment_method={"$ne":""} debited an ARBITRARY box on
            # the adjust path (proven on staging: cash -50, 200 OK).
            raise HTTPException(status_code=409, detail=POISONED_METHOD_DETAIL)
        if (update_data.items is not None or update_data.supplier_id is not None
                or update_data.payment_method is not None or update_data.code is not None):
            return await _apply_full_purchase_edit(purchase, update_data, admin, session)
        now = datetime.now(timezone.utc).isoformat()
        update_dict = {"updated_at": now, "updated_by": admin["name"]}
        old_paid = float(purchase.get("paid_amount", 0) or 0)
        old_total = float(purchase.get("total", 0) or 0)
        old_remaining = float(purchase.get("remaining", 0) or 0)
        payment_diff = 0.0
        financial_active = purchase.get("financial_status") == "active" or (
            "financial_status" not in purchase and purchase.get("stock_status", "confirmed") == "confirmed"
        )
        if update_data.paid_amount is not None:
            new_paid = float(update_data.paid_amount)
            if new_paid < 0 or new_paid > old_total + 0.001:
                raise HTTPException(status_code=400, detail="Paid amount must be between zero and the purchase total")
            new_remaining = max(0, old_total - new_paid)
            new_status = "paid" if new_remaining <= 0 else ("partial" if new_paid > 0 else "unpaid")
            update_dict.update({"paid_amount": new_paid, "remaining": new_remaining, "status": new_status})
            payment_diff = new_paid - old_paid
            if financial_active:
                balance_diff = old_remaining - new_remaining
                await adjust_supplier_mirror(
                    db, purchase["supplier_id"], balance=-balance_diff, session=session
                )
                if abs(payment_diff) > 1e-9:
                    method = purchase.get("payment_method", "cash")
                    # p588-003: same ghost-box wall on the adjust path — a
                    # legacy purchase whose method has no box used to adjust
                    # the mirror and store a ghost transaction row with zero
                    # money movement.
                    if not await db.cash_boxes.find_one({"id": method}, {"_id": 0, "id": 1}, session=session):
                        raise HTTPException(
                            status_code=404,
                            detail=f"الصندوق '{method}' غير موجود لدى هذا المستأجر — راجع الدعم لتهيئة الصناديق")
                    adjustment_id = str(uuid.uuid4())
                    await db.cash_boxes.update_one(
                        {"id": method}, {"$inc": {"balance": -payment_diff}, "$set": {"updated_at": now}},
                        session=session,
                    )
                    await db.transactions.insert_one({
                        "id": adjustment_id, "cash_box_id": method,
                        "type": "expense" if payment_diff > 0 else "income", "amount": abs(payment_diff),
                        "description": f"تعديل دفعة المشتريات - فاتورة {purchase.get('invoice_number', '')}",
                        "reference_type": "purchase", "reference_id": purchase_id,
                        "created_at": now, "created_by": admin["name"],
                    }, session=session)
                    from services.outbox import outbox_write
                    from config.database import main_db as _main_db
                    await outbox_write(
                        _main_db, "purchase.payment_adjusted",
                        {
                            "adjustment_id": adjustment_id, "purchase_id": purchase_id,
                            "invoice_number": purchase.get("invoice_number", ""),
                            "payment_diff": payment_diff, "payment_method": method,
                        },
                        tenant_id=admin.get("tenant_id") or "platform",
                        source="purchases_routes", session=session,
                    )
        if update_data.notes is not None:
            update_dict["notes"] = update_data.notes
        update_operation = {"$set": update_dict}
        if abs(payment_diff) > 1e-9:
            update_operation["$push"] = {"payments": {
                "amount": payment_diff, "method": purchase.get("payment_method", "cash"), "at": now,
            }}
        await db.purchases.update_one({"id": purchase_id}, update_operation, session=session)
        updated_purchase = await db.purchases.find_one(
            {"id": purchase_id}, {"_id": 0}, session=session
        )
        return {"message": "تم تحديث المشتريات بنجاح", "purchase": updated_purchase}

    @router.put("/{purchase_id}")
    async def update_purchase(purchase_id: str, update_data: PurchaseUpdate, admin: dict = Depends(require_permission("purchases.edit"))):
        import asyncio
        from config.database import client
        from pymongo.errors import DuplicateKeyError, PyMongoError
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        return await _update_purchase_impl(purchase_id, update_data, admin, tx_session)
            except (DuplicateKeyError, PyMongoError) as exc:
                if attempt == 4 or (
                    not isinstance(exc, DuplicateKeyError)
                    and not exc.has_error_label("TransientTransactionError")
                ):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    # ── Record Payment (p620) ──
    @router.post("/{purchase_id}/payments", status_code=201)
    async def add_purchase_payment(purchase_id: str, payment: PurchasePaymentCreate, admin: dict = Depends(require_permission("purchases.edit"))):
        import asyncio
        from config.database import client
        from pymongo.errors import DuplicateKeyError, PyMongoError
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        return await _add_purchase_payment_impl(purchase_id, payment, admin, tx_session)
            except (DuplicateKeyError, PyMongoError) as exc:
                if attempt == 4 or (
                    not isinstance(exc, DuplicateKeyError)
                    and not exc.has_error_label("TransientTransactionError")
                ):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    async def _add_purchase_payment_impl(purchase_id: str, payment, admin, session):
        # p620: delta-based payment against ONE invoice — the manager hands the
        # supplier cash at the office and records it here, from the box he
        # actually pays from. Same walls as the update path (non-finite doc,
        # ghost box) but the method is per-payment, not the invoice's.
        purchase = await db.purchases.find_one({"id": purchase_id}, session=session)
        if not purchase:
            raise HTTPException(status_code=404, detail="Purchase not found")
        if not _doc_money_finite(purchase):
            raise HTTPException(status_code=409, detail=NON_FINITE_DOC_DETAIL)
        method = (payment.payment_method or "cash").strip()
        if method not in ("cash", "bank", "wallet", "safe", "personal"):
            raise HTTPException(status_code=400, detail="طريقة دفع غير صالحة")
        amount = float(payment.amount)
        old_paid = float(purchase.get("paid_amount", 0) or 0)
        old_total = float(purchase.get("total", 0) or 0)
        old_remaining = float(purchase.get("remaining", 0) or 0)
        if old_remaining <= 0.001:
            raise HTTPException(status_code=409, detail="الفاتورة مسدّدة بالكامل")
        if amount > old_remaining + 0.001:
            raise HTTPException(status_code=400, detail=f"المبلغ أكبر من المتبقي ({old_remaining:.2f})")
        financial_active = purchase.get("financial_status") == "active" or (
            "financial_status" not in purchase and purchase.get("stock_status", "confirmed") == "confirmed"
        )
        now = datetime.now(timezone.utc).isoformat()
        new_paid = old_paid + amount
        new_remaining = max(0.0, old_total - new_paid)
        new_status = "paid" if new_remaining <= 0.001 else "partial"
        payment_id = str(uuid.uuid4())
        if financial_active:
            await adjust_supplier_mirror(
                db, purchase["supplier_id"], balance=-amount, session=session
            )
            if not await db.cash_boxes.find_one({"id": method}, {"_id": 0, "id": 1}, session=session):
                raise HTTPException(
                    status_code=404,
                    detail=f"الصندوق '{method}' غير موجود لدى هذا المستأجر — راجع الدعم لتهيئة الصناديق")
            await db.cash_boxes.update_one(
                {"id": method}, {"$inc": {"balance": -amount}, "$set": {"updated_at": now}},
                session=session,
            )
            await db.transactions.insert_one({
                "id": payment_id, "cash_box_id": method,
                "type": "expense", "amount": amount,
                "description": f"دفعة مورد - فاتورة شراء {purchase.get('invoice_number', '')}",
                "reference_type": "purchase", "reference_id": purchase_id,
                "created_at": now, "created_by": admin["name"],
            }, session=session)
            from services.outbox import outbox_write
            from config.database import main_db as _main_db
            await outbox_write(
                _main_db, "purchase.payment_recorded",
                {
                    "payment_id": payment_id, "purchase_id": purchase_id,
                    "invoice_number": purchase.get("invoice_number", ""),
                    "amount": amount, "payment_method": method,
                },
                tenant_id=admin.get("tenant_id") or "platform",
                source="purchases_routes", session=session,
            )
        await db.purchases.update_one(
            {"id": purchase_id},
            {
                "$set": {
                    "paid_amount": new_paid, "remaining": new_remaining,
                    "status": new_status, "updated_at": now, "updated_by": admin["name"],
                },
                "$push": {"payments": {
                    "id": payment_id, "amount": amount, "method": method,
                    "at": now, "by": admin["name"],
                }},
            },
            session=session,
        )
        updated_purchase = await db.purchases.find_one({"id": purchase_id}, {"_id": 0}, session=session)
        return {"ok": True, "payment_id": payment_id, "purchase": updated_purchase}

    # ── Delete Purchase ──
    async def _delete_purchase_impl(purchase_id: str, admin: dict, session):
        # Removing the document is the atomic claim. The transaction restores
        # it if any reversal fails, and a concurrent delete can only see 404.
        purchase = await db.purchases.find_one_and_delete({"id": purchase_id}, session=session)
        if not purchase:
            raise HTTPException(status_code=404, detail="Purchase not found")
        # p580-002: same NaN-spread wall as reopen (delete reverses payments).
        if not _doc_money_finite(purchase):
            raise HTTPException(status_code=409, detail=NON_FINITE_DOC_DETAIL)
        # p601-001: same items wall on the delete reversal — a legacy NaN
        # quantity used to be $inc'd into product stock AFTER the document
        # was already deleted (proven on staging: qty=nan, doc gone).
        if not _finite_money(*[it.get("quantity") for it in purchase.get("items", []) if isinstance(it, dict)]):
            raise HTTPException(status_code=409, detail=NON_FINITE_DOC_DETAIL)
        if not _doc_methods_sane(purchase):
            # P631-006: same poisoned-method wall on the delete reversal.
            raise HTTPException(status_code=409, detail=POISONED_METHOD_DETAIL)
        now = datetime.now(timezone.utc).isoformat()
        financial_active = purchase.get("financial_status") == "active" or (
            "financial_status" not in purchase and purchase.get("stock_status", "confirmed") == "confirmed"
        )
        if purchase.get("stock_status", "confirmed") == "confirmed":
            for item_index, item in enumerate(purchase.get("items", [])):
                product = await db.products.find_one({"id": item["product_id"]}, session=session)
                if purchase.get("warehouse_id") and product:
                    from services.warehouse_stock import adjust_warehouse_stock
                    await adjust_warehouse_stock(
                        db, item["product_id"], purchase["warehouse_id"], -item["quantity"],
                        product_quantity_before=float(product.get("quantity", 0) or 0), session=session,
                        initialize_from_product=True,
                        allow_negative=True,  # p501: deletion reversal must not be blocked by consumed stock
                    )
                await db.products.update_one(
                    {"id": item["product_id"]}, {"$inc": {"quantity": -item["quantity"]}}, session=session
                )
                await _reverse_item_extras(
                    {"id": item["product_id"]}, item, purchase.get("invoice_number", ""),
                    item_index=item_index, session=session,
                )

        if financial_active:
            await adjust_supplier_mirror(
                db, purchase["supplier_id"],
                total_purchases=-purchase.get("total", 0),
                balance=-purchase.get("remaining", 0),
                session=session,
            )
            payments_by_method = {}
            for pay in purchase.get("payments") or []:
                method = pay.get("method", "cash")
                payments_by_method[method] = payments_by_method.get(method, 0.0) + float(pay.get("amount", 0) or 0)
            if not payments_by_method and float(purchase.get("paid_amount", 0) or 0) != 0:
                payments_by_method[purchase.get("payment_method", "cash")] = float(purchase.get("paid_amount", 0) or 0)
            for method, net_paid in payments_by_method.items():
                if not method or abs(net_paid) < 1e-9:
                    continue
                await db.cash_boxes.update_one(
                    {"id": method}, {"$inc": {"balance": net_paid}, "$set": {"updated_at": now}}, session=session
                )
                await db.transactions.insert_one({
                    "id": str(uuid.uuid4()), "cash_box_id": method,
                    "type": "income" if net_paid > 0 else "expense",
                    "amount": abs(net_paid),
                    "description": f"إلغاء مشتريات - فاتورة {purchase.get('invoice_number', '')}",
                    "reference_type": "purchase_reversal", "reference_id": purchase_id,
                    "created_at": now, "created_by": admin["name"],
                }, session=session)
            from services.outbox import outbox_write
            from config.database import main_db as _main_db
            await outbox_write(
                _main_db, "purchase.deleted",
                {
                    "purchase_id": purchase_id,
                    "invoice_number": purchase.get("invoice_number", ""),
                    "total": purchase.get("total", 0),
                    "paid_amount": purchase.get("paid_amount", 0),
                    "remaining": purchase.get("remaining", 0),
                    "payment_method": purchase.get("payment_method", "cash"),
                    "supplier_id": purchase.get("supplier_id"),
                },
                tenant_id=admin.get("tenant_id") or "platform",
                source="purchases_routes",
                session=session,
            )
        return {"message": "تم حذف المشتريات بنجاح", "deleted_id": purchase_id}

    @router.delete("/{purchase_id}")
    async def delete_purchase(purchase_id: str, admin: dict = Depends(require_permission("purchases.delete"))):
        _require_purchase_manager(admin)  # p672: worker must request manager cancellation
        import asyncio
        from config.database import client
        from pymongo.errors import DuplicateKeyError, PyMongoError
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        return await _delete_purchase_impl(purchase_id, admin, tx_session)
            except (DuplicateKeyError, PyMongoError) as exc:
                if attempt == 4 or (
                    not isinstance(exc, DuplicateKeyError)
                    and not exc.has_error_label("TransientTransactionError")
                ):
                    raise
                if not await db.purchases.find_one({"id": purchase_id}, {"_id": 1}):
                    raise HTTPException(status_code=404, detail="Purchase not found")
                await asyncio.sleep(0.02 * (2 ** attempt))

    # ── p672: طلبات إلغاء المشتريات — العامل يطلب والمدير يوافق أو يرفض ──
    class CancelRequestBody(BaseModel):
        reason: str = Field(min_length=2, max_length=500)

    @router.post("/{purchase_id}/cancel-request", status_code=201)
    async def request_purchase_cancel(purchase_id: str, data: CancelRequestBody, user: dict = Depends(get_current_user)):
        purchase = await db.purchases.find_one({"id": purchase_id}, {"_id": 0})
        if not purchase:
            raise HTTPException(status_code=404, detail="فاتورة الشراء غير موجودة")
        if purchase.get("financial_status") == "inactive" and purchase.get("stock_status") != "confirmed":
            pass
        now_iso = datetime.now(timezone.utc).isoformat()
        existing = purchase.get("cancel_request") or {}
        req_name = user.get("name") or user.get("email") or "مستخدم"
        if existing.get("status") == "pending":
            cr = {**existing, "reason": data.reason.strip(), "updated_at": now_iso,
                  "reminded_by": req_name}
            await db.purchases.update_one({"id": purchase_id}, {"$set": {"cancel_request": cr}})
            return {"ok": True, "already_pending": True, "cancel_request": cr}
        cr = {
            "status": "pending", "reason": data.reason.strip(),
            "requested_by_id": user.get("id") or "", "requested_by_name": req_name,
            "requested_at": now_iso,
            "invoice_number": purchase.get("invoice_number", ""),
            "total": purchase.get("total", 0),
        }
        await db.purchases.update_one({"id": purchase_id}, {"$set": {"cancel_request": cr}})
        # Notify all managers/admins — unique reference per request event avoids unread-unique collisions
        admins = await db.users.find(
            {"role": {"$in": ["admin", "tenant_admin", "manager", "super_admin"]}},
            {"_id": 0, "id": 1}).to_list(50)
        from pymongo.errors import DuplicateKeyError as _DKE
        ref_base = f"purch_cancel_req:{purchase_id}"
        msg = f"طلب إلغاء مشتريات {purchase.get('code') or purchase.get('invoice_number', '')} ({purchase.get('total', 0):.0f} دج) من {req_name} — السبب: {data.reason.strip()}"
        for a in admins:
            rid = a.get("id")
            if not rid:
                continue
            try:
                await db.notifications.insert_one({
                    "id": str(uuid.uuid4()), "user_id": rid, "type": "purchase_cancel_request",
                    "title": "طلب إلغاء فاتورة مشتريات", "message": msg, "message_ar": msg,
                    "reference_id": f"{ref_base}:{uuid.uuid4().hex[:8]}",
                    "data": {"purchase_id": purchase_id, "request_reference": ref_base},
                    "read": False, "created_at": now_iso,
                })
            except _DKE:
                pass
            except Exception:
                pass
        return {"ok": True, "cancel_request": cr}

    @router.post("/{purchase_id}/cancel-request/approve")
    async def approve_purchase_cancel(purchase_id: str, user: dict = Depends(get_current_user)):
        _require_purchase_manager(user)
        import asyncio
        from config.database import client
        from pymongo.errors import DuplicateKeyError, PyMongoError
        purchase = await db.purchases.find_one({"id": purchase_id}, {"_id": 0})
        if not purchase:
            raise HTTPException(status_code=404, detail="فاتورة الشراء غير موجودة أو أُلغيت مسبقًا")
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        res = await _delete_purchase_impl(purchase_id, user, tx_session)
                        break
            except (DuplicateKeyError, PyMongoError) as exc:
                if attempt == 4 or (not isinstance(exc, DuplicateKeyError) and not exc.has_error_label("TransientTransactionError")):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))
        import re as _re
        await db.notifications.update_many(
            {"reference_id": {"$regex": "^" + _re.escape(f"purch_cancel_req:{purchase_id}") + "(:|$)"}},
            {"$set": {"read": True}})
        return {"ok": True, "approved": True, "purchase_id": purchase_id, "message": res.get("message")}

    @router.post("/{purchase_id}/cancel-request/reject")
    async def reject_purchase_cancel(purchase_id: str, data: dict = Body(default={}), user: dict = Depends(get_current_user)):
        _require_purchase_manager(user)
        purchase = await db.purchases.find_one({"id": purchase_id}, {"_id": 0})
        if not purchase:
            raise HTTPException(status_code=404, detail="فاتورة الشراء غير موجودة")
        now_iso = datetime.now(timezone.utc).isoformat()
        cr = {**(purchase.get("cancel_request") or {}), "status": "rejected",
              "rejected_by": user.get("name", ""), "rejected_at": now_iso,
              "reject_note": str(data.get("note") or "")[:500]}
        await db.purchases.update_one({"id": purchase_id}, {"$set": {"cancel_request": cr}})
        import re as _re
        await db.notifications.update_many(
            {"reference_id": {"$regex": "^" + _re.escape(f"purch_cancel_req:{purchase_id}") + "(:|$)"}},
            {"$set": {"read": True}})
        return {"ok": True, "cancel_request": cr}

    return router
