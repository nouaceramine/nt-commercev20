"""
Notifications Routes - Extracted from legacy_inline_routes.py
"""
from fastapi import APIRouter, HTTPException, Depends, UploadFile, File, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from typing import Optional, List
from datetime import datetime, timezone, timedelta
from utils.inventory_queries import low_stock_filter, fefo_projection
from utils.money import finite_or_zero as _fz  # p615-005
import math
import uuid
import io
import logging
from openpyxl import Workbook, load_workbook
from pymongo.errors import DuplicateKeyError, PyMongoError


def _is_transient_tx(exc) -> bool:
    # p522-006: retryable multi-document transaction errors
    try:
        return bool(exc.has_error_label("TransientTransactionError")) or \
            bool(exc.has_error_label("UnknownTransactionCommitResult"))
    except Exception:
        return False


logger = logging.getLogger(__name__)

_GEN_THROTTLE = {}  # p674: {tenant_id: last_epoch_seconds}


PRODUCT_EXCEL_HEADERS = [
    "الباركود", "الاسم (عربي)", "الاسم (إنجليزي)", "الوصف (عربي)",
    "الوصف (إنجليزي)", "سعر الشراء", "سعر الجملة", "سعر التجزئة",
    "الكمية", "حد المخزون المنخفض", "الموديلات المتوافقة", "رابط الصورة",
]


def validate_product_excel_headers(header: list) -> list:
    cleaned = [str(value).strip() if value is not None else "" for value in header]
    non_empty = [value for value in cleaned if value]
    if not non_empty:
        raise HTTPException(status_code=400, detail="الملف فارغ أو بلا صف عناوين")
    if len(set(non_empty)) != len(non_empty):
        raise HTTPException(status_code=400, detail="يوجد تكرار في عناوين أعمدة Excel")
    if "الاسم (عربي)" not in cleaned and "الاسم (إنجليزي)" not in cleaned:
        raise HTTPException(status_code=400, detail="عمود اسم المنتج مطلوب")
    return cleaned


def set_product_excel_cell(cell, value):
    """Keep user-controlled text as text, including spreadsheet formula prefixes."""
    cell.value = value
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
        cell.data_type = "s"
    return cell


def create_notifications_routes(db, require_tenant, get_tenant_admin, get_current_user, DEFAULT_PERMISSIONS) -> dict:
    """Create notifications routes"""
    from utils.permissions import create_cashier_block
    router = APIRouter()
    block_cashier = create_cashier_block(get_current_user)

    # ============ NOTIFICATIONS ============

    @router.get("/notifications")
    async def get_notifications(user: dict = Depends(require_tenant)):
        """Get all notifications for current user"""
        notifications = await db.notifications.find(
            {"channel": {"$ne": "smart"}, "$or": [{"user_id": user["id"]}, {"user_id": None}]},
            {"_id": 0}
        ).sort("created_at", -1).to_list(50)
        # p643: توحيد المخطط القديم (message_ar/read) مع الجديد (title/message/is_read)
        # كي لا تظهر أسطر فارغة في جرس الإشعارات
        for n in notifications:
            if not n.get("title") and (n.get("message_ar") or n.get("message_en")):
                n["title"] = n.get("message_ar") or n.get("message_en")
            if not n.get("message"):
                n["message"] = n.get("title") or ""
            if "is_read" not in n:
                n["is_read"] = bool(n.get("read"))
        return notifications

    @router.post("/notifications")
    async def create_notification(
        title: str = Query(max_length=300),  # p578-007
        message: str = Query(max_length=2000),
        notification_type: str = "info",
        user_id: Optional[str] = None,
        user: dict = Depends(require_tenant)
    ):
        """Create a notification"""
        # p518: validate inputs; broadcasting (user_id=None) is admin/manager-only,
        # a non-admin may only target himself. insert_one mutates the dict with an
        # ObjectId — return a pristine copy so serialization cannot 500.
        title = (title or "").strip()
        message = (message or "").strip()
        if not title or not message:
            raise HTTPException(status_code=400, detail="العنوان والرسالة مطلوبان")
        if notification_type not in ("info", "warning", "error", "debt", "success"):
            raise HTTPException(status_code=400, detail="نوع إشعار غير معروف")
        is_admin = user.get("role") in ("admin", "manager", "tenant_admin", "super_admin")
        if user_id is None and not is_admin:
            raise HTTPException(status_code=403, detail="البث العام متاح للإدارة فقط")
        if user_id is not None and user_id != user["id"] and not is_admin:
            raise HTTPException(status_code=403, detail="لا يمكنك إرسال إشعار لمستخدم آخر")
        # p550: no notifications addressed to ghosts. Tenant owners are synthetic
        # principals (id == tenant_id) with no row in tenant users; employees live
        # in tenant users. Anything else must resolve before accepting the address.
        if user_id is not None and user_id not in (user.get("id"), user.get("tenant_id")):
            _target = await db.users.find_one({"id": user_id}, {"_id": 0, "id": 1})
            if not _target:
                raise HTTPException(status_code=400, detail="المستخدم الهدف غير موجود")
        notification_doc = {
            "id": str(uuid.uuid4()),
            "title": title,
            "message": message,
            "type": notification_type,  # info, warning, error, debt
            "user_id": user_id,  # None = all users
            "is_read": False,
            "created_by": user["id"],
            "created_at": datetime.now(timezone.utc).isoformat()
        }
        await db.notifications.insert_one(notification_doc.copy())
        return notification_doc

    @router.put("/notifications/{notification_id}/read")
    async def mark_notification_read(notification_id: str, user: dict = Depends(require_tenant)):
        """Mark notification as read — p550: own + broadcast only, real 404."""
        existing = await db.notifications.find_one(
            {"id": notification_id}, {"_id": 0, "user_id": 1})
        if not existing:
            raise HTTPException(status_code=404, detail="الإشعار غير موجود")
        if existing.get("user_id") not in (None, user["id"]):
            raise HTTPException(status_code=403, detail="هذا الإشعار موجه لمستخدم آخر")
        await db.notifications.update_one(
            {"id": notification_id},
            {"$set": {"is_read": True, "read": True, "read_at": datetime.now(timezone.utc).isoformat()}}  # p643: مخططان معًا
        )
        return {"message": "تم تحديد الإشعار كمقروء"}

    @router.delete("/notifications/clear-all")
    async def clear_all_notifications(admin: dict = Depends(get_tenant_admin)):
        """Clear all notifications"""
        result = await db.notifications.delete_many({"channel": {"$ne": "smart"}})
        return {"success": True, "deleted_count": result.deleted_count}

    @router.delete("/notifications/{notification_id}")
    async def delete_notification(notification_id: str, user: dict = Depends(require_tenant)):
        """Delete a notification — p550: own targeted; broadcast is admin-only; real 404."""
        existing = await db.notifications.find_one(
            {"id": notification_id}, {"_id": 0, "user_id": 1})
        if not existing:
            raise HTTPException(status_code=404, detail="الإشعار غير موجود")
        is_admin = user.get("role") in ("admin", "manager", "tenant_admin", "super_admin")
        if existing.get("user_id") is None:
            if not is_admin:
                raise HTTPException(status_code=403, detail="حذف الإشعارات العامة متاح للإدارة فقط")
        elif existing.get("user_id") != user["id"] and not is_admin:
            raise HTTPException(status_code=403, detail="هذا الإشعار موجه لمستخدم آخر")
        await db.notifications.delete_one({"id": notification_id})
        return {"message": "تم حذف الإشعار"}

    @router.get("/notifications/unread-count")
    async def get_unread_notification_count(user: dict = Depends(require_tenant)):
        """Get count of unread notifications"""
        count = await db.notifications.count_documents({
            "$or": [{"user_id": user["id"]}, {"user_id": None}],
            "is_read": False
        })
        return {"count": count}

    # ============ NOTIFICATIONS (legacy, kept for compatibility) ============

    @router.put("/notifications/read-all")
    async def mark_all_notifications_read(user: dict = Depends(require_tenant)):
        await db.notifications.update_many(
            {"channel": {"$ne": "smart"},
             "$and": [{"$or": [{"user_id": user["id"]}, {"user_id": {"$exists": False}}]},
                      {"$or": [{"read": False}, {"is_read": False}]}]},  # p643: مخططان
            {"$set": {"read": True, "is_read": True}}
        )
        return {"message": "All notifications marked as read"}

    @router.get("/notifications/legacy", operation_id="get_notifications_legacy", include_in_schema=False)
    async def get_notifications_legacy(user: dict = Depends(require_tenant)):
        notifications = await db.notifications.find(
            {
                "read": False,
                "channel": {"$ne": "smart"},
                "$or": [
                    {"user_id": user["id"]},
                    {"user_id": {"$exists": False}}
                ]
            }, {"_id": 0}
        ).sort("created_at", -1).to_list(50)
        return notifications

    @router.put("/notifications/{notification_id}/read-legacy", operation_id="mark_notification_read_legacy", include_in_schema=False)
    async def mark_notification_read_legacy(notification_id: str, user: dict = Depends(require_tenant)):
        await db.notifications.update_one(
            {"id": notification_id, "$or": [{"user_id": user["id"]}, {"user_id": {"$exists": False}}]},
            {"$set": {"read": True}}
        )
        return {"message": "Notification marked as read"}

    # p674: كابح يمنع تكرار التوليد عبر التصفحات المتزامنة (مرة كل 15 دقيقة لكل مستأجر)
    @router.post("/notifications/generate")
    async def generate_auto_notifications(user: dict = Depends(require_tenant)):
        """Generate automatic notifications for low stock and due debts"""
        # p674: قفل ذري في Redis (SET NX EX) يعمل عبر جميع عمال uvicorn الأربعة
        import os as _os
        _tid = user.get("tenant_id") or user.get("sub") or "unknown"
        _locked = False
        try:
            import redis.asyncio as _aredis
            _r = _aredis.from_url(_os.environ.get("REDIS_URL", "redis://localhost:6379/0"))
            _locked = bool(await _r.set(f"notif_gen_lock:{_tid}", "1", nx=True, ex=900))
            await _r.aclose()
        except Exception:
            _locked = True  # عند غياب Redis لا نمنع الميزة
        if not _locked:
            return {"message": "Skipped recent run", "created": 0, "throttled": True, "notifications_created": []}
        notifications_created = []

        # p518: race-safe idempotency — the frontend Layout calls this before every
        # notification fetch, so concurrent calls (tabs/users/workers) must not
        # duplicate. A partial unique index enforces one UNREAD notification per
        # (type, reference_id); read notifications may be regenerated as before.
        async def _ensure_unread_index():
            spec = {"unique": True, "partialFilterExpression": {"read": False},
                    "name": "uniq_unread_type_ref"}
            try:
                await db.notifications.create_index([("type", 1), ("reference_id", 1)], **spec)
            except PyMongoError:
                # pre-existing duplicates block the unique index — keep the first
                # unread per (type, ref) and drop the newer unread copies, then retry
                pipeline = [
                    {"$match": {"read": False, "reference_id": {"$exists": True}}},
                    {"$group": {"_id": {"t": "$type", "r": "$reference_id"},
                                "ids": {"$push": "$id"}, "n": {"$sum": 1}}},
                    {"$match": {"n": {"$gt": 1}}},
                ]
                for grp in await db.notifications.aggregate(pipeline).to_list(1000):
                    dup_ids = grp["ids"][1:]
                    if dup_ids:
                        await db.notifications.delete_many({"id": {"$in": dup_ids}, "read": False})
                try:
                    await db.notifications.create_index([("type", 1), ("reference_id", 1)], **spec)
                except PyMongoError as exc:
                    logger.warning(f"notifications unread index unavailable: {exc}")

        async def _insert_once(notif):
            try:
                await db.notifications.insert_one(notif)
                notifications_created.append(notif["id"])
            except DuplicateKeyError:
                pass  # a concurrent caller already created this unread notification

        await _ensure_unread_index()

        # 1. Low stock notifications
        # p674: استثناء الأصناف غير المخزونية (الأطباق بوصفاتها) من تنبيهات النقص دون تغيير عقد low_stock_filter
        low_stock_products = await db.products.find({"$and": [low_stock_filter(), {"is_non_stockable": {"$ne": True}}]}).to_list(100)

        for product in low_stock_products:
            product_id = product.get("id")
            if not product_id:
                continue
            quantity = product.get("quantity", 0)
            # p674: عدم إعادة إنشاء تنبيه نفس المنتج خلال 24 ساعة حتى لو قرأه المستخدم سابقاً
            _day_ago_iso = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
            existing = await db.notifications.find_one({
                "type": "low_stock",
                "reference_id": product_id,
                "created_at": {"$gte": _day_ago_iso}
            })
            if not existing:
                notif = {
                    "id": str(uuid.uuid4()),
                    "type": "low_stock",
                    "reference_id": product_id,
                    "message_ar": f"تنبيه: المنتج '{product.get('name_ar', product.get('name_en', 'منتج'))}' مخزونه منخفض ({quantity} قطعة)",
                    "message_en": f"Alert: Product '{product.get('name_en', product.get('name_ar', 'Product'))}' is low on stock ({quantity} units)",
                    "read": False,
                    "created_at": datetime.now(timezone.utc).isoformat()
                }
                await _insert_once(notif)

        # 2. Customer debt notifications (debts > 7 days)
        week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        overdue_sales = await db.sales.find({
            "remaining": {"$gt": 0},
            "created_at": {"$lt": week_ago}
        }).to_list(100)

        for sale in overdue_sales:
            existing = await db.notifications.find_one({
                "type": "overdue_debt",
                "reference_id": sale["id"],
                "read": False
            })
            if not existing:
                customer = await db.customers.find_one({"id": sale.get("customer_id")})
                customer_name = customer["name"] if customer else "عميل"
                notif = {
                    "id": str(uuid.uuid4()),
                    "type": "overdue_debt",
                    "reference_id": sale["id"],
                    "message_ar": f"تذكير: دين مستحق من {customer_name} بقيمة {sale['remaining']:.2f} دج",
                    "message_en": f"Reminder: Overdue debt from {customer_name} of {sale['remaining']:.2f} DA",
                    "read": False,
                    "created_at": datetime.now(timezone.utc).isoformat()
                }
                await _insert_once(notif)

        # 3. Supplier debt notifications (debts > 7 days)
        overdue_purchases = await db.purchases.find({
            "remaining": {"$gt": 0},
            "created_at": {"$lt": week_ago}
        }).to_list(100)

        for purchase in overdue_purchases:
            existing = await db.notifications.find_one({
                "type": "supplier_debt",
                "reference_id": purchase["id"],
                "read": False
            })
            if not existing:
                notif = {
                    "id": str(uuid.uuid4()),
                    "type": "supplier_debt",
                    "reference_id": purchase["id"],
                    "message_ar": f"تذكير: دين للمورد {purchase.get('supplier_name', '')} بقيمة {purchase['remaining']:.2f} دج",
                    "message_en": f"Reminder: Supplier debt to {purchase.get('supplier_name', '')} of {purchase['remaining']:.2f} DA",
                    "read": False,
                    "created_at": datetime.now(timezone.utc).isoformat()
                }
                await _insert_once(notif)

        # 4. Expiry notifications (product lots) — p70
        from datetime import date as _date_cls
        _today = _date_cls.today()
        # p565: full scan (no silent 1000 cap) + virtual FEFO projection — a
        # lot whose stock is gone must NOT raise a phantom expiry alert, and
        # alert_days=0 is honored (the P564 `or` falsy-swallow lesson).
        exp_lots = await db.product_lots.find({"expiry_date": {"$ne": ""}}).to_list(None)
        _pids = [pid for pid in {lot.get("product_id") for lot in exp_lots} if pid]
        _prods = await db.products.find(
            {"id": {"$in": _pids}}, {"_id": 0, "id": 1, "quantity": 1, "name_ar": 1, "name_en": 1}
        ).to_list(None)
        _pmap = {p["id"]: p for p in _prods}
        _by_product = {}
        for lot in exp_lots:
            _by_product.setdefault(lot.get("product_id"), []).append(lot)
        _projection = {}
        for pid, prod_lots in _by_product.items():
            _prod = _pmap.get(pid)
            if _prod is None:
                continue
            _projection.update(fefo_projection(prod_lots, _prod.get("quantity")))

        for lot in exp_lots:
            if _projection.get(lot.get("id"), 0.0) <= 0:
                continue
            try:
                _exp = datetime.fromisoformat(lot["expiry_date"]).date()
            except Exception:
                continue
            _remaining = (_exp - _today).days
            # p625-011: one legacy alert_days='abc'/NaN killed the whole
            # generator with ValueError before any later notification type.
            try:
                _alert_raw = float(lot.get("alert_days") if lot.get("alert_days") is not None else 30)
            except (TypeError, ValueError):
                _alert_raw = 30
            _alert = max(0, min(int(_alert_raw), 3650)) if math.isfinite(_alert_raw) else 30
            if _remaining > _alert:
                continue
            existing = await db.notifications.find_one({
                "type": "expiry_warning",
                "reference_id": lot.get("id"),
                "read": False
            })
            if not existing:
                _prod = _pmap.get(lot.get("product_id"))
                _pname = (_prod.get("name_ar") or _prod.get("name_en")) if _prod else "منتج"
                _lot_no = lot.get("lot_number", "") or "-"
                if _remaining < 0:
                    _msg_ar = f"انتهت صلاحية الدُفعة '{_lot_no}' من المنتج '{_pname}' منذ {-_remaining} يوم"
                    _msg_en = f"Lot '{_lot_no}' of product '{_pname}' expired {-_remaining} days ago"
                else:
                    _msg_ar = f"تنبيه: الدُفعة '{_lot_no}' من المنتج '{_pname}' تنتهي صلاحيتها خلال {_remaining} يوم"
                    _msg_en = f"Alert: Lot '{_lot_no}' of product '{_pname}' expires in {_remaining} days"
                notif = {
                    "id": str(uuid.uuid4()),
                    "type": "expiry_warning",
                    "reference_id": lot.get("id"),
                    "message_ar": _msg_ar,
                    "message_en": _msg_en,
                    "read": False,
                    "created_at": datetime.now(timezone.utc).isoformat()
                }
                await _insert_once(notif)

        return {
            "message": f"Generated {len(notifications_created)} notifications",
            "notification_ids": notifications_created
        }

    # ============ EXCEL IMPORT/EXPORT ============

    @router.get("/products/export/excel")
    async def export_products_excel(admin: dict = Depends(get_tenant_admin)):

        products = await db.products.find({}, {"_id": 0}).to_list(10000)

        # Prepare data
        data = []
        for p in products:
            data.append({
                "الباركود": p.get("barcode", ""),
                "الاسم (عربي)": p.get("name_ar", ""),
                "الاسم (إنجليزي)": p.get("name_en", ""),
                "الوصف (عربي)": p.get("description_ar", ""),
                "الوصف (إنجليزي)": p.get("description_en", ""),
                # p615-005: legacy NaN/Inf export as an explicit 0.0 —
                # openpyxl silently ERASED non-finite cells (empty <v></v>),
                # corrupting the export->import round-trip.
                "سعر الشراء": _fz(p.get("purchase_price", 0)),
                "سعر الجملة": _fz(p.get("wholesale_price", 0)),
                "سعر التجزئة": _fz(p.get("retail_price", 0)),
                "الكمية": _fz(p.get("quantity", 0)),
                "حد المخزون المنخفض": _fz(p.get("low_stock_threshold", 10)),
                "الموديلات المتوافقة": ", ".join(p.get("compatible_models", [])),
                "رابط الصورة": p.get("image_url", "")
            })

        wb = Workbook()
        ws = wb.active
        ws.title = 'المنتجات'
        ws.append(PRODUCT_EXCEL_HEADERS)
        for row_index, row in enumerate(data, start=2):
            for column_index, header in enumerate(PRODUCT_EXCEL_HEADERS, start=1):
                set_product_excel_cell(
                    ws.cell(row=row_index, column=column_index), row.get(header, "")
                )

        output = io.BytesIO()
        wb.save(output)
        output.seek(0)

        return StreamingResponse(
            output,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": "attachment; filename=products.xlsx"}
        )


    async def _apply_excel_product_row(row: dict, row_number: int, now: str, admin: dict):
        from services.product_excel import apply_product_excel_row
        return await apply_product_excel_row(db, row, row_number, now, admin)


    @router.post("/products/import/excel")
    async def import_products_excel(file: UploadFile = File(...), admin: dict = Depends(get_tenant_admin)):

        filename = (file.filename or "").lower()
        if not filename.endswith(('.xlsx', '.xls')):
            raise HTTPException(status_code=400, detail="File must be Excel format (.xlsx or .xls)")

        contents = await file.read()
        try:
            wb = load_workbook(io.BytesIO(contents), read_only=True, data_only=True)
            ws = wb.active
            rows_iter = ws.iter_rows(values_only=True)
            header = validate_product_excel_headers(next(rows_iter, []))
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=400, detail="ملف Excel تالف أو غير قابل للقراءة")
        excel_rows = [
            {header[i]: cell for i, cell in enumerate(r) if i < len(header) and header[i]}
            for r in rows_iter
        ]

        now = datetime.now(timezone.utc).isoformat()
        imported = 0
        updated = 0
        errors = []

        for index, row in enumerate(excel_rows):
            try:
                outcome = await _apply_excel_product_row(row, index + 2, now, admin)
                if outcome == "created":
                    imported += 1
                elif outcome == "updated":
                    updated += 1
            except Exception as e:
                errors.append(f"Row {index + 2}: {str(e)}")

        return {
            "imported": imported,
            "updated": updated,
            "errors": errors[:10]
        }

    # ============ SELECTIVE DATA DELETE ============

    class SelectiveDeleteRequest(BaseModel):
        data_types: List[str]  # ["sales", "purchases", "customers", etc.]
        confirm_code: str

    @router.post("/system/selective-delete")
    async def selective_delete(request: SelectiveDeleteRequest, admin: dict = Depends(get_tenant_admin)):
        """Selectively delete specific data types"""
        if request.confirm_code != "DELETE-SELECTED":
            raise HTTPException(status_code=400, detail="Invalid confirmation code")

        # Check permissions
        user_permissions = admin.get("permissions") or DEFAULT_PERMISSIONS.get(admin.get("role", "user"), {})
        if not user_permissions.get("factory_reset", False):
            raise HTTPException(status_code=403, detail="No permission for data deletion")

        # p522-001: without a tenant context the db proxy would wipe main_db
        if not admin.get("tenant_id"):
            raise HTTPException(status_code=400, detail="الحذف الانتقائي متاح ضمن سياق مستأجر فقط")

        # Valid data types
        valid_types = {
            "sales": "sales",
            "purchases": "purchases",
            "customers": "customers",
            "suppliers": "suppliers",
            "products": "products",
            "employees": "employees",
            "debts": "debts",
            "expenses": "expenses",
            "repairs": "repairs",
            "inventory_adjustments": "inventory_adjustments",
            "daily_sessions": "daily_sessions",
            "notifications": "notifications"
        }

        # p522-006: reject unknown types instead of silently ignoring them
        unknown = [t for t in request.data_types if t not in valid_types]
        if unknown:
            raise HTTPException(status_code=400,
                                detail="أنواع بيانات غير معروفة: " + ", ".join(unknown))

        from config.database import client as mongo_client
        deleted_counts = {}
        # p522-006: one atomic transaction for the whole deletion set
        for _attempt in range(3):
            try:
                deleted_counts = {}
                async with await mongo_client.start_session() as _tx:
                    async with _tx.start_transaction():
                        for data_type in request.data_types:
                            collection_name = valid_types[data_type]
                            result = await db[collection_name].delete_many({}, session=_tx)
                            deleted_counts[data_type] = result.deleted_count

                            # Also delete related data
                            if data_type == "sales":
                                await db.debt_payments.delete_many({"type": "sale"}, session=_tx)
                            elif data_type == "customers":
                                await db.customer_families.delete_many({}, session=_tx)
                            elif data_type == "suppliers":
                                await db.supplier_families.delete_many({}, session=_tx)
                            elif data_type == "products":
                                await db.product_families.delete_many({}, session=_tx)

                        # Log deletion
                        await db.system_logs.insert_one({
                            "id": str(uuid.uuid4()),
                            "action": "selective_delete",
                            "performed_by": admin.get("name", ""),
                            "deleted_types": request.data_types,
                            "deleted_counts": deleted_counts,
                            "created_at": datetime.now(timezone.utc).isoformat()
                        }, session=_tx)
                break
            except Exception as exc:
                if _attempt == 2 or not _is_transient_tx(exc):
                    raise

        return {"success": True, "deleted_counts": deleted_counts}

    # ============ SIDEBAR ORDER SETTINGS ============

    @router.get("/settings/sidebar-order")
    async def get_sidebar_order(user: dict = Depends(block_cashier)):
        """Get sidebar menu order for user"""
        settings = await db.user_settings.find_one({"user_id": user["id"]}, {"_id": 0})
        if settings and "sidebar_order" in settings:
            return {"sidebar_order": settings["sidebar_order"]}
        return {"sidebar_order": None}  # Return null to use default order

    class SidebarMenuItem(BaseModel):
        # p611-002: the 200-SECTION cap alone did not bound document size —
        # a 1MB labelAr or a 5000-item section was stored verbatim toward
        # the 16MB BSON cap (the P578-007/P585-005 class).
        id: str = Field(max_length=100)
        path: Optional[str] = Field(default=None, max_length=300)
        icon: Optional[str] = Field(default=None, max_length=100)
        labelAr: Optional[str] = Field(default=None, max_length=200)
        labelFr: Optional[str] = Field(default=None, max_length=200)
        visible: bool = True

    class SidebarSection(BaseModel):
        id: str = Field(max_length=100)
        titleAr: Optional[str] = Field(default=None, max_length=200)
        titleFr: Optional[str] = Field(default=None, max_length=200)
        icon: Optional[str] = Field(default=None, max_length=100)
        visible: bool = True
        isCustom: bool = False
        items: List[SidebarMenuItem] = Field(default=[], max_length=200)

    @router.put("/settings/sidebar-order")
    async def update_sidebar_order(order: List[SidebarSection], user: dict = Depends(block_cashier)):
        """Update sidebar menu order for user"""
        # Convert to dict for storage
        # p578-007: an unbounded section list bloated the settings document
        # toward the 16MB BSON cap (the P577-009 class).
        if len(order) > 200:
            raise HTTPException(status_code=400, detail="عدد أقسام القائمة كبير جداً")
        order_data = [section.model_dump() for section in order]
        await db.user_settings.update_one(
            {"user_id": user["id"]},
            {"$set": {"sidebar_order": order_data, "updated_at": datetime.now(timezone.utc).isoformat()}},
            upsert=True
        )
        return {"success": True}

    # ============ NOTIFICATION MANAGEMENT ============

    @router.get("/notifications/settings")
    async def get_notification_settings(user: dict = Depends(require_tenant)):
        """Get notification settings"""
        settings = await db.notification_settings.find_one({"user_id": user["id"]}, {"_id": 0})
        if not settings:
            # Default settings
            settings = {
                "low_stock_enabled": True,
                "low_stock_threshold": 10,
                "debt_reminder_enabled": True,
                "debt_reminder_days": 7,
                "cash_difference_enabled": True,
                "cash_difference_threshold": 1000,
                "expense_reminder_enabled": True,
                "repair_status_enabled": True,
                "email_notifications": False,
                "sound_enabled": True
            }
        return settings

    _NOTIF_BOOL_KEYS = {"low_stock_enabled", "debt_reminder_enabled",
                        "cash_difference_enabled", "expense_reminder_enabled",
                        "repair_status_enabled", "email_notifications",
                        "sound_enabled"}
    _NOTIF_NUM_KEYS = {"low_stock_threshold", "debt_reminder_days",
                       "cash_difference_threshold"}

    @router.put("/notifications/settings")
    async def update_notification_settings(settings: dict, user: dict = Depends(require_tenant)):
        """Update notification settings"""
        # p578-005: the raw dict stored NaN thresholds (GET then 500s on
        # strict JSON), crashed on _id injection (immutable-field 500) and
        # persisted arbitrary keys. Whitelist the known keys, wall the types.
        if any(k in settings for k in ("_id", "id", "user_id", "created_at")):
            raise HTTPException(status_code=400, detail="حقول النظام غير قابلة للتعديل")
        clean = {}
        for k, v in settings.items():
            if k in _NOTIF_BOOL_KEYS:
                if not isinstance(v, bool):
                    raise HTTPException(status_code=400, detail="قيمة التفعيل غير صالحة")
                clean[k] = v
            elif k in _NOTIF_NUM_KEYS:
                if isinstance(v, bool) or not isinstance(v, (int, float)) \
                        or not math.isfinite(v) or v < 0:
                    raise HTTPException(status_code=400, detail="قيمة العتبة غير صالحة")
                clean[k] = v
            # unknown keys are silently dropped (P571-001 doctrine)
        clean["user_id"] = user["id"]
        clean["updated_at"] = datetime.now(timezone.utc).isoformat()
        await db.notification_settings.update_one(
            {"user_id": user["id"]},
            {"$set": clean},
            upsert=True
        )
        return {"success": True}

    @router.get("/notifications/all")
    async def get_all_notifications(
        skip: int = Query(0, ge=0),  # p578-004: negative values crashed pymongo (500)
        limit: int = Query(50, ge=1, le=200),
        unread_only: bool = False,
        user: dict = Depends(require_tenant)
    ):
        """Get all notifications with pagination"""
        # p550: /notifications/all must follow the same addressing rule as the
        # bell — own targeted + broadcast (+ legacy rows with no user_id). It
        # previously leaked admin-targeted notifications to every tenant role.
        query = {"channel": {"$ne": "smart"},
                 "$or": [{"user_id": user["id"]}, {"user_id": None}, {"user_id": {"$exists": False}}]}
        if unread_only:
            query["read"] = False

        notifications = await db.notifications.find(query, {"_id": 0}).sort("created_at", -1).skip(skip).limit(limit).to_list(limit)
        total = await db.notifications.count_documents(query)
        unread_count = await db.notifications.count_documents(
            {"read": False, "channel": {"$ne": "smart"},
             "$or": [{"user_id": user["id"]}, {"user_id": None}, {"user_id": {"$exists": False}}]})

        return {
            "notifications": notifications,
            "total": total,
            "unread_count": unread_count
        }

    @router.put("/notifications/mark-all-read")
    async def mark_all_notifications_read_v2(user: dict = Depends(require_tenant)):
        # p550: never mark other users' targeted notifications read.
        await db.notifications.update_many(
            {"read": False, "channel": {"$ne": "smart"},
             "$or": [{"user_id": user["id"]}, {"user_id": None}, {"user_id": {"$exists": False}}]},
            {"$set": {"read": True, "read_at": datetime.now(timezone.utc).isoformat()}}
        )
        return {"success": True}



    return router
