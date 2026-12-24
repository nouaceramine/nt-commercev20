"""SaaS Database Management Routes"""
from fastapi import APIRouter, HTTPException, Depends, Body
from fastapi.responses import StreamingResponse
from datetime import datetime, timedelta, timezone
import uuid
import json

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from config.database import db, main_db, client
from core.db_naming import resolve_db_name  # p347
from .helpers import get_super_admin

router = APIRouter(tags=["SaaS Databases"])


@router.get("/saas/databases")
async def get_databases(admin: dict = Depends(get_super_admin)):
    import asyncio
    tenants = await db.saas_tenants.find({}, {"_id": 0}).to_list(1000)
    sem = asyncio.Semaphore(16)

    async def _stat_tenant(tenant):
        async with sem:
            db_name = resolve_db_name(tenant["id"])
            tenant_db = client[db_name]
            try:
                st = await tenant_db.command("dbStats")
                col_count = int(st.get("collections") or 0)
                doc_count = int(st.get("objects") or 0)
                size_bytes = float(st.get("dataSize") or 0) + float(st.get("indexSize") or 0)
                size_mb = round(size_bytes / (1024 * 1024), 2)
            except Exception:
                col_count, doc_count, size_mb = 0, 0, 0.0
            return {
                "id": tenant["id"],
                "name": tenant.get("name", ""),
                "email": tenant.get("email", ""),
                "company_name": tenant.get("company_name", ""),
                "database_name": db_name,
                "collections_count": col_count,
                "documents_count": doc_count,
                "size_mb": size_mb,
                "is_active": tenant.get("is_active", True),
                "is_frozen": tenant.get("is_frozen", False),
                "created_at": tenant.get("created_at", ""),
            }

    return await asyncio.gather(*(_stat_tenant(t) for t in tenants))


@router.get("/saas/databases/stats")
async def get_databases_stats(admin: dict = Depends(get_super_admin)):
    import asyncio
    tenants = await db.saas_tenants.find({}, {"_id": 0, "id": 1}).to_list(1000)
    sem = asyncio.Semaphore(16)

    async def _count_tenant(tenant):
        async with sem:
            db_name = resolve_db_name(tenant["id"])
            tenant_db = client[db_name]
            try:
                st = await tenant_db.command("dbStats")
                size_bytes = float(st.get("dataSize") or 0) + float(st.get("indexSize") or 0)
                return int(st.get("collections") or 0), int(st.get("objects") or 0), size_bytes / (1024 * 1024)
            except Exception:
                return 0, 0, 0.0

    results = await asyncio.gather(*(_count_tenant(t) for t in tenants))
    return {
        "total_databases": len(tenants),
        "total_collections": sum(r[0] for r in results),
        "total_documents": sum(r[1] for r in results),
        "total_size": round(sum(r[2] for r in results), 2),
    }


@router.get("/saas/databases/logs")
async def get_databases_logs(admin: dict = Depends(get_super_admin)):
    return []


@router.get("/saas/databases/backups")
async def get_databases_backups(admin: dict = Depends(get_super_admin)):
    # p514-002: was a hardcoded [] stub — backups created via
    # POST /saas/databases/{id}/backup live in main_db.database_backups, so the
    # Databases > Backups tab could never list them. Return metadata only
    # (the "data" payload is excluded; it is served by the restore flow).
    return await db.database_backups.find(
        {}, {"_id": 0, "data": 0}
    ).sort("created_at", -1).limit(100).to_list(100)


@router.post("/saas/databases/{db_id}/backup")
async def create_database_backup(db_id: str, admin: dict = Depends(get_super_admin)):
    tenant = await db.saas_tenants.find_one({"id": db_id})
    if not tenant:
        raise HTTPException(status_code=404, detail="Database not found")

    db_name = resolve_db_name(db_id)
    tenant_db = client[db_name]
    backup_data = {}
    collections = await tenant_db.list_collection_names()
    # p612-003: the 10000-doc cap used to truncate SILENTLY — a restore then
    # wiped each live collection and wrote back only the capped subset
    # (measured 10100→10000 with the post-backup marker lost — silent data
    # loss). Fail closed instead: no partial backup is ever stored.
    BACKUP_COLL_CAP = 10000
    for coll in collections:
        n_docs = await tenant_db[coll].count_documents({})
        if n_docs > BACKUP_COLL_CAP:
            raise HTTPException(
                status_code=400,
                detail=f"المجموعة {coll} تحوي {n_docs} وثيقة تتجاوز حد النسخ المدمج ({BACKUP_COLL_CAP}) — استخدم التصدير")
        backup_data[coll] = await tenant_db[coll].find({}, {"_id": 0}).to_list(BACKUP_COLL_CAP)

    backup_doc = {
        "id": str(uuid.uuid4()),
        "tenant_id": db_id,
        "database_name": db_name,
        "data": backup_data,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": admin.get("id", "")
    }
    try:
        await db.database_backups.insert_one(backup_doc)
    except Exception as exc:
        # the whole-DB backup must fit one BSON document (16MB)
        if "InvalidDocument" in type(exc).__name__ or "too large" in str(exc).lower():
            raise HTTPException(
                status_code=400,
                detail="حجم النسخة يتجاوز الحد الأقصى للتخزين المدمج — استخدم التصدير")
        raise

    return {"message": "Backup created successfully", "backup_id": backup_doc["id"]}


@router.post("/saas/databases/{db_id}/freeze")
async def freeze_database(db_id: str, admin: dict = Depends(get_super_admin)):
    tenant = await db.saas_tenants.find_one({"id": db_id})
    if not tenant:
        raise HTTPException(status_code=404, detail="Database not found")
    # p612-002: atomic flip (the p551 toggle doctrine). The read-then-write
    # toggle lost flips under parallel calls (measured: 6 parallel ⇒ 6×True,
    # final True); is_frozen gates the tenant's own export (p512, 403) and
    # the sync bridge — a lost flip silently freezes/frees a tenant.
    toggled = await db.saas_tenants.find_one_and_update(
        {"id": db_id},
        [{"$set": {
            "is_frozen": {"$not": [{"$ifNull": ["$is_frozen", False]}]},
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }}],
        return_document=ReturnDocument.AFTER,
    )
    if not toggled:
        raise HTTPException(status_code=404, detail="Database not found")
    return {"is_frozen": toggled.get("is_frozen", False)}


@router.delete("/saas/databases/{db_id}")
async def delete_database(db_id: str, admin: dict = Depends(get_super_admin)):
    tenant = await db.saas_tenants.find_one({"id": db_id})
    if not tenant:
        raise HTTPException(status_code=404, detail="Database not found")
    # p612-001: this second delete path never inherited the p551 cascade — it
    # dropped the DB + tenant record but left identity_registry /
    # tenant_user_directory rows (re-register blocked ≥1h of reaper grace),
    # main-DB hijack users (p30 class — blocked forever), in-window pending
    # commissions (matured on a deleted tenant), the JSON archive and the
    # audit entry, and ran WITHOUT the lifecycle lock (two parallel deletes
    # both returned 200). Delegate to the canonical cascade under the SAME
    # lock so both paths are complete and mutually exclusive.
    from .tenants_routes import _cascade_delete_tenant
    lock_id = "tenant-delete:" + db_id
    now = datetime.now(timezone.utc)
    lock_doc = {
        "_id": lock_id,
        "tenant_id": db_id,
        "action": "tenant_cascade_delete",
        "admin_id": admin.get("id", ""),
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=30)).isoformat(),
    }
    try:
        await main_db.saas_tenant_lifecycle_locks.insert_one(lock_doc)
    except DuplicateKeyError:
        existing = await main_db.saas_tenant_lifecycle_locks.find_one(
            {"_id": lock_id}, {"_id": 1, "expires_at": 1})
        if existing and existing.get("expires_at", "") < now.isoformat():
            await main_db.saas_tenant_lifecycle_locks.delete_one(
                {"_id": lock_id, "expires_at": existing.get("expires_at")})
            try:
                await main_db.saas_tenant_lifecycle_locks.insert_one(lock_doc)
            except DuplicateKeyError:
                raise HTTPException(status_code=409, detail="عملية حذف أخرى جارية لهذا المشترك")
        else:
            raise HTTPException(status_code=409, detail="عملية حذف أخرى جارية لهذا المشترك")
    try:
        report = await _cascade_delete_tenant(tenant, admin)
    finally:
        await main_db.saas_tenant_lifecycle_locks.delete_one({"_id": lock_id})
    return {"message": "Database deleted successfully", "report": report}


@router.get("/saas/databases/{db_id}/export")
async def export_database(db_id: str, admin: dict = Depends(get_super_admin)):
    tenant = await db.saas_tenants.find_one({"id": db_id})
    if not tenant:
        raise HTTPException(status_code=404, detail="Database not found")

    db_name = resolve_db_name(db_id)
    tenant_db = client[db_name]
    collections = await tenant_db.list_collection_names()

    # p612-003: the export silently truncated every collection at 10000 docs
    # (measured). Stream every document instead — honest and memory-flat.
    async def _stream():
        yield '{"tenant_id": ' + json.dumps(db_id, ensure_ascii=False)
        yield ', "database_name": ' + json.dumps(db_name, ensure_ascii=False)
        yield ', "collections": {'
        first_coll = True
        for coll in collections:
            if not first_coll:
                yield ", "
            first_coll = False
            yield json.dumps(coll, ensure_ascii=False) + ": ["
            first_doc = True
            async for doc in tenant_db[coll].find({}, {"_id": 0}):
                if not first_doc:
                    yield ", "
                first_doc = False
                yield json.dumps(doc, ensure_ascii=False, default=str)
            yield "]"
        yield "}}"

    return StreamingResponse(
        _stream(),
        media_type="application/json",
        headers={"Content-Disposition": f"attachment; filename={db_name}_export.json"}
    )


@router.post("/saas/databases/{db_id}/schedule")
async def schedule_database_task(db_id: str, task: dict = Body(...), admin: dict = Depends(get_super_admin)):
    tenant = await db.saas_tenants.find_one({"id": db_id})
    if not tenant:
        raise HTTPException(status_code=404, detail="Database not found")
    return {"message": "Task scheduled", "task": task}

@router.post("/saas/databases/{db_id}/clear")
async def clear_database(db_id: str, admin: dict = Depends(get_super_admin)):
    """Clear all data collections of a tenant database (keeps the database itself)."""
    tenant = await db.saas_tenants.find_one({"id": db_id})
    if not tenant:
        raise HTTPException(status_code=404, detail="Database not found")
    db_name = resolve_db_name(db_id)
    tenant_db = client[db_name]
    collections = await tenant_db.list_collection_names()
    cleared = {}
    for coll in collections:
        result = await tenant_db[coll].delete_many({})
        cleared[coll] = result.deleted_count
    # p612-004: cross-DB coherence — the wipe killed every tenant-DB user, so
    # the identity_registry / tenant_user_directory rows (and any main-DB
    # hijack user, the p30 class) now dangle: the email stays reserved
    # against a dead account. Clean them exactly like the cascade does, and
    # audit the action.
    from utils.identity import remove_identity
    await remove_identity(user_id=db_id)
    email = (tenant.get("email") or "").strip()
    if email:
        from utils.auth import email_ci
        await remove_identity(email=email)
        await main_db.tenant_user_directory.delete_many(
            {"$or": [{"tenant_id": db_id}, {"email": email.lower()}]})
        await main_db.users.delete_many({"email": email_ci(email)})
    await main_db.platform_audit_log.insert_one({
        "id": str(uuid.uuid4()),
        "action": "tenant_database_cleared",
        "tenant_id": db_id,
        "tenant_email": email,
        "performed_by": admin.get("email") or admin.get("id"),
        "at": datetime.now(timezone.utc).isoformat(),
        "report": {"collections_cleared": len(cleared),
                   "docs_cleared": sum(cleared.values())},
    })
    return {"message": "Database cleared successfully", "database": db_name, "cleared": cleared}


@router.post("/saas/databases/{db_id}/restore")
async def restore_database(db_id: str, data: dict = Body(...), admin: dict = Depends(get_super_admin)):
    """Restore a tenant database from a previously created backup."""
    tenant = await db.saas_tenants.find_one({"id": db_id})
    if not tenant:
        raise HTTPException(status_code=404, detail="Database not found")
    backup_id = data.get("backup_id")
    if not backup_id:
        raise HTTPException(status_code=400, detail="backup_id is required")
    backup = await db.database_backups.find_one({"id": backup_id, "tenant_id": db_id}, {"_id": 0})
    if not backup:
        raise HTTPException(status_code=404, detail="Backup not found")
    db_name = resolve_db_name(db_id)
    tenant_db = client[db_name]
    restored = {}
    # p612-003: all-or-nothing — the old loop wiped each live collection and
    # inserted OUTSIDE any transaction, so a mid-restore failure (proven with
    # a duplicate-_id tampered backup: 500 with originals wiped and a partial
    # collection left) destroyed live data. The whole restore now commits or
    # rolls back together.
    try:
        async with await client.start_session() as session:
            async with session.start_transaction():
                for coll, docs in (backup.get("data") or {}).items():
                    await tenant_db[coll].delete_many({}, session=session)
                    if docs:
                        await tenant_db[coll].insert_many(docs, session=session)
                    restored[coll] = len(docs)
    except DuplicateKeyError:
        raise HTTPException(status_code=400,
                            detail="النسخة الاحتياطية تالفة (معرّفات مكررة)")
    return {"message": "Database restored successfully", "database": db_name, "restored": restored}

