"""Warehouse, stock-transfer and inventory-session routes."""
import asyncio
import math
import random
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pymongo.errors import DuplicateKeyError, PyMongoError

from config.database import client
from services.warehouse_stock import adjust_warehouse_stock
from utils.money import finite_or_zero as _fz, sanitize_finite_tree as _sft


def create_warehouse_routes(db, get_current_user, get_tenant_admin, require_tenant) -> dict:
    from utils.permissions import create_permission_checker
    require_permission = create_permission_checker(db, get_current_user)
    router = APIRouter(tags=["warehouses"])

    def _stored_quantity_or_409(value):
        """P595: legacy-poisoned products.quantity must fail CLOSED on
        stock-moving paths. Mongo `$gte` is blind to NaN (a transfer can
        succeed against an unknown stock), TEXT crashed with a bare 500, and
        +inf committed an inf location row before the response crashed."""
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(float(value))):
            raise HTTPException(
                status_code=409,
                detail="كمية المنتج المخزنة تالفة موروثة — راجع الدعم لإصلاح البيانات")
        return float(value)

    # ── Warehouses CRUD ──
    @router.post("/warehouses", status_code=201)
    async def create_warehouse(warehouse: dict, admin: dict = Depends(require_permission("warehouses.edit"))):
        from models.schemas import WarehouseCreate
        w = WarehouseCreate(**warehouse)
        wid = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        from services.code_generator import generate_code
        code = await generate_code(db, "warehouses", "DP", 5, with_year=False)
        doc = {
            "id": wid, "code": code, "name": w.name, "address": w.address or "",
            "phone": w.phone or "", "manager": w.manager or "", "notes": w.notes or "",
            "is_main": w.is_main, "created_at": now,
        }
        if w.is_main:
            # p558: the clear-then-set swap is ONE transaction guarded by the
            # p558_single_main_warehouse partial unique index — two concurrent
            # mains can no longer coexist (a racing loser retries into the
            # clear-then-set sequence and wins cleanly).
            for attempt in range(8):
                try:
                    async with await client.start_session() as tx_session:
                        async with tx_session.start_transaction():
                            await db.warehouses.update_many(
                                {"is_main": True}, {"$set": {"is_main": False}},
                                session=tx_session)
                            await db.warehouses.insert_one(dict(doc), session=tx_session)
                    break
                except DuplicateKeyError:
                    if attempt == 7:
                        raise HTTPException(status_code=409, detail="تعارض تزامن على المخزن الرئيسي — أعد المحاولة")
                    await asyncio.sleep(min(0.9, 0.02 * (2 ** attempt)) * (0.5 + random.random()))
                except PyMongoError as exc:
                    if attempt == 7 or not exc.has_error_label("TransientTransactionError"):
                        raise
                    await asyncio.sleep(min(0.9, 0.02 * (2 ** attempt)) * (0.5 + random.random()))
        else:
            await db.warehouses.insert_one(doc)
        doc.pop("_id", None)
        return doc

    @router.get("/warehouses")
    async def get_warehouses(user: dict = Depends(require_permission("warehouses.view"))):
        return await db.warehouses.find({}, {"_id": 0}).to_list(5000)  # p646-002

    @router.put("/warehouses/{warehouse_id}")
    async def update_warehouse(warehouse_id: str, updates: dict, admin: dict = Depends(require_permission("warehouses.edit"))):
        from models.schemas import WarehouseUpdate
        wh = await db.warehouses.find_one({"id": warehouse_id})
        if not wh:
            raise HTTPException(status_code=404, detail="Warehouse not found")
        update_data = WarehouseUpdate(**updates).model_dump(exclude_unset=True, exclude_none=True)
        if update_data.get("is_main"):
            # p558: atomic swap under the p558_single_main_warehouse index.
            for attempt in range(8):
                try:
                    async with await client.start_session() as tx_session:
                        async with tx_session.start_transaction():
                            await db.warehouses.update_many(
                                {"is_main": True}, {"$set": {"is_main": False}},
                                session=tx_session)
                            await db.warehouses.update_one(
                                {"id": warehouse_id}, {"$set": update_data},
                                session=tx_session)
                    break
                except DuplicateKeyError:
                    if attempt == 7:
                        raise HTTPException(status_code=409, detail="تعارض تزامن على المخزن الرئيسي — أعد المحاولة")
                    await asyncio.sleep(min(0.9, 0.02 * (2 ** attempt)) * (0.5 + random.random()))
                except PyMongoError as exc:
                    if attempt == 7 or not exc.has_error_label("TransientTransactionError"):
                        raise
                    await asyncio.sleep(min(0.9, 0.02 * (2 ** attempt)) * (0.5 + random.random()))
        elif update_data:
            await db.warehouses.update_one({"id": warehouse_id}, {"$set": update_data})
        return await db.warehouses.find_one({"id": warehouse_id}, {"_id": 0})

    @router.delete("/warehouses/{warehouse_id}")
    async def delete_warehouse(warehouse_id: str, admin: dict = Depends(require_permission("warehouses.edit"))):
        # P576: the four link checks + delete now share ONE transaction with a
        # TransientTransactionError retry — and the transfer path write-touches
        # the warehouse doc, so a concurrent transfer either WriteConflicts the
        # delete (retry re-sees the stock rows -> 400) or loses the race and
        # re-reads the deleted warehouse (404). Check-then-act without the tx
        # let a transfer commit orphan stock rows after the checks.
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        wh = await db.warehouses.find_one({"id": warehouse_id}, session=tx_session)
                        if not wh:
                            raise HTTPException(status_code=404, detail="Warehouse not found")
                        if wh.get("is_main"):
                            raise HTTPException(status_code=400, detail="Cannot delete main warehouse")
                        linked_transfer = await db.stock_transfers.find_one({
                            "$or": [{"from_warehouse": warehouse_id}, {"to_warehouse": warehouse_id}],
                        }, {"_id": 1}, session=tx_session)
                        linked_stock = await db.warehouse_stock.find_one(
                            {"warehouse_id": warehouse_id}, {"_id": 1}, session=tx_session)
                        linked_purchase = await db.purchases.find_one(
                            {"warehouse_id": warehouse_id}, {"_id": 1}, session=tx_session)
                        linked_sale = await db.sales.find_one(
                            {"warehouse_id": warehouse_id}, {"_id": 1}, session=tx_session)
                        if linked_transfer or linked_stock or linked_purchase or linked_sale:
                            raise HTTPException(
                                status_code=400,
                                detail="Cannot delete a warehouse with linked stock or movements")
                        await db.warehouses.delete_one({"id": warehouse_id}, session=tx_session)
                        return {"message": "Warehouse deleted successfully"}
            except PyMongoError as exc:
                if attempt == 4 or not exc.has_error_label("TransientTransactionError"):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    # ── Stock Transfers ──
    async def _create_stock_transfer_impl(t, session):
        if t.from_warehouse == t.to_warehouse:
            raise HTTPException(status_code=400, detail="Cannot transfer to the same warehouse")
        from_wh = await db.warehouses.find_one({"id": t.from_warehouse}, session=session)
        to_wh = await db.warehouses.find_one({"id": t.to_warehouse}, session=session)
        if not from_wh or not to_wh:
            raise HTTPException(status_code=404, detail="Warehouse not found")
        # P576: write-touch BOTH warehouse docs inside the transfer tx — a
        # concurrent delete_warehouse then WriteConflicts (one side retries
        # into a clean 400/404) instead of committing orphan stock rows.
        _touch = datetime.now(timezone.utc).isoformat()
        await db.warehouses.update_one(
            {"id": t.from_warehouse},
            {"$set": {"last_stock_movement_at": _touch}}, session=session)
        await db.warehouses.update_one(
            {"id": t.to_warehouse},
            {"$set": {"last_stock_movement_at": _touch}}, session=session)
        product = await db.products.find_one({"id": t.product_id}, session=session)
        if not product:
            raise HTTPException(status_code=404, detail="Product not found")
        product_quantity = _stored_quantity_or_409(product.get("quantity", 0))
        if product_quantity < t.quantity:
            raise HTTPException(status_code=400, detail="Insufficient quantity")
        source_quantity = await adjust_warehouse_stock(
            db, t.product_id, t.from_warehouse, -t.quantity,
            product_quantity_before=product_quantity, session=session,
            initialize_from_product=True,
        )
        destination_quantity = await adjust_warehouse_stock(
            db, t.product_id, t.to_warehouse, t.quantity,
            product_quantity_before=0, session=session,
            initialize_from_product=False,
        )
        now = datetime.now(timezone.utc).isoformat()
        doc = {
            "id": str(uuid.uuid4()), "from_warehouse": t.from_warehouse,
            "from_warehouse_name": from_wh["name"], "to_warehouse": t.to_warehouse,
            "to_warehouse_name": to_wh["name"], "product_id": t.product_id,
            "product_name": product.get("name_ar", product.get("name_en", "")),
            "quantity": t.quantity, "from_quantity": source_quantity,
            "to_quantity": destination_quantity, "created_at": now,
        }
        await db.stock_transfers.insert_one(doc, session=session)
        doc.pop("_id", None)
        return doc

    @router.post("/stock-transfers")
    async def create_stock_transfer(transfer: dict, admin: dict = Depends(require_permission("warehouses.edit"))):
        from models.schemas import StockTransferCreate
        t = StockTransferCreate(**transfer)
        # p558: 8 attempts with jittered backoff — under a 12-way depletion race
        # the 5 fixed-backoff attempts exhausted and the losing transfers died
        # with a bare 500 (WriteConflict) instead of settling as clean 400s.
        for attempt in range(8):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        return await _create_stock_transfer_impl(t, tx_session)
            except DuplicateKeyError:
                if attempt == 7:
                    raise
                await asyncio.sleep(min(0.9, 0.02 * (2 ** attempt)) * (0.5 + random.random()))
            except PyMongoError as exc:
                if attempt == 7 or not exc.has_error_label("TransientTransactionError"):
                    raise
                await asyncio.sleep(min(0.9, 0.02 * (2 ** attempt)) * (0.5 + random.random()))

    @router.get("/stock-transfers")
    async def get_stock_transfers(user: dict = Depends(require_permission("warehouses.view"))):
        _docs = await db.stock_transfers.find({}, {"_id": 0}).sort("created_at", -1).to_list(5000)  # p646-002
        # P604: legacy NaN/inf/TEXT quantities in transfer docs strict-JSON
        # 500'd the whole list — sanitize the three numeric fields.
        for _t in _docs:
            for _f in ("quantity", "from_quantity", "to_quantity"):
                _t[_f] = _fz(_t.get(_f))
        return _docs

    # ── Inventory Sessions ──
    async def _create_inventory_session_impl(s, session):
        existing = await db.inventory_sessions.find_one({"status": "active"}, session=session)
        if existing:
            raise HTTPException(status_code=400, detail="An active inventory session already exists")
        sid = str(uuid.uuid4())
        await db.inventory_session_claims.insert_one(
            {"_id": "active", "session_id": sid}, session=session,
        )
        doc = {
            "id": sid, "name": s.name, "code": s.code or "",
            "family_filter": s.family_filter, "status": "active", "started_at": s.started_at,
            "completed_at": None, "applied_changes": False, "counted_items": s.counted_items or {},
        }
        await db.inventory_sessions.insert_one(doc, session=session)
        doc.pop("_id", None)
        return doc

    @router.post("/inventory-sessions")
    async def create_inventory_session(session: dict, admin: dict = Depends(require_permission("warehouses.edit"))):
        from models.schemas import InventorySessionCreate
        s = InventorySessionCreate(**session)
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        return await _create_inventory_session_impl(s, tx_session)
            except DuplicateKeyError:
                raise HTTPException(status_code=400, detail="An active inventory session already exists")
            except PyMongoError as exc:
                if attempt == 4 or not exc.has_error_label("TransientTransactionError"):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    @router.get("/inventory-sessions")
    async def get_inventory_sessions(user: dict = Depends(require_permission("warehouses.view"))):
        _docs = await db.inventory_sessions.find({}, {"_id": 0}).sort("started_at", -1).to_list(5000)  # p646-002
        # P604: legacy NaN counted_items/adjustments strict-JSON 500'd the
        # sessions list — sanitize the whole doc tree.
        return [_sft(_d) for _d in _docs]

    async def _update_inventory_session_impl(session_id: str, updates: dict, session):
        current = await db.inventory_sessions.find_one({"id": session_id}, session=session)
        if not current:
            raise HTTPException(status_code=404, detail="Inventory session not found")
        if current.get("status") != "active":
            # Completion is exactly once. A repeated request returns the
            # committed session without rewriting products or location stock.
            current.pop("_id", None)
            return current

        from models.schemas import InventorySessionUpdate
        update_data = InventorySessionUpdate(**updates).model_dump(exclude_unset=True, exclude_none=True)
        completing = update_data.get("status") == "completed"
        apply_changes = completing and update_data.get("applied_changes") is True
        counted_items = update_data.get("counted_items", current.get("counted_items", {}))
        if completing:
            update_data["completed_at"] = update_data.get("completed_at") or datetime.now(timezone.utc).isoformat()
            update_data["counted_items"] = counted_items
            update_data["applied_changes"] = apply_changes

        if apply_changes:
            now = datetime.now(timezone.utc).isoformat()
            products = {}
            for product_id in counted_items:
                product = await db.products.find_one({"id": product_id}, session=session)
                if not product:
                    raise HTTPException(status_code=404, detail=f"Inventory product not found: {product_id}")
                products[product_id] = product
            main_warehouse = await db.warehouses.find_one({"is_main": True}, session=session)
            adjustments = []
            for product_id, counted_quantity in counted_items.items():
                product = products[product_id]
                old_quantity = _stored_quantity_or_409(product.get("quantity", 0))
                counted_quantity = float(counted_quantity)
                if main_warehouse:
                    await adjust_warehouse_stock(
                        db, product_id, main_warehouse["id"], counted_quantity - old_quantity,
                        product_quantity_before=old_quantity, session=session,
                        initialize_from_product=True,
                        # p558: the count is GLOBAL but the delta lands on the
                        # main location — when other locations hold stock the
                        # delta can exceed the main row, and blocking the whole
                        # session with a bare 400 stranded it active forever.
                        allow_negative=True,
                    )
                await db.products.update_one(
                    {"id": product_id},
                    {"$set": {"quantity": counted_quantity, "updated_at": now}}, session=session,
                )
                adjustments.append({
                    "product_id": product_id, "old_quantity": old_quantity,
                    "counted_quantity": counted_quantity, "difference": counted_quantity - old_quantity,
                })
            update_data["adjustments"] = adjustments

        if update_data:
            result = await db.inventory_sessions.update_one(
                {"id": session_id, "status": "active"}, {"$set": update_data}, session=session,
            )
            if result.matched_count != 1:
                raise HTTPException(status_code=409, detail="Inventory session changed concurrently")
        if completing:
            await db.inventory_session_claims.delete_one(
                {"_id": "active", "session_id": session_id}, session=session,
            )
        updated = await db.inventory_sessions.find_one({"id": session_id}, {"_id": 0}, session=session)
        return updated

    @router.put("/inventory-sessions/{session_id}")
    async def update_inventory_session(session_id: str, updates: dict, admin: dict = Depends(require_permission("warehouses.edit"))):
        # Validate before opening a transaction so malformed counts are 422,
        # including non-finite numbers and negative quantities.
        from models.schemas import InventorySessionUpdate
        InventorySessionUpdate(**updates)
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        return await _update_inventory_session_impl(session_id, updates, tx_session)
            except (DuplicateKeyError, PyMongoError) as exc:
                if attempt == 4 or (
                    not isinstance(exc, DuplicateKeyError)
                    and not exc.has_error_label("TransientTransactionError")
                ):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    async def _delete_inventory_session_impl(session_id: str, session):
        result = await db.inventory_sessions.delete_one({"id": session_id}, session=session)
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="Inventory session not found")
        await db.inventory_session_claims.delete_one(
            {"_id": "active", "session_id": session_id}, session=session,
        )
        return {"message": "Inventory session deleted successfully"}

    @router.delete("/inventory-sessions/{session_id}")
    async def delete_inventory_session(session_id: str, admin: dict = Depends(require_permission("warehouses.edit"))):
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        return await _delete_inventory_session_impl(session_id, tx_session)
            except PyMongoError as exc:
                if attempt == 4 or not exc.has_error_label("TransientTransactionError"):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    return router
