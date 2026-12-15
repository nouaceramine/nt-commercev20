"""Telecom card stock — physical scratch/recharge cards owned by the shop.

The shop buys cards (Mobilis/Djezzy/Ooredoo scratch cards, Idoom cards, any
other card) from suppliers BELOW face value, keeps them in stock, and sells
them from POS or the stock page.

Tenant-scoped collections (via the `db` proxy):
  - card_stock      : card types {id, kind, operator, name, denomination,
                      quantity, unit_cost (weighted avg), sell_price}
  - card_purchases  : تموين (restock) log — cash box → stock

Accounting:
  - Purchase (تموين): stock += qty at weighted-average cost; cash box −= total
    (capital-neutral: cash becomes stock).
  - Sell: stock −= qty; sales row type "card_sale" with purchase_price =
    unit_cost → profit reports compute (sell_price − unit_cost) × qty.
  - Stock value (Σ quantity × unit_cost) is added to total capital in stats.
"""
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime, timezone
from pymongo import ReturnDocument
from pymongo.errors import PyMongoError
import math
import uuid
import logging

logger = logging.getLogger(__name__)

CARD_KINDS = {"scratch_card", "idoom_card", "other_card"}
CARD_OPERATORS = {"mobilis", "djezzy", "ooredoo", "idoom", "other"}


def build_card_stock_router(db, main_db=None, require_tenant=None, get_tenant_admin=None):
    router = APIRouter()

    class CardTypeIn(BaseModel):
        kind: str = "scratch_card"        # scratch_card | idoom_card | other_card
        operator: str = "other"           # mobilis | djezzy | ooredoo | idoom | other
        name: str
        # p589-002: bare ge=0 passes +Inf (inf >= 0 is True) — one poisoned
        # doc used to blind GET /cards/stock forever (raw sums -> strict-JSON 500)
        denomination: float = Field(default=0, ge=0, le=1e9, allow_inf_nan=False)   # face value
        sell_price: float = Field(default=0, ge=0, le=1e9, allow_inf_nan=False)
        quantity: float = Field(default=0, ge=0, le=1e7, allow_inf_nan=False)       # opening stock (no cash movement)
        unit_cost: float = Field(default=0, ge=0, le=1e9, allow_inf_nan=False)      # opening stock unit cost

    class CardTypeUpdate(BaseModel):
        kind: Optional[str] = None
        operator: Optional[str] = None
        name: Optional[str] = None
        denomination: Optional[float] = None
        sell_price: Optional[float] = None

    class CardPurchaseIn(BaseModel):
        card_id: str
        quantity: float
        unit_cost: float
        payment_method: str = "cash"      # cash box id
        notes: Optional[str] = ""

    class CardSellIn(BaseModel):
        card_id: str
        quantity: float = 1
        sell_price: Optional[float] = None   # defaults to card sell_price / denomination
        payment_method: str = "cash"         # cash box id | credit
        customer_id: Optional[str] = None
        notes: Optional[str] = ""

    # ============ STOCK LISTING ============

    @router.get("/cards/stock")
    async def list_card_stock(user: dict = Depends(require_tenant)):
        items = await db.card_stock.find({}, {"_id": 0}).sort("created_at", -1).to_list(500)
        # p589-004: one legacy-poisoned doc (NaN/Inf written before the walls)
        # used to blind the whole list — sanitize on read (P587 doctrine)
        from utils.money import finite_or_zero as _fz, sanitize_finite_tree as _sft
        items = [_sft(i) for i in items]
        total_qty = sum(_fz(i.get("quantity")) for i in items)
        stock_value = round(sum(_fz(i.get("quantity")) * _fz(i.get("unit_cost")) for i in items), 2)
        if not math.isfinite(total_qty):
            total_qty = 0
        if not math.isfinite(stock_value):
            stock_value = 0
        return {"items": items, "total_quantity": total_qty, "stock_value": stock_value}

    # ============ CARD TYPES CRUD ============

    @router.post("/cards/stock", status_code=201)
    async def create_card_type(payload: CardTypeIn, admin: dict = Depends(get_tenant_admin)):
        name = (payload.name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="اسم البطاقة مطلوب")
        if payload.kind not in CARD_KINDS:
            raise HTTPException(status_code=400, detail="نوع البطاقة غير صالح")
        if payload.operator not in CARD_OPERATORS:
            raise HTTPException(status_code=400, detail="المتعامل غير صالح")
        now = datetime.now(timezone.utc).isoformat()
        doc = {
            "id": str(uuid.uuid4()),
            "kind": payload.kind,
            "operator": payload.operator,
            "name": name,
            "denomination": float(payload.denomination or 0),
            "sell_price": float(payload.sell_price or 0),
            "quantity": float(payload.quantity or 0),
            "unit_cost": float(payload.unit_cost or 0),
            "created_at": now,
            "updated_at": now,
            "created_by": admin.get("name", ""),
        }
        await db.card_stock.insert_one(dict(doc))
        doc.pop("_id", None)
        return doc

    @router.put("/cards/stock/{card_id}")
    async def update_card_type(card_id: str, payload: CardTypeUpdate, admin: dict = Depends(get_tenant_admin)):
        update = {k: v for k, v in payload.dict(exclude_none=True).items()}
        if not update:
            raise HTTPException(status_code=400, detail="لا توجد حقول للتحديث")
        if "kind" in update and update["kind"] not in CARD_KINDS:
            raise HTTPException(status_code=400, detail="نوع البطاقة غير صالح")
        if "operator" in update and update["operator"] not in CARD_OPERATORS:
            raise HTTPException(status_code=400, detail="المتعامل غير صالح")
        # p492: empty names and negative prices were silently accepted on update
        if "name" in update:
            update["name"] = (update["name"] or "").strip()
            if not update["name"]:
                raise HTTPException(status_code=400, detail="اسم البطاقة مطلوب")
        for _num_field in ("denomination", "sell_price"):
            if _num_field in update:
                # p589-002: the bare `< 0` check passed NaN/+Inf into the document
                try:
                    _fv = float(update[_num_field])
                except (TypeError, ValueError):
                    raise HTTPException(status_code=400, detail="قيمة رقمية غير صالحة")
                if not math.isfinite(_fv) or _fv < 0 or _fv > 1e9:
                    raise HTTPException(status_code=400, detail="القيمة الرقمية خارج النطاق المسموح")
                update[_num_field] = _fv
        update["updated_at"] = datetime.now(timezone.utc).isoformat()
        res = await db.card_stock.update_one({"id": card_id}, {"$set": update})
        if res.matched_count == 0:
            raise HTTPException(status_code=404, detail="البطاقة غير موجودة")
        return await db.card_stock.find_one({"id": card_id}, {"_id": 0})

    @router.delete("/cards/stock/{card_id}")
    async def delete_card_type(card_id: str, admin: dict = Depends(get_tenant_admin)):
        card = await db.card_stock.find_one({"id": card_id}, {"_id": 0})
        if not card:
            raise HTTPException(status_code=404, detail="البطاقة غير موجودة")
        # p596-001: fail CLOSED on a legacy-poisoned stored quantity — NaN used
        # to slip past `> 0` and delete the card WITH its poisoned stock
        # (measured 200), and a TEXT quantity crashed the guard outright (500).
        _dq = card.get("quantity", 0)
        if (isinstance(_dq, bool) or not isinstance(_dq, (int, float))
                or not math.isfinite(float(_dq))):
            raise HTTPException(status_code=409,
                                detail="كمية البطاقة المخزنة تالفة — راجع الدعم لإصلاح البيانات")
        if float(_dq) > 0:
            raise HTTPException(status_code=400, detail="لا يمكن حذف بطاقة لها مخزون — بِع أو سوِّ الكمية أولاً")
        await db.card_stock.delete_one({"id": card_id})
        return {"success": True}

    # ============ PURCHASE (تموين) ============

    @router.post("/cards/purchase", status_code=201)
    async def purchase_cards(payload: CardPurchaseIn, admin: dict = Depends(get_tenant_admin)):
        """Restock cards: stock += qty at weighted-average cost; cash box −= total.

        p492: the money leg never validated the cash box (a ghost payment_method
        recorded stock WITHOUT cash movement), and the read-then-$set weighted
        average lost quantity under concurrent purchases. Now everything runs in
        one MongoDB transaction (purchases/defective parity): card re-read inside
        the tx, box validated (404 «الصندوق غير موجود»), all-or-nothing.
        """
        qty = float(payload.quantity or 0)
        cost = float(payload.unit_cost or 0)
        # p555-001: NaN cost skips the cash leg (`total > 0` is False) while
        # stock += NaN poisons the card — silent asset corruption.
        if not math.isfinite(qty) or qty <= 0:
            raise HTTPException(status_code=400, detail="الكمية يجب أن تكون أكبر من صفر")
        if qty > 1e6:
            raise HTTPException(status_code=400, detail="الكمية تتجاوز الحد المسموح")
        if not math.isfinite(cost) or cost < 0:
            raise HTTPException(status_code=400, detail="سعر الشراء غير صالح")
        if cost > 1e9:
            raise HTTPException(status_code=400, detail="سعر الشراء يتجاوز الحد المسموح")

        now = datetime.now(timezone.utc).isoformat()
        total = round(qty * cost, 2)
        # p589-001: finite inputs still OVERFLOW to inf in the product — an inf
        # total used to $inc the cash box to -inf (measured at baseline)
        if not math.isfinite(total):
            raise HTTPException(status_code=400, detail="الإجمالي خارج النطاق المسموح")
        purchase_id = str(uuid.uuid4())
        result = None

        from config.database import client as _client
        for _attempt in range(5):
            try:
                async with await _client.start_session() as _tx:
                    async with _tx.start_transaction():
                        card = await db.card_stock.find_one({"id": payload.card_id}, {"_id": 0}, session=_tx)
                        if not card:
                            raise HTTPException(status_code=404, detail="البطاقة غير موجودة")
                        if total > 0 and not await db.cash_boxes.find_one({"id": payload.payment_method}, {"_id": 1}, session=_tx):
                            raise HTTPException(status_code=404, detail="الصندوق غير موجود")

                        # p596-006: fail closed BEFORE the weighted average when
                        # the STORED qty/cost is legacy poison — NaN used to debit
                        # the cash box real money (-400 measured) while the
                        # quantity stayed NaN / the cost became NaN, then the
                        # response crashed (commit-then-500).
                        for _v, _lbl in ((card.get("quantity", 0), "كمية البطاقة"),
                                         (card.get("unit_cost", 0), "تكلفة البطاقة")):
                            if (isinstance(_v, bool) or not isinstance(_v, (int, float))
                                    or not math.isfinite(float(_v))):
                                raise HTTPException(
                                    status_code=409,
                                    detail=_lbl + " المخزنة تالفة — راجع الدعم لإصلاح البيانات")
                        old_qty = float(card.get("quantity", 0) or 0)
                        old_cost = float(card.get("unit_cost", 0) or 0)
                        new_qty = old_qty + qty
                        new_avg_cost = round(((old_qty * old_cost) + total) / new_qty, 2) if new_qty > 0 else cost

                        await db.card_stock.update_one(
                            {"id": payload.card_id},
                            {"$set": {"quantity": new_qty, "unit_cost": new_avg_cost, "updated_at": now}},
                            session=_tx,
                        )
                        if total > 0:
                            await db.cash_boxes.update_one(
                                {"id": payload.payment_method},
                                {"$inc": {"balance": -total}, "$set": {"updated_at": now}},
                                session=_tx,
                            )
                            await db.transactions.insert_one({
                                "id": str(uuid.uuid4()),
                                "cash_box_id": payload.payment_method,
                                "type": "expense",
                                "amount": total,
                                "description": f"تموين كروت: {card.get('name')} × {qty:g}",
                                "reference_type": "card_purchase",
                                "reference_id": purchase_id,
                                "created_at": now,
                                "created_by": admin.get("name", ""),
                            }, session=_tx)
                        await db.card_purchases.insert_one({
                            "id": purchase_id,
                            "card_id": payload.card_id,
                            "card_name": card.get("name", ""),
                            "quantity": qty,
                            "unit_cost": cost,
                            "total_cost": total,
                            "payment_method": payload.payment_method,
                            "avg_cost_after": new_avg_cost,
                            "notes": payload.notes or "",
                            "created_at": now,
                            "created_by": admin.get("name", ""),
                        }, session=_tx)
                        result = {
                            "id": purchase_id,
                            "card_id": payload.card_id,
                            "quantity": qty,
                            "unit_cost": cost,
                            "total_cost": total,
                            "new_quantity": new_qty,
                            "avg_cost": new_avg_cost,
                        }
                break
            except HTTPException:
                raise
            except PyMongoError:
                if _attempt == 4:
                    logger.exception("card purchase failed after retries: %s", payload.card_id)
                    raise HTTPException(status_code=500, detail="فشل تسجيل التموين")
                continue
        # p549-011: restock moves cash → stock — bust the cached reports
        try:
            from services.cache_service import bust_stats_caches
            bust_stats_caches(admin.get("tenant_id"))
        except Exception:
            pass
        return result

    @router.get("/cards/purchases")
    async def list_card_purchases(admin: dict = Depends(get_tenant_admin)):
        rows = await db.card_purchases.find({}, {"_id": 0}).sort("created_at", -1).to_list(200)
        # p605-008: sanitize on read — one legacy NaN total_cost blinded the
        # list with a strict-JSON 500 (measured).
        from utils.money import sanitize_finite_tree as _sft
        return _sft(rows)

    # ============ SELL ============

    @router.post("/cards/sell", status_code=201)
    async def sell_card(payload: CardSellIn, user: dict = Depends(require_tenant)):
        """Sell cards from stock: sales row (type card_sale) + cash box / customer debt."""
        qty = float(payload.quantity or 0)
        # p555-001: NaN slips past `qty <= 0` and $inc poisons the stock forever
        if not math.isfinite(qty) or qty <= 0:
            raise HTTPException(status_code=400, detail="الكمية يجب أن تكون أكبر من صفر")
        if qty > 1e6:
            raise HTTPException(status_code=400, detail="الكمية تتجاوز الحد المسموح")

        # p492: validate the money/debt counterpart BEFORE claiming stock — a ghost
        # cash box recorded a "paid" sale with no cash, and a ghost customer
        # recorded a credit sale whose debt $inc matched nothing (debt lost).
        is_credit_check = payload.payment_method == "credit"
        if is_credit_check:
            if not payload.customer_id:
                raise HTTPException(status_code=400, detail="البيع الآجل يتطلب اختيار زبون")
            if not await db.customers.find_one({"id": payload.customer_id}, {"_id": 1}):
                raise HTTPException(status_code=404, detail="الزبون غير موجود")
        else:
            if not await db.cash_boxes.find_one({"id": payload.payment_method}, {"_id": 1}):
                raise HTTPException(status_code=404, detail="الصندوق غير موجود")

        # Atomic stock claim — prevents overselling under concurrent requests
        card = await db.card_stock.find_one_and_update(
            {"id": payload.card_id, "quantity": {"$gte": qty}},
            {"$inc": {"quantity": -qty}, "$set": {"updated_at": datetime.now(timezone.utc).isoformat()}},
            return_document=ReturnDocument.BEFORE,
        )
        if not card:
            raise HTTPException(status_code=400, detail="الكمية المتوفرة غير كافية")

        now = datetime.now(timezone.utc).isoformat()
        # p596-005: fail closed on a legacy-poisoned STORED cost/price — release
        # the claim, move no money. A NaN unit_cost used to commit the whole
        # sale + cash and then crash the response on a NaN profit (measured:
        # box +80, stock 10->9, sale row purchase_price=nan, then 500); a TEXT
        # cost crashed BEFORE the guarded section, leaking the claimed stock
        # with no sale at all (stock 10->9, 500).
        _uc_raw = card.get("unit_cost", 0)
        if (isinstance(_uc_raw, bool) or not isinstance(_uc_raw, (int, float))
                or not math.isfinite(float(_uc_raw))):
            await db.card_stock.update_one({"id": payload.card_id}, {"$inc": {"quantity": qty}})
            raise HTTPException(status_code=409,
                                detail="تكلفة البطاقة المخزنة تالفة — راجع الدعم لإصلاح البيانات")
        unit_cost = float(_uc_raw or 0)
        if payload.sell_price:
            sell_price = float(payload.sell_price)
        else:
            _sp_raw = card.get("sell_price")
            if _sp_raw is None:
                _sp_raw = card.get("denomination")
            if _sp_raw is not None and (isinstance(_sp_raw, bool)
                                        or not isinstance(_sp_raw, (int, float))):
                await db.card_stock.update_one({"id": payload.card_id}, {"$inc": {"quantity": qty}})
                raise HTTPException(status_code=409,
                                    detail="سعر البطاقة المخزن تالف — راجع الدعم لإصلاح البيانات")
            sell_price = float(_sp_raw or 0)
        if not math.isfinite(sell_price) or sell_price <= 0 or sell_price > 1e9:  # p555-001 + p589-001 ceiling
            await db.card_stock.update_one({"id": payload.card_id}, {"$inc": {"quantity": qty}})
            raise HTTPException(status_code=400, detail="أدخل سعر بيع صالحًا ضمن النطاق")
        total = round(sell_price * qty, 2)
        if not math.isfinite(total):  # p589-001: overflow guard (finite x finite -> inf)
            await db.card_stock.update_one({"id": payload.card_id}, {"$inc": {"quantity": qty}})
            raise HTTPException(status_code=400, detail="الإجمالي خارج النطاق المسموح")
        profit = round((sell_price - unit_cost) * qty, 2)
        is_credit = payload.payment_method == "credit"

        customer_name = "عميل نقدي"
        if is_credit:
            if not payload.customer_id:
                await db.card_stock.update_one({"id": payload.card_id}, {"$inc": {"quantity": qty}})
                raise HTTPException(status_code=400, detail="البيع الآجل يتطلب اختيار زبون")
            cust = await db.customers.find_one({"id": payload.customer_id}, {"_id": 0, "name": 1})
            if cust:
                customer_name = cust["name"]

        from services.code_generator import generate_code
        code = await generate_code(db, "sales", "CARD", 5, with_year=True)
        sale_id = str(uuid.uuid4())

        sale_inserted = cash_done = False
        try:
            await db.sales.insert_one({
                "id": sale_id,
                "invoice_number": code,
                "code": code,
                "items": [{
                    "product_id": None,
                    "product_name": f"بطاقة {card.get('name')}" + (f" × {qty:g}" if qty != 1 else ""),
                    "quantity": qty,
                    "unit_price": sell_price, "price": sell_price,
                    "purchase_price": unit_cost,
                    "discount": 0, "total": total,
                    "is_card_sale": True, "card_id": payload.card_id,
                }],
                "subtotal": total, "discount": 0, "discount_total": 0, "tax_total": 0,
                "total": total,
                "paid_amount": 0 if is_credit else total,
                "debt_amount": total if is_credit else 0,
                "remaining": total if is_credit else 0,
                "payment_method": "cash" if is_credit else payload.payment_method,
                "payment_type": "credit" if is_credit else "cash",
                "payments": [] if is_credit else [{"amount": total, "method": payload.payment_method, "at": now}],
                "customer_id": payload.customer_id or None,
                "customer_name": customer_name,
                "type": "card_sale", "source": "telecom_stock",
                "status": "unpaid" if is_credit else "paid",
                "notes": payload.notes or "",
                "user_id": user.get("id"), "user_name": user.get("name", ""),
                "created_at": now, "created_by": user.get("name", ""),
            })
            sale_inserted = True

            # p170: tag customer category (زبون شحن الرصيد)
            if payload.customer_id:
                from services.customer_sources import tag_customer_source, SOURCE_RECHARGE
                await tag_customer_source(db, SOURCE_RECHARGE, customer_id=payload.customer_id)

            if is_credit:
                # P632-002: through the guarded chokepoint — a poisoned legacy
                # mirror now fails CLOSED (409 + rollback below) instead of a
                # bare $inc 500 (probe-measured).
                from services.balances import adjust_customer_mirror
                await adjust_customer_mirror(
                    db, payload.customer_id,
                    total_purchases=total, balance=total, total_debt=total)
            else:
                await db.cash_boxes.update_one(
                    {"id": payload.payment_method},
                    {"$inc": {"balance": total}, "$set": {"updated_at": now}},
                )
                await db.transactions.insert_one({
                    "id": str(uuid.uuid4()),
                    "cash_box_id": payload.payment_method,
                    "type": "income",
                    "amount": total,
                    "description": f"بيع بطاقة {card.get('name')}" + (f" × {qty:g}" if qty != 1 else ""),
                    "reference_type": "card_sale",
                    "reference_id": sale_id,
                    "created_at": now,
                    "created_by": user.get("name", ""),
                })
            cash_done = True

            try:
                await db.daily_sessions.update_one(
                    {"user_id": user.get("id"), "status": "open"},
                    {"$inc": {"total_sales": total,
                              ("credit_sales" if is_credit else "cash_sales"): total,
                              "sales_count": 1}},
                )
            except Exception:
                pass
        except Exception as e:
            if sale_inserted:
                try:
                    await db.sales.delete_one({"id": sale_id})
                except Exception:
                    logger.exception("card sale rollback (sale) failed for %s", sale_id)
            if cash_done:
                try:
                    if is_credit:
                        await db.customers.update_one(
                            {"id": payload.customer_id},
                            {"$inc": {"total_purchases": -total, "balance": -total, "total_debt": -total}},
                        )
                    else:
                        await db.cash_boxes.update_one(
                            {"id": payload.payment_method},
                            {"$inc": {"balance": -total}, "$set": {"updated_at": now}},
                        )
                        await db.transactions.delete_one({"reference_type": "card_sale", "reference_id": sale_id})
                except Exception:
                    logger.exception("card sale rollback (money) failed for %s", sale_id)
            try:
                await db.card_stock.update_one({"id": payload.card_id}, {"$inc": {"quantity": qty}})
            except Exception:
                logger.exception("card sale rollback (stock) failed for %s", payload.card_id)
            if isinstance(e, HTTPException):
                # P632-002: the rollback above already ran (sale deleted,
                # stock restored — the mirror was never touched on a guard
                # 409); surface the fail-closed status unchanged.
                raise
            logger.exception("card sale failed: %s", e)
            raise HTTPException(status_code=500, detail="فشل تسجيل بيع البطاقة") from e

        # p549-011: the sale moved money/stock — bust the cached reports
        try:
            from services.cache_service import bust_stats_caches
            bust_stats_caches(user.get("tenant_id"))
        except Exception:
            pass

        return {
            "ok": True,
            "sale_id": sale_id,
            "invoice_number": code,
            "card_name": card.get("name"),
            "quantity": qty,
            "sell_price": sell_price,
            "total": total,
            "profit": profit,
            "remaining_stock": round(float(card.get("quantity", 0) or 0) - qty, 2),
        }

    return router
