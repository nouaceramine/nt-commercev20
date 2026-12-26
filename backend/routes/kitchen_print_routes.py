# -*- coding: utf-8 -*-
"""D2: kitchen thermal printing — settings, test ticket, manual re-fire.

Configuration lives under printer_settings (id "default").kitchen_printer:
  {enabled, host, port, auto_print, encoding, width, copies, store_name}
"""
import math
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request  # p635
from pydantic import BaseModel, Field

from services.escpos import (
    DEFAULT_PORT,
    DEFAULT_WIDTH,
    SUPPORTED_ENCODINGS,
    build_test_escpos,
    fire_kitchen_ticket,
    send_escpos,
)


def validate_kitchen_printer(data: dict) -> list:
    """Pure validation — returns a list of error codes (empty = valid)."""
    errors = []
    if (data.get("mode") or "direct") not in ("direct", "agent"):  # p623
        errors.append("bad_mode")
    if data.get("enabled") and not (data.get("host") or "").strip():
        errors.append("host_required")
    port = data.get("port", DEFAULT_PORT)
    try:
        p = int(port)
        if not 1 <= p <= 65535:
            errors.append("bad_port")
    except (TypeError, ValueError):
        errors.append("bad_port")
    if data.get("encoding", "cp1256") not in SUPPORTED_ENCODINGS:
        errors.append("bad_encoding")
    try:
        w = int(data.get("width", DEFAULT_WIDTH))
        if not 24 <= w <= 48:
            errors.append("bad_width")
    except (TypeError, ValueError):
        errors.append("bad_width")
    try:
        c = int(data.get("copies", 1))
        if not 1 <= c <= 3:
            errors.append("bad_copies")
    except (TypeError, ValueError):
        errors.append("bad_copies")
    return errors


_DEFAULT_KP = {
    "mode": "direct",  # p623
    "enabled": False,
    "host": "",
    "port": DEFAULT_PORT,
    "auto_print": False,
    "encoding": "cp1256",
    "width": DEFAULT_WIDTH,
    "copies": 1,
    "store_name": "",
}


class KitchenPrinterIn(BaseModel):
    enabled: bool = False
    host: str = ""
    port: int = DEFAULT_PORT
    auto_print: bool = False
    encoding: str = "cp1256"
    width: int = DEFAULT_WIDTH
    copies: int = Field(default=1, ge=1, le=3)
    store_name: str = ""
    mode: str = "direct"  # p623: direct (server→printer) | agent (LAN agent polls)


class PrinterIn(BaseModel):
    """p640: طابعة إضافية — قسم (تُوجَّه إليها أصناف عائلات محددة) أو كاشير (وصل الزبون)."""
    id: Optional[str] = None
    name: str = ""
    role: str = "section"  # section | receipt
    host: str = ""
    port: int = DEFAULT_PORT
    families: list = []    # معرّفات عائلات المنتجات (لدور section)
    copies: int = Field(default=1, ge=1, le=3)
    enabled: bool = True


def _sanitize_printer(p: dict) -> dict:
    """p640: تطبيع سجل طابعة — معرّف ثابت، حقول مضبوطة، بلا حقول زائدة."""
    import uuid as _uuid
    return {
        "id": (p.get("id") or "").strip() or "prt_" + _uuid.uuid4().hex[:8],
        "name": (p.get("name") or "").strip(),
        "role": p.get("role") if p.get("role") in ("section", "receipt") else "section",
        "host": (p.get("host") or "").strip(),
        "port": _safe_int(p.get("port", DEFAULT_PORT), DEFAULT_PORT, 1, 65535),
        "families": [str(f) for f in (p.get("families") or []) if f],
        "copies": _safe_int(p.get("copies", 1), 1, 1, 3),
        "enabled": bool(p.get("enabled", True)),
    }


def _safe_int(v, default, lo, hi):
    """p635: stored-pre-wall numerics may be NaN/text — default + clamp."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(f):
        return default
    return max(lo, min(int(f), hi))


def _safe_kp(kp: dict) -> dict:
    """p635 (عقيدة P615-002): تعقيم إعدادات الطابعة المخزنة للعرض والاستخدام —
    السم لا يكسر القراءة ولا تذكرة الاختبار؛ يُعرض بالقيم الافتراضية."""
    out = dict(kp or {})
    out["port"] = _safe_int(out.get("port", DEFAULT_PORT), DEFAULT_PORT, 1, 65535)
    out["width"] = _safe_int(out.get("width", DEFAULT_WIDTH), DEFAULT_WIDTH, 24, 48)
    out["copies"] = _safe_int(out.get("copies", 1), 1, 1, 3)
    if out.get("encoding") not in SUPPORTED_ENCODINGS:
        out["encoding"] = "cp1256"
    if (out.get("mode") or "direct") not in ("direct", "agent"):
        out["mode"] = "direct"
    for k in ("host", "store_name"):
        if not isinstance(out.get(k), str):
            out[k] = ""
    out["enabled"] = bool(out.get("enabled"))
    out["auto_print"] = bool(out.get("auto_print"))
    return out


def _json_safe(obj):
    """p635: strict-JSON read defense for stored print jobs — NaN/Inf -> 0."""
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else 0
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items() if k != "_id"}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    return obj


def create_kitchen_print_routes(db, get_current_user, get_tenant_admin) -> dict:
    router = APIRouter(prefix="/kitchen-print", tags=["kitchen-print"])
    from fastapi.security import HTTPBearer as _HTTPBearer
    from utils.permissions import create_cashier_block as _create_cashier_block
    _block_cashier = _create_cashier_block(get_current_user)
    _agent_bearer = _HTTPBearer(auto_error=False)

    async def _agent_or_user(request: Request, credentials=Depends(_agent_bearer)) -> dict:
        # Accept scoped kitchen_agent tokens on printer endpoints ONLY; delegate normal users.
        if credentials is not None:
            import jwt as _jwt
            from utils.jwt_config import SECRET_KEY as _SK, ALGORITHM as _ALG
            try:
                _payload = _jwt.decode(credentials.credentials, _SK, algorithms=[_ALG])
            except Exception:
                _payload = None
            if _payload and _payload.get("type") == "kitchen_agent":
                from utils.auth import ensure_token_not_revoked as _etr
                if not _payload.get("jti"):
                    raise HTTPException(status_code=401, detail="Agent token missing jti")
                await _etr(_payload)
                _tid = _payload.get("tenant_id")
                if not _tid:
                    raise HTTPException(status_code=401, detail="Agent token missing tenant")
                from config.database import get_tenant_db, set_tenant_context, main_db as _mdb
                _tenant = await _mdb.saas_tenants.find_one(
                    {"id": _tid}, {"_id": 0, "id": 1, "is_active": 1, "active": 1})
                if not _tenant or _tenant.get("is_active") is False or _tenant.get("active") is False:
                    raise HTTPException(status_code=403, detail="Tenant inactive")
                set_tenant_context(get_tenant_db(_tid))
                try:
                    from middleware.request_context import set_tenant_context as _rtc
                    _rtc(tenant_id=_tid, user_id=_payload.get("sub"))
                except Exception:
                    pass
                return {"id": _payload.get("sub"), "tenant_id": _tid,
                        "role": "kitchen_agent", "user_type": "kitchen_agent"}
        if credentials is None:
            raise HTTPException(status_code=401, detail="Authentication required")
        return await get_current_user(credentials, request)

    @router.get("/settings")
    async def get_kp_settings(user: dict = Depends(get_current_user)):
        doc = await db.printer_settings.find_one({"id": "default"}, {"_id": 0}) or {}
        kp = {**_DEFAULT_KP, **(doc.get("kitchen_printer") or {})}
        printers = [_sanitize_printer(p) for p in (doc.get("printers") or [])]  # p640
        return {"kitchen_printer": _safe_kp(kp), "printers": printers}  # p635

    @router.put("/settings")
    async def put_kp_settings(data: KitchenPrinterIn, admin: dict = Depends(get_tenant_admin)):
        payload = data.model_dump()
        payload["host"] = (payload["host"] or "").strip()
        errors = validate_kitchen_printer(payload)
        if errors:
            raise HTTPException(status_code=422, detail={"errors": errors})
        await db.printer_settings.update_one(
            {"id": "default"},
            {"$set": {"kitchen_printer": payload}},
            upsert=True,
        )
        return {"ok": True, "kitchen_printer": payload}

    class _PrintersBody(BaseModel):  # noqa: D101 — scoped body model
        printers: list = []

    @router.put("/printers")
    async def put_printers(data: _PrintersBody, admin: dict = Depends(get_tenant_admin)):
        """p640: استبدال قائمة الطابعات الإضافية بالكامل (أقسام + كاشير)."""
        printers, errors = [], []
        seen = set()
        for i, raw in enumerate(data.printers):
            p = _sanitize_printer(raw if isinstance(raw, dict) else {})
            if not p["name"]:
                errors.append(f"#{i + 1}: name_required")
            if p["enabled"] and not p["host"]:
                errors.append(f"#{i + 1}: host_required")
            if p["id"] in seen:
                p["id"] = ""  # يُعاد توليده أدناه
            if not p["id"]:
                import uuid as _uuid
                p["id"] = "prt_" + _uuid.uuid4().hex[:8]
            seen.add(p["id"])
            printers.append(p)
        if errors:
            raise HTTPException(status_code=422, detail={"errors": errors})
        await db.printer_settings.update_one(
            {"id": "default"},
            {"$set": {"printers": printers}},
            upsert=True,
        )
        return {"ok": True, "printers": printers}

    @router.post("/printers/{pid}/test")
    async def test_printer(pid: str, admin: dict = Depends(get_tenant_admin)):
        """p640: تذكرة اختبار على طابعة محددة عبر الوكيل (تُطبع على عنوانها هي)."""
        doc = await db.printer_settings.find_one({"id": "default"}, {"_id": 0}) or {}
        printers = [_sanitize_printer(p) for p in (doc.get("printers") or [])]
        target = next((p for p in printers if p["id"] == pid), None)
        if not target:
            raise HTTPException(status_code=404, detail="الطابعة غير موجودة")
        if not target["host"]:
            raise HTTPException(status_code=400, detail="عنوان الطابعة غير مضبوط")
        from services.escpos import _insert_job

        kind = "receipt" if target["role"] == "receipt" else "kot"
        payload = {
            "id": None,
            "code": "TEST-" + pid[-4:].upper(),
            "table_name": None,
            "source": "test",
            "items": [
                {"product_name": f"اختبار {target['name']}", "quantity": 1,
                 "unit_price": 0}
            ],
            "notes": "تذكرة اختبار — إن وصلتك فالطابعة جاهزة",
            "created_at": datetime.now().isoformat(),
            "total": 0,
        }
        if kind == "receipt":
            payload["receipt"] = {"invoice_number": "TEST", "method": "cash",
                                  "amount": 0, "paid_at": None, "paid_by": "test"}
        job = await _insert_job(
            db, {"id": None, "code": payload["code"]}, payload,
            trigger="test", role=target["role"], kind=kind, printer=target,
        )
        return {"ok": True, "job_id": job["id"], "printer": target["name"]}

    @router.post("/test")
    async def test_kp(admin: dict = Depends(get_tenant_admin)):
        doc = await db.printer_settings.find_one({"id": "default"}, {"_id": 0}) or {}
        kp = _safe_kp({**_DEFAULT_KP, **(doc.get("kitchen_printer") or {})})  # p635
        if not kp.get("host"):
            raise HTTPException(status_code=400, detail="عنوان الطابعة غير مضبوط")
        payload = build_test_escpos(kp.get("store_name", ""), kp["encoding"], kp["width"])
        try:
            import asyncio
            await asyncio.to_thread(send_escpos, kp["host"], int(kp["port"]), payload)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=502, detail=f"تعذّر الوصول للطابعة: {str(e)[:200]}")
        return {"ok": True}

    # ── p623: LAN print agent (الطابعة على شبكة المطعم المحلية) ──
    @router.get("/agent/jobs")
    async def agent_poll_jobs(limit: int = 5, user: dict = Depends(_agent_or_user)):
        """يسحب الوكيل التذاكر المعلّقة. التسليم lease لـ90 ثانية: إن لم يؤكّد
        الوكيل الطباعة يعود الطلب pending تلقائيًا."""
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc)
        stale = (now - timedelta(seconds=90)).isoformat()
        limit = max(1, min(int(limit or 5), 20))
        jobs = []
        cursor = db.print_jobs.find({
            "role": "kitchen",
            "$or": [
                {"status": "pending"},
                {"status": "delivered", "delivered_at": {"$lt": stale}},
            ],
        }, {"_id": 0}).sort("created_at", 1).limit(limit)
        async for j in cursor:
            await db.print_jobs.update_one(
                {"id": j["id"], "status": j["status"]},
                {"$set": {"status": "delivered", "delivered_at": now.isoformat()},
                 "$inc": {"attempts": 1}},
            )
            j["status"] = "delivered"
            jobs.append(_json_safe(j))  # p635
        # heartbeat — تعرضه الواجهة كـ«الوكيل متصل»
        await db.printer_settings.update_one(
            {"id": "default"},
            {"$set": {"kitchen_printer.agent_last_seen": now.isoformat()}},
            upsert=True,
        )
        return {"jobs": jobs}

    @router.post("/agent/jobs/{job_id}/ack")
    async def agent_ack_job(job_id: str, body: dict, user: dict = Depends(_agent_or_user)):
        from datetime import datetime, timezone
        ok = bool((body or {}).get("ok"))
        err = str((body or {}).get("error") or "")[:300] or None
        r = await db.print_jobs.update_one(
            {"id": job_id},
            {"$set": {
                "status": "printed" if ok else "failed",
                "printed_at": datetime.now(timezone.utc).isoformat(),
                "error": err,
            }},
        )
        if r.matched_count == 0:
            raise HTTPException(status_code=404, detail="job not found")
        # p643: وصل المطبخ طُبع فعلًا → الطلب «قيد التحضير» (قبل الجاهزية التلقائية)
        if ok:
            try:
                job = await db.print_jobs.find_one(
                    {"id": job_id}, {"_id": 0, "role": 1, "kind": 1, "order_id": 1}
                )
                if (
                    job
                    and job.get("role") == "kitchen"
                    and job.get("kind") == "kot"
                    and job.get("order_id")
                ):
                    await db.kitchen_orders.update_one(
                        {"id": job["order_id"], "status": "pending"},
                        {"$set": {
                            "status": "preparing",
                            "updated_at": datetime.now(timezone.utc),
                        }},
                    )
            except Exception:  # noqa: BLE001
                pass
        try:
            await db.print_logs.insert_one({
                "type": "kitchen_ticket_agent_ack",
                "job_id": job_id,
                "ok": ok,
                "error": err,
                "at": datetime.now(timezone.utc),
            })
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True}

    @router.get("/agent/status")
    async def agent_status(user: dict = Depends(get_current_user)):
        """للواجهة: آخر ظهور للوكيل + عدّادات الطلبات."""
        from datetime import datetime, timezone, timedelta
        doc = await db.printer_settings.find_one({"id": "default"}, {"_id": 0}) or {}
        kp = {**_DEFAULT_KP, **(doc.get("kitchen_printer") or {})}
        last = kp.get("agent_last_seen")
        if not isinstance(last, str):  # p635: سم مخزن لا يكسر strict-JSON
            last = None
        online = False
        if last:
            try:
                online = (datetime.now(timezone.utc) - datetime.fromisoformat(last.replace("Z", "+00:00"))) < timedelta(seconds=30)
            except Exception:  # noqa: BLE001
                online = False
        pending = await db.print_jobs.count_documents({"role": "kitchen", "status": "pending"})
        failed = await db.print_jobs.count_documents({"role": "kitchen", "status": "failed"})
        return {"agent_online": online, "agent_last_seen": last, "pending": pending, "failed": failed}

    @router.post("/agent/retry-failed")
    async def agent_retry_failed(user: dict = Depends(get_current_user)):
        r = await db.print_jobs.update_many(
            {"role": "kitchen", "status": "failed"},
            {"$set": {"status": "pending", "delivered_at": None, "error": None}},
        )
        return {"requeued": r.modified_count}

    # ── p625: تنزيل وكيل طابعة المطبخ من زر «تثبيت» في الواجهة ──
    async def _tenant_from_query_token(t: str) -> str:
        import jwt as _jwt
        from utils.jwt_config import SECRET_KEY, ALGORITHM
        from utils.auth import ensure_token_not_revoked as _etr
        try:
            payload = _jwt.decode(t or "", SECRET_KEY, algorithms=[ALGORITHM])
        except Exception:
            raise HTTPException(status_code=401, detail="invalid token")
        ptype = payload.get("type")
        tid = payload.get("tenant_id") or (payload.get("sub") if ptype != "kitchen_agent" else None)
        if not tid or ptype not in (None, "tenant", "kitchen_agent"):
            raise HTTPException(status_code=401, detail="invalid token")
        if ptype == "kitchen_agent" and not payload.get("jti"):
            raise HTTPException(status_code=401, detail="invalid agent token")
        await _etr(payload)
        from config.database import main_db as _mdb
        _tenant = await _mdb.saas_tenants.find_one(
            {"id": tid}, {"_id": 0, "id": 1, "is_active": 1, "active": 1})
        if not _tenant or _tenant.get("is_active") is False or _tenant.get("active") is False:
            raise HTTPException(status_code=403, detail="Tenant inactive")
        return tid

    @router.get("/agent/download-exe")
    async def agent_download_exe(t: str = ""):
        """يبث ملف الوكيل التنفيذي — محمي برمز مستأجر صالح (30 يومًا) في الاستعلام."""
        await _tenant_from_query_token(t)
        import os as _os
        from fastapi.responses import FileResponse
        path = "/app/downloads/NT-Kitchen-Agent.exe"
        if not _os.path.exists(path):
            raise HTTPException(status_code=404, detail="agent build not available")
        return FileResponse(path, media_type="application/octet-stream",
                            filename="NT-Kitchen-Agent.exe")

    @router.get("/agent/download-config")
    async def agent_download_config(t: str = ""):
        """يولّد config.json للوكيل من إعدادات طابعة المستأجر صاحب الرمز."""
        tid = await _tenant_from_query_token(t)
        from config.database import get_tenant_db
        tdb = get_tenant_db(tid)
        doc = await tdb.printer_settings.find_one({"id": "default"}, {"_id": 0}) or {}
        kp = {**_DEFAULT_KP, **(doc.get("kitchen_printer") or {})}
        return {
            "server": "https://nt-commerce.net",
            "email": "",
            "password": "",
            "token": t,
            "printer_host": kp.get("host") or "",
            "printer_port": int(kp.get("port") or 9100),
            "paper_width_dots": 576 if int(kp.get("width") or 42) >= 42 else 384,
            "copies": int(kp.get("copies") or 1),
            "poll_seconds": 2.5,
            "render_mode": "raster",
            "debug_dir": "debug",
            "store_name": kp.get("store_name") or "",
            # p626: شاشة الزبون VFD المدمجة — كشف تلقائي لأول منفذ COM، جسر محلي 18661
            "vfd": {"enabled": True, "port": "", "baudrate": 9600,
                    "protocol": "clr", "http_port": 18661},
        }

    # ── p626: شاشة الزبون VFD — المنصة وسيط بين صفحة POS والوكيل ──
    # (المتصفحات الحديثة تمنع fetch من صفحة https إلى جسر محلي على 127.0.0.1)
    _VFD_STALE_SECONDS = 45

    @router.put("/display-total")
    async def display_total_push(body: dict, user: dict = Depends(get_current_user)):
        """صفحة POS تدفع المجموع الحالي للسلة (قيمة رقمية فقط، لكل مستأجر)."""
        from datetime import datetime, timezone
        tid = user.get("tenant_id") or user.get("sub")
        try:
            total = float(body.get("total") or 0)
        except (TypeError, ValueError):
            total = 0.0
        if not math.isfinite(total) or total < 0:
            total = 0.0
        from config.database import get_tenant_db
        tdb = get_tenant_db(tid)
        await tdb.vfd_state.update_one(
            {"id": "display_total"},
            {"$set": {"id": "display_total", "total": total,
                      "at": datetime.now(timezone.utc).isoformat()}},
            upsert=True,
        )
        return {"ok": True}

    @router.get("/agent/display-total")
    async def agent_display_total(t: str = ""):
        """الوكيل يستطلع آخر مجموع مدفوع — 0 بعد انتهاء الصلاحية (شاشة ترحيب)."""
        from datetime import datetime, timezone
        tid = await _tenant_from_query_token(t)
        from config.database import get_tenant_db
        tdb = get_tenant_db(tid)
        doc = await tdb.vfd_state.find_one({"id": "display_total"}, {"_id": 0}) or {}
        total = float(doc.get("total") or 0)
        at = doc.get("at") or ""
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(
                at.replace("Z", "+00:00"))).total_seconds()
            if age > _VFD_STALE_SECONDS:
                total = 0.0
        except Exception:  # noqa: BLE001
            total = 0.0
        return {"total": total}

    @router.get("/agent/installer")
    async def agent_installer(user: dict = Depends(get_tenant_admin), _bc: dict = Depends(_block_cashier)):
        # SEC-C-01 fix: admins only (cashier blocked), mint scoped kitchen_agent token (jti, no admin role).
        tid = user.get("tenant_id") or user.get("sub")
        import uuid as _uuid
        import jwt as _jwt
        from datetime import datetime, timezone, timedelta
        from utils.jwt_config import SECRET_KEY, ALGORITHM
        from fastapi.responses import Response
        _now = datetime.now(timezone.utc)
        tok = _jwt.encode({
            "sub": f"kp_agent:{_uuid.uuid4().hex[:16]}",
            "tenant_id": tid,
            "type": "kitchen_agent",
            "role": "kitchen_agent",
            "jti": _uuid.uuid4().hex,
            "iat": _now,
            "exp": _now + timedelta(days=14),
        }, SECRET_KEY, algorithm=ALGORITHM)
        base = "https://nt-commerce.net/api/kitchen-print/agent"
        bat = (
            "@echo off\r\n"
            "chcp 65001 >nul\r\n"
            "title NT Kitchen Agent Installer\r\n"
            'set "DIR=%LOCALAPPDATA%\\NT-Kitchen-Agent"\r\n'
            'if not exist "%DIR%" mkdir "%DIR%"\r\n'
            "echo [1/3] Telechargement de l'agent...\r\n"
            f"powershell -NoProfile -ExecutionPolicy Bypass -Command \"Invoke-WebRequest -UseBasicParsing -Uri '{base}/download-exe?t={tok}' -OutFile '%DIR%\\\\NT-Kitchen-Agent.exe'\"\r\n"
            'if not exist "%DIR%\\NT-Kitchen-Agent.exe" ( echo ECHEC telechargement ^& pause ^& exit /b 1 )\r\n'
            "echo [2/3] Configuration...\r\n"
            f"powershell -NoProfile -ExecutionPolicy Bypass -Command \"Invoke-WebRequest -UseBasicParsing -Uri '{base}/download-config?t={tok}' -OutFile '%DIR%\\\\config.json'\"\r\n"
            "echo [3/3] Demarrage automatique...\r\n"
            'start "" "%DIR%\\NT-Kitchen-Agent.exe" --install\r\n'
            "echo Termine - l'agent tournera en arriere-plan a chaque demarrage.\r\n"
            "timeout /t 5 >nul\r\n"
        )
        return Response(
            content=bat.encode("utf-8"),
            media_type="application/octet-stream",
            headers={"Content-Disposition":
                     "attachment; filename=nt-kitchen-agent-installer.bat"},
        )

    @router.post("/ticket/{order_id}")
    async def fire_ticket(order_id: str, user: dict = Depends(get_current_user)):
        order = await db.kitchen_orders.find_one({"id": order_id}, {"_id": 0})
        if not order:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        result = await fire_kitchen_ticket(db, order, trigger="manual")
        if not result["sent"]:
            raise HTTPException(status_code=400, detail="طابعة المطبخ غير مفعّلة — اضبطها من الإعدادات")
        if not result["ok"]:
            raise HTTPException(status_code=502, detail=f"فشلت الطباعة: {result['error']}")
        return {"ok": True}

    return {"router": router}
