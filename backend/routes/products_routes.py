"""
Products Routes - Extracted from server.py
Full CRUD, pagination, quick search, barcode/SKU generation
"""
from fastapi import APIRouter, HTTPException, Depends, Query
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime, timezone
from utils.inventory_queries import (  # noqa: E501
    low_stock_filter, fefo_projection, sanitize_product_numbers, finite_or_zero)
from services.warehouse_stock import adjust_warehouse_stock
import math
import uuid
import re


# p530: light projection for list/search payloads — descriptions, image arrays
# and internal notes stay out of list responses (the detail endpoint serves
# them on demand). On a 7k-product catalog this shrinks /products ~10x.
PRODUCT_LIST_PROJECTION = {
    "_id": 0, "internal_notes": 0, "images": 0,
}
# Descriptions stay in list payloads (product cards show a 2-line clamp) but
# truncated — an e-commerce tenant with long HTML descriptions would otherwise
# push megabytes through the list endpoints.
DESCRIPTION_LIST_MAX = 300


def truncate_list_descriptions(products):
    for p in products:
        for f in ("description_ar", "description_en"):
            v = p.get(f)
            if v and len(v) > DESCRIPTION_LIST_MAX:
                p[f] = v[:DESCRIPTION_LIST_MAX]


def _low_stock_severity(quantity, threshold):
    """p658/F10: 'out' عند نفاد الكمية، 'low' دون العتبة، وإلا None.
    العتبة الافتراضية 10 — نفس fallback في low_stock_filter."""
    q = finite_or_zero(quantity)
    t = finite_or_zero(threshold) or 10
    if q <= 0:
        return "out"
    return "low" if q < t else None



def normalize_variant_quantities(raw_variants):
    """P568: variant quantities follow the same finite + non-negative
    contract as every other stock number (p501 doctrine). The dict payload
    bypassed schema validation: NaN/Inf passed every comparison and were
    summed straight into products.quantity (BSON nan/inf — strict-JSON 500s
    on every list endpoint, delete-guard bypass since `nan > 0` is False,
    int(nan) crashes in auto-reorder), non-numeric strings 500'd via
    float(), and compensated negatives ([-7, +12]) slipped through the
    create path that lacked the update-side `< 0` check."""
    import math
    norm = []
    for v in raw_variants or []:
        item = dict(v or {})
        try:
            q = float(item.get("quantity", 0) or 0)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422,
                                detail="كمية المتغير يجب أن تكون رقمًا")
        if not math.isfinite(q):
            raise HTTPException(status_code=422,
                                detail="كمية المتغير يجب أن تكون رقمًا منتهيًا")
        if q < 0:
            raise HTTPException(status_code=422,
                                detail="كمية المتغير يجب أن تكون صفر أو أكثر")
        norm.append({"color": item.get("color", ""), "size": item.get("size", ""),
                     "quantity": q})
    return norm


def product_search_or(search: str):
    """p530: tightened product search — exact barcode hits and index-anchored
    prefix clauses first (barcode/article_code are indexed); free text scans
    only the two name fields instead of eight unanchored regexes that also
    covered long description/compatible_models strings. Input is re.escape'd
    (raw regex chars like "[" used to be able to 500 the endpoint)."""
    s = re.escape(search)
    return [
        {"barcode": search},
        {"additional_barcodes": search},
        {"article_code": {"$regex": f"^{s}", "$options": "i"}},
        {"barcode": {"$regex": f"^{s}", "$options": "i"}},
        {"name_ar": {"$regex": s, "$options": "i"}},
        {"name_en": {"$regex": s, "$options": "i"}},
    ]


def _stored_finite_number_or_409(value, field_label="الكمية"):
    """P595: stored (pre-wall) numeric fields are data, not user input.
    Non-numeric or non-finite values fail CLOSED on mutation paths (409),
    while read paths sanitize them to zero."""
    if (not isinstance(value, (int, float)) or isinstance(value, bool)
            or not math.isfinite(float(value))):
        raise HTTPException(
            status_code=409,
            detail=field_label + " المخزنة تالفة موروثة — راجع الدعم لإصلاح البيانات")
    return float(value)


def product_supplier_link_mongo_id(product_id: str, supplier_id: str) -> str:
    """Unique per-tenant Mongo identity for a logical product/supplier link."""
    return str(uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"product-supplier-link:{product_id}:{supplier_id}",
    ))


def create_products_routes(db, get_current_user, get_tenant_admin, require_tenant) -> dict:
    from utils.permissions import create_permission_checker
    require_permission = create_permission_checker(db, get_current_user)
    router = APIRouter(prefix="/products", tags=["products"])

    def _identity_claim_ids(doc: dict) -> list:
        """Stable per-tenant claims close check-then-insert races, including legacy rows."""
        claims = []
        for field in ("name_en", "name_ar"):
            value = (doc.get(field) or "").strip().casefold()
            if value:
                claims.append(field + ":" + value)
        barcodes = ([doc.get("barcode")] if doc.get("barcode") else []) + list(doc.get("additional_barcodes") or [])
        for value in barcodes:
            value = str(value or "").strip()
            if value:
                claims.append("barcode:" + value)
        return list(dict.fromkeys(claims))

    async def _assert_product_identities_available(doc: dict, exclude_id: str = "", session=None):
        """Keep compatibility with legacy products that predate identity claims."""
        import re
        for field in ("name_en", "name_ar"):
            value = (doc.get(field) or "").strip()
            if not value:
                continue
            query = {field: {"$regex": f"^{re.escape(value)}$", "$options": "i"}}
            if exclude_id:
                query["id"] = {"$ne": exclude_id}
            existing = await db.products.find_one(query, {"_id": 0, "name_ar": 1, "name_en": 1}, session=session)
            if existing:
                raise HTTPException(status_code=409, detail=f"منتج بنفس الاسم موجود مسبقاً: {existing.get('name_ar') or existing.get('name_en')}")
        barcodes = ([doc.get("barcode")] if doc.get("barcode") else []) + list(doc.get("additional_barcodes") or [])
        for barcode in dict.fromkeys(str(v or "").strip() for v in barcodes if str(v or "").strip()):
            query = {"$or": [{"barcode": barcode}, {"additional_barcodes": barcode}]}
            if exclude_id:
                query["id"] = {"$ne": exclude_id}
            clash = await db.products.find_one(query, {"_id": 0, "name_ar": 1, "name_en": 1}, session=session)
            if clash:
                raise HTTPException(status_code=409, detail=f"الباركود مستعمل مسبقاً في المنتج: {clash.get('name_ar') or clash.get('name_en')}")

    async def _claim_product_identities(product_id: str, doc: dict, session):
        for claim_id in _identity_claim_ids(doc):
            existing = await db.product_identity_claims.find_one({"_id": claim_id}, session=session)
            if existing and existing.get("product_id") != product_id:
                raise HTTPException(status_code=409, detail="اسم المنتج أو الباركود مستعمل مسبقاً")
            if not existing:
                await db.product_identity_claims.insert_one({
                    "_id": claim_id, "product_id": product_id,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }, session=session)

    async def _audit_product(action: str, product_id: str, product_name: str, admin: dict, details: dict = None, session=None):
        """Write to product_audit_log in the same transaction as the product mutation."""
        await db.product_audit_log.insert_one({
            "id": str(uuid.uuid4()),
            "action": action,
            "product_id": product_id,
            "product_name": product_name,
            "user_id": admin.get("id", ""),
            "performed_by": admin.get("name", admin.get("email", "")),
            "details": details or {},
            "created_at": datetime.now(timezone.utc).isoformat(),
        }, session=session)

    # ── Inline Models ──
    class PaginatedProductsResponse(BaseModel):
        items: list
        total: int
        page: int
        page_size: int
        total_pages: int

    class QuickSearchProduct(BaseModel):
        id: str
        name_ar: str
        name_en: str
        barcode: Optional[str] = None
        article_code: Optional[str] = None
        retail_price: float = 0
        wholesale_price: float = 0
        quantity: int = 0
        min_quantity: int = 0
        family_id: Optional[str] = None
        family_name: Optional[str] = None
        image_url: Optional[str] = None

    class QuickSearchResponse(BaseModel):
        results: List[QuickSearchProduct]
        total: int
        families: Optional[List[dict]] = None

    # ── Create Product ──
    @router.post("", status_code=201)
    async def create_product(product: dict, admin: dict = Depends(require_permission("products.add"))):
        from models.schemas import ProductCreate
        p = ProductCreate(**product)
        from utils.plan_limits import enforce_plan_limit as _enforce_lim
        await _enforce_lim(admin.get("tenant_id"), "max_products", "products", "المنتجات")
        product_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()

        await _assert_product_identities_available({
            "name_en": p.name_en, "name_ar": p.name_ar,
            "barcode": p.barcode, "additional_barcodes": p.additional_barcodes or [],
        })

        family_name = ""
        if p.family_id:
            # p501: `is None`, not falsy — a legacy/template family without name_ar
            # projects to {} and must not masquerade as "not found".
            family = await db.product_families.find_one({"id": p.family_id}, {"_id": 0, "name_ar": 1, "name_en": 1, "name": 1})
            if family is None:
                raise HTTPException(status_code=400, detail="عائلة المنتجات المحددة غير موجودة")
            family_name = family.get("name_en") or family.get("name") or family.get("name_ar") or ""  # p602: French canonical key

        brand_name = ""  # p217
        if p.brand_id:
            brand = await db.product_brands.find_one({"id": p.brand_id}, {"_id": 0, "name_ar": 1, "name": 1})
            if brand is None:
                raise HTTPException(status_code=400, detail="الماركة المحددة غير موجودة")
            brand_name = brand.get("name_ar") or brand.get("name") or ""

        product_doc = {
            "id": product_id,
            "name": p.name_ar or p.name_en,
            "name_en": p.name_en, "name_ar": p.name_ar,
            "description_en": p.description_en or "",
            "description_ar": p.description_ar or "",
            "purchase_price": p.purchase_price,
            "wholesale_price": p.wholesale_price,
            "retail_price": p.retail_price,
            "super_wholesale_price": p.super_wholesale_price,
            "tariff_a": p.tariff_a or 0,
            "tariff_b": p.tariff_b or 0,
            "tariff_c": p.tariff_c or 0,
            "tariff_d": p.tariff_d or 0,
            "quantity": p.quantity,
            "image_url": p.image_url or "",
            "images": p.images or [],
            "compatible_models": p.compatible_models,
            "low_stock_threshold": p.low_stock_threshold,
            "barcode": p.barcode or "",
            "article_code": p.article_code or "",
            "family_id": p.family_id or "",
            "family_name": family_name,
            "brand_id": p.brand_id or "",  # p217
            "brand_name": brand_name,
            "use_average_price": p.use_average_price if p.use_average_price is not None else True,  # p650/F3: افتراضي متوسط مرجح
        "avg_cost": 0,  # p650/F3: متوسط التكلفة المرجح (يُحدَّث عند كل شراء وارد)
            "purchase_unit": p.purchase_unit or "",  # p661/F11
            "base_unit": p.base_unit or "",  # p661/F11
            "conversion_factor": p.conversion_factor if p.conversion_factor is not None else 1,  # p661/F11
            "unit_of_measure": p.unit_of_measure or "U",
            "storage_location": p.storage_location or "",
            "qty_per_package": p.qty_per_package or 1,
            "is_non_stockable": p.is_non_stockable or False,
            "is_blocked": p.is_blocked or False,
            "allow_online_payment": p.allow_online_payment if p.allow_online_payment is not None else True,  # p149
            "shipping_provider": p.shipping_provider or "",  # p150
            "fixed_price": p.fixed_price or False,
            "force_qty_entry": p.force_qty_entry or False,
            "force_price_entry": p.force_price_entry or False,
            "serial_number_tracking": p.serial_number_tracking or False,
            "sold_by_weight": p.sold_by_weight or False,  # p501: was silently dropped on create
            "scale_plu": p.scale_plu or "",
            "tax_rate": p.tax_rate or 0,
            "internal_notes": p.internal_notes or "",
            "additional_barcodes": p.additional_barcodes or [],
            "color": p.color or "",
            "sizes": p.sizes or [],
            "has_variants": p.has_variants or False,
            "variants": normalize_variant_quantities(p.variants) if p.has_variants else [],
            "created_at": now, "updated_at": now
        }
        if product_doc["has_variants"]:
            product_doc["quantity"] = sum(v["quantity"] for v in product_doc["variants"])
        import asyncio
        from config.database import client
        from pymongo.errors import DuplicateKeyError, PyMongoError
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        await _claim_product_identities(product_id, product_doc, tx_session)
                        await db.products.insert_one(product_doc, session=tx_session)
                        main_warehouse = await db.warehouses.find_one(
                            {"is_main": True}, {"_id": 0, "id": 1}, session=tx_session
                        )
                        if main_warehouse and not product_doc.get("is_non_stockable"):
                            await adjust_warehouse_stock(
                                db, product_id, main_warehouse["id"], product_doc["quantity"],
                                product_quantity_before=0, session=tx_session,
                            )
                        await _audit_product("create", product_id, product_doc["name"], admin,
                                             {"barcode": product_doc.get("barcode", ""), "retail_price": product_doc.get("retail_price", 0)},
                                             session=tx_session)
                        product_doc.pop("_id", None)
                        return product_doc
            except DuplicateKeyError:
                raise HTTPException(status_code=409, detail="اسم المنتج أو الباركود مستعمل مسبقاً (تعارض تزامن)")
            except PyMongoError as exc:
                if attempt == 4 or not exc.has_error_label("TransientTransactionError"):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    # ── Get Products ──
    @router.get("")
    async def get_products(search: Optional[str] = None, model: Optional[str] = None, barcode: Optional[str] = None, family_id: Optional[str] = None, kind: Optional[str] = None, limit: int = 1000, user: dict = Depends(require_permission("products.view"))):
        query = {}
        if barcode:
            query["$or"] = [{"barcode": barcode}, {"additional_barcodes": barcode}]
        elif search:
            query["$or"] = product_search_or(search)  # p530
        if model:
            if "$or" in query:
                query = {"$and": [{"$or": query["$or"]}, {"compatible_models": {"$regex": model, "$options": "i"}}]}
            else:
                query["compatible_models"] = {"$regex": model, "$options": "i"}
        if family_id:
            if "$and" in query:
                query["$and"].append({"family_id": family_id})
            elif "$or" in query:
                query = {"$and": [{"$or": query["$or"]}, {"family_id": family_id}]}
            else:
                query["family_id"] = family_id
        # p598: تمييز المنتجات النهائية (سعر بيع > 0) عن مكوّنات الوصفات (سعر بيع 0)
        if kind in ("final", "ingredient"):
            _kc = ({"retail_price": {"$gt": 0}} if kind == "final"
                   else {"$or": [{"retail_price": {"$lte": 0}}, {"retail_price": {"$exists": False}}]})
            query = {"$and": [query, _kc]} if query else _kc

        products = await db.products.find(query, PRODUCT_LIST_PROJECTION).to_list(max(1, min(limit, 50000)))  # p175/p174 limits; p530 light projection

        family_ids = list(set(p.get("family_id") for p in products if p.get("family_id")))  # p602: attach family_name_ar to every row
        families_map = {}
        if family_ids:
            families = await db.product_families.find({"id": {"$in": family_ids}}, {"_id": 0, "id": 1, "name_ar": 1, "name_en": 1, "name": 1}).to_list(len(family_ids))
            families_map = {f["id"]: ((f.get("name_en") or f.get("name") or f.get("name_ar") or ""), (f.get("name_ar") or f.get("name") or "")) for f in families}  # p602: (fr key, ar label); p501: legacy name-only docs

        # p530: last_purchase_date is now stamped on the product at purchase
        # time (purchases_routes._apply_purchase_stock) and backfilled once per
        # tenant — the per-read $unwind aggregation over purchases scaled with
        # BOTH collections and ran on every list call. Removed.
        for product in products:
            if product.get("family_id"):
                _ffr, _far = families_map.get(product["family_id"], ("", ""))  # p602
                if not product.get("family_name"):
                    product["family_name"] = _ffr
                product["family_name_ar"] = _far or product["family_name"]  # p602
            elif not product.get("family_name"):
                product["family_name"] = ""
            if not product.get("article_code"):
                product["article_code"] = ""
        for product in products:
            sanitize_product_numbers(product)  # P576: legacy nan must not 500 the list
        truncate_list_descriptions(products)
        return products

    # ── Paginated Products ──
    @router.get("/paginated")
    async def get_products_paginated(
        search: Optional[str] = None, model: Optional[str] = None,
        barcode: Optional[str] = None, family_id: Optional[str] = None, kind: Optional[str] = None,
        page: int = 1, page_size: int = 20,
        user: dict = Depends(require_tenant)
    ):
        query = {}
        if barcode:
            query["$or"] = [{"barcode": barcode}, {"additional_barcodes": barcode}]
        elif search:
            query["$or"] = product_search_or(search)  # p530
        if model:
            if "$or" in query:
                query = {"$and": [{"$or": query["$or"]}, {"compatible_models": {"$regex": model, "$options": "i"}}]}
            else:
                query["compatible_models"] = {"$regex": model, "$options": "i"}
        if family_id:
            if "$and" in query:
                query["$and"].append({"family_id": family_id})
            elif "$or" in query:
                query = {"$and": [{"$or": query["$or"]}, {"family_id": family_id}]}
            else:
                query["family_id"] = family_id
        # p598: تمييز المنتجات النهائية (سعر بيع > 0) عن مكوّنات الوصفات (سعر بيع 0)
        if kind in ("final", "ingredient"):
            _kc = ({"retail_price": {"$gt": 0}} if kind == "final"
                   else {"$or": [{"retail_price": {"$lte": 0}}, {"retail_price": {"$exists": False}}]})
            query = {"$and": [query, _kc]} if query else _kc

        page = max(1, page)  # p501: clamp — page=0/negative made skip negative (500)
        page_size = max(1, min(page_size, 500))
        total = await db.products.count_documents(query)
        total_pages = (total + page_size - 1) // page_size
        skip = (page - 1) * page_size
        products = await db.products.find(query, PRODUCT_LIST_PROJECTION).skip(skip).limit(page_size).to_list(page_size)

        # p530: batch the family lookup — one query per page, not per product
        _pg_fam_ids = list({p.get("family_id") for p in products if p.get("family_id")})  # p602
        _pg_fam_map = {}
        if _pg_fam_ids:
            async for _fam in db.product_families.find({"id": {"$in": _pg_fam_ids}}, {"_id": 0, "id": 1, "name_ar": 1, "name_en": 1, "name": 1}):
                _pg_fam_map[_fam["id"]] = ((_fam.get("name_en") or _fam.get("name") or _fam.get("name_ar") or ""), (_fam.get("name_ar") or _fam.get("name") or ""))  # p602
        for product in products:
            if product.get("family_id"):
                _ffr, _far = _pg_fam_map.get(product["family_id"], ("", ""))  # p602
                if not product.get("family_name"):
                    product["family_name"] = _ffr
                product["family_name_ar"] = _far or product["family_name"]  # p602
            elif not product.get("family_name"):
                product["family_name"] = ""
            if not product.get("article_code"):
                product["article_code"] = ""
        for product in products:
            sanitize_product_numbers(product)  # P576
        truncate_list_descriptions(products)

        return {"items": products, "total": total, "page": page, "page_size": page_size, "total_pages": total_pages}

    # ── Quick Search ──
    @router.get("/quick-search")
    async def quick_search_products(
        q: str = "", limit: int = 15, family_id: Optional[str] = None,  # p175: limit clamped below to 50000 — search returns ALL matches
        stock_filter: Optional[str] = None, min_price: Optional[float] = None,
        max_price: Optional[float] = None, include_families: bool = False,
        user: dict = Depends(require_tenant)
    ):
        conditions = []
        if q and len(q) >= 1:
            _qe = re.escape(q)  # p530: raw regex chars (e.g. "[") could 500
            conditions.append({
                "$or": [
                    {"barcode": q},
                    {"additional_barcodes": q},
                    {"scale_plu": q},
                    {"article_code": {"$regex": f"^{_qe}", "$options": "i"}},
                    {"barcode": {"$regex": f"^{_qe}", "$options": "i"}},
                    {"name_ar": {"$regex": _qe, "$options": "i"}},
                    {"name_en": {"$regex": _qe, "$options": "i"}},
                ]
            })
        if family_id:
            conditions.append({"family_id": family_id})
        if stock_filter == "out":
            conditions.append({"quantity": {"$lte": 0}})
        elif stock_filter == "low":
            conditions.append({"$expr": {"$lte": ["$quantity", "$min_quantity"]}})
        elif stock_filter == "available":
            conditions.append({"quantity": {"$gt": 0}})
        # P576: non-finite price filters silently matched EVERYTHING
        # (BSON NaN sorts below every number) — the P575-006 query-wall doctrine.
        if min_price is not None and not math.isfinite(min_price):
            raise HTTPException(status_code=422, detail="مرشح السعر الأدنى غير صالح")
        if max_price is not None and not math.isfinite(max_price):
            raise HTTPException(status_code=422, detail="مرشح السعر الأعلى غير صالح")
        if min_price is not None:
            conditions.append({"retail_price": {"$gte": min_price}})
        if max_price is not None:
            conditions.append({"retail_price": {"$lte": max_price}})

        search_query = {"$and": conditions} if conditions else {}
        projection = {
            "_id": 0, "id": 1, "name_ar": 1, "name_en": 1, "barcode": 1,
            "additional_barcodes": 1, "scale_plu": 1, "sold_by_weight": 1,
            "article_code": 1, "retail_price": 1, "wholesale_price": 1,
            "super_wholesale_price": 1, "purchase_price": 1,
            "tariff_a": 1, "tariff_b": 1, "tariff_c": 1, "tariff_d": 1,
            "quantity": 1, "min_quantity": 1, "family_id": 1, "image_url": 1,
            "unit_of_measure": 1, "is_non_stockable": 1,
            "is_blocked": 1, "fixed_price": 1,
            "force_qty_entry": 1, "force_price_entry": 1,
            "serial_number_tracking": 1, "tax_rate": 1,
            "modifier_groups": 1,  # p308: POS يحتاج مجموعات الإضافات عند اختيار الطبق
        }

        limit = max(1, min(limit, 500))  # p530: POS asked 50000/keystroke; top matches suffice
        total = await db.products.count_documents(search_query)
        products = await db.products.find(search_query, projection).limit(limit).to_list(limit)

        # p530: batch family names — was one find_one per product (N+1)
        _qs_fam_ids = list({p.get("family_id") for p in products if p.get("family_id")})
        _qs_fam_map = {}
        if _qs_fam_ids:
            async for _fam in db.product_families.find({"id": {"$in": _qs_fam_ids}}, {"_id": 0, "id": 1, "name_ar": 1, "name_en": 1, "name": 1}):
                _qs_fam_map[_fam["id"]] = ((_fam.get("name_en") or _fam.get("name") or _fam.get("name_ar") or ""), (_fam.get("name_ar") or ""))  # p602
        for product in products:
            _qfr, _qar = _qs_fam_map.get(product.get("family_id"), ("", "")) if product.get("family_id") else ("", "")  # p602
            product["family_name"] = _qfr
            product["family_name_ar"] = _qar  # p602
            if "min_quantity" not in product:
                product["min_quantity"] = 0

        def sort_key(p) -> dict:
            if q and p.get("barcode") == q:
                return 0
            if q and p.get("scale_plu") == q:
                return 0
            if q and q in (p.get("additional_barcodes") or []):
                return 0
            if q and p.get("article_code", "").lower() == q.lower():
                return 0
            if q and p.get("article_code", "").lower().startswith(q.lower()):
                return 1
            return 2

        if q:
            products.sort(key=sort_key)

        for product in products:
            sanitize_product_numbers(product)  # P576
        families_list = None
        if include_families:
            families_list = await db.product_families.find({}, {"_id": 0, "id": 1, "name_ar": 1, "name_en": 1}).to_list(5000)  # p646-002

        return {"results": products, "total": total, "families": families_list}

    # ── Generate Barcode ──
    @router.get("/generate-barcode")
    async def generate_barcode(article_code: Optional[str] = None, admin: dict = Depends(get_current_user)):
        import random

        def _mk(num: int) -> str:
            prefix = "213"
            company = "0001"
            product_num = str(num % 100000).zfill(5)
            code = prefix + company + product_num
            odd_sum = sum(int(code[i]) for i in range(0, 12, 2))
            even_sum = sum(int(code[i]) for i in range(1, 12, 2))
            check_digit = (10 - ((odd_sum + even_sum * 3) % 10)) % 10
            return code + str(check_digit)

        async def _is_free(bc: str) -> bool:
            clash = await db.products.find_one({"$or": [{"barcode": bc}, {"additional_barcodes": bc}]})
            return clash is None

        if article_code:
            try:
                num = int(article_code.replace("AR", "").lstrip("0") or "1") % 100000
            except (ValueError, AttributeError):
                num = random.randint(1, 99999)
            # deterministic base, but NEVER return a barcode that already exists:
            # increment until a free one is found
            for _ in range(100000):
                barcode = _mk(num)
                if await _is_free(barcode):
                    return {"barcode": barcode}
                num = (num + 1) % 100000

        while True:
            barcode = _mk(random.randint(10000, 99999))
            if await _is_free(barcode):
                return {"barcode": barcode}

    # ── Generate SKU ──
    @router.get("/generate-sku")
    async def generate_sku(family_id: Optional[str] = None, admin: dict = Depends(get_current_user)):
        prefix = "SG"
        if family_id:
            # p646-005: project the fallback names too — a legacy family with
            # a stored NULL name_en crashed on None[:2] with a bare 500
            # (a doc MISSING the field projects to {}, falsy — safe).
            family = await db.product_families.find_one(
                {"id": family_id},
                {"_id": 0, "name_en": 1, "name": 1, "name_ar": 1})
            if family:
                _raw = (family.get("name_en") or family.get("name")
                        or family.get("name_ar") or "")
                _cand = _raw[:2].upper()
                if _cand and _cand.isascii() and _cand.strip():
                    prefix = _cand
        # p257: atomic per-prefix counter (was count+1 — collides after deletions)
        from services.code_generator import next_code
        return {"sku": await next_code(db, "products", f"{prefix}-", 5, False, field="sku")}

    # ── Generate Article Code ──
    @router.get("/generate-article-code")
    async def generate_article_code(admin: dict = Depends(get_current_user)):
        # p257: atomic counter (field is article_code on products)
        from services.code_generator import next_code
        return {"article_code": await next_code(db, "products", "AR", 4, False, field="article_code")}

    # ── Low Stock Alert ──
    @router.get("/alerts/low-stock")
    async def get_low_stock_products(admin: dict = Depends(require_permission("products.view"))):
        pipeline = [
            {"$match": low_stock_filter()},
            {"$project": {"_id": 0}}
        ]
        products = await db.products.aggregate(pipeline).to_list(1000)
        for product in products:
            # P583-001: this aggregate endpoint bypassed the P576 sanitize
            # chokepoints — one legacy inf/NaN-priced product below its
            # threshold blinded the whole alert surface (strict-JSON 500).
            sanitize_product_numbers(product)
        return products

    # ── p658/F10: ملخص تنبيهات المخزون — نفاد/انخفاض بلا غير المخزَّن ──
    @router.get("/alerts/low-stock-summary")
    async def low_stock_summary(
            limit: int = Query(500, ge=1, le=2000),
            admin: dict = Depends(require_permission("products.view"))):
        # نفس منطق low_stock_filter (دون العتبة، افتراضي 10) + استبعاد
        # is_non_stockable — الخدمات والأصناف غير المخزَّنة لا تُنبِّه.
        pipeline = [
            {"$match": {**low_stock_filter(),
                        "is_non_stockable": {"$ne": True}}},
            {"$project": {"_id": 0, "id": 1, "name_ar": 1, "name_en": 1,
                          "barcode": 1, "quantity": 1,
                          "low_stock_threshold": 1,
                          # p665/F10-UI: حقول عرض الشبكة في صفحة المنتجات
                          "retail_price": 1, "purchase_price": 1,
                          "family_name": 1, "family_name_ar": 1,
                          "image_url": 1}},
            {"$limit": limit},
        ]
        docs = await db.products.aggregate(pipeline).to_list(limit)
        out, low = [], []
        for d in docs:
            sanitize_product_numbers(d)
            sev = _low_stock_severity(d.get("quantity"),
                                      d.get("low_stock_threshold"))
            d["severity"] = sev
            (out if sev == "out" else low).append(d)
        return {"out_of_stock_count": len(out), "low_count": len(low),
                "out_of_stock": out, "low": low}

    # ── p169: Expiry report — lots approaching/past their expiry date ──
    @router.get("/expiring-report")
    async def get_expiring_report(days: int = Query(60, ge=0, le=3650), admin: dict = Depends(require_permission("products.view"))):
        from datetime import date as _date_cls
        today = _date_cls.today()
        # p565: full scan (no silent 5000 cap) + virtual FEFO projection of the
        # CURRENT stock onto the lots — the report shows what is still on hand,
        # not what was once received (a sold-out lot reports nothing).
        lots = await db.product_lots.find({"expiry_date": {"$ne": ""}}, {"_id": 0}).to_list(None)
        prod_ids = [pid for pid in {lot.get("product_id") for lot in lots} if pid]
        products = await db.products.find(
            {"id": {"$in": prod_ids}},
            {"_id": 0, "id": 1, "name_ar": 1, "name_en": 1, "purchase_price": 1,
             "retail_price": 1, "quantity": 1, "image_url": 1, "barcode": 1},
        ).to_list(None)
        pmap = {prod["id"]: prod for prod in products}
        by_product = {}
        for lot in lots:
            by_product.setdefault(lot.get("product_id"), []).append(lot)
        projection = {}
        for pid, prod_lots in by_product.items():
            product = pmap.get(pid)
            if product is None:
                continue
            projection.update(fefo_projection(prod_lots, product.get("quantity")))
        rows = []
        for lot in lots:
            try:
                exp = datetime.fromisoformat(lot["expiry_date"]).date()
            except Exception:
                continue
            remaining = (exp - today).days
            if remaining > days:
                continue
            product = pmap.get(lot.get("product_id"))
            if not product:
                continue
            qty = projection.get(lot.get("id"), 0.0)
            if qty <= 0:
                continue
            if remaining < 0:
                status = "expired"
            elif remaining <= 7:
                status = "critical"
            elif remaining <= 30:
                status = "warning"
            else:
                status = "upcoming"
            rows.append({
                "lot_id": lot.get("id"),
                "lot_number": lot.get("lot_number", ""),
                "product_id": product.get("id"),
                "product_name": product.get("name_ar") or product.get("name_en") or "",
                "image_url": product.get("image_url", ""),
                "barcode": product.get("barcode", ""),
                "expiry_date": lot.get("expiry_date"),
                "remaining_days": remaining,
                "status": status,
                # P583-002: the NaN class was skipped accidentally (FEFO
                # zeroes NaN received quantities); the +inf class WAS emitted
                # raw (500) and a string alert_days crashed int(). Every
                # emitted number is finite-clamped for the read payload.
                "lot_quantity": finite_or_zero(qty),
                "received_quantity": finite_or_zero(lot.get("quantity")),
                "purchase_price": finite_or_zero(product.get("purchase_price")),
                "retail_price": finite_or_zero(product.get("retail_price")),
                "stock_value": round(finite_or_zero(qty) * finite_or_zero(product.get("purchase_price")), 2),
                "alert_days": int(finite_or_zero(lot.get("alert_days"))) if lot.get("alert_days") is not None else 30,
            })
        rows.sort(key=lambda r: r["remaining_days"])
        summary = {
            "expired": sum(1 for r in rows if r["status"] == "expired"),
            "critical": sum(1 for r in rows if r["status"] == "critical"),
            "warning": sum(1 for r in rows if r["status"] == "warning"),
            "upcoming": sum(1 for r in rows if r["status"] == "upcoming"),
            "total_stock_value": round(sum(r["stock_value"] for r in rows), 2),
        }
        return {"rows": rows, "summary": summary, "days": days}

    # ── Get Single Product ──
    @router.get("/{product_id}")
    async def get_product(product_id: str, user: dict = Depends(require_permission("products.view"))):
        product = await db.products.find_one({"id": product_id}, {"_id": 0})
        if not product:
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        if not product.get("family_name"):
            product["family_name"] = ""
        if not product.get("article_code"):
            product["article_code"] = ""
        sanitize_product_numbers(product)  # P576
        return product

    # ── Update Product ──
    @router.put("/{product_id}")
    async def update_product(product_id: str, updates: dict, admin: dict = Depends(require_permission("products.edit"))):
        from models.schemas import ProductUpdate
        validated = ProductUpdate(**updates)
        # p501: whitelist declared schema fields — the raw pass-through stored
        # unknown keys verbatim and bypassed validation for undeclared ones.
        _allowed_update_fields = set(ProductUpdate.model_fields)
        update_data = {k: v for k, v in updates.items()
                       if v is not None and k != "id" and k in _allowed_update_fields}
        for k, v in validated.model_dump(exclude_unset=True).items():
            if v is not None:
                update_data[k] = v

        import asyncio
        from config.database import client
        from pymongo.errors import DuplicateKeyError, PyMongoError
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        product = await db.products.find_one({"id": product_id}, session=tx_session)
                        if not product:
                            raise HTTPException(status_code=404, detail="المنتج غير موجود")

                        if "family_id" in update_data:
                            if update_data["family_id"]:
                                family = await db.product_families.find_one(
                                    {"id": update_data["family_id"]}, {"_id": 0, "name_ar": 1, "name": 1}, session=tx_session
                                )
                                if family is None:  # p501: legacy docs may lack name_ar -> {} is still a hit
                                    raise HTTPException(status_code=400, detail="عائلة المنتجات المحددة غير موجودة")
                                update_data["family_name"] = family.get("name_en") or family.get("name") or family.get("name_ar") or ""  # p602: French canonical key
                                update_data["family_name_ar"] = family.get("name_ar") or family.get("name") or ""  # p602
                            else:
                                update_data["family_name"] = ""

                        if "brand_id" in update_data:
                            if update_data["brand_id"]:
                                brand = await db.product_brands.find_one(
                                    {"id": update_data["brand_id"]}, {"_id": 0, "name_ar": 1, "name": 1}, session=tx_session
                                )
                                if brand is None:
                                    raise HTTPException(status_code=400, detail="الماركة المحددة غير موجودة")
                                update_data["brand_name"] = brand.get("name_ar") or brand.get("name") or ""
                            else:
                                update_data["brand_name"] = ""

                        if "variants" in update_data or "has_variants" in update_data:
                            eff_has = update_data.get("has_variants", product.get("has_variants", False))
                            if eff_has:
                                raw_variants = update_data.get("variants", product.get("variants", [])) or []
                                # P568: shared wall — NaN/Inf/non-numeric/negative all 422
                                norm = normalize_variant_quantities(raw_variants)
                                update_data["variants"] = norm
                                update_data["has_variants"] = True
                                update_data["quantity"] = sum(v["quantity"] for v in norm)
                            else:
                                update_data["has_variants"] = False
                                update_data["variants"] = []

                        identity_doc = {**product, **update_data}
                        await _assert_product_identities_available(identity_doc, product_id, tx_session)
                        await _claim_product_identities(product_id, identity_doc, tx_session)
                        desired_claims = _identity_claim_ids(identity_doc)
                        await db.product_identity_claims.delete_many(
                            {"product_id": product_id, "_id": {"$nin": desired_claims}}, session=tx_session
                        )

                        now = datetime.now(timezone.utc).isoformat()
                        changed_by = admin.get("name", admin.get("email", ""))
                        for price_field in ("purchase_price", "wholesale_price", "retail_price", "super_wholesale_price"):
                            # P583-003: a legacy NaN/inf stored price is truthy
                            # and survived `or 0` — the update then WROTE a new
                            # price_history row with old_price/change_percent
                            # = NaN (poison multiplication). Clamp both sides.
                            old_price = finite_or_zero(product.get(price_field))
                            new_price = finite_or_zero(update_data.get(price_field, old_price))
                            if new_price == old_price:
                                continue
                            await db.price_history.insert_one({
                                "id": str(uuid.uuid4()), "product_id": product_id,
                                "product_name": product.get("name_ar") or product.get("name_en") or product.get("name") or "",
                                "old_price": old_price, "new_price": new_price, "price_type": price_field,
                                "change_percent": round(((new_price - old_price) / old_price) * 100, 2) if old_price else 0.0,
                                "changed_by": changed_by, "changed_by_name": changed_by,
                                "source": "manual", "created_at": now,
                            }, session=tx_session)

                        # P595: touch warehouse stock ONLY when the caller
                        # actually changes quantity. nan != nan used to make a
                        # price-only edit on a legacy-poisoned product fail
                        # with a spurious 400. An explicit quantity change on
                        # TEXT/NaN stored stock fails closed instead.
                        if "quantity" in update_data:
                            old_quantity = _stored_finite_number_or_409(product.get("quantity", 0), "كمية المنتج")
                            new_quantity = _stored_finite_number_or_409(update_data.get("quantity"), "كمية المنتج")
                            if new_quantity != old_quantity:
                                main_warehouse = await db.warehouses.find_one(
                                    {"is_main": True}, {"_id": 0, "id": 1}, session=tx_session
                                )
                                if main_warehouse and not update_data.get(
                                    "is_non_stockable", product.get("is_non_stockable", False)
                                ):
                                    await adjust_warehouse_stock(
                                        db, product_id, main_warehouse["id"], new_quantity - old_quantity,
                                        product_quantity_before=old_quantity, session=tx_session,
                                        allow_negative=True,  # p501: absolute quantity set follows the product, even under drift
                                    )
                                # p664/F1-إتمام: التعديل اليدوي للكمية يُسجَّل
                                # في دفتر الحركات — يغلق الفجوة الموثقة الوحيدة
                                # (كانت التعديلات اليدوية تغيّر الرصيد بلا أثر).
                                from services.stock_ledger import record_movement as _rec_mv
                                await _rec_mv(
                                    db, product_id=product_id,
                                    change=new_quantity - old_quantity,
                                    source="adjust",
                                    reference_id=product_id,
                                    created_by=changed_by,
                                    note="تعديل يدوي عبر شاشة المنتج",
                                    session=tx_session,
                                )
                        update_data["updated_at"] = now
                        await db.products.update_one({"id": product_id}, {"$set": update_data}, session=tx_session)
                        await _audit_product("update", product_id, product.get("name_ar") or product.get("name_en") or "",
                                             admin, {"changed_fields": sorted(k for k in update_data if k != "updated_at")},
                                             session=tx_session)
                        _updated = await db.products.find_one({"id": product_id}, {"_id": 0}, session=tx_session)
                        # P595: mutation responses are read surfaces too — a
                        # legacy NaN quantity unrelated to the edit must not
                        # crash the successful price-only update response.
                        sanitize_product_numbers(_updated)
                        return _updated
            except DuplicateKeyError:
                raise HTTPException(status_code=409, detail="اسم المنتج أو الباركود مستعمل مسبقاً (تعارض تزامن)")
            except PyMongoError as exc:
                if attempt == 4 or not exc.has_error_label("TransientTransactionError"):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    # ── Delete Product ──
    @router.delete("/{product_id}")
    async def delete_product(product_id: str, admin: dict = Depends(require_permission("products.delete"))):
        # Archive, store cleanup, identity release and audit share one fate.
        import asyncio
        from config.database import client
        from pymongo.errors import PyMongoError
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        full_doc = await db.products.find_one({"id": product_id}, {"_id": 0}, session=tx_session)
                        if not full_doc:
                            raise HTTPException(status_code=404, detail="المنتج غير موجود")
                        pname = full_doc.get("name_ar") or full_doc.get("name_en") or ""
                        # P595: nan > 0 is False — a poisoned quantity used to
                        # bypass the stock guard, archive the product and drop
                        # its warehouse rows. Unknown stock must fail closed.
                        _qty = _stored_finite_number_or_409(full_doc.get("quantity", 0), "كمية المنتج")
                        if _qty > 0:
                            raise HTTPException(status_code=400, detail=f"لا يمكن حذف '{pname}': عليه مخزون ({full_doc.get('quantity')}). صفّر المخزون أولاً")
                        in_purchase = await db.purchases.find_one({"items.product_id": product_id}, {"_id": 1}, session=tx_session)
                        in_sale = await db.sales.find_one({"items.product_id": product_id}, {"_id": 1}, session=tx_session)
                        if in_purchase or in_sale:
                            raise HTTPException(status_code=400, detail=f"لا يمكن حذف '{pname}': منتج حقيقي له حركات شراء/بيع مسجلة")
                        product_lots = await db.product_lots.find({"product_id": product_id}, {"_id": 0}, session=tx_session).to_list(None)
                        warehouse_stock = await db.warehouse_stock.find(
                            {"product_id": product_id}
                        ).to_list(None)
                        await db.store_products.delete_many({"product_id": product_id}, session=tx_session)
                        archived = dict(full_doc)
                        archived["product_lots"] = product_lots
                        archived["warehouse_stock"] = warehouse_stock
                        archived["deleted_at"] = datetime.now(timezone.utc).isoformat()
                        archived["deleted_by"] = admin.get("full_name") or admin.get("email", "")
                        await db.deleted_products.update_one({"id": product_id}, {"$set": archived}, upsert=True, session=tx_session)
                        result = await db.products.delete_one({"id": product_id}, session=tx_session)
                        if result.deleted_count == 0:
                            raise HTTPException(status_code=404, detail="المنتج غير موجود")
                        await db.product_lots.delete_many({"product_id": product_id}, session=tx_session)
                        await db.warehouse_stock.delete_many({"product_id": product_id}, session=tx_session)
                        await db.product_identity_claims.delete_many({"product_id": product_id}, session=tx_session)
                        await _audit_product("delete", product_id, pname, admin, {}, session=tx_session)
                        return {"message": "تم حذف المنتج بنجاح"}
            except PyMongoError as exc:
                if attempt == 4 or not exc.has_error_label("TransientTransactionError"):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    # ── Restore Deleted Product (recycle bin) ──
    @router.post("/{product_id}/restore")
    async def restore_product(product_id: str, admin: dict = Depends(require_permission("products.delete"))):
        import asyncio
        from config.database import client
        from pymongo.errors import DuplicateKeyError, PyMongoError
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        archived = await db.deleted_products.find_one({"id": product_id}, {"_id": 0}, session=tx_session)
                        if not archived:
                            raise HTTPException(status_code=404, detail="لا يوجد منتج محذوف بهذا المعرّف")
                        # P595: restore is a mutation path, not a read. A
                        # poisoned archive must not be reactivated together
                        # with its location rows (quarantine doctrine).
                        _stored_finite_number_or_409(archived.get("quantity", 0), "كمية المنتج")
                        for _ws in (archived.get("warehouse_stock") or []):
                            _stored_finite_number_or_409((_ws or {}).get("quantity", 0), "رصيد الموقع")
                        existing = await db.products.find_one({"id": product_id}, {"_id": 1}, session=tx_session)
                        if existing:
                            raise HTTPException(status_code=400, detail="منتج بنفس المعرّف موجود حالياً")
                        archived.pop("deleted_at", None)
                        archived.pop("deleted_by", None)
                        product_lots = archived.pop("product_lots", [])
                        warehouse_stock = archived.pop("warehouse_stock", [])
                        archived["restored_at"] = datetime.now(timezone.utc).isoformat()
                        archived["restored_by"] = admin.get("full_name") or admin.get("email", "")
                        await _assert_product_identities_available(archived, product_id, tx_session)
                        await _claim_product_identities(product_id, archived, tx_session)
                        await db.products.insert_one(archived, session=tx_session)
                        if product_lots:
                            await db.product_lots.insert_many(product_lots, session=tx_session)
                        if warehouse_stock:
                            await db.warehouse_stock.insert_many(warehouse_stock, session=tx_session)
                        await db.deleted_products.delete_one({"id": product_id}, session=tx_session)
                        await _audit_product("restore", product_id, archived.get("name_ar") or archived.get("name_en") or "", admin, {}, session=tx_session)
                        return {"message": "تمت استعادة المنتج من سلة المحذوفات", "product_id": product_id}
            except DuplicateKeyError:
                raise HTTPException(status_code=409, detail="تعذر الاستعادة: اسم المنتج أو الباركود مستعمل مسبقاً")
            except PyMongoError as exc:
                if attempt == 4 or not exc.has_error_label("TransientTransactionError"):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    # ── Clone Product ──
    @router.post("/{product_id}/clone", status_code=201)
    async def clone_product(product_id: str, admin: dict = Depends(require_permission("products.add"))):
        import asyncio
        from config.database import client
        from pymongo.errors import DuplicateKeyError, PyMongoError
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        src = await db.products.find_one({"id": product_id}, {"_id": 0}, session=tx_session)
                        if not src:
                            raise HTTPException(status_code=404, detail="المنتج غير موجود")
                        now = datetime.now(timezone.utc).isoformat()
                        clone = dict(src)
                        clone["id"] = str(uuid.uuid4())
                        base_name = src.get("name_ar") or src.get("name_en") or ""
                        clone["name_ar"] = (src.get("name_ar") or "") + " (نسخة)" if src.get("name_ar") else ""
                        clone["name_en"] = (src.get("name_en") or "") + " (copy)" if src.get("name_en") else ""
                        clone["quantity"] = 0  # النسخة تبدأ بلا مخزون — لا تضخيم وهمي للمخزون
                        # P568: the create/update invariant (quantity ==
                        # sum(variants)) must hold for the clone too —
                        # copying variant quantities verbatim forked it
                        # (list showed 0 while variant views showed stock).
                        clone["variants"] = [
                            ({**v, "quantity": 0} if isinstance(v, dict) else v)
                            for v in (src.get("variants") or [])
                        ]
                        clone["barcode"] = ""
                        clone["additional_barcodes"] = []
                        clone["article_code"] = ""
                        clone["created_at"] = now
                        clone["updated_at"] = now
                        clone["cloned_from"] = product_id
                        clone.pop("restored_at", None)
                        clone.pop("restored_by", None)
                        # P576: a legacy-poisoned source must not birth a
                        # poisoned clone — clamp non-finite numbers to 0.
                        sanitize_product_numbers(clone)
                        await _assert_product_identities_available(clone, session=tx_session)
                        await _claim_product_identities(clone["id"], clone, tx_session)
                        await db.products.insert_one(clone, session=tx_session)
                        await _audit_product("clone", clone["id"], base_name, admin, {"cloned_from": product_id}, session=tx_session)
                        clone.pop("_id", None)
                        return clone
            except DuplicateKeyError:
                raise HTTPException(status_code=409, detail="اسم النسخة مستعمل مسبقاً")
            except PyMongoError as exc:
                if attempt == 4 or not exc.has_error_label("TransientTransactionError"):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    # ── Product History ──
    @router.get("/{product_id}/history")
    async def get_product_history(product_id: str, user: dict = Depends(require_tenant)):
        product = await db.products.find_one({"id": product_id}, {"_id": 0, "created_at": 1, "updated_at": 1})
        if not product:
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        last_purchase = await db.purchases.find_one(
            {"items.product_id": product_id},
            {"_id": 0, "created_at": 1},
            sort=[("created_at", -1)]
        )
        last_sale = await db.sales.find_one(
            {"items.product_id": product_id},
            {"_id": 0, "created_at": 1},
            sort=[("created_at", -1)]
        )
        return {
            "created_at": product.get("created_at"),
            "updated_at": product.get("updated_at"),
            "last_purchase_at": last_purchase["created_at"] if last_purchase else None,
            "last_sale_at": last_sale["created_at"] if last_sale else None
        }

    # ── Product Lots (Expiry Dates) ──
    @router.get("/{product_id}/lots")
    async def get_product_lots(product_id: str, user: dict = Depends(require_tenant)):
        from datetime import date as date_class
        lots = await db.product_lots.find({"product_id": product_id}, {"_id": 0}).to_list(5000)  # p646-002
        # P576/P595: legacy poisoned lot quantities must not 500 the read —
        # NaN/+inf and non-numeric TEXT all display as 0.
        for _lot in lots:
            _lot["quantity"] = finite_or_zero(_lot.get("quantity"))
        # p565: additive remaining_quantity (virtual FEFO of the live stock).
        product = await db.products.find_one({"id": product_id}, {"_id": 0, "quantity": 1})
        projection = fefo_projection(lots, (product or {}).get("quantity"))
        for lot in lots:
            lot["remaining_quantity"] = finite_or_zero(projection.get(lot.get("id"), 0.0))
            if lot.get("expiry_date"):
                try:
                    exp = datetime.fromisoformat(lot["expiry_date"]).date()
                    lot["remaining_days"] = (exp - date_class.today()).days
                except Exception:
                    lot["remaining_days"] = None
        return lots

    @router.post("/{product_id}/lots", status_code=201)
    async def add_product_lot(product_id: str, lot: dict, admin: dict = Depends(require_permission("products.edit"))):
        from models.schemas import ProductLotCreate
        validated = ProductLotCreate(**lot)
        product = await db.products.find_one({"id": product_id})
        if not product:
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        lot_doc = {
            "id": str(uuid.uuid4()),
            "product_id": product_id,
            "lot_number": validated.lot_number or "",
            "expiry_date": validated.expiry_date,
            "quantity": validated.quantity,
            "alert_days": validated.alert_days,
            "source": "manual",
            "created_at": datetime.now(timezone.utc).isoformat()
        }
        await db.product_lots.insert_one(lot_doc)
        lot_doc.pop("_id", None)
        from datetime import date as date_class
        if lot_doc.get("expiry_date"):
            try:
                exp = datetime.fromisoformat(lot_doc["expiry_date"]).date()
                lot_doc["remaining_days"] = (exp - date_class.today()).days
            except Exception:
                lot_doc["remaining_days"] = None
        return lot_doc

    @router.delete("/{product_id}/lots/{lot_id}")
    async def delete_product_lot(product_id: str, lot_id: str, force: bool = False, admin: dict = Depends(require_permission("products.edit"))):
        # p565 delete doctrine: a lot whose projected remaining is >0 is live
        # stock tracking — refuse silently dropping it (400) unless force=true,
        # and audit every deletion (P564-009/P555-003 doctrine).
        lot = await db.product_lots.find_one({"id": lot_id, "product_id": product_id}, {"_id": 0})
        if not lot:
            raise HTTPException(status_code=404, detail="الدُفعة غير موجودة")
        siblings = await db.product_lots.find(
            {"product_id": product_id}, {"_id": 0, "id": 1, "expiry_date": 1, "quantity": 1}
        ).to_list(None)
        product = await db.products.find_one({"id": product_id}, {"_id": 0, "quantity": 1})
        # P595: deleting lot history is a mutation — unknown stored stock
        # cannot prove remaining==0, so fail closed instead of guessing.
        _stored_finite_number_or_409((product or {}).get("quantity", 0), "كمية المنتج")
        remaining = fefo_projection(siblings, (product or {}).get("quantity")).get(lot_id, 0.0)
        if remaining > 0 and not force:
            raise HTTPException(
                status_code=400,
                detail=f"الدُفعة ما زالت تحمل {remaining:g} وحدة متبقية — أعد الطلب مع force=true للحذف القسري",
            )
        await db.product_lots.delete_one({"id": lot_id, "product_id": product_id})
        await _audit_product("lot_delete", product_id, "", admin, {
            "lot_id": lot_id, "lot_number": lot.get("lot_number", ""),
            "remaining_quantity": remaining, "forced": bool(force),
        })
        return {"message": "تم الحذف", "forced": bool(force), "remaining_quantity": remaining}

    # ── Product Supplier Links ──
    async def _lock_product_supplier_links(product_id: str, session):
        """Serialize default-link changes for one product inside the tenant DB."""
        now = datetime.now(timezone.utc).isoformat()
        await db.product_supplier_link_locks.find_one_and_update(
            {"_id": product_id},
            {
                "$set": {"updated_at": now},
                "$setOnInsert": {"product_id": product_id, "created_at": now},
            },
            upsert=True,
            session=session,
        )

    async def _supplier_display_name(supplier_id: str, session):
        supplier = await db.suppliers.find_one(
            {"id": supplier_id},
            {"_id": 0, "name": 1, "name_ar": 1, "company": 1},
            session=session,
        )
        if not supplier:
            raise HTTPException(status_code=404, detail="المورد غير موجود")
        return supplier.get("name_ar") or supplier.get("name") or supplier.get("company", "")

    @router.get("/{product_id}/suppliers")
    async def get_product_suppliers(product_id: str, user: dict = Depends(require_tenant)):
        product = await db.products.find_one({"id": product_id}, {"_id": 1})
        if not product:
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        links = await db.product_supplier_links.find({"product_id": product_id}, {"_id": 0}).to_list(5000)  # p646-002
        # P604: read surfaces sanitize legacy poison — a stored NaN
        # purchase_price strict-JSON 500'd the whole list.
        for _link in links:
            _link["purchase_price"] = finite_or_zero(_link.get("purchase_price"))
        return links

    @router.post("/{product_id}/suppliers", status_code=201)
    async def add_product_supplier(product_id: str, link: dict, admin: dict = Depends(require_permission("products.edit"))):
        import asyncio
        from config.database import client
        from models.schemas import ProductSupplierLinkCreate
        from pymongo.errors import DuplicateKeyError, PyMongoError

        validated = ProductSupplierLinkCreate(**link)
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        product = await db.products.find_one({"id": product_id}, {"_id": 1}, session=tx_session)
                        if not product:
                            raise HTTPException(status_code=404, detail="المنتج غير موجود")
                        supplier_name = await _supplier_display_name(validated.supplier_id, tx_session)
                        await _lock_product_supplier_links(product_id, tx_session)
                        duplicate = await db.product_supplier_links.find_one(
                            {"product_id": product_id, "supplier_id": validated.supplier_id},
                            {"_id": 1}, session=tx_session,
                        )
                        if duplicate:
                            raise HTTPException(status_code=409, detail="هذا المورد مرتبط بالمنتج مسبقاً")
                        if validated.is_default:
                            await db.product_supplier_links.update_many(
                                {"product_id": product_id, "is_default": True},
                                {"$set": {"is_default": False}}, session=tx_session,
                            )
                        link_doc = {
                            "_id": product_supplier_link_mongo_id(product_id, validated.supplier_id),
                            "id": str(uuid.uuid4()),
                            "product_id": product_id,
                            "supplier_id": validated.supplier_id,
                            "supplier_name": supplier_name,
                            "purchase_price": validated.purchase_price,
                            "is_default": validated.is_default,
                            "created_at": datetime.now(timezone.utc).isoformat(),
                        }
                        await db.product_supplier_links.insert_one(link_doc, session=tx_session)
                        link_doc.pop("_id", None)
                        return link_doc
            except DuplicateKeyError:
                if attempt == 4:
                    raise HTTPException(status_code=409, detail="هذا المورد مرتبط بالمنتج مسبقاً")
                await asyncio.sleep(0.02 * (2 ** attempt))
            except PyMongoError as exc:
                if attempt == 4 or not exc.has_error_label("TransientTransactionError"):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    @router.put("/{product_id}/suppliers/{link_id}")
    async def update_product_supplier(product_id: str, link_id: str, updates: dict, admin: dict = Depends(require_permission("products.edit"))):
        import asyncio
        from config.database import client
        from models.schemas import ProductSupplierLinkUpdate
        from pymongo.errors import DuplicateKeyError, PyMongoError

        validated = ProductSupplierLinkUpdate(**updates)
        update_data = validated.model_dump(exclude_unset=True, exclude_none=True)
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        product = await db.products.find_one({"id": product_id}, {"_id": 1}, session=tx_session)
                        if not product:
                            raise HTTPException(status_code=404, detail="المنتج غير موجود")
                        existing = await db.product_supplier_links.find_one(
                            {"id": link_id, "product_id": product_id}, session=tx_session,
                        )
                        if not existing:
                            raise HTTPException(status_code=404, detail="الربط غير موجود")
                        # P604: a legacy poisoned stored price fails CLOSED on
                        # mutation — the replacement path re-committed the NaN
                        # into the new _id doc, then crashed the response
                        # (write-then-500).
                        _stored_finite_number_or_409(
                            existing.get("purchase_price", 0),
                            "سعر الشراء المخزن في رابط المورد")
                        await _lock_product_supplier_links(product_id, tx_session)
                        supplier_id = update_data.get("supplier_id", existing.get("supplier_id"))
                        if "supplier_id" in update_data:
                            update_data["supplier_name"] = await _supplier_display_name(supplier_id, tx_session)
                            duplicate = await db.product_supplier_links.find_one(
                                {"product_id": product_id, "supplier_id": supplier_id, "id": {"$ne": link_id}},
                                {"_id": 1}, session=tx_session,
                            )
                            if duplicate:
                                raise HTTPException(status_code=409, detail="هذا المورد مرتبط بالمنتج مسبقاً")
                        if update_data.get("is_default") is True:
                            await db.product_supplier_links.update_many(
                                {"product_id": product_id, "id": {"$ne": link_id}, "is_default": True},
                                {"$set": {"is_default": False}}, session=tx_session,
                            )
                        target_mongo_id = product_supplier_link_mongo_id(product_id, supplier_id)
                        if target_mongo_id != existing["_id"]:
                            replacement = {**existing, **update_data, "_id": target_mongo_id}
                            await db.product_supplier_links.insert_one(replacement, session=tx_session)
                            await db.product_supplier_links.delete_one(
                                {"_id": existing["_id"]}, session=tx_session,
                            )
                        elif update_data:
                            await db.product_supplier_links.update_one(
                                {"_id": existing["_id"]}, {"$set": update_data}, session=tx_session,
                            )
                        _res = await db.product_supplier_links.find_one(
                            {"_id": target_mongo_id}, {"_id": 0}, session=tx_session,
                        )
                        # P604: mutation responses are read surfaces too.
                        _res["purchase_price"] = finite_or_zero(_res.get("purchase_price"))
                        return _res
            except DuplicateKeyError:
                if attempt == 4:
                    raise HTTPException(status_code=409, detail="هذا المورد مرتبط بالمنتج مسبقاً")
                await asyncio.sleep(0.02 * (2 ** attempt))
            except PyMongoError as exc:
                if attempt == 4 or not exc.has_error_label("TransientTransactionError"):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    @router.delete("/{product_id}/suppliers/{link_id}")
    async def delete_product_supplier(product_id: str, link_id: str, admin: dict = Depends(require_permission("products.edit"))):
        result = await db.product_supplier_links.delete_one({"id": link_id, "product_id": product_id})
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="الربط غير موجود")
        return {"message": "تم الحذف"}

    return router
