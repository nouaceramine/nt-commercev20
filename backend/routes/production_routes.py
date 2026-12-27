# p188: Bill of Materials — production recipes & manufacturing runs
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from typing import Optional, List
from datetime import datetime, timezone, timedelta
from pymongo.errors import PyMongoError, DuplicateKeyError
import math
import uuid

from utils.money import finite_or_zero as _fz, sanitize_finite_tree as _sft


class Component(BaseModel):
    product_id: str
    # p558: finite+positive — NaN slipped past every `<= 0` comparison guard
    # (nan <= 0 is False) and a negative component made a run INFLATE stock.
    quantity: float = Field(gt=0, le=1e12, allow_inf_nan=False)  # per one output batch


class RecipeCreate(BaseModel):
    product_id: str  # output product
    name: str
    output_qty: float = Field(default=1, gt=0, le=1e12, allow_inf_nan=False)
    components: List[Component]


class RecipeUpdate(BaseModel):
    name: Optional[str] = None
    output_qty: Optional[float] = Field(default=None, gt=0, le=1e12,
                                        allow_inf_nan=False)
    components: Optional[List[Component]] = None


class RunCreate(BaseModel):
    recipe_id: str
    batches: float = Field(default=1, gt=0, le=1e12, allow_inf_nan=False)


class WasteCreate(BaseModel):
    product_id: str
    quantity: float = Field(gt=0, le=1e12, allow_inf_nan=False)
    reason: Optional[str] = ""


class StaffMealCreate(BaseModel):
    """p651/F7 + p668: وجبة موظف — تُستهلك بلا إيراد وتُخصم من رصيد العامل."""
    product_id: str
    quantity: float = Field(gt=0, le=1e12, allow_inf_nan=False)
    worker_id: Optional[str] = ""
    employee_name: Optional[str] = ""
    note: Optional[str] = ""


def _meal_deduction_amount(unit_price, quantity) -> float:
    """مبلغ خصم الوجبة من الراتب — سعر بيع الوحدة × الكمية، بحدود مالية آمنة."""
    try:
        amount = float(unit_price) * float(quantity)
    except (TypeError, ValueError):
        raise ValueError("مبلغ خصم وجبة الموظف غير صالح")
    if not math.isfinite(amount) or amount <= 0 or amount > 1e12:
        raise ValueError("مبلغ خصم وجبة الموظف غير صالح")
    return round(amount, 2)


# p651/F7: منطق نقي — استهلاك مكوّنات وجبة الموظف (قابل للاختبار)
def _staff_meal_consumption(components: list, output_qty: float, qty: float):
    """components: [{product_id, quantity, unit_cost}] per output batch.
    يرجع (consumption, unit_cost): consumption=[{product_id, quantity, cost}]"""
    out_qty = output_qty or 1
    consumption = []
    per_unit_total = 0.0
    for c in components:
        per_unit = (c.get("quantity") or 0) / out_qty
        cost = c.get("unit_cost") or 0
        cons_qty = round(per_unit * qty, 4)
        if cons_qty:
            consumption.append({"product_id": c["product_id"],
                                "quantity": cons_qty, "cost": cost})
        per_unit_total += per_unit * cost
    return consumption, round(per_unit_total, 2)


def _now():
    return datetime.now(timezone.utc)


def _stored_finite_or_409(value, label="قيمة"):
    """P595: legacy-poisoned stored costs/stock fail CLOSED on production
    writes. Read surfaces use _fz instead (display 0, keep the surface alive)."""
    if (not isinstance(value, (int, float)) or isinstance(value, bool)
            or not math.isfinite(float(value))):
        raise HTTPException(
            status_code=409,
            detail=label + " المخزنة تالفة موروثة — راجع الدعم لإصلاح البيانات")
    return float(value)


def create_production_routes(db, get_current_user, get_tenant_admin) -> dict:
    router = APIRouter(prefix="/production", tags=["production"])

    def _recipes():
        # resolve per-call: _TenantDBProxy routes via ContextVar
        return db.recipes

    def _orders():
        return db.production_orders

    def _out(d):
        d = dict(d)
        d.pop("_id", None)
        return d

    async def _product(pid):
        return await db.products.find_one({"id": pid}, {"_id": 0, "name_ar": 1, "name_en": 1, "quantity": 1, "purchase_price": 1, "retail_price": 1, "is_non_stockable": 1})

    async def _validate_recipe(product_id: str, components: List[Component], output_qty: float):
        out_p = await _product(product_id)
        if not out_p:
            raise HTTPException(status_code=404, detail="المنتج النهائي غير موجود")
        if not components:
            raise HTTPException(status_code=400, detail="الوصفة تحتاج مكوّناً واحداً على الأقل")
        if not math.isfinite(output_qty) or output_qty <= 0:
            raise HTTPException(status_code=422, detail="كمية الإنتاج يجب أن تكون رقمًا منتهيًا موجبًا")
        seen = set()
        enriched = []
        for c in components:
            if c.product_id == product_id:
                raise HTTPException(status_code=400, detail="المنتج لا يمكن أن يكون مكوّناً لنفسه")
            if c.product_id in seen:
                raise HTTPException(status_code=400, detail="مكوّن مكرر في الوصفة")
            seen.add(c.product_id)
            if not math.isfinite(c.quantity) or c.quantity <= 0:
                raise HTTPException(status_code=422, detail="كمية المكوّن يجب أن تكون رقمًا منتهيًا موجبًا")
            cp = await _product(c.product_id)
            if not cp:
                raise HTTPException(status_code=404, detail=f"مكوّن غير موجود: {c.product_id}")
            enriched.append({
                "product_id": c.product_id,
                "product_name": cp.get("name_ar") or cp.get("name_en"),
                "quantity": c.quantity,
                # P595: a legacy NaN purchase_price used to be STORED on the
                # new recipe, then the response crashed (write-then-500).
                "unit_cost": _stored_finite_or_409(cp.get("purchase_price", 0), "تكلفة المكوّن"),
            })
        unit_cost = sum(c["quantity"] * c["unit_cost"] for c in enriched) / output_qty
        # P604: fail closed on a SATURATED result — a finite-huge legacy cost
        # (1e308 passes the per-cost wall) overflows the sum to inf and the
        # recipe COMMITTED unit_cost=inf (write-then-500).
        if not math.isfinite(unit_cost):
            raise HTTPException(status_code=409,
                                detail="تكلفة الوصفة تجاوزت النطاق المنتهي — راجع أسعار المكوّنات")
        return enriched, round(unit_cost, 2)

    # ---------- Recipes ----------
    @router.get("/recipes")
    async def list_recipes(user: dict = Depends(get_current_user)):
        cursor = _recipes().find({}).sort("created_at", -1).limit(5000)  # p646-002
        out = []
        async for r in cursor:
            r = _out(r)
            p = await _product(r["product_id"])
            r["product_name"] = (p.get("name_ar") or p.get("name_en")) if p else None
            r["output_stock"] = _fz(p.get("quantity")) if p else None
            # p304: live food cost & margin from CURRENT component purchase prices
            # (purchases keep product.purchase_price fresh; stored unit_cost is
            # only a fallback when a component product was deleted)
            live = 0.0
            for c in (r.get("components") or []):
                cp = await _product(c.get("product_id"))
                cc = _fz(cp.get("purchase_price")) if cp else 0
                # p622: سعر شراء 0 = غير مُدخل → نرجع لتكلفة المكوّن المسجلة في الوصفة
                # (نفس منطق sales_service — وإلا بقيت التكلفة الحية 0 رغم الإصلاح)
                if not cc:
                    cc = _fz(c.get("unit_cost"))
                live += _fz(c.get("quantity")) * cc
            live_unit = round(live / (_fz(r.get("output_qty")) or 1), 2)
            r["live_unit_cost"] = live_unit
            price = _fz(p.get("retail_price")) if p else 0
            r["dish_price"] = price
            r["margin"] = round(price - live_unit, 2)
            r["margin_pct"] = round((price - live_unit) / price * 100, 1) if price > 0 else None
            r["food_cost_pct"] = round(live_unit / price * 100, 1) if price > 0 else None
            out.append(_sft(r))
        return out

    @router.post("/recipes")
    async def create_recipe(data: RecipeCreate, admin: dict = Depends(get_tenant_admin)):
        name = data.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="اسم الوصفة مطلوب")
        if await _recipes().find_one({"product_id": data.product_id}):
            raise HTTPException(status_code=409, detail="لهذا المنتج وصفة موجودة — عدّلها")
        components, unit_cost = await _validate_recipe(data.product_id, data.components, data.output_qty)
        doc = {
            # p492: deterministic _id — one recipe per product is enforced by
            # Mongo itself, so concurrent creates can no longer both succeed.
            "_id": f"rcp_{data.product_id}",
            "id": f"rcp_{uuid.uuid4().hex[:12]}",
            "product_id": data.product_id,
            "name": name,
            "output_qty": data.output_qty,
            "components": components,
            "unit_cost": unit_cost,
            "created_at": _now(),
            "updated_at": _now(),
        }
        try:
            await _recipes().insert_one(doc)
        except DuplicateKeyError:
            raise HTTPException(status_code=409, detail="لهذا المنتج وصفة موجودة — عدّلها")
        return _out(doc)

    @router.put("/recipes/{recipe_id}")
    async def update_recipe(recipe_id: str, data: RecipeUpdate, admin: dict = Depends(get_tenant_admin)):
        r = await _recipes().find_one({"id": recipe_id})
        if not r:
            raise HTTPException(status_code=404, detail="الوصفة غير موجودة")
        output_qty = data.output_qty if data.output_qty is not None else r["output_qty"]
        comps = data.components if data.components is not None else [
            Component(product_id=c["product_id"], quantity=c["quantity"]) for c in r["components"]
        ]
        name = data.name.strip() if data.name is not None else r["name"]
        if not name:
            raise HTTPException(status_code=400, detail="اسم الوصفة مطلوب")
        components, unit_cost = await _validate_recipe(r["product_id"], comps, output_qty)
        await _recipes().update_one({"id": recipe_id}, {"$set": {
            "name": name, "output_qty": output_qty, "components": components,
            "unit_cost": unit_cost, "updated_at": _now(),
        }})
        return _out(await _recipes().find_one({"id": recipe_id}))

    @router.delete("/recipes/{recipe_id}")
    async def delete_recipe(recipe_id: str, admin: dict = Depends(get_tenant_admin)):
        if not await _recipes().find_one({"id": recipe_id}):
            raise HTTPException(status_code=404, detail="الوصفة غير موجودة")
        if await _orders().count_documents({"recipe_id": recipe_id}):
            raise HTTPException(status_code=400, detail="للوصفة أوامر إنتاج — لا يمكن حذفها")
        await _recipes().delete_one({"id": recipe_id})
        return {"ok": True}

    @router.get("/recipes/{recipe_id}/max-batches")
    async def max_batches(recipe_id: str, user: dict = Depends(get_current_user)):
        r = await _recipes().find_one({"id": recipe_id})
        if not r:
            raise HTTPException(status_code=404, detail="الوصفة غير موجودة")
        limits = []
        for c in r["components"]:
            cp = await _product(c["product_id"])
            stock = _fz(cp.get("quantity")) if cp else 0.0
            needed = _fz(c.get("quantity"))
            limits.append({
                "product_id": c["product_id"], "product_name": c["product_name"],
                "needed_per_batch": needed, "stock": stock,
                "max_batches": math.floor(stock / needed) if needed > 0 else 0,
            })
        return {"max_batches": min(x["max_batches"] for x in limits), "components": limits}

    # ---------- Production runs ----------
    @router.get("/orders")
    async def list_orders(user: dict = Depends(get_current_user)):
        cursor = _orders().find({}).sort("created_at", -1).limit(5000)  # p646-002
        return [_sft(_out(o)) async for o in cursor]

    @router.post("/run")
    async def run_production(data: RunCreate, admin: dict = Depends(get_tenant_admin)):  # p646-006
        r = await _recipes().find_one({"id": data.recipe_id})
        if not r:
            raise HTTPException(status_code=404, detail="الوصفة غير موجودة")
        if data.batches <= 0:
            raise HTTPException(status_code=400, detail="عدد الدفعات يجب أن يكون موجباً")
        out_p = await _product(r["product_id"])
        if not out_p:
            raise HTTPException(status_code=404, detail="المنتج النهائي غير موجود")

        # snapshot component costs/stock before the transaction
        comp_snap = []
        for c in r["components"]:
            cp = await _product(c["product_id"])
            # P595: cost and stock are STORED legacy data. Validate before
            # opening the transaction — a NaN cost used to move stock, write
            # a NaN order/output price, then crash AFTER commit.
            cost = (_stored_finite_or_409(cp.get("purchase_price", 0), "تكلفة المكوّن")
                    if cp else _stored_finite_or_409(c.get("unit_cost", 0), "تكلفة المكوّن"))
            stock = (_stored_finite_or_409(cp.get("quantity", 0), "مخزون المكوّن")
                     if cp else 0.0)
            comp_snap.append({**c, "unit_cost": cost,
                              "consumed": c["quantity"] * data.batches,
                              "is_non_stockable": bool(cp and cp.get("is_non_stockable")),
                              "stock": stock})
        output_qty = r["output_qty"] * data.batches
        # p558: runtime wall — recipes written before the schema walls (or
        # seeded directly) could carry negative/NaN components; a run must
        # refuse them instead of inflating or poisoning stock.
        if not (math.isfinite(output_qty) and output_qty > 0):
            raise HTTPException(status_code=422, detail="كمية إنتاج الوصفة غير صالحة")
        # P604: output ceiling before $inc (P603 lesson 4) — batches x
        # output_qty reached 1e15 finite and was committed into the output
        # product's stock with no wall.
        if output_qty > 1e12:
            raise HTTPException(status_code=422, detail="كمية الإنتاج تتجاوز السقف المسموح")
        for c in comp_snap:
            if not (math.isfinite(c["consumed"]) and c["consumed"] > 0):
                raise HTTPException(
                    status_code=422,
                    detail=f"كمية مكوّن غير صالحة في الوصفة: {c.get('product_name') or c['product_id']}")
        total_cost = sum(c["unit_cost"] * c["consumed"] for c in comp_snap)
        if not math.isfinite(total_cost):
            raise HTTPException(status_code=409, detail="تكلفة الإنتاج تجاوزت النطاق المنتهي")
        unit_cost = round(total_cost / output_qty, 2) if output_qty else 0
        _stored_finite_or_409(out_p.get("quantity", 0), "مخزون المنتج النهائي")

        # p492: unique order codes via the atomic counters collection
        # (count-then-insert raced into duplicate PRD codes under concurrency)
        from config.database import client as _client
        from pymongo import ReturnDocument
        day = _now().strftime("%Y%m%d")
        cnt = await db.counters.find_one_and_update(
            {"_id": f"PRD_{day}"}, {"$inc": {"seq": 1}},
            upsert=True, return_document=ReturnDocument.AFTER)
        doc = {
            "id": f"prd_{uuid.uuid4().hex[:12]}",
            "code": f"PRD-{day}-{cnt['seq']:04d}",
            "recipe_id": r["id"],
            "recipe_name": r["name"],
            "product_id": r["product_id"],
            "product_name": out_p.get("name_ar") or out_p.get("name_en"),
            "batches": data.batches,
            "output_qty": output_qty,
            "components": [{k: v for k, v in c.items()
                            if k not in ("is_non_stockable", "stock")}
                           for c in comp_snap],
            "total_cost": round(total_cost, 2),
            "unit_cost": unit_cost,
            "created_by": admin.get("name") or admin.get("username"),  # p646-006
            "created_at": _now(),
        }
        # p492: the whole run (component claims + output + order + recipe cost)
        # in ONE transaction — a mid-run failure no longer leaves stock moved
        # without a record, and the atomic $gte claims still prevent oversell.
        for _attempt in range(5):
            try:
                async with await _client.start_session() as _tx:
                    async with _tx.start_transaction():
                        # p558: mirror every stock move into the main location
                        # row so sum(warehouse_stock) == products.quantity.
                        from services.warehouse_stock import adjust_warehouse_stock
                        _main = await db.warehouses.find_one(
                            {"is_main": True}, {"_id": 0, "id": 1}, session=_tx)
                        for c in comp_snap:
                            if c["is_non_stockable"]:
                                continue
                            res = await db.products.find_one_and_update(
                                {"id": c["product_id"],
                                 "quantity": {"$gte": c["consumed"]}},
                                {"$inc": {"quantity": -c["consumed"]}},
                                session=_tx)
                            if res is None:
                                raise HTTPException(
                                    status_code=400,
                                    detail=f"مخزون غير كافٍ للمكوّن '{c['product_name']}': "
                                           f"المتاح {c['stock']} والمطلوب {c['consumed']}")
                            if _main:
                                await adjust_warehouse_stock(
                                    db, c["product_id"], _main["id"], -c["consumed"],
                                    product_quantity_before=c["stock"],
                                    session=_tx, initialize_from_product=True,
                                    allow_negative=True)
                        await db.products.update_one(
                            {"id": r["product_id"]},
                            {"$inc": {"quantity": output_qty},
                             "$set": {"purchase_price": unit_cost}},
                            session=_tx)
                        if _main and not out_p.get("is_non_stockable"):
                            await adjust_warehouse_stock(
                                db, r["product_id"], _main["id"], output_qty,
                                product_quantity_before=_stored_finite_or_409(out_p.get("quantity", 0), "مخزون المنتج النهائي"),
                                session=_tx, initialize_from_product=True,
                                allow_negative=True)
                        await _orders().insert_one(dict(doc), session=_tx)
                        await _recipes().update_one(
                            {"id": r["id"]},
                            {"$set": {"unit_cost": unit_cost, "updated_at": _now()}},
                            session=_tx)
                break
            except HTTPException:
                raise
            except PyMongoError:
                if _attempt == 4:
                    raise HTTPException(status_code=500, detail="خطأ في قاعدة البيانات")
                continue
        return _out(doc)

    # ---------- p305: waste log + food cost report ----------
    @router.post("/waste")
    async def add_waste(data: WasteCreate, admin: dict = Depends(get_tenant_admin)):
        """Record ingredient waste/spoilage: deduct stock, log cost, post JE
        (Dr 610 مصاريف / Cr 380 مخزون — idempotent via auto_entry_unique)."""
        if data.quantity <= 0:
            raise HTTPException(status_code=400, detail="الكمية يجب أن تكون موجبة")
        p = await _product(data.product_id)
        if not p:
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        now = datetime.now(timezone.utc).isoformat()
        # P595: waste deducts stock and writes the official waste_log in
        # one transaction — never let a legacy NaN/TEXT cost commit first.
        unit_cost = _stored_finite_or_409(p.get("purchase_price", 0), "تكلفة المنتج")
        total_cost = round(unit_cost * data.quantity, 2)
        # P604: fail closed BEFORE the stock claim and the journal entry —
        # finite-huge legacy cost x quantity saturated to inf and committed
        # waste_log.total_cost=inf plus an official JE with inf lines.
        if not math.isfinite(total_cost):
            raise HTTPException(status_code=409,
                                detail="تكلفة الهالك تجاوزت النطاق المنتهي — راجع سعر المنتج")
        wid = "wst_" + uuid.uuid4().hex[:12]
        doc = {
            "id": wid,
            "product_id": data.product_id,
            "product_name": p.get("name_ar") or p.get("name_en"),
            "quantity": data.quantity,
            "unit_cost": unit_cost,
            "total_cost": total_cost,
            "reason": (data.reason or "").strip(),
            "created_by": admin.get("name") or admin.get("email"),
            "created_at": now,
        }
        # p492: waste used an unconditional $inc — recording more waste than
        # the stock on hand drove the quantity negative. Atomic claim inside
        # a transaction: stock and waste_log move together or not at all.
        from config.database import client as _client
        for _attempt in range(5):
            try:
                async with await _client.start_session() as _tx:
                    async with _tx.start_transaction():
                        claimed = await db.products.find_one_and_update(
                            {"id": data.product_id,
                             "quantity": {"$gte": data.quantity}},
                            {"$inc": {"quantity": -data.quantity},
                             "$set": {"updated_at": now}},
                            session=_tx)
                        if not claimed:
                            raise HTTPException(
                                status_code=400,
                                detail="الكمية أكبر من المخزون المتاح")
                        # p558: mirror into the main location row.
                        if not p.get("is_non_stockable"):
                            _main = await db.warehouses.find_one(
                                {"is_main": True}, {"_id": 0, "id": 1}, session=_tx)
                            if _main:
                                from services.warehouse_stock import adjust_warehouse_stock
                                await adjust_warehouse_stock(
                                    db, data.product_id, _main["id"], -data.quantity,
                                    product_quantity_before=float(claimed.get("quantity", 0) or 0),
                                    session=_tx, initialize_from_product=True,
                                    allow_negative=True)
                        await db.waste_log.insert_one(dict(doc), session=_tx)
                        # p654/F1: دفتر حركات المخزون — حركة هالك داخل نفس المعاملة
                        from services.stock_ledger import record_movement as _rec_mv
                        await _rec_mv(
                            db, product_id=data.product_id,
                            change=-data.quantity, source="waste",
                            reference_id=wid, unit_cost=unit_cost,
                            created_by=doc["created_by"], session=_tx)
                break
            except HTTPException:
                raise
            except PyMongoError:
                if _attempt == 4:
                    raise HTTPException(status_code=500, detail="خطأ في قاعدة البيانات")
                continue
        try:
            from services.accounting_auto import ensure_accounts, _insert_entry, _line, already_posted
            if total_cost > 0 and not await already_posted(db, wid, "production_waste"):
                accounts = await ensure_accounts(db)
                await _insert_entry(
                    db, reference="هالك-" + wid, reference_id=wid,
                    source_tag="production_waste",
                    description="هالك مخزون: " + str(doc["product_name"]),
                    lines=[_line(accounts["610"], debit=total_cost),
                           _line(accounts["380"], credit=total_cost)],
                )
        except Exception:
            pass  # فشل القيد لا يمنع تسجيل الهالك (يُراجع يدوياً)
        out = dict(doc)
        out.pop("_id", None)
        return out

    # ---------- p651/F7: وجبة موظف — استهلاك وصفة كما في البيع، بلا إيراد ----------
    @router.post("/staff-meal")
    async def staff_meal(data: StaffMealCreate, admin: dict = Depends(get_tenant_admin)):
        """وجبة موظف: تستهلك مكوّنات وصفة المنتج من المخزون كما في البيع
        (خصم غير حاظر — واقع المطبخ)، تسجَّل في waste_log بسبب staff_meal،
        وقيد محاسبي Dr 613 وجبات الموظفين / Cr 380 المخزون.
        بلا فاتورة بيع وبلا إيراد — تُحسب تكلفة فقط."""
        from services.application.sales_service import _cost_basis  # p650/F3
        p = await db.products.find_one({"id": data.product_id}, {"_id": 0})
        if not p:
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        worker = None
        if (data.worker_id or "").strip():
            worker = await db.workers.find_one(
                {"id": data.worker_id.strip(), "active": {"$ne": False}}, {"_id": 0})
            if not worker:
                raise HTTPException(status_code=404, detail="العامل غير موجود أو غير نشط")
        try:
            deduction_amount = _meal_deduction_amount(
                p.get("retail_price"), data.quantity) if worker else 0.0
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        now = datetime.now(timezone.utc).isoformat()
        smid = "sml_" + uuid.uuid4().hex[:12]  # p654: يُولَّد مبكرًا لختم حركات الدفتر
        recipe = await db.recipes.find_one(
            {"product_id": data.product_id}, {"_id": 0})
        consumption = []
        if recipe:
            enriched = []
            for c in (recipe.get("components") or []):
                cp = await db.products.find_one(
                    {"id": c["product_id"]},
                    {"_id": 0, "purchase_price": 1, "avg_cost": 1,
                     "use_average_price": 1})
                ccost = (_cost_basis(cp) if cp else 0)
                if not ccost:  # p622: 0 = غير مُدخل → تكلفة الوصفة المسجلة
                    ccost = c.get("unit_cost", 0) or 0
                enriched.append({"product_id": c["product_id"],
                                 "quantity": c.get("quantity") or 0,
                                 "unit_cost": ccost})
            consumption, unit_cost = _staff_meal_consumption(
                enriched, recipe.get("output_qty") or 1, data.quantity)
            for cons in consumption:  # كما في البيع: خصم غير حاظر
                await db.products.update_one(
                    {"id": cons["product_id"]},
                    {"$inc": {"quantity": -cons["quantity"]}})
                # p654/F1: دفتر حركات المخزون — استهلاك وجبة الموظف
                from services.stock_ledger import record_movement as _rec_mv
                await _rec_mv(
                    db, product_id=cons["product_id"],
                    change=-cons["quantity"], source="staff_meal",
                    reference_id=smid, unit_cost=cons.get("cost"),
                    created_by=admin.get("name") or admin.get("email"))
        else:
            unit_cost = _stored_finite_or_409(
                p.get("purchase_price", 0), "تكلفة المنتج")
            if not p.get("is_non_stockable"):
                consumption = [{"product_id": data.product_id,
                                "quantity": data.quantity, "cost": unit_cost}]
                await db.products.update_one(
                    {"id": data.product_id},
                    {"$inc": {"quantity": -data.quantity}})
                # p654/F1: دفتر حركات المخزون
                from services.stock_ledger import record_movement as _rec_mv
                await _rec_mv(
                    db, product_id=data.product_id,
                    change=-data.quantity, source="staff_meal",
                    reference_id=smid, unit_cost=unit_cost,
                    created_by=admin.get("name") or admin.get("email"))
        total_cost = round(unit_cost * data.quantity, 2)
        if not math.isfinite(total_cost):  # P604: fail closed
            raise HTTPException(
                status_code=409,
                detail="تكلفة وجبة الموظف تجاوزت النطاق المنتهي — راجع سعر المنتج")
        doc = {
            "id": smid,
            "product_id": data.product_id,
            "product_name": p.get("name_ar") or p.get("name_en"),
            "quantity": data.quantity,
            "unit_cost": unit_cost,
            "total_cost": total_cost,
            "reason": "staff_meal",
            "worker_id": worker["id"] if worker else None,
            "employee_name": (worker.get("name") if worker else (data.employee_name or "").strip()),
            "deduction_amount": deduction_amount,
            "note": (data.note or "").strip(),
            "components": consumption,  # p651: تفصيل الاستهلاك للمراجعة
            "created_by": admin.get("name") or admin.get("email"),
            "created_at": now,
        }
        await db.waste_log.insert_one(dict(doc))
        if worker and deduction_amount > 0:
            # حركة خصم ضمن سلف/خصومات العامل: تظهر في كشفه وتنقص الرصيد، بلا حركة صندوق.
            advance_doc = {
                "id": "adv_" + uuid.uuid4().hex[:16],
                "worker_id": worker["id"],
                "amount": deduction_amount,
                "expense_id": None,
                "notes": ("وجبة موظف — " + str(doc["product_name"]) +
                          " × " + str(data.quantity) +
                          (" — " + doc["note"] if doc["note"] else "")),
                "date": datetime.now(timezone.utc).astimezone(
                    timezone(timedelta(hours=1))).date().isoformat(),
                "created_at": now,
                "created_by": admin.get("name") or admin.get("email") or "",
                "kind": "staff_meal",
                "reference_id": smid,
            }
            await db.worker_advances.insert_one(advance_doc)
            doc["deduction_id"] = advance_doc["id"]
            await db.waste_log.update_one(
                {"id": smid}, {"$set": {"deduction_id": advance_doc["id"]}})
        try:
            from services.accounting_auto import (
                ensure_accounts, _insert_entry, _line, already_posted)
            if total_cost > 0 and not await already_posted(
                    db, smid, "staff_meal"):
                accounts = await ensure_accounts(db)
                await _insert_entry(
                    db, reference="وجبة-موظف-" + smid, reference_id=smid,
                    source_tag="staff_meal",
                    description="وجبة موظف: " + str(doc["product_name"]),
                    lines=[_line(accounts["613"], debit=total_cost),
                           _line(accounts["380"], credit=total_cost)],
                )
        except Exception:
            pass  # فشل القيد لا يمنع التسجيل (يُراجع يدوياً)
        out = dict(doc)
        out.pop("_id", None)
        return out

    # ---------- p478: تصدير الهدر والمهذورات CSV/PDF من waste_log ----------
    async def _waste_export_rows(days: int):
        days = max(1, min(int(days), 365))
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        rows = await db.waste_log.find(
            {"created_at": {"$gte": since}}, {"_id": 0}).sort("created_at", -1).to_list(1000)
        # P595: exports/read lists display legacy poison as 0.
        for _w in rows:
            for _f in ("quantity", "unit_cost", "total_cost"):
                _w[_f] = _fz(_w.get(_f))
        total_qty = round(sum(_fz(w.get("quantity")) for w in rows), 2)
        total_cost = round(sum(_fz(w.get("total_cost")) for w in rows), 2)
        return days, rows, total_qty, total_cost

    @router.get("/waste.csv")
    async def waste_csv(days: int = 30, user: dict = Depends(get_current_user)):
        days, rows, total_qty, total_cost = await _waste_export_rows(days)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell
            return csv_cell(v)

        lines = ["التاريخ,الصنف,الكمية,تكلفة الوحدة,التكلفة الإجمالية,السبب,المسجل"]
        for w in rows:
            lines.append(",".join([
                _cell(str(w.get("created_at") or "")[:19]), _cell(w.get("product_name")),
                _cell(_fz(w.get("quantity"))), _cell(_fz(w.get("unit_cost"))),
                _cell(_fz(w.get("total_cost"))), _cell(w.get("reason")), _cell(w.get("created_by"))]))
        lines.append(",".join([_cell("المجموع ←"), "", _cell(total_qty), "", _cell(total_cost), "", ""]))
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "waste-" + str(days) + "d.csv"
        return Response(body.encode("utf-8"), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="' + fname + '"'})

    @router.get("/waste.pdf")
    async def waste_pdf(days: int = 30, user: dict = Depends(get_current_user)):
        days, rows, total_qty, total_cost = await _waste_export_rows(days)
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(_os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf")
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb
            tdoc = await _mdb.saas_tenants.find_one(
                {"id": user.get("tenant_id")}, {"_id": 0, "company_name": 1, "name": 1}) or {}
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 24:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _row(label, value, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(label))
            c.drawString(MARGIN, y[0], str(value))
            y[0] -= size + 5

        if store:
            _center(store, 13)
        _center("تقرير الهدر والمهذورات", 12)
        _center("آخر " + str(days) + " يومًا", 9)
        y[0] -= 4
        _row("عدد السجلات", len(rows))
        _row("إجمالي الكمية", total_qty)
        _row("إجمالي التكلفة", str(total_cost) + " دج")
        y[0] -= 6
        if rows:
            _center("الصنف | الكمية | التكلفة | السبب", 10)
            for w in rows:
                value = "{} | {} دج | {}".format(
                    _fz(w.get("quantity")), _fz(w.get("total_cost")), w.get("reason") or "—")
                _row(w.get("product_name") or "—", value)
        else:
            _center("لا هدر في الفترة", 10)
        c.showPage()
        c.save()
        buf.seek(0)
        fname = "waste-" + str(days) + "d.pdf"
        return StreamingResponse(buf, media_type="application/pdf",
                                 headers={"Content-Disposition": 'attachment; filename="' + fname + '"'})

    @router.get("/waste")
    async def list_waste(days: int = 30, user: dict = Depends(get_current_user)):
        since = (datetime.now(timezone.utc) - timedelta(days=max(1, min(days, 365)))).isoformat()
        rows = await db.waste_log.find({"created_at": {"$gte": since}}, {"_id": 0}).sort("created_at", -1).to_list(5000)  # p646-002
        for _w in rows:
            for _f in ("quantity", "unit_cost", "total_cost"):
                _w[_f] = _fz(_w.get(_f))
        return _sft(rows)

    @router.get("/food-cost-report")
    async def food_cost_report(days: int = 30, user: dict = Depends(get_current_user)):
        """Restaurant P&L core: per-dish food cost & margin (from sale lines costed
        by recipe since p303) + theoretical ingredient consumption + waste."""
        since = (datetime.now(timezone.utc) - timedelta(days=max(1, min(days, 365)))).isoformat()
        rmap = {}
        async for r in _recipes().find({}, {"_id": 0, "product_id": 1}):
            rmap[r["product_id"]] = True
        dishes = {}
        ingredients = {}
        revenue_total = 0.0
        cost_total = 0.0
        async for sale in db.sales.find(
            {"created_at": {"$gte": since}, "status": {"$ne": "returned"}},
            {"_id": 0, "items": 1},
        ):
            for it in (sale.get("items") or []):
                pid = it.get("product_id")
                if not pid or (not it.get("recipe_id") and pid not in rmap):
                    continue
                qty = abs(_fz(it.get("quantity")))
                rev = abs(_fz(it.get("total")))
                cost = _fz(it.get("purchase_price")) * qty
                d = dishes.setdefault(pid, {
                    "product_id": pid,
                    "product_name": it.get("product_name") or "",
                    "qty": 0.0, "revenue": 0.0, "cost": 0.0,
                })
                d["qty"] += qty
                d["revenue"] += rev
                d["cost"] += cost
                revenue_total += rev
                cost_total += cost
                for cons in (it.get("recipe_consumption") or []):
                    cpid = cons.get("product_id")
                    if not cpid:
                        continue
                    ing = ingredients.setdefault(cpid, {"product_id": cpid, "qty": 0.0})
                    ing["qty"] += abs(_fz(cons.get("quantity")))
        dish_list = []
        for d in dishes.values():
            d["qty"] = round(d["qty"], 3)
            d["revenue"] = round(d["revenue"], 2)
            d["cost"] = round(d["cost"], 2)
            d["margin"] = round(d["revenue"] - d["cost"], 2)
            d["food_cost_pct"] = round(d["cost"] / d["revenue"] * 100, 1) if d["revenue"] > 0 else None
            dish_list.append(d)
        dish_list.sort(key=lambda x: -x["revenue"])
        ing_list = []
        for ing in ingredients.values():
            p = await _product(ing["product_id"])
            ing["product_name"] = (p.get("name_ar") or p.get("name_en")) if p else "؟"
            price = _fz(p.get("purchase_price")) if p else 0.0
            ing["qty"] = round(ing["qty"], 4)
            ing["cost"] = round(ing["qty"] * price, 2)
            ing["stock_now"] = _fz(p.get("quantity")) if p else None
            ing_list.append(ing)
        ing_list.sort(key=lambda x: -x["cost"])
        waste_items = []
        waste_total = 0.0
        async for w in db.waste_log.find({"created_at": {"$gte": since}}, {"_id": 0}).sort("created_at", -1).limit(200):
            waste_items.append(_sft(w))
            waste_total += _fz(w.get("total_cost"))
        return {
            "days": days,
            "since": since[:10],
            "summary": {
                "revenue": round(revenue_total, 2),
                "cost": round(cost_total, 2),
                "margin": round(revenue_total - cost_total, 2),
                "food_cost_pct": round(cost_total / revenue_total * 100, 1) if revenue_total > 0 else None,
                "waste_total": round(waste_total, 2),
                "waste_pct_of_revenue": round(waste_total / revenue_total * 100, 1) if revenue_total > 0 else None,
                "dishes_sold": round(sum(d["qty"] for d in dish_list), 3),
            },
            "dishes": dish_list,
            "ingredients": ing_list,
            "waste": waste_items,
        }

    @router.get("/menu-engineering")
    async def menu_engineering(days: int = 30, user: dict = Depends(get_current_user)):
        """p358: هندسة القائمة (Kasavana–Smith) — كل الأصناف المباعة:
        الهامش (كلفة الوصفة منذ p303 أو purchase_price) + سرعة الدوران
        + تصنيف نجمة/حصان/لغز/كلب مع توصية عملية لكل طبق.
        عتبة الشعبية: 70% من النصيب العادل؛ عتبة الهامش: متوسط الهامش المرجح."""
        since = (datetime.now(timezone.utc) - timedelta(days=max(1, min(days, 365)))).isoformat()
        rmap = {}
        async for r in _recipes().find({}, {"_id": 0, "product_id": 1}):
            rmap[r["product_id"]] = True
        dishes = {}
        async for sale in db.sales.find(
            {"created_at": {"$gte": since}, "status": {"$ne": "returned"}},
            {"_id": 0, "items": 1},
        ):
            for it in (sale.get("items") or []):
                pid = it.get("product_id")
                if not pid:
                    continue
                qty = abs(_fz(it.get("quantity")))
                rev = abs(_fz(it.get("total")))
                if qty == 0 and rev == 0:
                    continue
                cost = _fz(it.get("purchase_price")) * qty
                d = dishes.setdefault(pid, {
                    "product_id": pid,
                    "product_name": it.get("product_name") or "",
                    "qty": 0.0, "revenue": 0.0, "cost": 0.0,
                })
                d["qty"] += qty
                d["revenue"] += rev
                d["cost"] += cost
        items = list(dishes.values())
        if not items:
            return {"days": days, "since": since[:10], "items": [],
                    "summary": {"dishes": 0, "total_qty": 0, "revenue": 0,
                                "margin": 0, "avg_margin_pct": 0,
                                "pop_threshold_pct": 0,
                                "counts": {"star": 0, "workhorse": 0, "puzzle": 0, "dog": 0}}}
        n = len(items)
        total_qty = sum(d["qty"] for d in items)
        total_rev = sum(d["revenue"] for d in items)
        total_cost = sum(d["cost"] for d in items)
        avg_margin_pct = ((total_rev - total_cost) / total_rev * 100) if total_rev > 0 else 0.0
        pop_threshold = (1.0 / n) * 0.7  # Kasavana–Smith
        CLASSES = {
            "star":      ("نجمة", "حافظ عليه بارزاً — مربح ومطلوب"),
            "workhorse": ("حصان", "مطلوب بهامش ضعيف — ارفع السعر قليلاً أو خفّف كلفته"),
            "puzzle":    ("لغز", "مربح لكنه لا يُباع — روّج له أو حسّن وصفه وموقعه في القائمة"),
            "dog":       ("كلب", "ضعيف الطلب والهامش — أعد تسعيره أو احذفه من القائمة"),
        }
        out = []
        for d in items:
            margin = d["revenue"] - d["cost"]
            margin_pct = (margin / d["revenue"] * 100) if d["revenue"] > 0 else 0.0
            pop_share = (d["qty"] / total_qty) if total_qty > 0 else 0.0
            high_margin = margin_pct >= avg_margin_pct
            high_pop = pop_share >= pop_threshold
            if high_margin and high_pop:
                cls = "star"
            elif high_pop:
                cls = "workhorse"
            elif high_margin:
                cls = "puzzle"
            else:
                cls = "dog"
            ar, advice = CLASSES[cls]
            out.append({
                "product_id": d["product_id"],
                "product_name": d["product_name"],
                "qty": round(d["qty"], 2),
                "revenue": round(d["revenue"], 2),
                "cost": round(d["cost"], 2),
                "margin": round(margin, 2),
                "margin_pct": round(margin_pct, 1),
                "popularity": round(pop_share * 100, 1),
                "has_recipe": d["product_id"] in rmap,
                "classification": cls,
                "class_ar": ar,
                "advice_ar": advice,
            })
        out.sort(key=lambda x: -x["margin"])
        counts = {k: sum(1 for i in out if i["classification"] == k) for k in CLASSES}
        return {
            "days": days, "since": since[:10],
            "summary": {
                "dishes": n,
                "total_qty": round(total_qty, 2),
                "revenue": round(total_rev, 2),
                "margin": round(total_rev - total_cost, 2),
                "avg_margin_pct": round(avg_margin_pct, 1),
                "pop_threshold_pct": round(pop_threshold * 100, 1),
                "counts": counts,
            },
            "items": out,
        }

    @router.get("/demand-forecast")
    async def demand_forecast(days: int = 30, cover: int = 7, user: dict = Depends(get_current_user)):
        """p313: تنبؤ طلب المكوّنات من الاستهلاك الفعلي للوصفات (أسطر البيع المكلفة)
        + اقتراح كميات شراء لتغطية `cover` يومًا. قراءة فقط — لا ينشئ مشتريات."""
        days = max(1, min(days, 365))
        cover = max(1, min(cover, 90))
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        consumed = {}
        async for sale in db.sales.find(
            {"created_at": {"$gte": since}, "status": {"$ne": "returned"}},
            {"_id": 0, "items": 1},
        ):
            for it in (sale.get("items") or []):
                for cons in (it.get("recipe_consumption") or []):
                    cpid = cons.get("product_id")
                    if not cpid:
                        continue
                    consumed[cpid] = consumed.get(cpid, 0.0) + abs(_fz(cons.get("quantity")))
        items = []
        for cpid, qty in consumed.items():
            p = await _product(cpid)
            if not p:
                continue
            avg_daily = qty / days
            stock = _fz(p.get("quantity"))
            price = _fz(p.get("purchase_price"))
            days_left = (stock / avg_daily) if avg_daily > 0 else None
            suggested = max(0.0, avg_daily * cover - stock)
            items.append({
                "product_id": cpid,
                "product_name": p.get("name_ar") or p.get("name_en") or cpid,
                "consumed_qty": round(qty, 3),
                "avg_daily": round(avg_daily, 3),
                "stock_now": round(stock, 3),
                "days_remaining": round(days_left, 1) if days_left is not None else None,
                "suggested_qty": round(suggested, 3),
                "est_cost": round(suggested * price, 2),
                "urgent": bool(days_left is not None and days_left < cover),
            })
        items.sort(key=lambda x: (x["days_remaining"] is None, x["days_remaining"] if x["days_remaining"] is not None else 0))
        return {
            "days": days,
            "cover": cover,
            "since": since[:10],
            "summary": {
                "ingredients": len(items),
                "urgent": sum(1 for i in items if i["urgent"]),
                "est_purchase_cost": round(sum(i["est_cost"] for i in items), 2),
            },
            "items": items,
        }

    # ---------- p364: تحويل توقع الطلب إلى مسودة شراء بنقرة ----------
    class ForecastPurchaseIn(BaseModel):
        supplier_id: str
        days: int = 30
        cover: int = 7
        product_ids: Optional[List[str]] = None  # افتراضياً: كل الأصناف المقترحة

    @router.post("/demand-forecast/create-purchase")
    async def forecast_create_purchase(data: ForecastPurchaseIn, admin: dict = Depends(get_tenant_admin)):
        """p364: يحوّل اقتراحات p313 إلى مسودة شراء حقيقية (draft — لا تلامس المخزون
        ولا الأسعار حتى تأكيدها من صفحة المشتريات، فيسري عليها كل شيء بما فيه p359)."""
        fc = await demand_forecast(data.days, data.cover, admin)
        picks = [i for i in fc["items"] if i["suggested_qty"] > 0
                 and (not data.product_ids or i["product_id"] in data.product_ids)]
        if not picks:
            raise HTTPException(status_code=400, detail="لا أصناف مقترحة للشراء في هذه التغطية")
        supplier = await db.suppliers.find_one({"id": data.supplier_id})
        if not supplier:
            raise HTTPException(status_code=404, detail="المورد غير موجود")
        items = []
        total = 0.0
        for i in picks:
            qty = max(1, int(math.ceil(i["suggested_qty"])))
            cp = await _product(i["product_id"]) or {}
            price = _stored_finite_or_409(cp.get("purchase_price", 0), "تكلفة المنتج")
            items.append({"product_id": i["product_id"], "product_name": i["product_name"],
                          "quantity": qty, "unit_price": price, "total": round(qty * price, 2)})
            total += qty * price
        today = datetime.now(timezone.utc).strftime("%Y%m%d")
        cnt = await db.counters.find_one_and_update(
            {"_id": f"PUR_{today}"}, {"$inc": {"seq": 1}}, upsert=True, return_document=True)
        now = datetime.now(timezone.utc).isoformat()
        doc = {
            "id": str(uuid.uuid4()),
            "invoice_number": f"PUR-{today}-{cnt['seq']:04d}",
            "code": "",
            "supplier_id": data.supplier_id, "supplier_name": supplier.get("name", ""),
            "items": items, "total": round(total, 2), "paid_amount": 0,
            "remaining": round(total, 2), "payment_method": "cash", "payments": [],
            "status": "unpaid",
            "notes": f"مسودة آلية من توقع الطلب — تغطية {fc['cover']} يوماً على استهلاك {fc['days']} يوماً",
            "warehouse_id": "", "warehouse_name": "",
            "stock_status": "draft",
            "source": "forecast",
            "created_at": now, "created_by": admin.get("name", ""),
        }
        await db.purchases.insert_one(doc)
        doc.pop("_id", None)
        return {"ok": True, "purchase": doc, "items_count": len(items)}

    return {"router": router}
