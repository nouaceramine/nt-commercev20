
from fastapi import APIRouter, Depends, HTTPException, Query
from datetime import datetime, timezone
from repositories.base_repository import BaseRepository
from utils.money import sanitize_finite_tree  # p580-001
import math
import re
import uuid
import logging

logger = logging.getLogger(__name__)

def create_suppliers_routes(db, get_current_user):
    # p492: permission parity — writes on suppliers (a money-linked party) require
    # suppliers.edit, same as the core update/delete paths and customers.delete.
    from utils.permissions import create_permission_checker
    require_permission = create_permission_checker(db, get_current_user)
    repo = BaseRepository(lambda: db["suppliers"])  # lazy: resolve per-request (tenant-aware)
    router = APIRouter(prefix="/suppliers", tags=["Suppliers"])

    @router.get("")
    async def list_items(skip: int = Query(0, ge=0),
                         limit: int = Query(1000, ge=1, le=5000),
                         search: str = None, user=Depends(get_current_user)):
        # p572-006 (p554 doctrine): raw negative skip/limit crashed pymongo
        # (500). Query walls → 422.
        # Frontend expects a plain array (legacy contract).
        # p492: default limit raised 100 -> 1000 (parity with GET /customers) —
        # tenants with >100 suppliers silently lost rows in SuppliersPage.
        if search:
            # p580-003: raw search crashed the driver on invalid regex ("[")
            esc = re.escape(search)
            docs = await db["suppliers"].find(
                {"$or": [{"name": {"$regex": esc, "$options": "i"}},
                         {"phone": {"$regex": esc, "$options": "i"}},
                         {"email": {"$regex": esc, "$options": "i"}}]},
                {"_id": 0},
            ).skip(skip).limit(limit).to_list(limit)
            return sanitize_finite_tree(docs)  # p580-001
        items = await repo.find_all(skip=skip, limit=limit, sort_field="created_at")
        return sanitize_finite_tree(items)  # p580-001

    @router.post("")
    async def create_item(data: dict, user=Depends(require_permission("suppliers.edit"))):
        # p492: was raw `repo.create(data)` — any authenticated role could insert
        # arbitrary unvalidated docs (empty/HTML name, ghost family_id, no
        # family_name, datetime created_at, missing balances). Now: schema
        # validation (pydantic -> 422 via the global handler), ghost family 404,
        # family_name resolution and normalized defaults (parity with customers).
        from models.schemas import SupplierCreate
        s = SupplierCreate(**data)
        family_name = ""
        if s.family_id:
            family = await db["supplier_families"].find_one({"id": s.family_id}, {"_id": 0, "name": 1})
            if not family:
                raise HTTPException(status_code=404, detail="عائلة الموردين غير موجودة")
            family_name = family["name"]
        now = datetime.now(timezone.utc).isoformat()
        doc = {
            "id": str(uuid.uuid4()),
            "name": s.name,
            "phone": s.phone or "",
            "email": s.email or "",
            "address": s.address or "",
            "notes": s.notes or "",
            "code": s.code or "",
            "family_id": s.family_id or "",
            "family_name": family_name,
            "advance_balance": 0,
            "balance": 0,
            "total_purchases": 0,
            "created_at": now,
        }
        await db["suppliers"].insert_one(doc)
        doc.pop("_id", None)
        return doc

    @router.delete("/{id}")
    async def delete_item(id: str, user=Depends(require_permission("suppliers.edit"))):
        # p492: was any-authenticated-user hard delete with no guards — an agent
        # could delete a supplier that has purchases history or a prepaid
        # advance balance, orphaning both. Guards mirror delete_customer.
        supplier = await db["suppliers"].find_one({"id": id}, {"_id": 0, "name": 1, "advance_balance": 1, "balance": 1})
        if not supplier:
            raise HTTPException(status_code=404, detail="المورد غير موجود")
        _raw_adv = supplier.get("advance_balance")
        if _raw_adv is not None and (
                isinstance(_raw_adv, bool)
                or not isinstance(_raw_adv, (int, float))
                or not math.isfinite(_raw_adv)):
            # p580-002: `advance > 0` is FALSE for NaN — a poisoned advance
            # balance silently bypassed the delete guard (proven on staging:
            # 200, supplier gone). P631-002: a TEXT value crashed float() with
            # a bare ValueError (500) — the numeric-type wall covers both.
            raise HTTPException(
                status_code=409,
                detail="رصيد الدفعات المسبقة تالف (قيمة موروثة غير رقمية أو غير منتهية) — راجع الدعم لإصلاح البيانات",
            )
        advance = float(_raw_adv or 0)
        if advance > 0:
            raise HTTPException(
                status_code=400,
                detail=f"لا يمكن حذف '{supplier.get('name', '')}': له رصيد دفعات مسبقة قائم ({advance})",
            )
        # p588-006: the guard covered only the advance — a legacy supplier
        # with a non-zero DEBT mirror (balance) but no purchase rows was
        # deleted 200 and the debt evaporated (P563 doctrine); NaN bypassed
        # the comparison entirely (P580-002 doctrine: fail closed).
        _raw_bal = supplier.get("balance")
        if _raw_bal is not None and (
                isinstance(_raw_bal, bool)
                or not isinstance(_raw_bal, (int, float))
                or not math.isfinite(_raw_bal)):
            # P631-002: TEXT balance — float("نص") raised a bare ValueError
            # (500) in the guard below. Fail closed instead.
            raise HTTPException(
                status_code=409,
                detail="رصيد المورد تالف (قيمة موروثة غير رقمية أو غير منتهية) — راجع الدعم لإصلاح البيانات",
            )
        if abs(float(_raw_bal or 0)) > 0.005:
            raise HTTPException(
                status_code=400,
                detail=f"لا يمكن حذف '{supplier.get('name', '')}': له رصيد دين قائم ({_raw_bal})",
            )
        purchases_count = await db["purchases"].count_documents({"supplier_id": id})
        if purchases_count:
            raise HTTPException(
                status_code=400,
                detail=f"لا يمكن حذف '{supplier.get('name', '')}': مورد حقيقي له {purchases_count} حركة شراء مسجلة",
            )
        # p601-008: the guard ignored OPEN commitments — a supplier with a
        # pending tracking order or pending return was deleted 200 and the
        # commitments orphaned (proven on staging).
        open_orders = await db["supplier_goods_orders"].count_documents(
            {"supplier_id": id, "status": {"$in": ["pending", "confirmed", "shipped"]}})
        if open_orders:
            raise HTTPException(
                status_code=400,
                detail=f"لا يمكن حذف '{supplier.get('name', '')}': له {open_orders} طلبية توريد مفتوحة",
            )
        pending_returns = await db["supplier_returns"].count_documents(
            {"supplier_id": id, "status": "pending"})
        if pending_returns:
            raise HTTPException(
                status_code=400,
                detail=f"لا يمكن حذف '{supplier.get('name', '')}': له {pending_returns} مرتجع قيد الانتظار",
            )
        result = await db["suppliers"].delete_one({"id": id})
        if result.deleted_count == 0:
            # lost a concurrent delete race (parity with delete_customer)
            raise HTTPException(status_code=404, detail="المورد غير موجود")
        return {"success": True}

    return router
