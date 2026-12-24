"""Administrative API for cost control phases 1, 2 and 3."""
import asyncio
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pymongo.errors import DuplicateKeyError, PyMongoError

from config.database import client
from models.schemas.cost_control import (
    CostControlSettings, CostControlSettingsUpdate, GapClassificationUpdate,
    UsageReportGenerate,
)
from models.schemas.profitability import (
    FixedCostCreate, FixedCostUpdate, ProfitabilityReportGenerate,
    ProfitabilitySettings, ProfitabilitySettingsUpdate,
)
from models.schemas.operations import (
    ForecastGenerate, OperationsSettings, OperationsSettingsUpdate,
    PurchaseDraftCreate, PurchaseRecommendationGenerate,
)
from services.operations import (
    build_daily_dashboard, build_demand_forecast, build_purchase_recommendations,
    create_purchase_drafts, ensure_operations_indexes, get_operations_settings,
    save_demand_forecast, save_purchase_recommendations,
)
from services.profitability import (
    build_profitability_report, ensure_profitability_indexes,
    get_profitability_settings, save_profitability_report,
)
from services.cost_control import (
    _iso, _utc_now, build_usage_report, ensure_cost_control_indexes,
    get_cost_control_settings, get_purchase_price_quality, resolve_period,
    save_usage_report,
)


async def run_transaction(operation):
    """Commit both the business document and its audit record, or neither."""
    for attempt in range(5):
        try:
            async with await client.start_session() as tx_session:
                async with tx_session.start_transaction():
                    return await operation(tx_session)
        except (DuplicateKeyError, PyMongoError) as exc:
            if attempt == 4 or (
                not isinstance(exc, DuplicateKeyError)
                and not exc.has_error_label("TransientTransactionError")
            ):
                raise
            await asyncio.sleep(0.02 * (2 ** attempt))


def create_cost_control_routes(db, get_current_user, get_tenant_admin):
    router = APIRouter(prefix="/cost-control", tags=["cost-control"])

    @router.get("/settings")
    async def read_settings(admin: dict = Depends(get_tenant_admin)):
        return await get_cost_control_settings(db)

    @router.put("/settings")
    async def update_settings(data: CostControlSettingsUpdate, admin: dict = Depends(get_tenant_admin)):
        current = await get_cost_control_settings(db)
        changes = data.model_dump(exclude_unset=True, exclude_none=True)
        try:
            validated = CostControlSettings(**{**current, **changes}).model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        now = _utc_now().isoformat()
        doc = {
            "id": "cost_control", **validated, "updated_at": now,
            "updated_by_id": admin.get("id", ""), "updated_by_name": admin.get("name", ""),
        }
        await db.settings.update_one({"id": "cost_control"}, {"$set": doc}, upsert=True)
        await db.audit_log.insert_one({
            "id": str(uuid.uuid4()), "action": "cost_control_settings_updated",
            "entity_type": "settings", "entity_id": "cost_control",
            "performed_by_id": admin.get("id", ""), "performed_by": admin.get("name", ""),
            "before": current, "after": validated, "created_at": now,
        })
        return validated

    @router.post("/reports/generate")
    async def generate_report(data: UsageReportGenerate, admin: dict = Depends(get_tenant_admin)):
        await ensure_cost_control_indexes(db)
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        calculated = await build_usage_report(
                            db, data.period_type, data.anchor_date, admin, session=tx_session,
                        )
                        return await save_usage_report(db, calculated, admin, session=tx_session)
            except (DuplicateKeyError, PyMongoError) as exc:
                if attempt == 4 or (
                    not isinstance(exc, DuplicateKeyError)
                    and not exc.has_error_label("TransientTransactionError")
                ):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    @router.get("/reports")
    async def list_reports(
        period_type: str | None = Query(default=None, pattern="^(daily|weekly|monthly)$"),
        limit: int = Query(default=30, ge=1, le=100),
        admin: dict = Depends(get_tenant_admin),
    ):
        query = {"period_type": period_type} if period_type else {}
        return await db.usage_variance_reports.find(query, {"_id": 0, "rows": 0}).sort(
            "period_start", -1,
        ).to_list(limit)

    @router.get("/reports/{report_id}")
    async def read_report(report_id: str, admin: dict = Depends(get_tenant_admin)):
        report = await db.usage_variance_reports.find_one({"id": report_id}, {"_id": 0})
        if not report:
            raise HTTPException(status_code=404, detail="التقرير غير موجود")
        return report

    @router.patch("/reports/{report_id}/rows/{product_id}")
    async def classify_gap(
        report_id: str, product_id: str, data: GapClassificationUpdate,
        admin: dict = Depends(get_tenant_admin),
    ):
        now = _utc_now().isoformat()
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        report = await db.usage_variance_reports.find_one({"id": report_id}, session=tx_session)
                        if not report:
                            raise HTTPException(status_code=404, detail="التقرير غير موجود")
                        row = next((r for r in report.get("rows") or [] if r.get("product_id") == product_id), None)
                        if not row:
                            raise HTTPException(status_code=404, detail="المكوّن غير موجود في التقرير")
                        update = {
                            "rows.$.gap_reason": data.gap_reason,
                            "rows.$.reason_note": data.reason_note,
                            "rows.$.classified_by_id": admin.get("id", ""),
                            "rows.$.classified_by_name": admin.get("name", ""),
                            "rows.$.classified_at": now, "updated_at": now,
                        }
                        result = await db.usage_variance_reports.update_one(
                            {"id": report_id, "rows.product_id": product_id},
                            {"$set": update, "$inc": {"version": 1}}, session=tx_session,
                        )
                        if result.matched_count != 1:
                            raise HTTPException(status_code=409, detail="تغير التقرير بالتزامن — أعد المحاولة")
                        await db.audit_log.insert_one({
                            "id": str(uuid.uuid4()), "action": "cost_control_gap_classified",
                            "entity_type": "usage_variance_report", "entity_id": report_id,
                            "entity_ref": product_id, "gap_reason": data.gap_reason,
                            "reason_note": data.reason_note, "gap_qty": row.get("gap_qty"),
                            "gap_pct": row.get("gap_pct"), "input_hash": report.get("input_hash"),
                            "performed_by_id": admin.get("id", ""), "performed_by": admin.get("name", ""),
                            "created_at": now,
                        }, session=tx_session)
                        return {"ok": True, "classified_at": now, "gap_reason": data.gap_reason}
            except PyMongoError as exc:
                if attempt == 4 or not exc.has_error_label("TransientTransactionError"):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    @router.get("/data-quality/purchase-prices")
    async def purchase_price_quality(admin: dict = Depends(get_tenant_admin)):
        return await get_purchase_price_quality(db)

    @router.get("/snapshots")
    async def report_snapshots(
        session_id: str = Query(min_length=1, max_length=120),
        admin: dict = Depends(get_tenant_admin),
    ):
        return await db.inventory_stock_snapshots.find(
            {"session_id": session_id}, {"_id": 0},
        ).sort([("product_id", 1), ("source", 1)]).to_list(None)

    @router.get("/overview")
    async def overview(admin: dict = Depends(get_tenant_admin)):
        latest = await db.usage_variance_reports.find_one(
            {}, {"_id": 0, "rows": 0}, sort=[("period_start", -1)],
        )
        settings = await get_cost_control_settings(db)
        quality = await get_purchase_price_quality(db)
        return {
            "latest_report": latest, "settings": settings,
            "zero_purchase_price_count": quality["count"],
        }

    @router.get("/inventory-plan")
    async def inventory_plan(admin: dict = Depends(get_tenant_admin)):
        settings = await get_cost_control_settings(db)
        now = _utc_now()
        result = {"settings": settings, "periods": {}}
        for period_type, session_type in (
            ("daily", "random_daily"), ("weekly", "full_weekly"), ("monthly", "full_monthly"),
        ):
            start, end = resolve_period(period_type, None, settings["timezone"], now=now)
            completed = await db.inventory_sessions.find_one({
                "session_type": session_type, "status": "completed",
                "completed_at": {"$gte": _iso(start), "$lt": _iso(end)},
            }, {"_id": 0, "id": 1, "name": 1, "completed_at": 1, "item_ids": 1})
            result["periods"][period_type] = {
                "session_type": session_type, "period_start": _iso(start), "period_end": _iso(end),
                "completed": bool(completed), "last_session": completed,
            }
        return result

    @router.get("/profitability/settings")
    async def read_profitability_settings(admin: dict = Depends(get_tenant_admin)):
        return await get_profitability_settings(db)

    @router.put("/profitability/settings")
    async def update_profitability_settings(
        data: ProfitabilitySettingsUpdate, admin: dict = Depends(get_tenant_admin),
    ):
        changes = data.model_dump(exclude_unset=True, exclude_none=True)
        now = _utc_now().isoformat()

        async def operation(tx_session):
            current = await get_profitability_settings(db, session=tx_session)
            try:
                validated = ProfitabilitySettings(**{**current, **changes}).model_dump()
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc))
            await db.settings.update_one({"id": "profitability"}, {"$set": {
                "id": "profitability", **validated, "updated_at": now,
                "updated_by_id": admin.get("id", ""), "updated_by_name": admin.get("name", ""),
            }}, upsert=True, session=tx_session)
            await db.audit_log.insert_one({
                "id": str(uuid.uuid4()), "action": "profitability_settings_updated",
                "entity_type": "settings", "entity_id": "profitability",
                "performed_by_id": admin.get("id", ""), "performed_by": admin.get("name", ""),
                "before": current, "after": validated, "created_at": now,
            }, session=tx_session)
            return validated

        return await run_transaction(operation)

    @router.get("/fixed-costs")
    async def list_fixed_costs(
        include_inactive: bool = Query(default=False),
        admin: dict = Depends(get_tenant_admin),
    ):
        query = {} if include_inactive else {"is_active": {"$ne": False}}
        return await db.cost_fixed_entries.find(query, {"_id": 0}).sort(
            [("is_active", -1), ("name_ar", 1)],
        ).to_list(10000)

    @router.post("/fixed-costs", status_code=201)
    async def create_fixed_cost(data: FixedCostCreate, admin: dict = Depends(get_tenant_admin)):
        await ensure_profitability_indexes(db)
        now = _utc_now().isoformat()
        doc = {
            "id": str(uuid.uuid4()), **data.model_dump(), "is_active": True, "version": 1,
            "created_at": now, "created_by_id": admin.get("id", ""),
            "created_by_name": admin.get("name", ""), "updated_at": now,
            "updated_by_id": admin.get("id", ""), "updated_by_name": admin.get("name", ""),
        }

        async def operation(tx_session):
            await db.cost_fixed_entries.insert_one(doc, session=tx_session)
            await db.audit_log.insert_one({
                "id": str(uuid.uuid4()), "action": "fixed_cost_created",
                "entity_type": "cost_fixed_entry", "entity_id": doc["id"],
                "performed_by_id": admin.get("id", ""), "performed_by": admin.get("name", ""),
                "after": data.model_dump(), "created_at": now,
            }, session=tx_session)
            return {key: value for key, value in doc.items() if key != "_id"}

        return await run_transaction(operation)

    @router.put("/fixed-costs/{entry_id}")
    async def update_fixed_cost(
        entry_id: str, data: FixedCostUpdate, admin: dict = Depends(get_tenant_admin),
    ):
        changes = data.model_dump(exclude_unset=True)
        now = _utc_now().isoformat()

        async def operation(tx_session):
            existing = await db.cost_fixed_entries.find_one(
                {"id": entry_id, "is_active": {"$ne": False}}, {"_id": 0}, session=tx_session,
            )
            if not existing:
                raise HTTPException(status_code=404, detail="التكلفة الثابتة غير موجودة")
            base = {key: existing.get(key) for key in FixedCostCreate.model_fields}
            try:
                validated = FixedCostCreate(**{**base, **changes}).model_dump()
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc))
            result = await db.cost_fixed_entries.update_one(
                {"id": entry_id, "version": existing.get("version", 1)},
                {"$set": {
                    **validated, "updated_at": now, "updated_by_id": admin.get("id", ""),
                    "updated_by_name": admin.get("name", ""),
                }, "$inc": {"version": 1}}, session=tx_session,
            )
            if result.matched_count != 1:
                raise HTTPException(status_code=409, detail="تغيرت التكلفة بالتزامن — أعد المحاولة")
            await db.audit_log.insert_one({
                "id": str(uuid.uuid4()), "action": "fixed_cost_updated",
                "entity_type": "cost_fixed_entry", "entity_id": entry_id,
                "performed_by_id": admin.get("id", ""), "performed_by": admin.get("name", ""),
                "before": base, "after": validated, "created_at": now,
            }, session=tx_session)
            return await db.cost_fixed_entries.find_one(
                {"id": entry_id}, {"_id": 0}, session=tx_session,
            )

        return await run_transaction(operation)

    @router.delete("/fixed-costs/{entry_id}")
    async def deactivate_fixed_cost(entry_id: str, admin: dict = Depends(get_tenant_admin)):
        now = _utc_now().isoformat()

        async def operation(tx_session):
            existing = await db.cost_fixed_entries.find_one(
                {"id": entry_id, "is_active": {"$ne": False}}, {"_id": 0}, session=tx_session,
            )
            if not existing:
                raise HTTPException(status_code=404, detail="التكلفة الثابتة غير موجودة")
            result = await db.cost_fixed_entries.update_one(
                {"id": entry_id, "version": existing.get("version", 1)},
                {"$set": {
                    "is_active": False, "deleted_at": now, "deleted_by_id": admin.get("id", ""),
                    "deleted_by_name": admin.get("name", ""),
                }, "$inc": {"version": 1}}, session=tx_session,
            )
            if result.matched_count != 1:
                raise HTTPException(status_code=409, detail="تغيرت التكلفة بالتزامن — أعد المحاولة")
            await db.audit_log.insert_one({
                "id": str(uuid.uuid4()), "action": "fixed_cost_deactivated",
                "entity_type": "cost_fixed_entry", "entity_id": entry_id,
                "performed_by_id": admin.get("id", ""), "performed_by": admin.get("name", ""),
                "before": existing, "created_at": now,
            }, session=tx_session)
            return {"ok": True, "id": entry_id, "is_active": False}

        return await run_transaction(operation)

    @router.post("/profitability/reports/generate")
    async def generate_profitability_report(
        data: ProfitabilityReportGenerate, admin: dict = Depends(get_tenant_admin),
    ):
        await ensure_profitability_indexes(db)
        for attempt in range(5):
            try:
                async with await client.start_session() as tx_session:
                    async with tx_session.start_transaction():
                        calculated = await build_profitability_report(
                            db, data.period_type, data.anchor_date, admin, session=tx_session,
                        )
                        return await save_profitability_report(db, calculated, admin, session=tx_session)
            except (DuplicateKeyError, PyMongoError) as exc:
                if attempt == 4 or (
                    not isinstance(exc, DuplicateKeyError)
                    and not exc.has_error_label("TransientTransactionError")
                ):
                    raise
                await asyncio.sleep(0.02 * (2 ** attempt))

    @router.get("/profitability/reports")
    async def list_profitability_reports(
        period_type: str | None = Query(default=None, pattern="^(daily|weekly|monthly)$"),
        limit: int = Query(default=30, ge=1, le=100),
        admin: dict = Depends(get_tenant_admin),
    ):
        query = {"period_type": period_type} if period_type else {}
        return await db.profitability_reports.find(query, {"_id": 0, "dishes": 0}).sort(
            "period_start", -1,
        ).to_list(limit)

    @router.get("/profitability/reports/{report_id}")
    async def read_profitability_report(report_id: str, admin: dict = Depends(get_tenant_admin)):
        report = await db.profitability_reports.find_one({"id": report_id}, {"_id": 0})
        if not report:
            raise HTTPException(status_code=404, detail="تقرير الربحية غير موجود")
        return report

    @router.get("/operations/settings")
    async def read_operations_settings(admin: dict = Depends(get_tenant_admin)):
        return await get_operations_settings(db)

    @router.put("/operations/settings")
    async def update_operations_settings(
        data: OperationsSettingsUpdate, admin: dict = Depends(get_tenant_admin),
    ):
        changes = data.model_dump(exclude_unset=True, exclude_none=True)
        now = _utc_now().isoformat()

        async def operation(tx_session):
            current = await get_operations_settings(db, session=tx_session)
            try:
                validated = OperationsSettings(**{**current, **changes}).model_dump()
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc))
            await db.settings.update_one({"id": "operations"}, {"$set": {
                "id": "operations", **validated, "updated_at": now,
                "updated_by_id": admin.get("id", ""), "updated_by_name": admin.get("name", ""),
            }}, upsert=True, session=tx_session)
            await db.audit_log.insert_one({
                "id": str(uuid.uuid4()), "action": "operations_settings_updated",
                "entity_type": "settings", "entity_id": "operations",
                "performed_by_id": admin.get("id", ""), "performed_by": admin.get("name", ""),
                "before": current, "after": validated, "created_at": now,
            }, session=tx_session)
            return validated

        return await run_transaction(operation)

    @router.post("/purchase-recommendations/generate")
    async def generate_purchase_recommendations(
        data: PurchaseRecommendationGenerate, admin: dict = Depends(get_tenant_admin),
    ):
        await ensure_operations_indexes(db)

        async def operation(tx_session):
            calculated = await build_purchase_recommendations(
                db, source_report_id=data.source_report_id, admin=admin, session=tx_session,
            )
            return await save_purchase_recommendations(db, calculated, admin, session=tx_session)

        return await run_transaction(operation)

    @router.get("/purchase-recommendations")
    async def list_purchase_recommendations(
        limit: int = Query(default=30, ge=1, le=100),
        admin: dict = Depends(get_tenant_admin),
    ):
        return await db.purchase_recommendations.find(
            {}, {"_id": 0, "rows": 0},
        ).sort("created_at", -1).to_list(limit)

    @router.get("/purchase-recommendations/{recommendation_id}")
    async def read_purchase_recommendation(
        recommendation_id: str, admin: dict = Depends(get_tenant_admin),
    ):
        report = await db.purchase_recommendations.find_one(
            {"id": recommendation_id}, {"_id": 0},
        )
        if not report:
            raise HTTPException(status_code=404, detail="تقرير توصيات الشراء غير موجود")
        links = await db.purchase_recommendation_drafts.find(
            {"recommendation_id": recommendation_id}, {"_id": 0},
        ).to_list(5000)
        purchases = await db.purchases.find(
            {"id": {"$in": sorted({link["purchase_id"] for link in links})}},
            {"_id": 0, "id": 1, "invoice_number": 1, "stock_status": 1, "financial_status": 1},
        ).to_list(len(links)) if links else []
        purchase_map = {purchase["id"]: purchase for purchase in purchases}
        link_by_product = {link.get("product_id"): link for link in links}
        for row in report.get("rows") or []:
            link = link_by_product.get(row.get("product_id")) or {}
            purchase = purchase_map.get(link.get("purchase_id")) or {}
            row["draft_purchase_id"] = purchase.get("id")
            row["draft_invoice_number"] = purchase.get("invoice_number")
            row["draft_stock_status"] = purchase.get("stock_status")
        return report

    @router.post("/purchase-recommendations/{recommendation_id}/create-drafts")
    async def convert_recommendation_to_drafts(
        recommendation_id: str, data: PurchaseDraftCreate,
        admin: dict = Depends(get_tenant_admin),
    ):
        await ensure_operations_indexes(db)

        async def operation(tx_session):
            return await create_purchase_drafts(
                db, recommendation_id, data, admin, session=tx_session,
            )

        return await run_transaction(operation)

    @router.post("/forecasts/generate")
    async def generate_demand_forecast(
        data: ForecastGenerate, admin: dict = Depends(get_tenant_admin),
    ):
        await ensure_operations_indexes(db)

        async def operation(tx_session):
            calculated = await build_demand_forecast(db, data, admin=admin, session=tx_session)
            return await save_demand_forecast(db, calculated, admin, session=tx_session)

        return await run_transaction(operation)

    @router.get("/forecasts")
    async def list_demand_forecasts(
        limit: int = Query(default=30, ge=1, le=100),
        admin: dict = Depends(get_tenant_admin),
    ):
        return await db.demand_forecasts.find({}, {
            "_id": 0, "dish_forecasts": 0, "ingredient_forecasts": 0,
            "fixed_cost_snapshots": 0, "employee_snapshots": 0,
        }).sort("created_at", -1).to_list(limit)

    @router.get("/forecasts/{forecast_id}")
    async def read_demand_forecast(
        forecast_id: str, admin: dict = Depends(get_tenant_admin),
    ):
        forecast = await db.demand_forecasts.find_one({"id": forecast_id}, {"_id": 0})
        if not forecast:
            raise HTTPException(status_code=404, detail="تقرير التنبؤ غير موجود")
        return forecast

    @router.get("/daily-dashboard")
    async def daily_dashboard(admin: dict = Depends(get_tenant_admin)):
        return await build_daily_dashboard(db)

    return router
