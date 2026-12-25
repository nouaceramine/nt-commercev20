"""p349 — Legacy system migration API.

First adapter: rlynx/BDV10 (Microsoft Access .dblx/.mdb/.accdb).
Tenant admin uploads the legacy DB file; a background job converts it
(mdbtools), imports masters + transactions with the faithful p159 logic
(FIFO debt allocation, opening balances), verifies against source
aggregates, and stores a full reconciliation report on the job doc.

Safety:
- One active job per tenant.
- Non-empty tenant DBs require ?force=true (import is additive — it never
  touches docs lacking import_source="BDV10").
- Full rollback endpoint purges every imported doc.
- Job state lives in the tenant DB (survives worker restarts, consistent
  across the 4 uvicorn workers).
"""
import asyncio
import os
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Query
from pymongo import MongoClient

from config.database import get_tenant_db
from utils.auth import get_tenant_admin
from core.db_naming import resolve_db_name
from services.legacy_import import bdv_service

router = APIRouter(prefix="/migration", tags=["legacy-migration"])

UPLOAD_ROOT = os.environ.get("LEGACY_UPLOAD_ROOT", "/legacy_uploads")
ALLOWED_EXT = (".dblx", ".mdb", ".accdb", ".zip")  # p351: .zip = canonical bundle (agent --dump)
MAX_BYTES = 300 * 1024 * 1024  # 300MB hard cap per legacy DB file
MAX_ZIP_MEMBERS = 256
MAX_ZIP_MEMBER_BYTES = 150 * 1024 * 1024
MAX_ZIP_TOTAL_BYTES = 600 * 1024 * 1024
JOBS_COLL = "migration_jobs"


def _now():
    return datetime.now(timezone.utc).isoformat()


def _sync_db(tenant_id: str):
    return MongoClient(os.environ["MONGO_URL"])[resolve_db_name(tenant_id)]


def _run_job(job_id: str, tenant_id: str, dblx_path: str, work_dir: str,
             bundle_dir: str = None):
    """Background worker (thread): runs the full pipeline, writes progress
    into the job doc in the tenant DB. bundle_dir set ⇒ p351 canonical bundle
    (agent --dump) — skip mdbtools, import directly."""
    db = _sync_db(tenant_id)

    def cb(step, label, done, total):
        db[JOBS_COLL].update_one(
            {"id": job_id},
            {"$set": {"step": step, "step_label": label, "done": done,
                      "total": total, "updated_at": _now()}})

    db[JOBS_COLL].update_one({"id": job_id},
                             {"$set": {"status": "running", "started_at": _now()}})
    try:
        if bundle_dir:
            report = bdv_service.run_import_from_dir(db, bundle_dir, cb)
        else:
            report = bdv_service.run_full_import(db, dblx_path, work_dir, cb)
        db[JOBS_COLL].update_one(
            {"id": job_id},
            {"$set": {"status": "done", "report": report, "finished_at": _now(),
                      "step": "done",
                      "step_label": "اكتمل الاستيراد بنجاح" if report.get("all_ok")
                      else "اكتمل الاستيراد مع فروقات — راجع التقرير"}})
        # success: free disk (source file + exported tables)
        try:
            import shutil
            shutil.rmtree(work_dir, ignore_errors=True)
            if os.path.exists(dblx_path):
                os.remove(dblx_path)
        except Exception:
            pass
    except Exception as e:
        db[JOBS_COLL].update_one(
            {"id": job_id},
            {"$set": {"status": "failed", "error": str(e)[:500],
                      "finished_at": _now(), "step_label": "فشل الاستيراد"}})


def _extract_bundle_zip(dblx_path: str, bundle_dir: str) -> None:
    """Extract only flat canonical JSON with compressed/uncompressed limits."""
    import shutil
    import zipfile
    try:
        with zipfile.ZipFile(dblx_path) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_MEMBERS:
                raise HTTPException(status_code=413, detail="حزمة ZIP تحتوي ملفات أكثر من الحد المسموح")
            extracted_total = 0
            seen_names = set()
            for info in infos:
                member = info.filename
                base = os.path.basename(member)
                if member != base or not base.endswith(".json") or ".." in member or base in seen_names:
                    continue
                if info.flag_bits & 0x1:
                    raise HTTPException(status_code=400, detail="حزم ZIP المشفرة غير مدعومة")
                if info.file_size > MAX_ZIP_MEMBER_BYTES or extracted_total + info.file_size > MAX_ZIP_TOTAL_BYTES:
                    raise HTTPException(status_code=413, detail="محتوى ZIP بعد فك الضغط يتجاوز الحد المسموح")
                seen_names.add(base)
                written = 0
                with zf.open(info) as src_fh, open(os.path.join(bundle_dir, base), "wb") as dst_fh:
                    while True:
                        chunk = src_fh.read(1024 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        extracted_total += len(chunk)
                        if written > MAX_ZIP_MEMBER_BYTES or extracted_total > MAX_ZIP_TOTAL_BYTES:
                            raise HTTPException(status_code=413, detail="محتوى ZIP بعد فك الضغط يتجاوز الحد المسموح")
                        dst_fh.write(chunk)
    except HTTPException:
        shutil.rmtree(bundle_dir, ignore_errors=True)
        try:
            os.remove(dblx_path)
        except OSError:
            pass
        raise
    except zipfile.BadZipFile:
        shutil.rmtree(bundle_dir, ignore_errors=True)
        try:
            os.remove(dblx_path)
        except OSError:
            pass
        raise HTTPException(status_code=400, detail="ملف ZIP تالف أو غير قابل للقراءة")


@router.post("/legacy/jobs")
async def create_legacy_import_job(
    file: UploadFile = File(...),
    force: bool = Query(False),
    user: dict = Depends(get_tenant_admin),
):
    """Upload a legacy DB file (rlynx/BDV10 .dblx) and start the import job."""
    tenant_id = user.get("tenant_id")
    if not tenant_id:
        raise HTTPException(status_code=400,
                            detail="هذه الميزة لحسابات المشتركين — حدّد المستأجر")
    fname = (file.filename or "").lower()
    if not fname.endswith(ALLOWED_EXT):
        raise HTTPException(
            status_code=400,
            detail="صيغة غير مدعومة — ارفع ملف قاعدة النظام القديم (.dblx / .mdb / .accdb) أو حزمة وكيل (.zip)")

    tdb = get_tenant_db(tenant_id)
    active = await tdb[JOBS_COLL].find_one(
        {"status": {"$in": ["queued", "running"]}}, {"_id": 0, "id": 1})
    if active:
        raise HTTPException(status_code=409,
                            detail="توجد عملية استيراد جارية — انتظر انتهاءها")

    existing_sales = await tdb.sales.estimated_document_count()
    if existing_sales > 0 and not force:
        raise HTTPException(
            status_code=409,
            detail=f"قاعدة بياناتك تحتوي {existing_sales} عملية بيع. الاستيراد إضافي "
                   "ولا يمس بياناتك الحالية، لكن أعد الإرسال مع force=true للتأكيد.")

    job_id = str(uuid.uuid4())
    job_dir = os.path.join(UPLOAD_ROOT, tenant_id, job_id)
    os.makedirs(job_dir, exist_ok=True)
    dblx_path = os.path.join(job_dir, "source" + os.path.splitext(fname)[1])

    import asyncio as _aio_m
    size = 0
    out = await _aio_m.to_thread(open, dblx_path, "wb")
    try:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_BYTES:
                await _aio_m.to_thread(out.close)
                try:
                    os.remove(dblx_path)
                except OSError:
                    pass
                raise HTTPException(status_code=413,
                                    detail="الملف أكبر من 300MB")
            await _aio_m.to_thread(out.write, chunk)
    finally:
        if not out.closed:
            await _aio_m.to_thread(out.close)

    bundle_dir = None
    if fname.endswith(".zip"):
        # p351: canonical bundle (sync agent --dump) — {Table}.json files
        bundle_dir = os.path.join(job_dir, "bundle")
        os.makedirs(bundle_dir, exist_ok=True)
        _extract_bundle_zip(dblx_path, bundle_dir)
        ok, missing = bdv_service.validate_bundle_dir(bundle_dir)
        if not ok:
            import shutil
            shutil.rmtree(bundle_dir, ignore_errors=True)
            try:
                os.remove(dblx_path)
            except OSError:
                pass
            raise HTTPException(
                status_code=400,
                detail="حزمة غير صالحة — أنتجها بأمر --dump من وكيل المزامنة "
                       f"(النواقص: {', '.join(missing)})")
    elif not bdv_service.detect_access_file(dblx_path):
        try:
            os.remove(dblx_path)
        except OSError:
            pass
        raise HTTPException(
            status_code=400,
            detail="الملف ليس قاعدة بيانات Access صالحة ولا حزمة وكيل — "
                   "تأكد أنه ملف rlynx/BDV10 الأصلي أو مخرجات --dump")

    job = {
        "id": job_id, "source_system": ("canonical-bundle" if bundle_dir else "rlynx-bdv10"),
        "file_name": file.filename, "file_size": size,
        "status": "queued", "step": "queued", "step_label": "في الانتظار",
        "done": 0, "total": 0, "report": None, "error": None,
        "created_by": user.get("name") or user.get("email", ""),
        "created_at": _now(), "updated_at": _now(),
    }
    await tdb[JOBS_COLL].insert_one(job)
    job.pop("_id", None)

    loop = asyncio.get_running_loop()
    loop.run_in_executor(None, _run_job, job_id, tenant_id, dblx_path, job_dir,
                         bundle_dir)
    return {"ok": True, "job": job}


@router.get("/legacy/jobs")
async def list_legacy_import_jobs(user: dict = Depends(get_tenant_admin)):
    tenant_id = user.get("tenant_id")
    if not tenant_id:
        raise HTTPException(status_code=400, detail="حساب غير مرتبط بمستأجر")
    tdb = get_tenant_db(tenant_id)
    jobs = await tdb[JOBS_COLL].find(
        {}, {"_id": 0, "report.checks": 0, "report.samples": 0,
             "report.export_counts": 0, "report.purged_previous": 0}
    ).sort("created_at", -1).limit(10).to_list(10)
    return {"jobs": jobs}


@router.get("/legacy/jobs/{job_id}")
async def get_legacy_import_job(job_id: str, user: dict = Depends(get_tenant_admin)):
    tenant_id = user.get("tenant_id")
    if not tenant_id:
        raise HTTPException(status_code=400, detail="حساب غير مرتبط بمستأجر")
    tdb = get_tenant_db(tenant_id)
    job = await tdb[JOBS_COLL].find_one({"id": job_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="عملية الاستيراد غير موجودة")
    return {"job": job}


@router.post("/legacy/jobs/{job_id}/rollback")
async def rollback_legacy_import(job_id: str, user: dict = Depends(get_tenant_admin)):
    """Purge every doc this importer wrote (import_source=BDV10)."""
    tenant_id = user.get("tenant_id")
    if not tenant_id:
        raise HTTPException(status_code=400, detail="حساب غير مرتبط بمستأجر")
    tdb = get_tenant_db(tenant_id)
    job = await tdb[JOBS_COLL].find_one({"id": job_id}, {"_id": 0, "status": 1})
    if not job:
        raise HTTPException(status_code=404, detail="عملية الاستيراد غير موجودة")
    if job["status"] in ("queued", "running"):
        raise HTTPException(status_code=409, detail="العملية جارية — لا يمكن التراجع الآن")
    loop = asyncio.get_running_loop()
    purged = await loop.run_in_executor(None, bdv_service.rollback_import, _sync_db(tenant_id))
    await tdb[JOBS_COLL].update_one(
        {"id": job_id},
        {"$set": {"status": "rolled_back", "rolled_back_at": _now(),
                  "rollback_counts": purged}})
    return {"ok": True, "purged": purged}


# ════════════════════════ p350: live mirror ════════════════════════
import hashlib
import secrets

from fastapi import Header, Request
from fastapi.responses import FileResponse

from config.database import main_db
from services.legacy_import import live_sync

AGENTS_COLL = "sync_agents"
AGENT_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "agents", "rlynx", "nt_sync_agent.py")


def _hash_token(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


async def _agent_from_token(x_sync_token: str = Header(None)):
    """Authenticate a sync agent by its bearer-style X-Sync-Token."""
    if not x_sync_token:
        raise HTTPException(status_code=401, detail="رمز المزامنة مفقود")
    agent = await main_db[AGENTS_COLL].find_one(
        {"token_hash": _hash_token(x_sync_token), "enabled": True}, {"_id": 0})
    if not agent:
        raise HTTPException(status_code=401, detail="رمز مزامنة غير صالح أو موقوف")
    return agent


@router.post("/live/tokens")
async def create_sync_token(body: dict = None, user: dict = Depends(get_tenant_admin)):
    """Generate a live-mirror sync token (shown ONCE — store it in the agent)."""
    tenant_id = user.get("tenant_id")
    if not tenant_id:
        raise HTTPException(status_code=400, detail="حساب غير مرتبط بمستأجر")
    existing = await main_db[AGENTS_COLL].count_documents(
        {"tenant_id": tenant_id, "enabled": True})
    if existing >= 3:
        raise HTTPException(status_code=409, detail="الحد الأقصى 3 وكلاء نشطين لكل مشترك")
    token = "ntsync_" + secrets.token_urlsafe(32)
    doc = {
        "id": str(uuid.uuid4()), "tenant_id": tenant_id,
        "label": (body or {}).get("label", "")[:80],
        "token_hash": _hash_token(token),
        "token_hint": token[-6:], "enabled": True,
        "created_at": _now(), "created_by": user.get("name") or user.get("email", ""),
        "last_seen_at": None, "last_push": None,
    }
    await main_db[AGENTS_COLL].insert_one(doc)
    return {"ok": True, "token": token, "agent": {k: v for k, v in doc.items()
            if k not in ("token_hash", "_id")}}


@router.get("/live/tokens")
async def list_sync_tokens(user: dict = Depends(get_tenant_admin)):
    tenant_id = user.get("tenant_id")
    if not tenant_id:
        raise HTTPException(status_code=400, detail="حساب غير مرتبط بمستأجر")
    # p513: revoked agents stay in the collection as an audit trail but must
    # not clutter the list (UI rendered them indistinguishable from active ones)
    agents = await main_db[AGENTS_COLL].find(
        {"tenant_id": tenant_id, "enabled": True},
        {"_id": 0, "token_hash": 0}).sort("created_at", -1).to_list(10)
    return {"agents": agents}


@router.delete("/live/tokens/{agent_id}")
async def revoke_sync_token(agent_id: str, user: dict = Depends(get_tenant_admin)):
    tenant_id = user.get("tenant_id")
    if not tenant_id:
        raise HTTPException(status_code=400, detail="حساب غير مرتبط بمستأجر")
    res = await main_db[AGENTS_COLL].update_one(
        {"id": agent_id, "tenant_id": tenant_id},
        {"$set": {"enabled": False, "revoked_at": _now()}})
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="الوكيل غير موجود")
    return {"ok": True}


@router.post("/live/push")
async def live_push(request: Request, agent: dict = Depends(_agent_from_token)):
    """Agent delta push. Body: {"tables": {"receipts": [...], "items": [...], ...}}.
    Applied idempotently into the tenant DB; masters first, then transactions."""
    body = await request.json()
    tables = body.get("tables") or {}
    if not isinstance(tables, dict) or not tables:
        raise HTTPException(status_code=400, detail="حمولة فارغة")
    total_rows = sum(len(v) for v in tables.values() if isinstance(v, list))
    if total_rows > 5000:
        raise HTTPException(status_code=413, detail="الدفعة أكبر من 5000 سطر — جزّئها")
    tenant_id = agent["tenant_id"]
    loop = asyncio.get_running_loop()

    def _apply():
        db = _sync_db(tenant_id)
        return live_sync.apply_push(db, tables)

    applied = await loop.run_in_executor(None, _apply)
    await main_db[AGENTS_COLL].update_one(
        {"id": agent["id"]},
        {"$set": {"last_seen_at": _now(), "last_push": applied,
                  "agent_version": body.get("agent_version", "")}})
    return {"ok": True, "applied": applied}


@router.get("/live/status")
async def live_status(user: dict = Depends(get_tenant_admin)):
    """Mirror status for the UI: agents heartbeat + per-kind synced counters."""
    tenant_id = user.get("tenant_id")
    if not tenant_id:
        raise HTTPException(status_code=400, detail="حساب غير مرتبط بمستأجر")
    agents = await main_db[AGENTS_COLL].find(
        {"tenant_id": tenant_id, "enabled": True},
        {"_id": 0, "token_hash": 0}).to_list(10)
    tdb = get_tenant_db(tenant_id)
    stats = await tdb.sync_stats.find_one({"_id": "live"}, {"_id": 0}) or {"rows": {}}
    live_counts = {
        "sales": await tdb.sales.count_documents({"sync_live": True}),
        "products": await tdb.products.count_documents({"sync_live": True}),
    }
    return {"agents": agents, "counters": stats.get("rows", {}),
            "live_docs": live_counts, "updated_at": stats.get("updated_at")}


@router.get("/live/reconciliation")
async def live_reconciliation(days: int = Query(40, le=120),
                              user: dict = Depends(get_tenant_admin)):
    """p355: two-system daily reconciliation — the agent's digest (truth computed
    from the LEGACY database) vs what the mirror actually stored here.
    Suggests cutover (dropping the legacy system) after 30 consecutive
    matching days with matching masters."""
    tenant_id = user.get("tenant_id")
    if not tenant_id:
        raise HTTPException(status_code=400, detail="حساب غير مرتبط بمستأجر")
    tdb = get_tenant_db(tenant_id)
    SRC = live_sync.SRC

    digests = await tdb.sync_digests.find(
        {"_id": {"$ne": "masters"}}, {"_id": 0}).sort("day", -1).to_list(days * 2)

    async def _actual(coll):
        pipeline = [
            {"$match": {"import_source": SRC}},
            {"$group": {
                "_id": {"$substrCP": [{"$ifNull": ["$created_at", ""]}, 0, 10]},
                "n": {"$sum": 1},
                "t": {"$sum": {"$ifNull": ["$total", 0]}},
                "c": {"$sum": {"$ifNull": ["$debt_amount", 0]}},
            }},
        ]
        return {d["_id"]: d for d in await tdb[coll].aggregate(pipeline).to_list(None)}

    actual = {"sale": await _actual("sales"),
              "purchase": await _actual("purchases")}

    by_day = {}
    for dg in digests:
        by_day.setdefault(dg.get("day", ""), []).append(dg)

    out_days = []
    for day in sorted(by_day.keys(), reverse=True)[:days]:
        ok_all, diffs = True, []
        for dg in by_day[day]:
            kind = dg.get("kind")
            act = actual.get(kind, {}).get(day) or {"n": 0, "t": 0.0, "c": 0.0}
            dn = int(dg.get("count") or 0) - int(act["n"])
            dt = round(float(dg.get("total") or 0) - float(act["t"]), 2)
            dc = (round(float(dg.get("credit") or 0) - float(act.get("c", 0.0)), 2)
                  if kind == "sale" else 0.0)
            if dn or abs(dt) >= 0.01 or abs(dc) >= 0.01:
                ok_all = False
                diffs.append(f"{kind}: n{dn:+d} t{dt:+.2f} c{dc:+.2f}")
        out_days.append({"day": day, "match": ok_all, "diff": "; ".join(diffs)})

    streak = 0
    for d in out_days:
        if d["match"]:
            streak += 1
        else:
            break

    md = await tdb.sync_digests.find_one({"_id": "masters"}, {"_id": 0})
    masters = None
    if md:
        mi = await tdb.products.count_documents({"import_source": SRC})
        mc = await tdb.customers.count_documents({"import_source": SRC})
        ms = await tdb.suppliers.count_documents({"import_source": SRC})
        masters = {
            "legacy": {"items": md.get("items", 0),
                       "customers": md.get("customers", 0),
                       "suppliers": md.get("suppliers", 0)},
            "mirrored": {"items": mi, "customers": mc, "suppliers": ms},
            "match": (mi == md.get("items", 0)
                      and mc == md.get("customers", 0)
                      and ms == md.get("suppliers", 0)),
        }

    suggested = streak >= 30 and (masters is None or masters["match"])
    return {
        "has_data": bool(digests),
        "days": out_days,
        "streak": streak,
        "masters": masters,
        "cutover": {
            "suggested": suggested,
            "reason": ("30+ يوماً متتالية متطابقة — الفصال آمن"
                       if suggested else "لم تكتمل 30 يوماً متطابقة بعد"),
        },
    }


@router.get("/live/agent/download")
async def download_agent(user: dict = Depends(get_tenant_admin)):
    """Serve the Windows sync agent script."""
    if not os.path.exists(AGENT_FILE):
        raise HTTPException(status_code=404, detail="ملف الوكيل غير منشور بعد")
    return FileResponse(AGENT_FILE, filename="nt_sync_agent.py",
                        media_type="text/x-python")


@router.get("/live/agent/kit")
async def download_agent_kit(user: dict = Depends(get_tenant_admin)):
    """p352: full Windows kit zip — agent + exe builder + auto-start installer
    + Arabic README. Subscriber builds the .exe with one double-click."""
    import io as _io
    import zipfile as _zipfile
    kit_dir = os.path.join(os.path.dirname(AGENT_FILE), "kit")
    files = [("nt_sync_agent.py", AGENT_FILE)]
    for name in ("build_exe.bat", "install_task.bat", "README_WINDOWS.txt"):
        files.append((name, os.path.join(kit_dir, name)))
    buf = _io.BytesIO()
    with _zipfile.ZipFile(buf, "w", _zipfile.ZIP_DEFLATED) as zf:
        for arcname, path in files:
            if not os.path.exists(path):
                raise HTTPException(status_code=404,
                                    detail=f"ملف الحزمة مفقود: {arcname}")
            zf.write(path, arcname)
    buf.seek(0)
    from fastapi.responses import StreamingResponse
    return StreamingResponse(
        buf, media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=nt_sync_agent_kit.zip"})
