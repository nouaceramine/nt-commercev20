"""
Backup System Routes — Enterprise Grade
========================================
المشاكل المُصلَحة عن النظام القديم:
1. البيانات تُخزَّن على القرص فوراً (gzip JSON) — لا تُعاد توليدها عند التحميل
2. نسخة احتياطية تلقائية قبل أي استعادة (شبكة الأمان)
3. تحقق من تكامل البيانات بعد الاستعادة (مقارنة الأعداد)
4. تراجع تلقائي إذا فشلت الاستعادة
5. Super-admin: backup شامل لجميع قواعد بيانات المستأجرين والمنصة دفعة واحدة
6. تتبع إصدار المخطط (schema_version) لمعرفة حالة الترقية

Storage: data/backups/*.json.gz
"""
import gzip
import json
import io
import os
import logging
from core.db_naming import is_tenant_db  # p348
import uuid
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from fastapi.responses import FileResponse
from pathlib import Path
from pydantic import BaseModel, Field
from typing import Literal
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

logger = logging.getLogger(__name__)

BACKUP_DIR = os.environ.get("BACKUP_DIR", os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "data", "backups"
))
os.makedirs(BACKUP_DIR, exist_ok=True)

SCHEMA_VERSION = "2.0.0"
MAX_BACKUP_UPLOAD_BYTES = int(os.environ.get("BACKUP_MAX_UPLOAD_BYTES", str(100 * 1024 * 1024)))
MAX_BACKUP_JSON_BYTES = int(os.environ.get("BACKUP_MAX_JSON_BYTES", str(512 * 1024 * 1024)))

# p522: bounded per-tenant resource use (anti disk-fill)
MAX_TENANT_BACKUPS = 30
MAX_TENANT_SCHEDULES = 10
_TIME_RE = r"^([01]\d|2[0-3]):[0-5]\d$"


class AutoBackupSettingsIn(BaseModel):
    # p522-002: validated tenant auto-backup settings (UI sends exactly these)
    enabled: bool = False
    frequency: Literal["daily", "weekly", "monthly"] = "daily"
    time: str = Field(default="03:00", pattern=_TIME_RE)
    keep_count: int = Field(default=7, ge=1, le=365)
    include_uploads: bool = True


class BackupScheduleIn(BaseModel):
    # p522-004: validated backup schedule
    frequency: Literal["daily", "weekly", "monthly"] = "daily"
    time: str = Field(default="02:00", pattern=_TIME_RE)
    format: Literal["json.gz", "json"] = "json.gz"
    auto_email: bool = False
    email_to: str = Field(default="", max_length=320)
    keep_last: int = Field(default=7, ge=1, le=365)


def _read_limited(stream, limit: int) -> bytes:
    chunks = []
    total = 0
    while True:
        chunk = stream.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HTTPException(status_code=413, detail="حجم المحتوى بعد فك الضغط يتجاوز الحد المسموح")
        chunks.append(chunk)
    return b"".join(chunks)


def _count_records(db_data: dict) -> int:
    return sum(len(v) for v in db_data.values() if isinstance(v, list))


async def _dump_db(database) -> dict:
    result = {}
    try:
        colls = await database.list_collection_names()
    except Exception:
        return result
    for c in colls:
        if c.startswith("system."):
            continue
        try:
            docs = await database[c].find({}, {"_id": 0}).to_list(None)
            result[c] = docs
        except Exception as e:
            logger.warning(f"Could not dump collection {c}: {e}")
    return result


def _backup_path(filename: str) -> Path:
    """Resolve a stored backup name without ever leaving BACKUP_DIR."""
    if not filename or Path(filename).name != filename:
        raise HTTPException(status_code=404, detail="ملف النسخة الاحتياطية غير موجود")
    root = Path(BACKUP_DIR).resolve()
    path = (root / filename).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=404, detail="ملف النسخة الاحتياطية غير موجود")
    return path


async def _write_to_disk(filename: str, data: dict) -> int:
    path = _backup_path(filename)
    content = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
    with gzip.open(path, "wb", compresslevel=6) as f:
        f.write(content)
    return os.path.getsize(path)


async def _read_from_disk(filename: str) -> dict:
    path = _backup_path(filename)
    if not path.is_file():
        raise HTTPException(
            status_code=404,
            detail="ملف النسخة الاحتياطية غير موجود على القرص — ربما تم حذفه يدوياً"
        )
    try:
        with gzip.open(path, "rb") as f:
            return json.loads(_read_limited(f, MAX_BACKUP_JSON_BYTES).decode("utf-8"))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"خطأ في قراءة ملف النسخة الاحتياطية: {str(e)}")


async def _auto_pre_restore_snapshot(db, main_db, admin: dict) -> dict:
    """Create a safety snapshot before any restore operation."""
    pre_data = await _dump_db(db)
    entity_id = admin.get("tenant_id", admin.get("id", "unknown"))
    ts = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')
    pre_filename = f"pre_restore_{entity_id}_{ts}.json.gz"
    pre_envelope = {
        "schema_version": SCHEMA_VERSION,
        "backup_type": "pre_restore_snapshot",
        "entity_type": "tenant",
        "entity_id": entity_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data": pre_data,
    }
    pre_size = await _write_to_disk(pre_filename, pre_envelope)
    pre_count = await main_db.backups.count_documents({}) + 1
    # p509: suffix prevents same-second concurrent runs from sharing a number.
    pre_rec = {
        "id": str(uuid.uuid4()),
        "backup_number": f"PRE-{pre_count:05d}-{uuid.uuid4().hex[:6]}",
        "entity_type": "tenant",
        "entity_id": entity_id,
        "entity_name": admin.get("company_name", admin.get("name", "")),
        "backup_type": "pre_restore_snapshot",
        "format": "json.gz",
        "status": "completed",
        "file_name": pre_filename,
        "file_size": pre_size,
        "tables_count": len(pre_data),
        "records_count": _count_records(pre_data),
        "schema_version": SCHEMA_VERSION,
        "is_encrypted": False,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await main_db.backups.insert_one(pre_rec)
    pre_rec.pop("_id", None)
    return pre_rec, pre_data


async def _do_restore(db, restore_data: dict, session=None) -> tuple:
    """Restore collections inside the caller's transaction.

    p509: the old loop swallowed a bad collection AFTER deleting it, so a file
    with one good collection followed by one malformed document returned
    success while silently erasing tenant data. Any write error now aborts the
    surrounding transaction instead of producing a partial restore.
    """
    restored_collections = 0
    restored_records = 0
    for coll_name, docs in restore_data.items():
        if not isinstance(docs, list):
            continue
        if coll_name.startswith("system."):
            continue
        try:
            await db[coll_name].delete_many({}, session=session)
            if docs:
                await db[coll_name].insert_many(docs, session=session)
                restored_records += len(docs)
            restored_collections += 1
        except Exception as e:
            logger.error(f"Restore error for collection {coll_name}: {e}")
            raise HTTPException(status_code=422, detail=f"فشلت استعادة المجموعة {coll_name}: {str(e)}")
    return restored_collections, restored_records, []


def create_backup_routes(db, main_db, get_current_user, get_tenant_admin, get_super_admin) -> dict:
    router = APIRouter(prefix="/backup", tags=["backup"])

    def _is_super_admin(user: dict) -> bool:
        return user.get("role") == "super_admin" or user.get("user_type") == "super_admin"

    def _entity_id(user: dict) -> str:
        return user.get("tenant_id") or user.get("id") or ""

    def _owner_query(user: dict, **extra) -> dict:
        """Super-admins may administer all records; everyone else only their own tenant records."""
        if _is_super_admin(user):
            return dict(extra)
        return {**extra, "entity_type": "tenant", "entity_id": _entity_id(user)}

    async def _owned_backup(backup_id: str, user: dict) -> dict:
        backup = await main_db.backups.find_one(_owner_query(user, id=backup_id), {"_id": 0})
        if not backup:
            raise HTTPException(status_code=404, detail="النسخة الاحتياطية غير موجودة")
        return backup

    # ── p522: race-safe per-tenant slot caps (backup_counters doc per tenant) ──
    async def _slot_actual(entity_id: str, kind: str) -> int:
        if kind == "sched":
            return await main_db.backup_schedules.count_documents(
                {"entity_type": "tenant", "entity_id": entity_id})
        return await main_db.backups.count_documents(
            {"entity_type": "tenant", "entity_id": entity_id,
             "backup_type": {"$nin": ["pre_restore_snapshot", "restore"]}})

    async def _claim_slot(entity_id: str, kind: str, cap: int) -> bool:
        counters = main_db.backup_counters
        doc = await counters.find_one({"_id": entity_id})
        if doc is None:
            try:
                await counters.insert_one({"_id": entity_id,
                                           "manual": await _slot_actual(entity_id, "manual"),
                                           "sched": await _slot_actual(entity_id, "sched")})
            except DuplicateKeyError:
                pass
        elif kind not in doc:
            # counter created by the other kind — initialise this kind once
            await counters.update_one({"_id": entity_id},
                                      {"$set": {kind: await _slot_actual(entity_id, kind)}})
        claimed = await counters.find_one_and_update(
            {"_id": entity_id, kind: {"$lt": cap}}, {"$inc": {kind: 1}},
            return_document=ReturnDocument.AFTER)
        return claimed is not None

    async def _release_slot(entity_id: str, kind: str) -> None:
        if entity_id:
            await main_db.backup_counters.update_one(
                {"_id": entity_id, kind: {"$gt": 0}}, {"$inc": {kind: -1}})

    def _require_tenant_scope(admin: dict) -> None:
        # p522-001: without a tenant context the `db` proxy targets main_db —
        # dumping it leaks platform data, restoring/wiping it is catastrophic.
        if not admin.get("tenant_id"):
            raise HTTPException(status_code=400,
                                detail="هذه العملية متاحة ضمن سياق مستأجر فقط")

    def _file_exists(filename: str) -> bool:
        try:
            return _backup_path(filename).is_file()
        except HTTPException:
            return False

    # ────────────────────────────────────────────────
    # Schema Version Tracking
    # ────────────────────────────────────────────────

    @router.get("/schema-version")
    async def get_schema_version(user: dict = Depends(get_current_user)):
        meta = await main_db.system_meta.find_one({"key": "schema_version"}, {"_id": 0})
        current = meta.get("version", "1.0.0") if meta else "1.0.0"
        return {
            "current_version": current,
            "system_version": SCHEMA_VERSION,
            "needs_migration": current != SCHEMA_VERSION,
            "updated_at": meta.get("updated_at") if meta else None,
        }

    @router.post("/schema-version/sync")
    async def sync_schema_version(admin: dict = Depends(get_super_admin)):
        """Mark DB as upgraded to current schema version."""
        now = datetime.now(timezone.utc).isoformat()
        await main_db.system_meta.update_one(
            {"key": "schema_version"},
            {"$set": {"key": "schema_version", "version": SCHEMA_VERSION, "updated_at": now}},
            upsert=True
        )
        return {"message": "تم تحديث إصدار المخطط", "version": SCHEMA_VERSION}

    # ────────────────────────────────────────────────
    # Stats
    # ────────────────────────────────────────────────

    @router.get("/stats/summary")
    async def get_backup_stats(user: dict = Depends(get_current_user)):
        owner = _owner_query(user)
        total = await main_db.backups.count_documents(owner)
        # p633-003: band the sums (P581-001) — one tenant-owned legacy NaN
        # file_size NaN'd the whole aggregate and 500'd the summary (probed)
        from utils.money import FINITE_BAND as _FB, finite_or_zero as _fz
        size_agg = await main_db.backups.aggregate([
            {"$match": {**owner, "file_size": dict(_FB), "records_count": dict(_FB)}},
            {"$group": {"_id": None, "total_size": {"$sum": "$file_size"}, "total_records": {"$sum": "$records_count"}}}
        ]).to_list(1)
        schedules_active = await main_db.backup_schedules.count_documents(_owner_query(user, is_active=True))
        meta = await main_db.system_meta.find_one({"key": "schema_version"}, {"_id": 0})
        owned_files = await main_db.backups.find(owner, {"_id": 0, "file_name": 1}).to_list(5000)
        disk_files = [_backup_path(b.get("file_name", "")) for b in owned_files if _file_exists(b.get("file_name", ""))]
        disk_size = sum(f.stat().st_size for f in disk_files)
        return {
            "total_backups": total,
            "total_size": _fz(size_agg[0]["total_size"]) if size_agg else 0,  # p633-003
            "total_records": _fz(size_agg[0]["total_records"]) if size_agg else 0,  # p633-003
            "active_schedules": schedules_active,
            "schema_version": meta.get("version", "1.0.0") if meta else "1.0.0",
            "system_version": SCHEMA_VERSION,
            "needs_migration": (meta.get("version", "1.0.0") if meta else "1.0.0") != SCHEMA_VERSION,
            "disk_files_count": len(disk_files),
            "disk_size_bytes": disk_size,
        }

    # ────────────────────────────────────────────────
    # List & Get
    # ────────────────────────────────────────────────

    @router.get("/list")
    async def get_backups(user: dict = Depends(get_current_user)):
        backups = await main_db.backups.find(_owner_query(user), {"_id": 0}).sort("created_at", -1).to_list(300)
        for b in backups:
            b["file_exists"] = _file_exists(b.get("file_name", ""))
        return backups

    @router.get("/schedules/list")
    async def get_schedules(user: dict = Depends(get_current_user)):
        return await main_db.backup_schedules.find(_owner_query(user), {"_id": 0}).to_list(50)

    # ── Auto-backup settings (singleton per tenant) ──
    @router.get("/auto-settings")
    async def get_auto_settings(user: dict = Depends(get_current_user)):
        entity_id = user.get("tenant_id", user.get("id", ""))
        doc = await main_db.backup_auto_settings.find_one({"entity_id": entity_id}, {"_id": 0})
        if not doc:
            doc = {
                "entity_id": entity_id,
                "enabled": False,
                "frequency": "daily",
                "time": "03:00",
                "keep_count": 7,
                "include_uploads": True,
            }
        return doc

    @router.post("/auto-settings")
    async def save_auto_settings(data: AutoBackupSettingsIn, user: dict = Depends(get_tenant_admin)):
        # p522-002: backup policy is an admin decision (the settings tab is adminOnly)
        entity_id = user.get("tenant_id", user.get("id", ""))
        doc = data.model_dump()
        doc["entity_id"] = entity_id
        doc["updated_at"] = datetime.now(timezone.utc).isoformat()
        await main_db.backup_auto_settings.update_one(
            {"entity_id": entity_id}, {"$set": doc}, upsert=True
        )
        doc.pop("_id", None)
        return {"message": "تم حفظ إعدادات النسخ التلقائي", "settings": doc}

    @router.post("/run-auto")
    async def run_auto_backup(user: dict = Depends(get_tenant_admin)):
        """Run an automatic-style backup right now (full tenant backup)."""
        return await create_backup({"backup_type": "auto"}, user)

    @router.post("/save-to-server")
    async def save_backup_to_server(user: dict = Depends(get_tenant_admin)):
        """Create a full backup and keep it on the server disk."""
        return await create_backup({"backup_type": "full"}, user)

    @router.get("/{backup_id}")
    async def get_backup(backup_id: str, user: dict = Depends(get_current_user)):
        b = await _owned_backup(backup_id, user)
        b["file_exists"] = _file_exists(b.get("file_name", ""))
        return b

    # ────────────────────────────────────────────────
    # Create Backup — Tenant
    # ────────────────────────────────────────────────

    @router.post("/create")
    async def create_backup(data: dict, admin: dict = Depends(get_tenant_admin)):
        backup_type = data.get("backup_type", "full")
        collections_to_backup = data.get("collections", None)

        db_data = await _dump_db(db)
        if collections_to_backup:
            db_data = {k: v for k, v in db_data.items() if k in collections_to_backup}

        total_records = _count_records(db_data)
        entity_id = admin.get("tenant_id", admin.get("id", ""))
        _require_tenant_scope(admin)  # p522-001
        # p522-003: bounded per-tenant storage (race-safe slot claim)
        if not await _claim_slot(entity_id, "manual", MAX_TENANT_BACKUPS):
            raise HTTPException(status_code=400,
                                detail=f"بلغت الحد الأقصى من النسخ المحفوظة ({MAX_TENANT_BACKUPS}) — احذف النسخ القديمة أولاً")
        ts = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')
        count = await main_db.backups.count_documents({}) + 1
        backup_num = f"BKP-{count:05d}-{uuid.uuid4().hex[:6]}"
        filename = f"tenant_{entity_id}_{ts}_{backup_num}.json.gz"

        envelope = {
            "schema_version": SCHEMA_VERSION,
            "backup_number": backup_num,
            "backup_type": backup_type,
            "entity_type": "tenant",
            "entity_id": entity_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "collections_count": len(db_data),
            "records_count": total_records,
            "data": db_data,
        }
        try:
            file_size = await _write_to_disk(filename, envelope)
        except Exception:
            await _release_slot(entity_id, "manual")  # p522-003
            raise

        record = {
            "id": str(uuid.uuid4()),
            "backup_number": backup_num,
            "entity_type": "tenant",
            "entity_id": entity_id,
            "entity_name": admin.get("company_name", admin.get("name", "")),
            "backup_type": backup_type,
            "format": "json.gz",
            "status": "completed",
            "file_name": filename,
            "file_size": file_size,
            "tables_count": len(db_data),
            "records_count": total_records,
            "schema_version": SCHEMA_VERSION,
            "is_encrypted": False,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            await main_db.backups.insert_one(record)
        except Exception:
            await _release_slot(entity_id, "manual")  # p522-003
            try:
                _backup_path(filename).unlink(missing_ok=True)
            except OSError:
                pass
            raise
        record.pop("_id", None)
        return record

    # ────────────────────────────────────────────────
    # Create Global Backup — Super Admin Only
    # Backs up: main_db + ALL tenant databases
    # ────────────────────────────────────────────────

    @router.post("/global")
    async def create_global_backup(admin: dict = Depends(get_super_admin)):
        from config.database import client as mongo_client

        ts = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')

        all_db_names = await mongo_client.list_database_names()
        tenant_db_names = [n for n in all_db_names if is_tenant_db(n)]  # p348

        global_data: dict = {
            "schema_version": SCHEMA_VERSION,
            "backup_type": "global",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "tenant_count": len(tenant_db_names),
            "databases": {},
        }

        total_records = 0

        # Main platform DB (strip passwords)
        main_dump = await _dump_db(main_db)
        for col_docs in main_dump.values():
            for doc in col_docs:
                doc.pop("password", None)
                doc.pop("hashed_password", None)
        global_data["databases"]["main"] = main_dump
        total_records += _count_records(main_dump)

        # All tenant DBs
        for db_name in tenant_db_names:
            try:
                tdb = mongo_client[db_name]
                tdb_dump = await _dump_db(tdb)
                global_data["databases"][db_name] = tdb_dump
                total_records += _count_records(tdb_dump)
            except Exception as e:
                logger.error(f"Failed to dump {db_name}: {e}")
                global_data["databases"][db_name] = {"_error": str(e)}

        count = await main_db.backups.count_documents({}) + 1
        backup_num = f"GLB-{count:05d}-{uuid.uuid4().hex[:6]}"
        filename = f"global_all_tenants_{ts}_{backup_num}.json.gz"
        global_data["backup_number"] = backup_num
        global_data["records_count"] = total_records

        file_size = await _write_to_disk(filename, global_data)

        record = {
            "id": str(uuid.uuid4()),
            "backup_number": backup_num,
            "entity_type": "global",
            "entity_id": "platform",
            "entity_name": f"Platform — {len(tenant_db_names)} مستأجر",
            "backup_type": "global",
            "format": "json.gz",
            "status": "completed",
            "file_name": filename,
            "file_size": file_size,
            "tables_count": len(tenant_db_names) + 1,
            "records_count": total_records,
            "schema_version": SCHEMA_VERSION,
            "is_encrypted": False,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        await main_db.backups.insert_one(record)
        record.pop("_id", None)
        return record

    # ────────────────────────────────────────────────
    # Download — serves actual stored file
    # ────────────────────────────────────────────────

    @router.get("/{backup_id}/download")
    async def download_backup(backup_id: str, user: dict = Depends(get_current_user)):
        backup = await _owned_backup(backup_id, user)
        fname = backup.get("file_name", "")
        fpath = _backup_path(fname)
        if not fpath.is_file():
            raise HTTPException(
                status_code=404,
                detail="ملف النسخة الاحتياطية غير موجود على القرص — تم حذفه أو لم يُنشأ بعد"
            )

        await main_db.backup_downloads.insert_one({
            "id": str(uuid.uuid4()),
            "backup_id": backup_id,
            "entity_type": "user",
            "entity_id": user.get("id", ""),
            "tenant_id": user.get("tenant_id"),
            "downloaded_by": user.get("name", user.get("email", "")),
            "downloaded_at": datetime.now(timezone.utc).isoformat(),
        })

        return FileResponse(fpath, media_type="application/gzip", filename=fname)

    # ────────────────────────────────────────────────
    # Safe Restore — from stored backup
    # Auto-snapshot → Restore → Validate → Rollback if needed
    # ────────────────────────────────────────────────

    @router.post("/{backup_id}/restore")
    async def restore_backup(backup_id: str, admin: dict = Depends(get_tenant_admin)):
        _require_tenant_scope(admin)  # p522-001
        backup = await _owned_backup(backup_id, admin)
        fname = backup.get("file_name", "")
        envelope = await _read_from_disk(fname)
        restore_data = envelope.get("data", {})

        if not restore_data:
            raise HTTPException(status_code=400, detail="ملف النسخة الاحتياطية فارغ أو غير صالح")

        # Step 1: Auto-snapshot before restore
        pre_rec, pre_data = await _auto_pre_restore_snapshot(db, main_db, admin)

        # Step 2: Perform restore atomically — any bad collection aborts all writes.
        from config.database import client as mongo_client
        async with await mongo_client.start_session() as _tx:
            async with _tx.start_transaction():
                restored_coll, restored_records, errors = await _do_restore(db, restore_data, session=_tx)

        # Step 3: Integrity check on the restored collections only. Older code
        # compared against EVERY tenant collection, so a valid partial backup
        # falsely reported drift whenever unrelated collections existed.
        post_data = await _dump_db(db)
        post_records = sum(len(post_data.get(c, [])) for c in restore_data if isinstance(restore_data.get(c), list))
        expected = _count_records(restore_data)
        integrity_ok = (post_records == expected)

        # Step 5: Log restore operation
        count = await main_db.backups.count_documents({}) + 1
        entity_id = admin.get("tenant_id", admin.get("id", ""))
        rst_rec = {
            "id": str(uuid.uuid4()),
            "backup_number": f"RST-{count:05d}-{uuid.uuid4().hex[:6]}",
            "entity_type": "tenant",
            "entity_id": entity_id,
            "entity_name": admin.get("company_name", admin.get("name", "")),
            "backup_type": "restore",
            "format": "json.gz",
            "status": "completed",
            "file_name": f"restored_from:{fname}",
            "file_size": 0,
            "tables_count": restored_coll,
            "records_count": restored_records,
            "schema_version": envelope.get("schema_version", "unknown"),
            "is_encrypted": False,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        await main_db.backups.insert_one(rst_rec)

        return {
            "success": True,
            "restored_collections": restored_coll,
            "restored_records": restored_records,
            "pre_restore_backup": pre_rec["backup_number"],
            "integrity_ok": integrity_ok,
            "expected_records": expected,
            "actual_records": post_records,
            "source_schema_version": envelope.get("schema_version", "unknown"),
            "errors": errors,
            "message": (
                "تم الاستعادة بنجاح مع التحقق من تكامل البيانات" if integrity_ok
                else f"تمت الاستعادة مع تحذير: {post_records} سجل بدلاً من {expected}"
            ),
        }

    # ────────────────────────────────────────────────
    # Restore from Upload — disaster recovery
    # ────────────────────────────────────────────────

    @router.post("/restore")
    @router.post("/restore-upload")
    async def restore_from_upload(
        admin: dict = Depends(get_tenant_admin),
        file: UploadFile = File(...)
    ):
        """Upload a .json or .json.gz backup file and restore from it."""
        _require_tenant_scope(admin)  # p522-001
        _upname = file.filename or ""
        if not (_upname.endswith('.json') or _upname.endswith('.json.gz') or _upname.endswith('.gz')):
            raise HTTPException(status_code=400, detail="الملف يجب أن يكون بصيغة .json أو .json.gz")

        chunks = []
        size = 0
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_BACKUP_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail="ملف النسخة الاحتياطية أكبر من الحد المسموح")
            chunks.append(chunk)
        content = b"".join(chunks)
        try:
            if _upname.endswith('.gz'):
                with gzip.GzipFile(fileobj=io.BytesIO(content), mode="rb") as gz:
                    raw = _read_limited(gz, MAX_BACKUP_JSON_BYTES)
            else:
                raw = content
            envelope = json.loads(raw.decode("utf-8"))
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"ملف غير صالح أو تالف: {str(e)}")

        restore_data = envelope.get("data", {})
        if not isinstance(restore_data, dict) or not restore_data:
            raise HTTPException(status_code=400, detail="بنية الملف غير صحيحة أو فارغة")

        # Pre-restore snapshot
        pre_rec, pre_data = await _auto_pre_restore_snapshot(db, main_db, admin)

        # Restore atomically; a malformed collection aborts with zero partial writes.
        from config.database import client as mongo_client
        async with await mongo_client.start_session() as _tx:
            async with _tx.start_transaction():
                restored_coll, restored_records, errors = await _do_restore(db, restore_data, session=_tx)

        return {
            "success": True,
            "restored_collections": restored_coll,
            "restored_records": restored_records,
            "pre_restore_backup": pre_rec["backup_number"],
            "source_schema_version": envelope.get("schema_version", "unknown"),
            "errors": errors,
            "message": "تم الاستعادة من الملف المرفوع بنجاح",
        }

    # ────────────────────────────────────────────────
    # Delete
    # ────────────────────────────────────────────────

    @router.delete("/{backup_id}")
    async def delete_backup(backup_id: str, admin: dict = Depends(get_tenant_admin)):
        b = await _owned_backup(backup_id, admin)
        fname = b.get("file_name", "")
        if fname:
            try:
                fpath = _backup_path(fname)
                if fpath.is_file():
                    fpath.unlink()
            except HTTPException:
                raise
            except OSError as e:
                logger.warning("Could not delete owned backup file: %s", type(e).__name__)
                raise HTTPException(status_code=500, detail="تعذر حذف ملف النسخة الاحتياطية")
        await main_db.backups.delete_one(_owner_query(admin, id=backup_id))
        # p522-003: deleting a manual backup frees the tenant's slot
        if b.get("backup_type") not in ("pre_restore_snapshot", "restore"):
            await _release_slot(b.get("entity_id", ""), "manual")
        return {"message": "تم حذف النسخة الاحتياطية من القاعدة والقرص"}

    # ────────────────────────────────────────────────
    # Schedules
    # ────────────────────────────────────────────────

    @router.post("/schedules")
    async def create_schedule(data: BackupScheduleIn, admin: dict = Depends(get_tenant_admin)):
        entity_id = admin.get("tenant_id", admin.get("id", ""))
        # p522-004: bounded schedule count per tenant (race-safe slot claim)
        if not await _claim_slot(entity_id, "sched", MAX_TENANT_SCHEDULES):
            raise HTTPException(status_code=400,
                                detail=f"بلغت الحد الأقصى من جداول النسخ ({MAX_TENANT_SCHEDULES}) — احذف جدولاً قديماً أولاً")
        schedule = {
            "id": str(uuid.uuid4()),
            "entity_type": "tenant",
            "entity_id": entity_id,
            **data.model_dump(),
            "is_active": True,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            await main_db.backup_schedules.insert_one(schedule)
        except Exception:
            await _release_slot(entity_id, "sched")
            raise
        schedule.pop("_id", None)
        return schedule

    @router.put("/schedules/{schedule_id}")
    async def update_schedule(schedule_id: str, data: dict, admin: dict = Depends(get_tenant_admin)):
        query = _owner_query(admin, id=schedule_id)
        existing = await main_db.backup_schedules.find_one(query, {"_id": 0})
        if not existing:
            raise HTTPException(status_code=404, detail="جدول النسخ الاحتياطي غير موجود")
        allowed = {"frequency", "time", "format", "auto_email", "email_to", "keep_last", "is_active"}
        update = {key: value for key, value in data.items() if key in allowed}
        update["updated_at"] = datetime.now(timezone.utc).isoformat()
        await main_db.backup_schedules.update_one(query, {"$set": update})
        return await main_db.backup_schedules.find_one(query, {"_id": 0})

    @router.delete("/schedules/{schedule_id}")
    async def delete_schedule(schedule_id: str, admin: dict = Depends(get_tenant_admin)):
        result = await main_db.backup_schedules.delete_one(_owner_query(admin, id=schedule_id))
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="جدول النسخ الاحتياطي غير موجود")
        await _release_slot(admin.get("tenant_id", admin.get("id", "")), "sched")  # p522-004
        return {"message": "تم حذف الجدول"}

    return router
