"""Digital Services — topups, gift cards, subscriptions with instant code delivery,
wallet payments and affiliate system (FastAPI + MongoDB implementation)."""
import csv
import io
import logging
import math
import uuid
from datetime import datetime, timezone
from typing import Optional, List

from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, Field
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from utils.permissions import create_cashier_block

logger = logging.getLogger(__name__)

DIGITAL_TYPES = ["MOBILE_TOPUP", "INTERNET_BUNDLE", "GIFT_CARD", "SUBSCRIPTION"]
DELIVERY_METHODS = ["INSTANT_CODE", "QR_CODE", "DIRECT_TOPUP", "SMS_DELIVERY"]
PAYMENT_METHODS = ["wallet", "ccp", "d17"]


def create_digital_services_routes(db, main_db, get_current_user, get_tenant_admin) -> APIRouter:
    router = APIRouter(prefix="/digital", tags=["digital-services"])

    # p529: /digital-services and /digital-admin are hidden from the cashier
    # (sidebar minRole) — the backing APIs enforce the same boundary.
    block_cashier = create_cashier_block(get_current_user)

    # ── Models ──
    class DigitalProductCreate(BaseModel):
        name: str
        type: str = "GIFT_CARD"
        provider: str = ""
        price: float
        cost_price: float = 0
        delivery_method: str = "INSTANT_CODE"
        image_url: str = ""
        description: str = ""
        is_active: bool = True

    class OrderCreate(BaseModel):
        product_id: str
        target_phone: str = ""
        payment_method: str = "wallet"
        # p589-006: uncapped quantity — price x 10**307 raised OverflowError (500)
        quantity: int = Field(1, ge=1, le=1000)

    class DepositBody(BaseModel):
        amount: float
        note: str = ""

    class CodeRow(BaseModel):
        code: str
        serial: Optional[str] = None
        expiry_date: Optional[str] = None

    # ── Helpers ──
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    async def _get_wallet(user_id: str) -> dict:
        w = await db.wallets.find_one({"entity_type": "user", "entity_id": user_id}, {"_id": 0})
        if not w:
            # p266: coded tenant wallet
            from services.code_generator import public_order_code as _poc
            w = {
                "id": str(uuid.uuid4()), "entity_type": "user", "entity_id": user_id,
                "code": await _poc(db, "wallets", "WL", 6, field="code"),
                "balance": 0, "currency": "DZD", "created_at": _now(),
            }
            try:
                await db.wallets.insert_one(dict(w))
            except DuplicateKeyError:
                # p549-013: lost the create race against the wallet unique index
                # — re-read the winner's wallet instead of 500ing/duplicating
                w = await db.wallets.find_one(
                    {"entity_type": "user", "entity_id": user_id}, {"_id": 0})
        return w

    async def _wallet_txn(user_id: str, ttype: str, amount: float, before: float, after: float, desc: str, ref: str = None):
        await db.wallet_transactions.insert_one({
            "id": str(uuid.uuid4()), "user_id": user_id, "type": ttype,
            "amount": amount, "balance_before": before, "balance_after": after,
            "description": desc, "reference_id": ref, "created_at": _now(),
        })

    async def _product_stock(product_id: str) -> int:
        return await db.digital_codes.count_documents({"product_id": product_id, "is_used": False})

    def _code_hash(code: str) -> str:
        # p492: sha256 fingerprint for duplicate detection — codes are
        # AES-GCM encrypted with random IVs, so equality needs a hash column
        import hashlib
        return hashlib.sha256(code.encode("utf-8")).hexdigest()

    async def _code_exists(product_id: str, code: str, serial: str = ""):
        # duplicate = same code value OR same live serial within the product
        clauses = [{"code_hash": _code_hash(code)}]
        if serial:
            clauses.append({"serial": serial})
        return await db.digital_codes.find_one(
            {"product_id": product_id, "is_used": False, "$or": clauses})

    async def _with_stock(p: dict) -> dict:
        p["stock"] = await _product_stock(p["id"])
        return p

    def _public_product(p: dict) -> dict:
        return {k: p.get(k) for k in ("id", "name", "type", "provider", "price", "delivery_method", "image_url", "description", "is_active")}

    # ── Products ──
    @router.get("/products")
    async def list_products(type: Optional[str] = None, provider: Optional[str] = None,
                            user: dict = Depends(block_cashier)):
        query = {"is_active": True}
        if type:
            query["type"] = type
        if provider:
            query["provider"] = {"$regex": f"^{provider}$", "$options": "i"}
        items = await db.digital_products.find(query, {"_id": 0}).to_list(500)
        return [await _with_stock(_public_product(p)) for p in items]

    @router.get("/products/all")
    async def list_all_products(admin: dict = Depends(get_tenant_admin)):
        items = await db.digital_products.find({}, {"_id": 0}).to_list(500)
        return [await _with_stock(p) for p in items]

    # p492: whitelist for the raw-dict update payload — everything else
    # (id/_id/created_at/created_by/stock...) is server-owned.
    _PRODUCT_UPDATE_FIELDS = {"name", "type", "provider", "price", "cost_price",
                              "delivery_method", "image_url", "description",
                              "is_active"}

    def _validate_product_fields(payload: dict, partial: bool = False):
        if not partial or "type" in payload:
            if payload.get("type") not in DIGITAL_TYPES:
                raise HTTPException(status_code=400, detail="نوع المنتج غير صالح")
        if not partial or "delivery_method" in payload:
            if payload.get("delivery_method") not in DELIVERY_METHODS:
                raise HTTPException(status_code=400, detail="طريقة التسليم غير صالحة")
        for field in ("price", "cost_price"):
            if field in payload:
                try:
                    numeric = float(payload[field])
                except (TypeError, ValueError):
                    raise HTTPException(status_code=400, detail="السعر غير صالح")
                # p506: NaN passed the old `value < 0` check and poisoned orders.
                if not math.isfinite(numeric) or numeric < 0:
                    raise HTTPException(status_code=400, detail="السعر غير صالح")
                # p605-007: ceiling le=1e12 (P604 doctrine) — a finite 1e308
                # price was stored verbatim (measured 201) and price x qty
                # overflows to inf at order time.
                if numeric > 1e12:
                    raise HTTPException(status_code=400, detail="السعر يتجاوز الحد المسموح")
                payload[field] = numeric
        if "name" in payload and not (payload["name"] or "").strip():
            raise HTTPException(status_code=400, detail="اسم المنتج مطلوب")

    @router.post("/products", status_code=201)
    async def create_product(data: DigitalProductCreate, admin: dict = Depends(get_tenant_admin)):
        payload = data.model_dump()
        _validate_product_fields(payload)
        payload["name"] = payload["name"].strip()
        doc = {"id": str(uuid.uuid4()), **payload, "created_at": _now(), "created_by": admin.get("name", "")}
        await db.digital_products.insert_one(dict(doc))
        doc["stock"] = 0
        return doc

    @router.put("/products/{product_id}")
    async def update_product(product_id: str, data: dict, admin: dict = Depends(get_tenant_admin)):
        p = await db.digital_products.find_one({"id": product_id}, {"_id": 0})
        if not p:
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        payload = {k: v for k, v in (data or {}).items() if k in _PRODUCT_UPDATE_FIELDS}
        if not payload:
            raise HTTPException(status_code=400, detail="لا توجد حقول قابلة للتحديث")
        _validate_product_fields(payload, partial=True)
        if "name" in payload:
            payload["name"] = payload["name"].strip()
        payload["updated_at"] = _now()
        await db.digital_products.update_one({"id": product_id}, {"$set": payload})
        p = await db.digital_products.find_one({"id": product_id}, {"_id": 0})
        return await _with_stock(p)

    @router.delete("/products/{product_id}")
    async def delete_product(product_id: str, admin: dict = Depends(get_tenant_admin)):
        # p492: ghost products must 404 — the blind update returned 200 before
        p = await db.digital_products.find_one({"id": product_id}, {"_id": 0, "id": 1})
        if not p:
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        await db.digital_products.update_one({"id": product_id}, {"$set": {"is_active": False}})
        return {"message": "تم تعطيل المنتج"}

    # ── Codes (admin) ──
    @router.post("/products/{product_id}/codes")
    async def upload_codes(product_id: str, codes: List[CodeRow], admin: dict = Depends(get_tenant_admin)):
        """Bulk upload codes (JSON list). Each code is AES-256-GCM encrypted at rest."""
        from utils.code_crypto import encrypt_code
        product = await db.digital_products.find_one({"id": product_id})
        if not product:
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        inserted, skipped = 0, 0
        for row in codes:
            code = (row.code or "").strip()
            if not code:
                skipped += 1
                continue
            serial = (row.serial or "").strip()
            if await _code_exists(product_id, code, serial):
                skipped += 1
                continue
            enc = encrypt_code(code)
            try:
                await db.digital_codes.insert_one({
                    "id": str(uuid.uuid4()), "product_id": product_id,
                    "code_encrypted": enc["encrypted"], "iv": enc["iv"], "tag": enc["tag"],
                    "code_hash": _code_hash(code),
                    "serial": serial, "expiry_date": row.expiry_date or "",
                    "is_used": False, "used_at": None, "order_id": None, "created_at": _now(),
                })
            except DuplicateKeyError:
                # p549-003: lost the race against the p549_digital_code unique
                # index — the other upload wins, this copy is a duplicate
                skipped += 1
                continue
            inserted += 1
        return {"inserted": inserted, "skipped": skipped, "stock": await _product_stock(product_id)}

    @router.post("/products/{product_id}/codes/csv")
    async def upload_codes_csv(product_id: str, body: dict, admin: dict = Depends(get_tenant_admin)):
        """Upload codes as CSV text: code,serial,expiryDate (header optional)."""
        from utils.code_crypto import encrypt_code
        product = await db.digital_products.find_one({"id": product_id})
        if not product:
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        text = body.get("csv", "")
        inserted, skipped = 0, 0
        reader = csv.reader(io.StringIO(text))
        for row in reader:
            if not row or not row[0].strip() or row[0].strip().lower() == "code":
                continue
            code = row[0].strip()
            serial = row[1].strip() if len(row) > 1 else ""
            expiry = row[2].strip() if len(row) > 2 else ""
            if await _code_exists(product_id, code, serial):
                skipped += 1
                continue
            enc = encrypt_code(code)
            try:
                await db.digital_codes.insert_one({
                    "id": str(uuid.uuid4()), "product_id": product_id,
                    "code_encrypted": enc["encrypted"], "iv": enc["iv"], "tag": enc["tag"],
                    "code_hash": _code_hash(code),
                    "serial": serial, "expiry_date": expiry,
                    "is_used": False, "used_at": None, "order_id": None, "created_at": _now(),
                })
            except DuplicateKeyError:
                # p549-003: same unique-index race guard as the JSON uploader
                skipped += 1
                continue
            inserted += 1
        return {"inserted": inserted, "skipped": skipped, "stock": await _product_stock(product_id)}

    @router.get("/products/{product_id}/codes")
    async def list_codes(product_id: str, admin: dict = Depends(get_tenant_admin)):
        codes = await db.digital_codes.find(
            {"product_id": product_id},
            {"_id": 0, "code_encrypted": 0, "iv": 0, "tag": 0}
        ).sort("created_at", -1).to_list(1000)
        return codes

    # ── Orders ──
    async def _notify_order_completed(order: dict):
        """إشعار تلقائي (إشعار داخلي + SMS إن كان مضبوطاً) عند اكتمال الطلب."""
        try:
            from services.smart_notifications import notify
            await notify(
                db, "digital_order",
                "اكتمل طلب رقمي",
                f"الطلب {order.get('order_number')} — {order.get('product_name')} بقيمة {order.get('amount')} دج",
                user_id=order.get("user_id"), link="/digital-services",
            )
        except Exception as exc:
            logger.warning("digital order notify failed: %s", exc)
        phone = order.get("target_phone")
        if phone:
            try:
                from services.sms_service import SMSService
                sms = SMSService(main_db if main_db is not None else db)
                await sms.send_sms(phone, f"تم تسليم طلبك {order.get('order_number')}: {order.get('product_name')}. شكراً لثقتك.")
            except Exception as exc:
                logger.warning("digital order sms failed: %s", exc)

    async def _assign_codes(product_id: str, order_id: str, quantity: int) -> list:
        from services.digital_inventory import claim_codes
        docs = await claim_codes(
            db, "digital_codes",
            {"product_id": product_id, "is_used": False},
            {"is_used": True, "used_at": _now(), "order_id": order_id},
            {"is_used": False, "used_at": None, "order_id": None},
            quantity=quantity,
        )
        return [d["id"] for d in docs]

    @router.post("/orders", status_code=201)
    async def create_order(data: OrderCreate, user: dict = Depends(block_cashier)):
        if data.payment_method not in PAYMENT_METHODS:
            raise HTTPException(status_code=400, detail="طريقة الدفع غير صالحة")
        # p506-002: quantity=-2 used to make amount negative; the conditional
        # wallet "debit" then CREDITED the user's wallet and completed an order
        # with zero codes. Quantity is a positive integer before anything moves.
        if not isinstance(data.quantity, int) or isinstance(data.quantity, bool) or data.quantity <= 0:
            raise HTTPException(status_code=400, detail="الكمية يجب أن تكون عددًا صحيحًا أكبر من صفر")
        product = await db.digital_products.find_one({"id": data.product_id, "is_active": True}, {"_id": 0})
        if not product:
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        amount = product["price"] * data.quantity
        # p589-006: a legacy-poisoned product price (pre-p506 data) made amount
        # NaN/Inf — fail closed with a truthful 400, never a phantom order
        try:
            _amount_f = float(amount)
        except (TypeError, ValueError, OverflowError):
            _amount_f = float("nan")
        if not math.isfinite(_amount_f):
            raise HTTPException(status_code=400, detail="سعر المنتج غير صالح")
        amount = _amount_f
        # p549-006: atomic counter — count+1 duplicated DIG- numbers under races
        from services.code_generator import next_code as _next_code
        order_number = await _next_code(db, "digital_orders", "DIG-", 6,
                                        with_year=False, field="order_number")
        order = {
            "id": str(uuid.uuid4()),
            "order_number": order_number,
            # p549-007: sale-time cost snapshot (p548 doctrine) — stats must not
            # rewrite history when the product cost changes later
            "cost_price": product.get("cost_price", 0) or 0,
            "user_id": user.get("id"),
            "user_name": user.get("name", user.get("email", "")),
            "product_id": product["id"],
            "product_name": product["name"],
            "product_type": product["type"],
            "provider": product.get("provider", ""),
            "target_phone": data.target_phone,
            "quantity": data.quantity,
            "amount": amount,
            "payment_method": data.payment_method,
            "status": "PENDING",
            "code_ids": [],
            "created_at": _now(),
        }

        if data.payment_method == "wallet":
            wallet = await _get_wallet(user.get("id"))
            if wallet.get("balance", 0) < amount:
                raise HTTPException(status_code=400, detail=f"رصيد المحفظة غير كافٍ ({wallet.get('balance', 0)} دج)")
            if product["delivery_method"] in ("INSTANT_CODE", "QR_CODE"):
                stock = await _product_stock(product["id"])
                if stock < data.quantity:
                    raise HTTPException(status_code=400, detail="نفدت الأكواد المتاحة لهذا المنتج")
                order["code_ids"] = await _assign_codes(product["id"], order["id"], data.quantity)
                if len(order["code_ids"]) < data.quantity:
                    raise HTTPException(status_code=400, detail="نفدت الأكواد المتاحة لهذا المنتج")
                order["status"] = "COMPLETED"
            else:
                order["status"] = "PENDING"  # DIRECT_TOPUP / SMS need manual or provider API
            # p495c: atomic conditional debit — concurrent wallet orders
            # cannot overdraw; claimed codes are released if the debit fails.
            debited = await db.wallets.find_one_and_update(
                {"entity_type": "user", "entity_id": user.get("id"),
                 "balance": {"$gte": amount}},
                {"$inc": {"balance": -amount}},
                return_document=ReturnDocument.AFTER, projection={"_id": 0})
            if not debited:
                if order["code_ids"]:
                    await db.digital_codes.update_many(
                        {"id": {"$in": order["code_ids"]}, "order_id": order["id"]},
                        {"$set": {"is_used": False, "used_at": None,
                                  "order_id": None}})
                raise HTTPException(status_code=400, detail="رصيد المحفظة غير كافٍ")
            before = debited["balance"] + amount
            await _wallet_txn(user.get("id"), "PURCHASE", amount, before, before - amount,
                              f"شراء {product['name']}", order["id"])
            await db.digital_orders.insert_one(dict(order))
            order.pop("_id", None)
            # p549-011: the order moved money/codes — bust the cached reports
            try:
                from services.cache_service import bust_stats_caches
                bust_stats_caches(user.get("tenant_id"))
            except Exception:
                pass
            if order["status"] == "COMPLETED":
                await _notify_order_completed(order)
            return order

        # CCP / D17 — manual confirmation by admin
        order["payment_instructions"] = {
            "ccp": "حوّل المبلغ إلى حساب CCP ثم أرسل الوصل للإدارة",
            "d17": "ادفع عبر تطبيق D17 إلى الرقم المعتمد ثم أرسل لقطة شاشة",
        }.get(data.payment_method, "")
        await db.digital_orders.insert_one(dict(order))
        order.pop("_id", None)
        try:  # p549-011
            from services.cache_service import bust_stats_caches
            bust_stats_caches(user.get("tenant_id"))
        except Exception:
            pass
        return order

    @router.get("/orders")
    async def list_orders(status: Optional[str] = None, user: dict = Depends(block_cashier)):
        query = {}
        if user.get("role") not in ("admin", "super_admin") and user.get("user_type") != "super_admin":
            query["user_id"] = user.get("id")
        if status:
            query["status"] = status
        rows = await db.digital_orders.find(query, {"_id": 0}).sort("created_at", -1).to_list(500)
        from utils.money import sanitize_finite_tree as _sft  # p589-004
        return _sft(rows)

    @router.get("/orders/{order_id}/codes")
    async def get_order_codes(order_id: str, user: dict = Depends(block_cashier)):
        from utils.code_crypto import decrypt_code
        order = await db.digital_orders.find_one({"id": order_id}, {"_id": 0})
        if not order:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        is_admin = user.get("role") in ("admin", "super_admin") or user.get("user_type") == "super_admin"
        if order.get("user_id") != user.get("id") and not is_admin:
            raise HTTPException(status_code=403, detail="غير مصرّح")
        codes = []
        for cid in order.get("code_ids", []):
            c = await db.digital_codes.find_one({"id": cid}, {"_id": 0})
            if c:
                codes.append({
                    "code": decrypt_code(c["code_encrypted"], c["iv"], c["tag"]),
                    "serial": c.get("serial", ""),
                    "expiry_date": c.get("expiry_date", ""),
                })
        return {"order_number": order["order_number"], "product_name": order["product_name"], "codes": codes}

    @router.post("/orders/{order_id}/deliver")
    async def manual_deliver(order_id: str, admin: dict = Depends(get_tenant_admin)):
        """Manual delivery for PENDING orders (CCP/D17 confirmed or direct topup)."""
        order = await db.digital_orders.find_one({"id": order_id}, {"_id": 0})
        if not order:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        if order["status"] == "COMPLETED":
            return {"message": "الطلب مسلَّم مسبقاً", "status": "COMPLETED"}

        # p506-003: claim PENDING -> DELIVERING atomically. The old read-then-update
        # allowed concurrent admins to assign one code each while the order row
        # retained only the last code_ids list (inventory vanished untracked).
        claimed = await db.digital_orders.find_one_and_update(
            {"id": order_id, "status": "PENDING"},
            {"$set": {"status": "DELIVERING"}},
            projection={"_id": 0},
        )
        if not claimed:
            current = await db.digital_orders.find_one({"id": order_id}, {"_id": 0, "status": 1})
            return {"message": "التسليم جارٍ أو مكتمل", "status": (current or {}).get("status", "COMPLETED")}

        quantity = order.get("quantity", 1)
        code_ids = []
        try:
            product = await db.digital_products.find_one({"id": order["product_id"]}, {"_id": 0, "delivery_method": 1})
            if product and product.get("delivery_method") in ("INSTANT_CODE", "QR_CODE"):
                code_ids = await _assign_codes(order["product_id"], order_id, quantity)
                if len(code_ids) < quantity:
                    raise HTTPException(status_code=400, detail="نفدت الأكواد المتاحة لهذا المنتج")
            await db.digital_orders.update_one(
                {"id": order_id, "status": "DELIVERING"},
                {"$set": {"status": "COMPLETED", "code_ids": code_ids,
                          "delivered_by": admin.get("name", ""), "delivered_at": _now()}},
            )
        except Exception:
            if code_ids:
                await db.digital_codes.update_many(
                    {"id": {"$in": code_ids}, "order_id": order_id},
                    {"$set": {"is_used": False, "used_at": None, "order_id": None}})
            await db.digital_orders.update_one(
                {"id": order_id, "status": "DELIVERING"}, {"$set": {"status": "PENDING"}})
            raise

        try:  # p549-011
            from services.cache_service import bust_stats_caches
            bust_stats_caches(admin.get("tenant_id"))
        except Exception:
            pass
        order["status"] = "COMPLETED"
        order["code_ids"] = code_ids
        await _notify_order_completed(order)
        return {"message": "تم التسليم", "status": "COMPLETED", "codes_assigned": len(code_ids)}

    # ── Wallet ──
    @router.get("/wallet")
    async def get_wallet(user: dict = Depends(block_cashier)):
        wallet = await _get_wallet(user.get("id"))
        txns = await db.wallet_transactions.find(
            {"user_id": user.get("id")}, {"_id": 0}
        ).sort("created_at", -1).limit(20).to_list(20)
        wallet.pop("_id", None)
        # p605-008: sanitize on read — a raw wallet/ledger with one legacy
        # NaN blinded this endpoint with a strict-JSON 500 (measured).
        from utils.money import sanitize_finite_tree as _sft
        return {"wallet": _sft(wallet), "transactions": _sft(txns)}

    @router.post("/wallet/deposit")
    async def wallet_deposit(data: DepositBody, user: dict = Depends(block_cashier)):
        if not math.isfinite(data.amount) or data.amount <= 0:
            raise HTTPException(status_code=400, detail="المبلغ غير صالح")
        if data.amount > 1e8:
            # p589-005: ceiling — uncapped deposits overflowed the balance to +Inf
            raise HTTPException(status_code=400, detail="المبلغ يتجاوز الحد المسموح")
        _w = await _get_wallet(user.get("id"))
        # p605-006: fail CLOSED on a legacy-poisoned stored balance — a NaN
        # balance used to absorb the $inc (staying NaN), commit a ledger row
        # with balance_after=NaN, and crash the response (500 after commit,
        # measured); a TEXT balance crashed the $inc itself (500 measured).
        _bal = (_w or {}).get("balance", 0)
        if (isinstance(_bal, bool) or not isinstance(_bal, (int, float))
                or not math.isfinite(float(_bal))):
            raise HTTPException(status_code=409,
                                detail="رصيد المحفظة المخزن تالف — راجع الدعم لإصلاح البيانات")
        # p549-005: atomic read-modify-write — the old read-then-$inc broke the
        # ledger chain (two concurrent deposits both logged before=X/after=X+amt)
        # and one response returned a stale balance.
        updated = await db.wallets.find_one_and_update(
            {"entity_type": "user", "entity_id": user.get("id")},
            {"$inc": {"balance": data.amount}},
            return_document=ReturnDocument.AFTER, projection={"_id": 0})
        after = round(float((updated or {}).get("balance", 0) or 0), 2)
        before = round(after - data.amount, 2)
        await _wallet_txn(user.get("id"), "DEPOSIT", data.amount, before, after,
                          data.note or "شحن رصيد")
        return {"balance": after, "message": "تم شحن الرصيد"}

    @router.post("/wallet/pay")
    async def wallet_pay(body: dict, user: dict = Depends(block_cashier)):
        """Pay a PENDING order from wallet (e.g. after choosing CCP then switching)."""
        order_id = body.get("order_id")
        order = await db.digital_orders.find_one({"id": order_id}, {"_id": 0})
        if not order:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        if order.get("user_id") != user.get("id"):
            raise HTTPException(status_code=403, detail="غير مصرّح")
        # p563-003: a wallet-paid order is never re-payable, even while it
        # still awaits delivery (status stays PENDING for the deliver flow —
        # the admin UI keys the deliver button on it).
        if order["status"] == "COMPLETED" or order.get("wallet_paid"):
            return {"message": "مدفوع مسبقاً", "status": order["status"], "paid": True}
        # p495c: atomically claim the order so concurrent pays cannot
        # double-debit; revert to PENDING on any failure.
        # p563-003: the claim also requires wallet_paid to be unset — the old
        # filter matched a wallet-paid PENDING order again and every repeat
        # call debited the wallet once more.
        claimed = await db.digital_orders.find_one_and_update(
            {"id": order_id, "status": "PENDING", "wallet_paid": {"$ne": True}},
            {"$set": {"status": "PAYING"}},
            projection={"_id": 0})
        if not claimed:
            return {"message": "مدفوع مسبقاً"}
        await _get_wallet(user.get("id"))
        amount = order["amount"]
        product = await db.digital_products.find_one({"id": order["product_id"]}, {"_id": 0})
        code_ids = []
        status = "PENDING"
        try:
            if product and product["delivery_method"] in ("INSTANT_CODE", "QR_CODE"):
                stock = await _product_stock(product["id"])
                if stock < order.get("quantity", 1):
                    raise HTTPException(status_code=400, detail="نفدت الأكواد")
                code_ids = await _assign_codes(product["id"], order_id, order.get("quantity", 1))
                status = "COMPLETED"
            debited = await db.wallets.find_one_and_update(
                {"entity_type": "user", "entity_id": user.get("id"),
                 "balance": {"$gte": amount}},
                {"$inc": {"balance": -amount}},
                return_document=ReturnDocument.AFTER, projection={"_id": 0})
            if not debited:
                raise HTTPException(status_code=400, detail="رصيد غير كافٍ")
            before = debited["balance"] + amount
        except Exception:
            if code_ids:
                await db.digital_codes.update_many(
                    {"id": {"$in": code_ids}, "order_id": order_id},
                    {"$set": {"is_used": False, "used_at": None, "order_id": None}})
            await db.digital_orders.update_one(
                {"id": order_id, "status": "PAYING"}, {"$set": {"status": "PENDING"}})
            raise
        # p563-003: the wallet is already debited — a failure here must
        # refund it, release the codes and re-open the order (house saga
        # doctrine), never leave money taken on a stuck PAYING order.
        try:
            await _wallet_txn(user.get("id"), "PURCHASE", amount, before, before - amount,
                              f"شراء {order['product_name']}", order_id)
            await db.digital_orders.update_one(
                {"id": order_id},
                {"$set": {"status": status, "code_ids": code_ids, "payment_method": "wallet",
                          "wallet_paid": True, "paid_at": _now()}}
            )
        except Exception:
            try:
                await db.wallets.update_one(
                    {"entity_type": "user", "entity_id": user.get("id")},
                    {"$inc": {"balance": amount}})
                if code_ids:
                    await db.digital_codes.update_many(
                        {"id": {"$in": code_ids}, "order_id": order_id},
                        {"$set": {"is_used": False, "used_at": None, "order_id": None}})
                await db.digital_orders.update_one(
                    {"id": order_id, "status": "PAYING"}, {"$set": {"status": "PENDING"}})
            except Exception:
                logger.critical("wallet_pay post-debit compensation FAILED for order %s", order_id)
            raise
        try:  # p549-011
            from services.cache_service import bust_stats_caches
            bust_stats_caches(user.get("tenant_id"))
        except Exception:
            pass
        return {"status": status, "paid": True, "balance": before - amount}

    # ── Stats / profit report (admin) ──
    @router.get("/stats")
    async def digital_stats(admin: dict = Depends(get_tenant_admin)):
        orders = await db.digital_orders.find({"status": "COMPLETED"}, {"_id": 0}).to_list(5000)
        product_cost = {}
        async for p in db.digital_products.find({}, {"_id": 0, "id": 1, "cost_price": 1}):
            product_cost[p["id"]] = p.get("cost_price", 0) or 0
        # p549-007: sale-time cost snapshot first (p548 doctrine) — the live
        # product cost is only a fallback for pre-snapshot legacy rows
        def _line_cost(o):
            snap = o.get("cost_price")
            if snap is None:
                snap = product_cost.get(o.get("product_id"), 0)
            # p633-004: coerce BOTH operands (P593-003) — a legacy TEXT
            # quantity raised TypeError (500), a NaN quantity NaN'd the row
            return _fz(snap) * _fz(o.get("quantity", 1))
        # p589-004: one legacy NaN order used to NaN the whole report
        from utils.money import finite_or_zero as _fz
        revenue = sum(_fz(o.get("amount")) for o in orders)
        cost = sum(_fz(_line_cost(o)) for o in orders)
        by_product = {}
        for o in orders:
            bp = by_product.setdefault(o.get("product_name", ""), {"orders": 0, "revenue": 0, "cost": 0})
            bp["orders"] += _fz(o.get("quantity", 1))  # p633-004: TEXT/NaN qty counts 0, not a 500
            bp["revenue"] += _fz(o.get("amount"))
            bp["cost"] += _fz(_line_cost(o))
        for v in by_product.values():
            v["profit"] = v["revenue"] - v["cost"]
        pending = await db.digital_orders.count_documents({"status": "PENDING"})
        return {
            "completed_orders": len(orders),
            "pending_orders": pending,
            "revenue": revenue,
            "cost": cost,
            "profit": revenue - cost,
            "by_product": [{"product": k, **v} for k, v in sorted(by_product.items(), key=lambda x: -x[1]["profit"])],
        }

    # ── Affiliate ──
    def _affiliate_code(user_id: str) -> str:
        return "REF-" + user_id.replace("-", "")[:8].upper()

    @router.get("/affiliate")
    async def get_affiliate(user: dict = Depends(block_cashier)):
        aff = await db.affiliates.find_one({"referrer_id": user.get("id")}, {"_id": 0})
        if not aff:
            return {"active": False, "message": "فعّل رابط الإحالة للبدء"}
        aff["active"] = aff.get("is_active", True)
        return aff

    @router.post("/affiliate")
    async def activate_affiliate(user: dict = Depends(block_cashier)):
        existing = await db.affiliates.find_one({"referrer_id": user.get("id")}, {"_id": 0})
        if existing:
            await db.affiliates.update_one({"id": existing["id"]}, {"$set": {"is_active": True}})
            existing["is_active"] = True
            return existing
        aff = {
            "id": str(uuid.uuid4()),
            "referrer_id": user.get("id"),
            "code": _affiliate_code(user.get("id")),
            "total_clicks": 0, "total_conversions": 0,
            "total_earnings": 0, "commission_rate": 5,
            "is_active": True, "created_at": _now(),
        }
        await db.affiliates.insert_one(dict(aff))
        aff.pop("_id", None)
        return aff

    @router.get("/affiliate/track")
    async def track_click(code: str):
        """Public click tracker for affiliate links."""
        aff = await db.affiliates.find_one({"code": code, "is_active": True})
        if aff:
            await db.affiliates.update_one({"id": aff["id"]}, {"$inc": {"total_clicks": 1}})
            return {"ok": True}
        return {"ok": False}

    return router
