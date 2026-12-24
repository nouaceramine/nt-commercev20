"""Administrative API for phase-1 cost control."""
import asyncio
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pymongo.errors import DuplicateKeyError, PyMongoError

from config.database import client
from models.schemas.cost_control import (
    CostControlSettings, CostControlSettingsUpdate, GapClassificationUpdate,
    UsageReportGenerate,
)
from services.cost_control import (
    _iso, _utc_now, build_usage_report, ensure_cost_control_indexes,
    get_cost_control_settings, get_purchase_price_quality, resolve_period,
    save_usage_report,
)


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

    return router
