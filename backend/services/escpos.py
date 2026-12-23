# -*- coding: utf-8 -*-
"""D2: ESC/POS direct thermal printing for kitchen order tickets (KOT).

Algerian kitchens typically run 58/80mm thermal printers reachable over raw
TCP on port 9100. The browser print path (KDS window.print) needs a manned
screen + print dialog; this module fires the ticket straight to the printer
when a kitchen order is created/appended.

- build_kot_escpos: pure builder → ESC/POS byte payload (testable, no I/O)
- send_escpos: blocking TCP sender (run via asyncio.to_thread)
- maybe_auto_fire_kitchen_ticket: fire-and-forget hook used by the
  restaurant routes after order create/append; never raises.
"""
import asyncio
import socket
from datetime import datetime, timezone

ESC = b"\x1b"
GS = b"\x1d"
INIT = ESC + b"@"
ALIGN_CENTER = ESC + b"a" + b"\x01"
ALIGN_LEFT = ESC + b"a" + b"\x00"
DOUBLE_ON = GS + b"!" + b"\x11"   # double width + height
DOUBLE_OFF = GS + b"!" + b"\x00"
BOLD_ON = ESC + b"E" + b"\x01"
BOLD_OFF = ESC + b"E" + b"\x00"
CUT = GS + b"V" + b"\x41" + b"\x03"  # partial cut with feed

DEFAULT_WIDTH = 42          # 80mm printers; 58mm ≈ 32
DEFAULT_PORT = 9100
# cp864 is the DOS Arabic page many DZ printers ship with, but CPython codec
# lacks the Arabic block — cp1256 is the safe default.
SUPPORTED_ENCODINGS = ("cp1256", "utf-8", "cp864")


def _fmt_qty(q) -> str:
    try:
        f = float(q)
        return str(int(f)) if f == int(f) else f"{f:g}"
    except Exception:  # noqa: BLE001
        return str(q)


def _clip(text: str, width: int) -> str:
    text = (text or "").replace("\n", " ").strip()
    return text if len(text) <= width else text[: max(width - 2, 1)] + ".."


def build_kot_escpos(order: dict, store_name: str = "", encoding: str = "cp1256",
                     width: int = DEFAULT_WIDTH) -> bytes:
    """Build the ESC/POS payload for a kitchen order ticket. Pure — no I/O."""
    if encoding not in SUPPORTED_ENCODINGS:
        encoding = "cp1256"
    width = max(24, min(int(width or DEFAULT_WIDTH), 48))
    sep = "-" * width

    def line(text: str) -> bytes:
        return (text + "\n").encode(encoding, errors="replace")

    parts = [INIT, ALIGN_CENTER]
    if store_name:
        parts += [BOLD_ON, line(_clip(store_name, width)), BOLD_OFF]
    parts += [DOUBLE_ON, line(_clip(str(order.get("code") or "—"), width)), DOUBLE_OFF]

    table = order.get("table_name")
    if table:
        parts += [BOLD_ON, line(_clip(f"طاولة: {table}", width)), BOLD_OFF]
    parts.append(line(sep))
    parts.append(ALIGN_LEFT)

    for it in order.get("items") or []:
        name = _clip(str(it.get("product_name") or "?"), width - 8)
        qty = _fmt_qty(it.get("quantity", 1))
        parts += [BOLD_ON, line(f"{qty} x {name}"), BOLD_OFF]
        variant = it.get("variant")
        if isinstance(variant, dict) and variant.get("name"):
            parts.append(line(f"   • {_clip(str(variant['name']), width - 5)}"))
        for mod in it.get("modifiers") or []:
            if isinstance(mod, dict) and mod.get("name"):
                parts.append(line(f"   + {_clip(str(mod['name']), width - 5)}"))
        for rem in it.get("removed_ingredients") or []:  # p623: «بدون» على التذكرة
            rn = rem.get("name_ar") or rem.get("name") if isinstance(rem, dict) else str(rem)
            if rn:
                parts.append(line(f"   - بدون {_clip(str(rn), width - 9)}"))
        if it.get("note"):
            parts.append(line(f"   ! {_clip(str(it['note']), width - 5)}"))

    parts.append(ALIGN_CENTER)
    parts.append(line(sep))
    if order.get("notes"):
        parts += [BOLD_ON, line(_clip(f"ملاحظة: {order['notes']}", width)), BOLD_OFF]
    ts = order.get("created_at")
    if isinstance(ts, datetime):
        ts = ts.isoformat()
    if ts:
        parts.append(line(str(ts)[:16].replace("T", " ")))
    parts.append(line(f"المصدر: {order.get('source') or 'pos'}"))
    parts.append(b"\n\n\n")
    parts.append(CUT)
    return b"".join(parts)


def build_test_escpos(store_name: str = "", encoding: str = "cp1256",
                      width: int = DEFAULT_WIDTH) -> bytes:
    return build_kot_escpos(
        {"code": "TEST-PRINT", "table_name": None, "source": "test",
         "items": [{"product_name": "اختبار طباعة المطبخ", "quantity": 1}],
         "notes": "تذكرة اختبار — إن وصلتك فالطابعة جاهزة",
         "created_at": datetime.now(timezone.utc).isoformat()},
        store_name=store_name, encoding=encoding, width=width)


def send_escpos(host: str, port: int, payload: bytes, timeout: float = 5.0) -> None:
    """Blocking raw-TCP sender — call via asyncio.to_thread. Raises on failure."""
    with socket.create_connection((host, int(port)), timeout=timeout) as sock:
        sock.sendall(payload)


def _jsonable(obj):
    """Kitchen order docs carry datetimes — jobs must be plain JSON."""
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items() if k != "_id"}
    if isinstance(obj, list):
        return [_jsonable(v) for v in obj]
    return obj


async def _insert_job(db, order: dict, payload: dict, trigger: str,
                      role: str, kind: str, printer: dict = None,
                      part: tuple = None) -> dict:
    """Insert one print job. `printer` (p640) targets a specific printer by
    host/port — the agent falls back to its own configured printer when null."""
    import uuid as _uuid
    if part:
        payload = dict(payload)
        payload["part_index"], payload["part_total"] = part
    job = {
        "id": "pj_" + _uuid.uuid4().hex[:16],
        "role": role,
        "kind": kind,
        "order_id": order.get("id"),
        "order_code": order.get("code"),
        "payload": _jsonable(payload),
        "printer": (  # p640: وجهة محددة — الوكيل يطبع عليها بدل طابعته الافتراضية
            {
                "host": printer.get("host"),
                "port": int(printer.get("port") or DEFAULT_PORT),
                "name": printer.get("name") or "",
                "copies": max(1, min(int(printer.get("copies") or 1), 3)),
            }
            if printer
            else None
        ),
        "status": "pending",          # pending → delivered → printed | failed
        "trigger": trigger,
        "attempts": 0,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "delivered_at": None,
        "printed_at": None,
        "error": None,
    }
    await db.print_jobs.insert_one(job)
    return job


async def enqueue_kitchen_ticket(db, order: dict, trigger: str = "auto") -> dict:
    """p623: queue a KOT for the LAN print agent (cloud server cannot reach
    the restaurant's private 192.168.x.x printer). The agent polls
    /kitchen-print/agent/jobs, prints, and ACKs.
    p643: أصناف «سفري» تُعلَّم بادئة على الاسم كي تُجهَّز في كيس منفصل."""
    payload = order
    items = order.get("items") or []
    if any(it.get("takeaway") for it in items) and not all(
        it.get("takeaway") for it in items
    ):
        payload = dict(order)
        payload["items"] = [
            dict(it, product_name=("⏏ سفري: " + (it.get("product_name") or ""))
                 if it.get("takeaway") else it.get("product_name"))
            for it in items
        ]
    job = await _insert_job(db, order, payload, trigger, role="kitchen", kind="kot")
    return {"ok": True, "error": None, "sent": True, "queued": True, "job_id": job["id"]}


async def enqueue_routed_tickets(db, order: dict, trigger: str = "auto") -> dict:
    """p640: multi-printer routing — يُقسَّم وصل المطبخ حسب عائلات المنتجات على
    الطابعات المضبوطة في الإعدادات. كل قسم يستلم أصنافه فقط مع ترويسة
    «جزء X من Y»؛ ما لا يطابق أي طابعة يذهب للطابعة الافتراضية (الوكيل).
    بدون طابعات أقسام مضبوطة → السلوك القديم (وصل واحد)."""
    settings = await db.printer_settings.find_one({"id": "default"}, {"_id": 0}) or {}
    printers = [
        p for p in (settings.get("printers") or [])
        if p.get("enabled") and p.get("role") == "section" and p.get("host")
    ]
    if not printers:
        return await enqueue_kitchen_ticket(db, order, trigger=trigger)
    # p643: أصناف «سفري» تنفصل في جزء مستقل أخير — تُجهَّز في كيس منفصل
    takeaway_items = [
        it for it in (order.get("items") or []) if it.get("takeaway")
    ]
    dinein_items = [
        it for it in (order.get("items") or []) if not it.get("takeaway")
    ]
    # عائلة كل صنف من كتالوج المنتجات
    pids = [
        it.get("product_id")
        for it in dinein_items
        if it.get("product_id")
    ]
    fam_of = {}
    if pids:
        async for p in db.products.find(
            {"id": {"$in": pids}}, {"_id": 0, "id": 1, "family_id": 1}
        ):
            fam_of[p["id"]] = p.get("family_id")
    buckets = {}   # printer_id -> (printer, items)
    fallback = []
    for it in dinein_items:
        fid = fam_of.get(it.get("product_id"))
        target = None
        if fid:
            for pr in printers:
                if fid in (pr.get("families") or []):
                    target = pr
                    break
        if target:
            buckets.setdefault(target["id"], (target, []))[1].append(it)
        else:
            fallback.append(it)
    total_parts = (
        len(buckets) + (1 if fallback else 0) + (1 if takeaway_items else 0)
    )
    job_ids, idx = [], 0
    for pr, items in buckets.values():
        idx += 1
        payload = dict(order)
        payload["items"] = items
        payload["section_printer"] = pr.get("name") or ""
        job = await _insert_job(
            db, order, payload, trigger, role="kitchen", kind="kot",
            printer=pr, part=(idx, total_parts),
        )
        job_ids.append(job["id"])
    if fallback:
        idx += 1
        payload = dict(order)
        payload["items"] = fallback
        payload["section_printer"] = ""  # الطابعة الافتراضية (إعدادات الوكيل)
        job = await _insert_job(
            db, order, payload, trigger, role="kitchen", kind="kot",
            printer=None, part=(idx, total_parts),
        )
        job_ids.append(job["id"])
    if takeaway_items:
        idx += 1
        payload = dict(order)
        payload["items"] = takeaway_items
        payload["section_printer"] = "سفري"  # p643: جزء مستقل لطلبات «يأخذه معه»
        job = await _insert_job(
            db, order, payload, trigger, role="kitchen", kind="kot",
            printer=None, part=(idx, total_parts),
        )
        job_ids.append(job["id"])
    return {
        "ok": True, "error": None, "sent": True, "queued": True,
        "job_id": job_ids[0] if job_ids else None, "jobs": job_ids,
        "parts": total_parts,
    }


async def enqueue_receipt_tickets(db, order: dict, payment: dict,
                                  sale: dict = None, trigger: str = "receipt") -> dict:
    """p640: وصل الزبون على طابعات الكاشير (role=receipt) بعد كل دفعة نقدية/بطاقة —
    الأصناف + المجموع + رقم الفاتورة. بلا طابعة كاشير مضبوطة → تخطٍّ صامت."""
    settings = await db.printer_settings.find_one({"id": "default"}, {"_id": 0}) or {}
    printers = [
        p for p in (settings.get("printers") or [])
        if p.get("enabled") and p.get("role") == "receipt" and p.get("host")
    ]
    if not printers:
        return {"ok": True, "skipped": True, "jobs": []}
    payload = dict(order)
    payload["receipt"] = {
        "invoice_number": (sale or {}).get("invoice_number") or payment.get("invoice_number"),
        "method": payment.get("method"),
        "amount": payment.get("amount"),
        "received": payment.get("received"),              # p643: المستلم نقدًا — يُطبع على الوصل
        "change_returned": payment.get("change_returned"),  # p643: الباقي المُرجَع للزبون
        "paid_at": payment.get("paid_at"),
        "paid_by": payment.get("paid_by"),
    }
    job_ids = []
    for pr in printers:
        job = await _insert_job(
            db, order, payload, trigger, role="receipt", kind="receipt",
            printer=pr,
        )
        job_ids.append(job["id"])
    return {"ok": True, "jobs": job_ids}


async def fire_kitchen_ticket(db, order: dict, trigger: str = "auto") -> dict:
    """Send a KOT for `order` to the configured kitchen printer. Never raises.

    Returns {"ok": bool, "error": str|None, "sent": bool} and appends a
    print_logs entry when the printer is configured.
    """
    try:
        settings = await db.printer_settings.find_one({"id": "default"}, {"_id": 0}) or {}
        kp = settings.get("kitchen_printer") or {}
        if not kp.get("enabled") or not kp.get("host"):
            return {"ok": False, "error": "kitchen printer not configured", "sent": False}
        # p623: agent mode — the printer sits on the restaurant LAN; queue the
        # ticket for the local print agent instead of dialing it from here.
        if (kp.get("mode") or "direct") == "agent":
            result = await enqueue_routed_tickets(db, order, trigger=trigger)  # p640
            try:
                await db.print_logs.insert_one({
                    "type": "kitchen_ticket",
                    "order_id": order.get("id"),
                    "order_code": order.get("code"),
                    "trigger": trigger,
                    "mode": "agent",
                    "ok": True,
                    "error": None,
                    "at": datetime.now(timezone.utc),
                })
            except Exception:  # noqa: BLE001
                pass
            return result
        payload = build_kot_escpos(
            order,
            store_name=kp.get("store_name") or settings.get("store_name") or "",
            encoding=kp.get("encoding", "cp864"),
            width=kp.get("width", DEFAULT_WIDTH),
        )
        copies = max(1, min(int(kp.get("copies", 1)), 3))
        for _ in range(copies):
            await asyncio.to_thread(send_escpos, kp["host"], int(kp.get("port", DEFAULT_PORT)), payload)
        result = {"ok": True, "error": None, "sent": True}
    except Exception as e:  # noqa: BLE001 — printing must never break ordering
        result = {"ok": False, "error": str(e)[:300], "sent": True}
    try:
        await db.print_logs.insert_one({
            "type": "kitchen_ticket",
            "order_id": order.get("id"),
            "order_code": order.get("code"),
            "trigger": trigger,
            "ok": result["ok"],
            "error": result["error"],
            "at": datetime.now(timezone.utc),
        })
    except Exception:  # noqa: BLE001
        pass
    return result


async def maybe_auto_fire_kitchen_ticket(db, order: dict) -> None:
    """Fire-and-forget hook: auto-print only when settings opt in. Never raises."""
    try:
        settings = await db.printer_settings.find_one({"id": "default"}, {"_id": 0}) or {}
        kp = settings.get("kitchen_printer") or {}
        if kp.get("enabled") and kp.get("auto_print") and kp.get("host"):
            await fire_kitchen_ticket(db, order, trigger="auto")
    except Exception:  # noqa: BLE001
        pass
