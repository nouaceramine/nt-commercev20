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
        from utils.plan_limits import enforce_plan_limit as _enforce_lim
        await _enforce_lim(admin.get("tenant_id"), "max_warehouses", "warehouses", "المخازن")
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
    async def _planned_inventory_product_ids(s, session):
        """Resolve a frozen count plan. Random counts default to recipe
        ingredients; explicit tracked products/families narrow that pool."""
        query = {"is_non_stockable": {"$ne": True}}
        explicit_ids = list(s.item_ids or [])
        if s.session_type == "manual" and not explicit_ids and not s.counted_items:
            # Preserve the legacy open manual count. Only planned session types
            # freeze a product list and capture a full opening system snapshot.
            return [], []
        if explicit_ids:
            query["id"] = {"$in": explicit_ids}
        if s.family_filter and s.family_filter != "all":
            query["family_id"] = s.family_filter

        settings = await db.settings.find_one({"id": "cost_control"}, session=session) or {}
        tracked_products = settings.get("tracked_product_ids") or []
        tracked_families = settings.get("tracked_family_ids") or []
        tracking = []
        if not explicit_ids and (tracked_products or tracked_families):
            tracking = []
            if tracked_products:
                tracking.append({"id": {"$in": tracked_products}})
            if tracked_families:
                tracking.append({"family_id": {"$in": tracked_families}})
            query["$or"] = tracking

        if s.session_type == "random_daily" and not explicit_ids and not tracking:
            ingredient_ids = set()
            cursor = db.recipes.find({}, {"_id": 0, "components.product_id": 1}, session=session)
            async for recipe in cursor:
                for component in recipe.get("components") or []:
                    if component.get("product_id"):
                        ingredient_ids.add(component["product_id"])
            if ingredient_ids:
                query["id"] = {"$in": sorted(ingredient_ids)}

        products = await db.products.find(query, {"_id": 0}).sort("id", 1).to_list(10000)
        if explicit_ids:
            found = {p.get("id") for p in products}
            missing = sorted(set(explicit_ids) - found)
            if missing:
                raise HTTPException(status_code=404, detail=f"Inventory product not found: {missing[0]}")
            return explicit_ids, products
        ids = [p["id"] for p in products]
        if s.session_type == "random_daily" and ids:
            minimum = int(settings.get("daily_random_min", 8) or 8)
            maximum = int(settings.get("daily_random_max", 12) or 12)
            target = min(len(ids), random.SystemRandom().randint(minimum, maximum))
            selected = set(random.SystemRandom().sample(ids, target))
            products = [p for p in products if p["id"] in selected]
            ids = [p["id"] for p in products]
        return ids, products

    async def _insert_inventory_snapshots(
            session_id, session_type, products, quantities, source, counted_at,
            admin, warehouse_id, session):
        """Write immutable quantity+cost evidence in the caller's transaction."""
        product_map = {p["id"]: p for p in products}
        fallback_costs = {}
        cursor = db.recipes.find(
            {"components.product_id": {"$in": list(product_map)}},
            {"_id": 0, "components": 1}, session=session,
        )
        async for recipe in cursor:
            for component in recipe.get("components") or []:
                pid = component.get("product_id")
                if pid in product_map and pid not in fallback_costs:
                    fallback_costs[pid] = component.get("unit_cost") or 0
        now = datetime.now(timezone.utc).isoformat()
        docs = []
        for product_id, product in product_map.items():
            quantity = quantities.get(product_id, product.get("quantity", 0))
            quantity = _stored_quantity_or_409(quantity)
            raw_cost = product.get("purchase_price", 0)
            if (not isinstance(raw_cost, (int, float)) or isinstance(raw_cost, bool)
                    or not math.isfinite(float(raw_cost))):
                raise HTTPException(status_code=409, detail="سعر شراء المكوّن المخزن تالف موروث")
            cost_source = "product_purchase_price"
            unit_cost = float(raw_cost or 0)
            if unit_cost <= 0 and fallback_costs.get(product_id):
                unit_cost = float(fallback_costs[product_id])
                cost_source = "recipe_fallback"
            elif unit_cost <= 0:
                cost_source = "zero"
            docs.append({
                "id": str(uuid.uuid4()), "session_id": session_id,
                "product_id": product_id, "warehouse_id": warehouse_id or "",
                "session_type": session_type, "quantity": quantity,
                "unit_of_measure": product.get("unit_of_measure") or product.get("unit") or "",
                "unit_cost": unit_cost, "purchase_price": float(raw_cost or 0),
                "cost_source": cost_source, "source": source,
                "counted_at": counted_at,
                "counted_by_id": admin.get("id", ""),
                "counted_by_name": admin.get("name", ""),
                "created_at": now,
            })
        if docs:
            await db.inventory_stock_snapshots.insert_many(docs, session=session)
        return [d["id"] for d in docs]

    async def _create_inventory_session_impl(s, admin, session):
        existing = await db.inventory_sessions.find_one({"status": "active"}, session=session)
        if existing:
            raise HTTPException(status_code=400, detail="An active inventory session already exists")
        sid = str(uuid.uuid4())
        await db.inventory_session_claims.insert_one(
            {"_id": "active", "session_id": sid}, session=session,
        )
        planned_ids, planned_products = await _planned_inventory_product_ids(s, session)
        if s.session_type in ("random_daily", "full_weekly", "full_monthly") and not planned_ids:
            raise HTTPException(status_code=400, detail="لا توجد منتجات مطابقة لخطة الجرد")
        if not planned_ids and s.counted_items:
            planned_ids = sorted(s.counted_items)
            planned_products = await db.products.find(
                {"id": {"$in": planned_ids}}, {"_id": 0}, session=session,
            ).to_list(len(planned_ids))
        if set(s.counted_items or {}) - set(planned_ids) and planned_ids:
            raise HTTPException(status_code=400, detail="توجد منتجات خارج خطة الجرد")
        now = datetime.now(timezone.utc).isoformat()
        main_warehouse = await db.warehouses.find_one({"is_main": True}, session=session)
        quantities = {pid: s.counted_items.get(pid) for pid in planned_ids}
        # For a fresh planned count the system evidence is the CURRENT stock,
        # not a client-supplied historical quantity or timestamp.
        for product in planned_products:
            if quantities.get(product["id"]) is None:
                quantities[product["id"]] = product.get("quantity", 0)
        system_snapshot_ids = await _insert_inventory_snapshots(
            sid, s.session_type, planned_products, quantities, "system", now,
            admin, (main_warehouse or {}).get("id", ""), session,
        )
        settings = await db.settings.find_one({"id": "cost_control"}, session=session) or {}
        doc = {
            "id": sid, "name": s.name.strip(), "code": s.code or "",
            "family_filter": s.family_filter, "status": "active", "started_at": s.started_at,
            "created_at": now, "completed_at": None, "applied_changes": False,
            "counted_items": s.counted_items or {}, "session_type": s.session_type,
            "item_ids": planned_ids, "count_timestamps": {"started_at": now, "last_saved_at": None, "completed_at": None},
            "created_by_id": admin.get("id", ""), "created_by_name": admin.get("name", ""),
            "approved_by_id": "", "approved_by_name": "", "approved_at": None,
            "system_snapshot_ids": system_snapshot_ids, "snapshot_ids": [], "version": 1,
            "plan_target_min": int(settings.get("daily_random_min", 8) or 8) if s.session_type == "random_daily" else None,
            "plan_target_max": int(settings.get("daily_random_max", 12) or 12) if s.session_type == "random_daily" else None,
        }
        doc["plan_shortfall"] = max(0, doc["plan_target_min"] - len(planned_ids)) if s.session_type == "random_daily" else 0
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
                        return await _create_inventory_session_impl(s, admin, tx_session)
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

    async def _update_inventory_session_impl(session_id: str, updates: dict, admin: dict, session):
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
        planned_ids = set(current.get("item_ids") or [])
        outside_plan = set(counted_items) - planned_ids
        if planned_ids and outside_plan:
            raise HTTPException(status_code=400, detail="توجد منتجات خارج خطة الجرد")
        server_now = datetime.now(timezone.utc).isoformat()
        if "counted_items" in update_data or completing:
            update_data["count_timestamps"] = {
                **(current.get("count_timestamps") or {}),
                "last_saved_at": server_now,
                **({"completed_at": server_now} if completing else {}),
            }
        if completing:
            update_data["completed_at"] = server_now
            update_data["counted_items"] = counted_items
            update_data["applied_changes"] = apply_changes
            update_data["approved_at"] = server_now
            update_data["approved_by_id"] = admin.get("id", "")
            update_data["approved_by_name"] = admin.get("name", "")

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

        if completing:
            if not apply_changes:
                products_list = await db.products.find(
                    {"id": {"$in": list(counted_items)}}, {"_id": 0}, session=session,
                ).to_list(len(counted_items))
                products = {p["id"]: p for p in products_list}
                missing = set(counted_items) - set(products)
                if missing:
                    raise HTTPException(status_code=404, detail=f"Inventory product not found: {sorted(missing)[0]}")
                main_warehouse = await db.warehouses.find_one({"is_main": True}, session=session)
            snapshot_ids = await _insert_inventory_snapshots(
                session_id, current.get("session_type", "manual"),
                list(products.values()), counted_items, "physical", server_now,
                admin, (main_warehouse or {}).get("id", ""), session,
            )
            update_data["snapshot_ids"] = snapshot_ids

        if update_data:
            result = await db.inventory_sessions.update_one(
                {"id": session_id, "status": "active"},
                {"$set": update_data, "$inc": {"version": 1}}, session=session,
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
                        return await _update_inventory_session_impl(session_id, updates, admin, tx_session)
            except (DuplicateKeyError, PyMongoError) as exc:
                if attempt == 4 or (
                    not isinstance(exc, DuplicateKeyError)
                    and not exc.has_error_label("TransientTransactionError")
                ):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    async def _delete_inventory_session_impl(session_id: str, session):
        current = await db.inventory_sessions.find_one({"id": session_id}, session=session)
        if not current:
            raise HTTPException(status_code=404, detail="Inventory session not found")
        if current.get("status") == "completed" or current.get("snapshot_ids"):
            raise HTTPException(status_code=409, detail="الجرد المعتمد دليل تاريخي غير قابل للحذف")
        await db.inventory_stock_snapshots.delete_many({"session_id": session_id}, session=session)
        result = await db.inventory_sessions.delete_one({"id": session_id, "status": "active"}, session=session)
        if result.deleted_count == 0:
            raise HTTPException(status_code=409, detail="Inventory session changed concurrently")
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
