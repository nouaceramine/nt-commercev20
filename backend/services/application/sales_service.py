"""Sales application service — create/delete/return sale operations.

Owns invoice numbering, stock deduction, customer balance, cashbox side
effects, installment scheduling, audit logging and the sale.completed event.
"""
from datetime import datetime, timezone, timedelta
import uuid

from fastapi import HTTPException


def _cost_basis(prod: dict):
    """p650/F3: أساس تكلفة المنتج — متوسط مرجح (avg_cost) عند تفعيل
    use_average_price وتوفر متوسط موجب، وإلا آخر سعر شراء (purchase_price).
    الرجوع لآخر سعر يحفظ سلوك ما قبل F3 لكل المنتجات القديمة/بلا مشتريات."""
    if prod.get("use_average_price") and float(prod.get("avg_cost") or 0) > 0:
        return float(prod["avg_cost"])
    return prod.get("purchase_price", 0) or 0


def _sale_stored_fields_guard(sale):
    """P609-001: fail CLOSED on legacy-poisoned stored money/stock fields
    before any reversal mutation. The PUT path got this wall in P594-002/003
    and the installment path in P594-006, but return/delete had NONE: a NaN
    remaining/total was $inc'd straight into the customer mirror (COMMITTED —
    the whole balance became NaN), a NaN item quantity poisoned the product
    stock, a NaN paid_amount skipped the box reversal entirely (the money
    stayed in the drawer after the refund), and any TEXT value raised a bare
    500 that locked the sale out of return/delete forever."""
    import math as _m

    def _bad(v):
        return (not isinstance(v, (int, float)) or isinstance(v, bool)
                or not _m.isfinite(v))

    for _f in ("total", "paid_amount", "remaining"):
        if _bad(sale.get(_f, 0)):
            raise HTTPException(
                status_code=409,
                detail="فاتورة بقيم مالية تالفة موروثة — راجع الدعم لإصلاح البيانات")
    for _it in sale.get("items") or []:
        if not isinstance(_it, dict):
            continue
        for _f in ("quantity", "unit_price", "purchase_price", "total"):
            if _it.get(_f) is not None and _bad(_it.get(_f)):
                raise HTTPException(
                    status_code=409,
                    detail="فاتورة بقيم مالية تالفة موروثة — راجع الدعم لإصلاح البيانات")
    for _p in sale.get("payments") or []:
        if isinstance(_p, dict) and _p.get("amount") is not None and _bad(_p.get("amount")):
            raise HTTPException(
                status_code=409,
                detail="فاتورة بقيم مالية تالفة موروثة — راجع الدعم لإصلاح البيانات")


async def generate_invoice_number(db, prefix: str) -> str:
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    count = await db.counters.find_one_and_update(
        {"_id": f"{prefix}_{today}"},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=True,
    )
    return f"{prefix}-{today}-{count['seq']:04d}"


async def create_sale_op(db, s, user: dict) -> dict:
    """p189: ACID wrapper — stock claims, serials, sale doc, installments,
    notifications, customer stats, cash box and the outbox event all commit
    atomically in one MongoDB transaction; any failure aborts everything.
    p494: also retry on TransientTransactionError (a racing sale used to
    surface as a bare 500 instead of a clean 400 after re-read)."""
    import asyncio
    from config.database import client
    from pymongo.errors import DuplicateKeyError, PyMongoError
    for _attempt in range(10):  # P577-004
        try:
            async with await client.start_session() as _tx_session:
                async with _tx_session.start_transaction():
                    result = await _create_sale_impl(db, s, user, _tx_session)
            # p356: كسب نقاط الولاء بعد commit المعاملة — خارجها حتى لا يؤثر
            # على ذرّية البيع، والمساعد idempotent ولا يفشل البيع أبداً
            if result.get("customer_id") and float(result.get("total") or 0) > 0 \
                    and result.get("sale_type", "sale") == "sale":
                from services import pos_loyalty
                earned = await pos_loyalty.earn_points(
                    db, amount=result["total"], ref_id=result["id"],
                    ref_label=f"فاتورة {result.get('invoice_number', '')}",
                    user_name=user.get("name", ""),
                    customer_id=result["customer_id"])
                if earned:
                    result["loyalty_earned"] = earned["points"]
            return result
        except DuplicateKeyError:
            if _attempt == 9:  # P577-004
                raise
            # p348: كود مُدخل من العميل تسابق مع عامل آخر (فاتورة مجزأة) —
            # المعاملة أُجهضت بالكامل؛ اسحب كوداً ذرياً جديداً وأعد العملية كلها
            from services.code_generator import next_code as _next_sale_code
            s.code = await _next_sale_code(db, "sales", "BV", 4, True)
        except PyMongoError as exc:
            # p494/P577-004: transient conflict with a concurrent sale — back
            # off with JITTER and re-run the whole validation+claim on fresh
            # state. The linear 5-attempt loop let 8+ concurrent POS sales
            # collide in lockstep and surface bare 500s (proven: 7x500 in 40
            # racing sales) — the P569-003 jitter doctrine.
            if _attempt == 9 or not exc.has_error_label("TransientTransactionError"):
                raise
            import random as _random
            await asyncio.sleep(min(0.02 * (2 ** _attempt), 0.5)
                                * (0.5 + _random.random()))



async def _create_sale_impl(db, s, user: dict, _tx) -> dict:
    """Create a sale with all side effects. Returns the sale document."""
    # p504: offline-POS idempotency — a queued offline sale whose response was
    # lost (network drop after commit) replays its client_ref on sync; return
    # the original document instead of double-selling (stock/cash/journal).
    # The check sits before ANY side effect so a replay is a pure read.
    client_ref = (getattr(s, "client_ref", None) or "").strip() or None
    if client_ref:
        _replay = await db.sales.find_one({"client_ref": client_ref}, {"_id": 0}, session=_tx)
        if _replay:
            _replay["_idempotent_replay"] = True
            return _replay
    sale_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    invoice_number = await generate_invoice_number(db, "INV")

    customer_name = "عميل نقدي"
    if s.customer_id:
        customer = await db.customers.find_one({"id": s.customer_id})
        # p494: a credit/debt sale must land on a REAL customer — a ghost id
        # used to be accepted silently ("عميل نقدي" name, debt on nobody)
        if not customer:
            raise HTTPException(status_code=404, detail="الزبون غير موجود")
        customer_name = customer["name"]
        # p170: tag customer category (زبون المحل)
        from services.customer_sources import tag_customer_source, SOURCE_POS
        await tag_customer_source(db, SOURCE_POS, customer_id=s.customer_id)

    if s.payment_type in ["credit", "partial"] and not s.customer_id:
        raise HTTPException(status_code=400, detail="Customer required for credit sale")

    # p674: منع بيع نقدي بمبلغ ناقص بلا زبون — يُحسب قبل أي خصم مخزون أو أثر جانبي
    _early_dfee = float(s.delivery.fee or 0) if (s.delivery and s.delivery.enabled) else 0.0
    _early_rem = round(float(s.total or 0) + _early_dfee - float(s.paid_amount or 0), 2)
    if _early_rem > 0.01 and not s.customer_id and s.payment_type not in ("credit", "installment"):
        raise HTTPException(
            status_code=400,
            detail="لا يُقبل نقص الدفع بدون زبون مسجّل — استلم المبلغ كاملاً أو اختر زبوناً للدين",
        )

    # ── Atomic stock claim (all-or-nothing) — BEFORE any side effect ──
    # Same pattern as services/digital_inventory.claim_codes: conditional
    # find_one_and_update per product; any shortfall rolls back prior claims
    # and rejects the sale 400. Non-catalog lines (no product_id) and
    # is_non_stockable products are exempt, preserving prior semantics.
    _claim_qty = {}
    _claim_variants = {}  # p184: (pid, color, size) -> qty
    for item in s.items:
        if item.product_id:
            _claim_qty[item.product_id] = _claim_qty.get(item.product_id, 0) + item.quantity
            _v = getattr(item, "variant", None) or {}
            if _v.get("color") or _v.get("size"):
                _vk = (item.product_id, _v.get("color") or "", _v.get("size") or "")
                _claim_variants[_vk] = _claim_variants.get(_vk, 0) + item.quantity
    # p606: وضع المطعم المرن (settings.general.auto_consume_recipe) — نقص مخزون
    # منتج قابل للتخزين (مشروبات...) لا يوقف البيع: رصيد سالب = شراء غير مسجَّل بعد،
    # تمامًا كما تتصرّف مكوّنات الوصفات في p303. الافتراضي (غياب العلم) = السلوك الصارم القديم.
    _auto_consume = False
    try:
        _gs = await db.settings.find_one({"id": "general"}, {"_id": 0, "auto_consume_recipe": 1})
        _auto_consume = bool((_gs or {}).get("auto_consume_recipe"))
    except Exception:
        _auto_consume = False
    _claimed = []
    _claimed_variants = []

    async def _rollback_claims():
        for cid, cqty in _claimed:
            await db.products.update_one({"id": cid}, {"$inc": {"quantity": cqty}}, session=_tx)
        for vpid, vc, vsz, vqty in _claimed_variants:
            await db.products.update_one(
                {"id": vpid, "variants": {"$elemMatch": {"color": vc, "size": vsz}}},
                {"$inc": {"variants.$.quantity": vqty}},
                session=_tx,
            )

    _pre_qty = {}  # p503: global quantity per product BEFORE the claim (location init)
    # p674: منع الخصم المزدوج — الصنف ذو الوصفة يُخصم عبر مكونات وصفته فقط (p303)
    if _claim_qty:
        _recipe_pids = set()
        async for _rd in db.recipes.find(
            {"product_id": {"$in": list(_claim_qty.keys())}, "components": {"$exists": True, "$ne": []}},
            {"_id": 0, "product_id": 1},
        ):
            if _rd.get("product_id"):
                _recipe_pids.add(_rd["product_id"])
        for _rp in _recipe_pids:
            _claim_qty.pop(_rp, None)
        if _recipe_pids and _claim_variants:
            for _vk in list(_claim_variants.keys()):
                if _vk[0] in _recipe_pids:
                    _claim_variants.pop(_vk, None)

    for pid, qty in _claim_qty.items():
        product = await db.products.find_one({"id": pid}, {"_id": 0, "name_ar": 1, "name_en": 1, "quantity": 1, "is_non_stockable": 1})
        # p494: a referenced product must EXIST — ghosts were silently exempt
        # from the stock claim, selling nonexistent merchandise with COGS 0
        if not product:
            await _rollback_claims()
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        if product.get("is_non_stockable"):
            continue
        _pre_qty[pid] = float(product.get("quantity", 0) or 0)
        _claim_filter = {"id": pid} if _auto_consume else {"id": pid, "quantity": {"$gte": qty}}  # p606
        res = await db.products.find_one_and_update(
            _claim_filter,
            {"$inc": {"quantity": -qty}},
            session=_tx,
        )
        if res is None:
            await _rollback_claims()
            pname = product.get("name_ar") or product.get("name_en") or pid
            raise HTTPException(
                status_code=400,
                detail=f"مخزون غير كافٍ للمنتج '{pname}': المتاح {product.get('quantity', 0)} والمطلوب {qty}",
            )
        _claimed.append((pid, qty))
        # p654/F1: دفتر حركات المخزون — خصم بيع داخل نفس المعاملة
        from services.stock_ledger import record_movement as _rec_mv
        await _rec_mv(db, product_id=pid, change=-qty, source="sale",
                      reference_id=sale_id, created_by=None, session=_tx)

    # p503/M9: a warehouse-tagged sale (van sales load a van location, then the
    # agent sells from it through the POS) must ALSO move the per-location
    # balance — the old code dropped warehouse_id entirely, so the van row
    # never decremented and day-close reconciled against phantom stock. Runs
    # inside the same transaction: a location shortfall aborts the whole sale.
    _wh_name = None
    if getattr(s, "warehouse_id", None):
        _wh = await db.warehouses.find_one({"id": s.warehouse_id}, {"_id": 0, "name": 1}, session=_tx)
        if not _wh:
            await _rollback_claims()
            raise HTTPException(status_code=404, detail="المخزن غير موجود")
        _wh_name = _wh.get("name")
        from services.warehouse_stock import adjust_warehouse_stock
        for pid, qty in _claimed:
            await adjust_warehouse_stock(
                db, pid, s.warehouse_id, -qty,
                product_quantity_before=_pre_qty.get(pid, 0.0),
                session=_tx, initialize_from_product=True)

    # p184: variant-level claims — after all product-level claims succeed
    for (pid, vcolor, vsize), vqty in _claim_variants.items():
        product = await db.products.find_one({"id": pid}, {"_id": 0, "name_ar": 1, "name_en": 1, "has_variants": 1, "variants": 1})
        if not product or not product.get("has_variants"):
            continue
        vres = await db.products.find_one_and_update(
            {"id": pid, "variants": {"$elemMatch": {"color": vcolor, "size": vsize, "quantity": {"$gte": vqty}}}},
            {"$inc": {"variants.$.quantity": -vqty}},
            session=_tx,
        )
        if vres is None:
            await _rollback_claims()
            pname = product.get("name_ar") or product.get("name_en") or pid
            vlabel = " / ".join(x for x in [vcolor, vsize] if x)
            vstock = next(
                (v.get("quantity", 0) for v in (product.get("variants") or [])
                 if (v.get("color") or "") == vcolor and (v.get("size") or "") == vsize),
                0,
            )
            raise HTTPException(
                status_code=400,
                detail=f"مخزون غير كافٍ للمتغير «{vlabel}» من '{pname}': المتاح {vstock} والمطلوب {vqty}",
            )
        _claimed_variants.append((pid, vcolor, vsize, vqty))

    # p187: serial-number tracking — reject already-sold serials, mark sold
    for item in s.items:
        _sn = (getattr(item, "serial_number", None) or "").strip()
        if not _sn or not item.product_id:
            continue
        if item.quantity < 0:  # return line: serial goes back in stock
            await db.product_serials.update_many(
                {"serial": _sn, "status": "sold"},
                {"$set": {"status": "in_stock", "sale_id": None, "sold_at": None, "updated_at": now}},
                session=_tx,
            )
            continue
        _existing = await db.product_serials.find_one({"serial": _sn})
        if _existing and _existing.get("status") == "sold":
            await _rollback_claims()
            raise HTTPException(status_code=400, detail=f"الرقم التسلسلي «{_sn}» مُباع مسبقاً")
        if _existing:
            await db.product_serials.update_one(
                {"id": _existing["id"]},
                {"$set": {"status": "sold", "sale_id": sale_id, "sold_at": now, "updated_at": now}},
                session=_tx,
            )
        else:
            await db.product_serials.insert_one({
                "id": str(uuid.uuid4()), "product_id": item.product_id, "serial": _sn,
                "status": "sold", "sale_id": sale_id, "sold_at": now, "created_at": now,
            }, session=_tx)

    delivery_fee = 0
    delivery_info = None
    if s.delivery and s.delivery.enabled:
        delivery_fee = s.delivery.fee
        delivery_info = {
            "enabled": True, "wilaya_code": s.delivery.wilaya_code,
            "wilaya_name": s.delivery.wilaya_name, "city": s.delivery.city,
            "address": s.delivery.address, "delivery_type": s.delivery.delivery_type,
            "fee": delivery_fee
        }

    final_total = s.total + delivery_fee
    if s.payment_type == "installment" and s.installment_plan:
        s.paid_amount = s.installment_plan.down_payment
    # p494: no overpayment — the paid amount may never exceed the invoice
    # total (a 500-over-200 sale used to be accepted, inflating the cash box
    # and the ledger by money that never existed)
    if final_total >= 0 and s.paid_amount > final_total + 0.01:
        raise HTTPException(status_code=400,
                            detail="المبلغ المدفوع يتجاوز إجمالي الفاتورة")
    remaining = final_total - s.paid_amount
    # p58: mirror debt whenever the sale is under-paid AND has a customer,
    # regardless of the payment_type label (a "cash" sale paid 100/3600
    # previously recorded remaining=3500 on the invoice but 0 on the customer).
    debt_amount = remaining if (s.payment_type in ["credit", "partial", "installment"] or (s.customer_id and remaining > 0)) else 0
    status = "paid" if remaining <= 0 else ("partial" if s.paid_amount > 0 else "unpaid")

    # p303: recipe-linked items (restaurant dishes) — consume raw ingredients
    # from stock and cost the line by its recipe, so COGS (600) is real.
    # Deduction never blocks the sale (kitchen reality: ingredients may go
    # negative until a purchase lands); returns/deletes restore exactly the
    # stored signed consumption.
    _recipe_map = {}
    for item in s.items:
        if not item.product_id or item.product_id in _recipe_map:
            continue
        recipe = await db.recipes.find_one({"product_id": item.product_id}, {"_id": 0})
        if not recipe:
            continue
        out_qty = recipe.get("output_qty") or 1
        unit_cost = 0.0
        components = []
        for c in (recipe.get("components") or []):
            cp = await db.products.find_one({"id": c["product_id"]}, {"_id": 0, "purchase_price": 1, "avg_cost": 1, "use_average_price": 1})  # p650
            ccost = (_cost_basis(cp) if cp else None)  # p650/F3: متوسط مرجح عند التفعيل
            # p622: سعر شراء المكوّن = 0 يعني «غير مُدخل» عند معظم التجار، فيُحسب
            # ربحًا وهميًا 100%. نعامل 0/None كغياب ونرجع لتكلفة المكوّن المسجلة
            # في الوصفة نفسها (unit_cost).
            if not ccost:
                ccost = c.get("unit_cost", 0) or 0
            per_unit = (c.get("quantity") or 0) / out_qty
            unit_cost += per_unit * (ccost or 0)
            # p621: نحتفظ بتكلفة المكوّن لطرحها عند «بدون» (بدون جبن = بلا خصم جبن وبلا تكلفته)
            components.append({"product_id": c["product_id"], "per_unit": per_unit, "cost": ccost or 0})
        _recipe_map[item.product_id] = {
            "recipe_id": recipe.get("id"),
            "unit_cost": round(unit_cost, 2),
            "components": components,
        }
    _consumption_by_idx = {}
    _removed_cost_by_idx = {}  # p621: تكلفة المكوّنات المحذوفة «بدون» لكل سطر
    for _idx, item in enumerate(s.items):
        _rc = _recipe_map.get(item.product_id) if item.product_id else None
        if not _rc or not item.quantity:
            continue
        # p621: «بدون جبن» — المكوّن المحذوف لا يُستهلك من المخزون ولا يُحسب في التكلفة
        _removed_ids = set()
        for _r in (getattr(item, "removed_ingredients", None) or []):
            if isinstance(_r, dict) and _r.get("product_id"):
                _removed_ids.add(_r["product_id"])
        consumption = []
        for comp in _rc["components"]:
            if comp["product_id"] in _removed_ids:
                _removed_cost_by_idx[_idx] = round(
                    _removed_cost_by_idx.get(_idx, 0) + comp["per_unit"] * (comp.get("cost") or 0), 4)
                continue
            cons_qty = round(comp["per_unit"] * item.quantity, 4)
            if not cons_qty:
                continue
            await db.products.update_one(
                {"id": comp["product_id"]},
                {"$inc": {"quantity": -cons_qty}},
                session=_tx,
            )
            # p654/F1: دفتر حركات المخزون — استهلاك مكوّن وصفة
            from services.stock_ledger import record_movement as _rec_mv
            await _rec_mv(db, product_id=comp["product_id"], change=-cons_qty,
                          source="sale", reference_id=sale_id,
                          unit_cost=comp.get("cost"), session=_tx)
            consumption.append({"product_id": comp["product_id"], "quantity": cons_qty})
        if consumption:
            _consumption_by_idx[_idx] = consumption
    # p308: modifier options linked to stock products are consumed per dish unit
    # (merged into recipe_consumption so return/delete restore them automatically)
    _mod_cost_by_idx = {}  # p317: per-unit modifier ingredient cost -> COGS
    for _idx, item in enumerate(s.items):
        if not item.quantity:
            continue
        for _m in (getattr(item, "modifiers", None) or []):
            if not isinstance(_m, dict):
                continue
            _mp = _m.get("product_id")
            if not _mp:
                continue
            try:
                _mq = round(float(_m.get("qty") or 1) * item.quantity, 4)
            except (TypeError, ValueError):
                continue
            if not _mq:
                continue
            await db.products.update_one(
                {"id": _mp},
                {"$inc": {"quantity": -_mq}},
                session=_tx,
            )
            _consumption_by_idx.setdefault(_idx, []).append(
                {"product_id": _mp, "quantity": _mq}
            )
            # p317: the modifier's ingredient cost joins the line's COGS,
            # otherwise inventory value (380) drifts from quantities
            _mpd = await db.products.find_one({"id": _mp}, {"_id": 0, "purchase_price": 1, "avg_cost": 1, "use_average_price": 1})  # p650
            _mpc = _cost_basis(_mpd) if _mpd else 0  # p650/F3
            if _mpc:
                _per_unit = round(float(_m.get("qty") or 1) * float(_mpc), 4)
                _mod_cost_by_idx[_idx] = round(_mod_cost_by_idx.get(_idx, 0) + _per_unit, 4)

    enriched_items = []
    for _idx, item in enumerate(s.items):
        item_dict = item.model_dump()
        _rc = _recipe_map.get(item.product_id) if item.product_id else None
        if _rc:
            # p303: dish lines are costed by their recipe (authoritative)
            # p621: ناقص تكلفة المكوّنات المحذوفة «بدون» من هذا السطر
            item_dict["purchase_price"] = round(
                _rc["unit_cost"] - _removed_cost_by_idx.get(_idx, 0), 4)
            item_dict["recipe_id"] = _rc["recipe_id"]
        # p308: consumption record applies to modifier-only lines too (no recipe)
        _cons = _consumption_by_idx.get(_idx)
        if _cons:
            item_dict["recipe_consumption"] = _cons
        # p317: add modifier ingredient cost on top of recipe/product cost
        _mc = _mod_cost_by_idx.get(_idx)
        if _mc:
            _base = item_dict.get("purchase_price")
            if _base is None:
                _pd = await db.products.find_one({"id": item.product_id}, {"_id": 0, "purchase_price": 1, "avg_cost": 1, "use_average_price": 1})  # p650
                _base = _cost_basis(_pd) if _pd else 0  # p650/F3
            item_dict["purchase_price"] = round(float(_base) + _mc, 4)
        if "purchase_price" not in item_dict or item_dict.get("purchase_price") is None:
            product = await db.products.find_one({"id": item.product_id}, {"_id": 0, "purchase_price": 1, "avg_cost": 1, "use_average_price": 1})  # p650
            item_dict["purchase_price"] = _cost_basis(product) if product else 0  # p650/F3
        enriched_items.append(item_dict)

    # p190: COGS snapshot for the accounting event payload
    cogs = round(sum((it.get("purchase_price") or 0) * abs(it.get("quantity") or 0) for it in enriched_items), 2)

    installment_info = None
    if s.payment_type == "installment" and s.installment_plan:
        plan = s.installment_plan
        remaining_after_down = round(final_total - plan.down_payment, 2)
        interest_amount = round(remaining_after_down * plan.interest_rate / 100, 2)
        total_with_interest = round(remaining_after_down + interest_amount, 2)
        count = plan.installments_count
        # p494c: per-row principal/interest split — the LAST row absorbs the
        # rounding remainder so the rows sum EXACTLY to the declared totals
        # (uniform rounding drifted: 91.67 x 3 = 275.01 on a 275.00 plan, and
        # the customer mirror plus the AR account stayed permanently off by
        # the interest + drift because mirrors moved by the full amount).
        base_p = round(remaining_after_down / count, 2)
        base_i = round(interest_amount / count, 2)
        schedule = []
        for i in range(count):
            p_share = base_p if i < count - 1 else round(remaining_after_down - base_p * (count - 1), 2)
            i_share = base_i if i < count - 1 else round(interest_amount - base_i * (count - 1), 2)
            schedule.append({"amount": round(p_share + i_share, 2),
                             "principal_share": p_share, "interest_share": i_share})
        installment_info = {
            "down_payment": plan.down_payment,
            "installments_count": count,
            "interest_rate": plan.interest_rate,
            "interest_amount": interest_amount,
            "installment_amount": schedule[0]["amount"] if schedule else 0,
            "total_with_interest": total_with_interest,
            "frequency": plan.frequency,
            "first_due_date": plan.first_due_date,
            "schedule": schedule,
        }

    # p167: worker-linked cash box — a worker's cash sales land in HIS box
    resolved_cash_box = s.payment_method
    if s.payment_method == "cash" and s.paid_amount > 0:
        try:
            worker_box = await db.cash_boxes.find_one(
                {"assigned_user_id": user.get("id")}, {"_id": 0, "id": 1})
            if worker_box:
                resolved_cash_box = worker_box["id"]
        except Exception:
            resolved_cash_box = s.payment_method

    # p508: per-box payment plan. "mixed" sales split paid_amount across the
    # REAL cash/bank boxes via payment_details — the old code booked the whole
    # amount against a phantom box literally named "mixed" (the update matched
    # nothing and the transaction row referenced air, so mixed money vanished
    # from every ledger). Each plan entry carries the RESOLVED box so returns
    # and deletes reverse the money from the box that actually received it.
    _pay_plan = []  # [(box_id, amount, method_label)]
    if s.paid_amount > 0:
        if s.payment_method == "mixed":
            import math as _math
            _pd = s.payment_details or {}
            try:
                _cash_part = float(_pd.get("cash") or 0)
                _bank_part = float(_pd.get("bank") or 0)
            except (TypeError, ValueError):
                _cash_part = _bank_part = float("nan")
            if (not _math.isfinite(_cash_part) or not _math.isfinite(_bank_part)
                    or _cash_part < 0 or _bank_part < 0
                    or abs((_cash_part + _bank_part) - s.paid_amount) > 0.01):
                raise HTTPException(
                    status_code=400,
                    detail="تفاصيل الدفع المختلط يجب أن تطابق المبلغ المدفوع (cash + bank)")
            if _cash_part > 0:
                _pay_plan.append(("cash", _cash_part, "cash"))
            if _bank_part > 0:
                _pay_plan.append(("bank", _bank_part, "bank"))
        else:
            _pay_plan.append((resolved_cash_box, s.paid_amount, s.payment_method))

    # p310b: a client-supplied code that already exists (split-bill parts reuse
    # the prefetched code) is replaced by a fresh atomic one before insert
    if s.code:
        _dup = await db.sales.find_one({"code": s.code}, {"_id": 1}, session=_tx)
        if _dup:
            from services.code_generator import next_code as _next_code
            s.code = await _next_code(db, "sales", "BV", 4, True)

    sale_doc = {
        "id": sale_id, "invoice_number": invoice_number,
        "code": s.code or "",
        "client_ref": client_ref,
        "customer_id": s.customer_id, "customer_name": customer_name,
        "items": enriched_items,
        "subtotal": s.subtotal, "discount": s.discount,
        "delivery_fee": delivery_fee, "delivery": delivery_info,
        "total": final_total,
        "paid_amount": s.paid_amount, "debt_amount": debt_amount,
        "remaining": max(0, remaining),
        "payment_method": s.payment_method, "payment_type": s.payment_type,
        "cash_box_id": resolved_cash_box,
        # p503/M9: persist the warehouse tag so van day-close can book the
        # van's sales (the field used to be accepted by the schema then DROPPED)
        **({"warehouse_id": s.warehouse_id, "warehouse_name": _wh_name}
           if getattr(s, "warehouse_id", None) else {}),
        "payments": [{"amount": _amt, "method": _lbl, "cash_box_id": _bid, "at": now}
                     for _bid, _amt, _lbl in _pay_plan],  # p67/p508: resolved box per entry
        "installment_plan": installment_info,
        "status": status,
        "notes": s.notes or "", "created_at": now, "created_by": user["name"],
        # p494b: attribute the sale to its maker so the employee filter,
        # employee report and by_employee grouping are not dead weight
        "employee_id": user.get("id", ""), "employee_name": user.get("name", ""),
    }
    await db.sales.insert_one(sale_doc, session=_tx)

    if s.payment_type == "installment" and installment_info:
        first_due = datetime.strptime(installment_info["first_due_date"], "%Y-%m-%d")
        freq_days = 30 if installment_info["frequency"] == "monthly" else 7
        for i, row in enumerate(installment_info["schedule"]):
            due = (first_due + timedelta(days=freq_days * i)).strftime("%Y-%m-%d")
            await db.installment_payments.insert_one({
                "id": str(uuid.uuid4()),
                "sale_id": sale_id,
                "invoice_number": invoice_number,
                "customer_id": s.customer_id,
                "customer_name": customer_name,
                "installment_number": i + 1,
                "total_installments": installment_info["installments_count"],
                "amount": row["amount"],
                # p494c: mirrors move by principal_share; interest_share is
                # revenue, booked on its own account at pay time
                "principal_share": row["principal_share"],
                "interest_share": row["interest_share"],
                "due_date": due,
                "status": "pending",
                "paid_date": None,
                "paid_by": None,
                "created_at": now,
            }, session=_tx)

    for item in s.items:
        product = await db.products.find_one({"id": item.product_id}, session=_tx)
        if product:
            threshold = product.get("low_stock_threshold", 10)
            if product.get("quantity", 0) < threshold:
                # p606: التنبيه ثانوي ولا يجوز أن يُسقط البيع — فحص الوجود أولًا
                # (مسارا الإنشاء: product_id هنا، reference_id في smart_notifications)
                _nl_exists = await db.notifications.find_one(
                    {"type": "low_stock", "read": False,
                     "$or": [{"product_id": item.product_id}, {"reference_id": item.product_id}]},
                    {"_id": 1}, session=_tx)
                if not _nl_exists:
                    await db.notifications.insert_one({
                        "id": str(uuid.uuid4()), "type": "low_stock",
                        "reference_id": item.product_id,
                        "message_en": f"Low stock alert: '{product.get('name_en')}' ({product.get('quantity')} remaining)",
                        "message_ar": f"تنبيه مخزون: '{product.get('name_ar')}' ({product.get('quantity')} متبقي)",
                        "product_id": item.product_id, "read": False, "created_at": now
                    }, session=_tx)

    if s.customer_id:
        await db.customers.update_one(
            {"id": s.customer_id},
            {"$inc": {"total_purchases": final_total, "balance": debt_amount, "total_debt": debt_amount}},
            session=_tx,
        )

    for _bid, _amt, _lbl in _pay_plan:  # p508: book each box its real share
        await db.cash_boxes.update_one({"id": _bid}, {"$inc": {"balance": _amt}, "$set": {"updated_at": now}}, session=_tx)
        await db.transactions.insert_one({
            "id": str(uuid.uuid4()), "cash_box_id": _bid,
            "type": "income", "amount": _amt,
            "description": f"مبيعات - فاتورة {invoice_number}",
            "reference_type": "sale", "reference_id": sale_id,
            "created_at": now, "created_by": user["name"]
        }, session=_tx)

    sale_doc.pop("_id", None)

    # p189: transactional outbox — the event commits atomically with the sale;
    # the relay publishes it to the Redis bus asynchronously (at-least-once,
    # consumers are idempotent via processed_events).
    from services.outbox import outbox_write
    from config.database import main_db as _main_db
    await outbox_write(
        _main_db,
        "sale.completed",
        {
            "sale_id": sale_id,
            "invoice_number": invoice_number,
            "total": final_total,
            "paid_amount": s.paid_amount,
            "remaining": max(0, remaining),
            "cash_box_id": resolved_cash_box,
            "cogs": cogs,
            "customer_id": s.customer_id,
            "items": [{"product_id": it.product_id, "quantity": it.quantity, "price": it.unit_price} for it in s.items],
            "channel": "pos",
        },
        tenant_id=user.get("tenant_id") or "platform",
        source="sales_service",
        session=_tx,
    )

    # p273: bust dashboard caches so stats stay fresh after a new sale
    try:
        from services.cache_service import cache as _cache
        _tid = user.get("tenant_id") or "main"
        for _p in ("dashboard", "sales", "profit"):
            _cache.delete(f"stats:{_p}:{_tid}")
        _cache.delete_pattern(f"stats:dailyfull:{_tid}:*")
    except Exception:
        pass

    return sale_doc


async def delete_sale_op(db, sale_id: str, reason: str, user: dict) -> None:
    """p189: ACID wrapper — full reversal commits atomically in one transaction.
    p494: retry on TransientTransactionError so a racing delete settles as a
    clean 404 instead of a bare 500."""
    import asyncio
    from config.database import client
    from pymongo.errors import PyMongoError
    for _attempt in range(5):
        try:
            async with await client.start_session() as _tx_session:
                async with _tx_session.start_transaction():
                    await _delete_sale_impl(db, sale_id, reason, user, _tx_session)
            # p548: same bust after a committed delete
            try:
                from services.cache_service import cache as _cache
                _tid = user.get("tenant_id") or "main"
                for _p in ("dashboard", "sales", "profit"):
                    _cache.delete(f"stats:{_p}:{_tid}")
                _cache.delete_pattern(f"stats:dailyfull:{_tid}:*")
            except Exception:
                pass
            return
        except PyMongoError as exc:
            if _attempt == 4 or not exc.has_error_label("TransientTransactionError"):
                raise
            # A competing delete may already have committed — re-read and
            # report the same clean 404 instead of retrying the reversal
            existing = await db.sales.find_one({"id": sale_id}, {"_id": 0, "id": 1})
            if not existing:
                raise HTTPException(status_code=404, detail="Sale not found")
            await asyncio.sleep(0.02 * (2 ** _attempt))


async def _delete_sale_impl(db, sale_id: str, reason: str, user: dict, _tx) -> None:
    """Delete a sale: restore stock, revert customer stats, reverse cash, audit-log."""
    sale = await db.sales.find_one({"id": sale_id})
    if not sale:
        raise HTTPException(status_code=404, detail="Sale not found")
    if not reason:
        raise HTTPException(status_code=400, detail="يجب إدخال سبب الحذف")
    # P569-001: a RETURNED sale has already reversed every effect once
    # (stock restored, boxes drained, mirrors decremented). Deleting it used
    # to reverse all of that a SECOND time and then erase the document —
    # phantom stock, double cash drain, negative customer mirrors, and only
    # the audit snapshot remembered. Refuse; the return IS the reversal.
    if sale.get("status") == "returned":
        raise HTTPException(
            status_code=409,
            detail="الفاتورة مُرجعة مسبقاً وأُعيدت آثارها كاملة — لا تُحذف")
    _sale_stored_fields_guard(sale)  # P609-001: fail closed before any reversal
    # P577-003: an installment sale with OPEN installments must not be
    # deleted — the orphaned rows stayed payable, crediting real cash boxes
    # against a vanished invoice (proven: orphan pay 200, box +100)
    _open_inst = await db.installment_payments.count_documents(
        {"sale_id": sale_id, "status": {"$ne": "paid"}}, session=_tx)
    if _open_inst:
        raise HTTPException(
            status_code=409,
            detail="فاتورة تقسيط بأقساط غير مسددة — سوّ الأقساط أو أرجع الفاتورة أولاً")
    now = datetime.now(timezone.utc).isoformat()
    from services.stock_ledger import record_movement as _rec_mv  # p654/F1
    for item in sale.get("items", []):
        # p508: non-stockable lines were never claimed at sale time — the old
        # unconditional restore INFLATED their stock on every delete
        if item.get("product_id"):
            _pd = await db.products.find_one({"id": item["product_id"]},
                                             {"_id": 0, "id": 1, "is_non_stockable": 1}, session=_tx)
            if _pd and not _pd.get("is_non_stockable"):
                await db.products.update_one({"id": item["product_id"]}, {"$inc": {"quantity": item["quantity"]}}, session=_tx)
                # p654/F1: دفتر حركات — استرجاع منتج عند حذف الفاتورة
                await _rec_mv(db, product_id=item["product_id"],
                              change=item["quantity"], source="return",
                              reference_id=sale_id, note="حذف فاتورة", session=_tx)
        for _cons in (item.get("recipe_consumption") or []):  # p303: restore consumed ingredients
            if _cons.get("product_id") and _cons.get("quantity"):
                await db.products.update_one({"id": _cons["product_id"]}, {"$inc": {"quantity": _cons["quantity"]}}, session=_tx)
                # p654/F1: دفتر حركات — استرجاع مكوّن عند حذف الفاتورة
                await _rec_mv(db, product_id=_cons["product_id"],
                              change=_cons["quantity"], source="return",
                              reference_id=sale_id, note="حذف فاتورة", session=_tx)
        _v = item.get("variant") or {}  # p184
        if _v.get("color") or _v.get("size"):
            await db.products.update_one(
                {"id": item["product_id"], "variants": {"$elemMatch": {"color": _v.get("color") or "", "size": _v.get("size") or ""}}},
                {"$inc": {"variants.$.quantity": item["quantity"]}},
                session=_tx,
            )
        _sn = (item.get("serial_number") or "").strip()  # p187: serial back in stock
        if _sn:
            await db.product_serials.update_many(
                {"serial": _sn, "sale_id": sale_id},
                {"$set": {"status": "in_stock", "sale_id": None, "sold_at": None, "updated_at": now}},
                session=_tx,
            )
    if sale.get("customer_id"):
        await db.customers.update_one(
            {"id": sale["customer_id"]},
            {"$inc": {"total_purchases": -sale.get("total", 0), "balance": -sale.get("remaining", 0), "total_debt": -sale.get("remaining", 0)}},
            session=_tx,
        )
    payments_log = sale.get("payments") or []
    if payments_log:
        # p67: reverse each payment from the box it actually entered
        for pay in payments_log:
            m = pay.get("cash_box_id") or pay.get("method")  # p508: the box that actually received the money
            if pay.get("amount", 0) > 0 and m:  # p68
                await db.cash_boxes.update_one({"id": m}, {"$inc": {"balance": -pay["amount"]}, "$set": {"updated_at": now}}, session=_tx)
                await db.transactions.insert_one({
                    "id": str(uuid.uuid4()), "cash_box_id": m,
                    "type": "expense", "amount": pay["amount"],
                    "description": f"حذف مبيعات - فاتورة {sale.get('invoice_number', '')}",
                    "reference_type": "sale_delete", "reference_id": sale_id,
                    "created_at": now, "created_by": user.get("name", "")
                }, session=_tx)
    elif sale.get("paid_amount", 0) > 0:
        cash_box_id = sale.get("cash_box_id") or sale.get("payment_method")
        if cash_box_id:
            await db.cash_boxes.update_one(
                {"id": cash_box_id},
                {"$inc": {"balance": -sale["paid_amount"]}, "$set": {"updated_at": now}},
                session=_tx,
            )
            await db.transactions.insert_one({
                "id": str(uuid.uuid4()), "cash_box_id": cash_box_id,
                "type": "expense", "amount": sale["paid_amount"],
                "description": f"حذف مبيعات - فاتورة {sale.get('invoice_number', '')}",
                "reference_type": "sale_delete", "reference_id": sale_id,
                "created_at": now, "created_by": user.get("name", "")
            }, session=_tx)
    await db.audit_log.insert_one({
        "id": str(uuid.uuid4()), "action": "delete_sale",
        "entity_type": "sale", "entity_id": sale_id,
        "entity_ref": sale.get("invoice_number", ""),
        "reason": reason, "performed_by": user.get("name", ""),
        "performed_by_id": user.get("id", ""),
        "sale_total": sale.get("total", 0),
        "snapshot": {k: v for k, v in sale.items() if k != "_id"},
        "created_at": now
    }, session=_tx)
    await db.sales.delete_one({"id": sale_id}, session=_tx)

    # p189: outbox event (same transaction)
    from services.outbox import outbox_write
    from config.database import main_db as _main_db
    await outbox_write(
        _main_db, "sale.deleted",
        {
            "sale_id": sale_id, "invoice_number": sale.get("invoice_number", ""), "total": sale.get("total", 0),
            "reason": reason,
            "paid_amount": sale.get("paid_amount", 0),
            "cash_box_id": sale.get("cash_box_id") or sale.get("payment_method"),
            "remaining": sale.get("remaining", 0),
            "cogs": round(sum((it.get("purchase_price") or 0) * abs(it.get("quantity") or 0) for it in sale.get("items", [])), 2),
        },
        tenant_id=user.get("tenant_id") or "platform",
        source="sales_service", session=_tx,
    )


async def return_sale_op(db, sale_id: str, user: dict, reason: str = "") -> None:
    """ACID, idempotent return; a concurrent retry re-reads the claimed state."""
    import asyncio
    from config.database import client
    from pymongo.errors import PyMongoError
    for _attempt in range(5):
        try:
            async with await client.start_session() as _tx_session:
                async with _tx_session.start_transaction():
                    await _return_sale_impl(db, sale_id, user, _tx_session, reason)
            # p548: a return moves every report number (past-day daily-full
            # caches for 3600s) — bust after commit like the create path does
            try:
                from services.cache_service import cache as _cache
                _tid = user.get("tenant_id") or "main"
                for _p in ("dashboard", "sales", "profit"):
                    _cache.delete(f"stats:{_p}:{_tid}")
                _cache.delete_pattern(f"stats:dailyfull:{_tid}:*")
            except Exception:
                pass
            return
        except PyMongoError as exc:
            if _attempt == 4 or not exc.has_error_label("TransientTransactionError"):
                raise
            # A competing request may already have committed the return. Do
            # not retry its stock/cash effects; report the same idempotent 409
            # as a sequential second return. Otherwise back off before retry.
            existing = await db.sales.find_one({"id": sale_id}, {"_id": 0, "status": 1})
            if existing and existing.get("status") == "returned":
                raise HTTPException(status_code=409, detail="Sale already returned")
            await asyncio.sleep(0.02 * (2 ** _attempt))


async def _return_sale_impl(db, sale_id: str, user: dict, _tx, reason: str = "") -> None:
    """Return a sale: restore stock, revert customer stats, reverse cash."""
    now = datetime.now(timezone.utc).isoformat()
    # Claim the return atomically before reversing anything. The transaction
    # rolls this status back if any later effect fails; an already returned
    # sale can never restore stock, customer mirrors or cash a second time.
    sale = await db.sales.find_one_and_update(
        {"id": sale_id, "status": {"$ne": "returned"}},
        # p494b: stamp returned_at (+ optional reason) so returns-report date
        # filters and by_reason grouping stop being dead
        {"$set": {"status": "returned", "updated_at": now, "returned_at": now,
                  "return_reason": (reason or "").strip()}},
        session=_tx,
    )
    if sale is None:
        existing = await db.sales.find_one({"id": sale_id}, {"_id": 0, "status": 1}, session=_tx)
        if existing:
            raise HTTPException(status_code=409, detail="Sale already returned")
        raise HTTPException(status_code=404, detail="Sale not found")

    # P609-001: poisoned stored fields abort the transaction — the claim
    # above rolls back with it, so the sale stays exactly as it was
    _sale_stored_fields_guard(sale)

    # p503/M9: the return re-credits the ORIGINAL location for warehouse-tagged
    # sales (mirror of the create-side location deduction).
    _ret_wh = sale.get("warehouse_id")
    for item in sale["items"]:
        # p508: skip the quantity restore for non-stockable lines (never claimed)
        if item.get("product_id"):
            _pd = await db.products.find_one({"id": item["product_id"]},
                                             {"_id": 0, "id": 1, "is_non_stockable": 1}, session=_tx)
            if _pd and not _pd.get("is_non_stockable"):
                await db.products.update_one({"id": item["product_id"]}, {"$inc": {"quantity": item["quantity"]}}, session=_tx)
                # p654/F1: دفتر حركات — استرجاع منتج عند الإرجاع
                from services.stock_ledger import record_movement as _rec_mv
                await _rec_mv(db, product_id=item["product_id"],
                              change=item["quantity"], source="return",
                              reference_id=sale_id, note="إرجاع فاتورة", session=_tx)
        if _ret_wh and item.get("product_id") and item.get("quantity"):
            _p = await db.products.find_one({"id": item["product_id"]},
                                            {"_id": 0, "is_non_stockable": 1}, session=_tx)
            if _p and not _p.get("is_non_stockable"):
                from services.warehouse_stock import adjust_warehouse_stock
                await adjust_warehouse_stock(
                    db, item["product_id"], _ret_wh, item["quantity"],
                    product_quantity_before=0, session=_tx,
                    initialize_from_product=False, allow_negative=True)
        for _cons in (item.get("recipe_consumption") or []):  # p303: restore consumed ingredients
            if _cons.get("product_id") and _cons.get("quantity"):
                await db.products.update_one({"id": _cons["product_id"]}, {"$inc": {"quantity": _cons["quantity"]}}, session=_tx)
                # p654/F1: دفتر حركات — استرجاع مكوّن عند الإرجاع
                from services.stock_ledger import record_movement as _rec_mv
                await _rec_mv(db, product_id=_cons["product_id"],
                              change=_cons["quantity"], source="return",
                              reference_id=sale_id, note="إرجاع فاتورة", session=_tx)
        _v = item.get("variant") or {}  # p184
        if _v.get("color") or _v.get("size"):
            await db.products.update_one(
                {"id": item["product_id"], "variants": {"$elemMatch": {"color": _v.get("color") or "", "size": _v.get("size") or ""}}},
                {"$inc": {"variants.$.quantity": item["quantity"]}},
                session=_tx,
            )
        _sn = (item.get("serial_number") or "").strip()  # p187: serial back in stock
        if _sn:
            await db.product_serials.update_many(
                {"serial": _sn, "sale_id": sale_id},
                {"$set": {"status": "in_stock", "sale_id": None, "sold_at": None, "updated_at": now}},
                session=_tx,
            )

    if sale.get("customer_id"):
        await db.customers.update_one(
            {"id": sale["customer_id"]},
            {"$inc": {"total_purchases": -sale["total"], "balance": -sale.get("remaining", 0), "total_debt": -sale.get("remaining", 0)}},
            session=_tx,
        )

    # p508: reverse each payment from the box that ACTUALLY received it
    # (worker-box resolution / mixed split) — the old code drained the box
    # named by payment_method, which for worker sales was never credited.
    _ret_payments = [p for p in (sale.get("payments") or []) if p.get("amount", 0) > 0]
    if not _ret_payments and sale.get("paid_amount", 0) > 0:
        _ret_payments = [{"amount": sale["paid_amount"],
                          "cash_box_id": sale.get("cash_box_id") or sale.get("payment_method")}]
    for _pay in _ret_payments:
        _box = _pay.get("cash_box_id") or _pay.get("method")
        if not _box:
            continue
        await db.cash_boxes.update_one(
            {"id": _box},
            {"$inc": {"balance": -_pay["amount"]}, "$set": {"updated_at": now}},
            session=_tx,
        )
        await db.transactions.insert_one({
            "id": str(uuid.uuid4()), "cash_box_id": _box,
            "type": "expense", "amount": _pay["amount"],
            "description": f"إرجاع مبيعات - فاتورة {sale['invoice_number']}",
            "reference_type": "return", "reference_id": sale_id,
            "created_at": now, "created_by": user["name"]
        }, session=_tx)

    # p189: outbox event (same transaction)
    from services.outbox import outbox_write
    from config.database import main_db as _main_db
    await outbox_write(
        _main_db, "sale.refunded",
        {
            "sale_id": sale_id, "invoice_number": sale.get("invoice_number", ""), "total": sale.get("total", 0),
            "paid_amount": sale.get("paid_amount", 0),
            "cash_box_id": sale.get("cash_box_id") or sale.get("payment_method"),
            "remaining": sale.get("remaining", 0),
            "cogs": round(sum((it.get("purchase_price") or 0) * abs(it.get("quantity") or 0) for it in sale.get("items", [])), 2),
        },
        tenant_id=user.get("tenant_id") or "platform",
        source="sales_service", session=_tx,
    )
