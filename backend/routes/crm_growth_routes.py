"""M13b: Marketing growth layer — ad campaigns (Meta/TikTok…), unified
omnichannel team inbox (6 channels) with phone-based client identification,
assignment, internal notes, evaluation; and marketer performance ranking.

Tenant-scoped (tenant db). Codes: CMP_YYYY / CNV_YYYY counters.
"""
from datetime import datetime, timezone
from typing import Optional
import math
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from pymongo.errors import DuplicateKeyError

from utils.ids import new_id
from utils.money import sanitize_finite_tree as _sft  # p614-006
from utils.permissions import create_cashier_block
from .crm_routes import normalize_phone

CAMPAIGN_PLATFORMS = ["meta", "tiktok", "google", "snapchat", "other"]
CAMPAIGN_DECISIONS = ["continue", "stop", "review"]
CHANNELS = ["whatsapp", "messenger", "instagram", "telegram", "tiktok", "x"]
CONV_STATUSES = ["open", "pending", "resolved", "converted", "closed"]


# ── Pure helpers (unit-tested) ──────────────────────────────────────────────
def _finite_float(value, default=0.0) -> float:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def campaign_metrics(spend: float, leads: int, conversions: int) -> dict:
    spend = max(0.0, _finite_float(spend))
    leads = max(0, int(_finite_float(leads)))
    conversions = max(0, int(_finite_float(conversions)))
    return {
        "cost_per_lead": round(spend / leads, 2) if leads > 0 else None,
        "cost_per_conversion": round(spend / conversions, 2) if conversions > 0 else None,
        "conversion_rate": round(conversions / leads * 100, 2) if leads > 0 else None,
    }


def performance_score(conversations: int, conversions: int, tasks_done: int,
                      viewings: int, minutes_active: float) -> float:
    """Weighted marketer score: conversion 40/ea, task 20/ea, viewing 10/ea,
    conversation 2/ea, activity up to 10 (capped at 160 active hours)."""
    score = conversions * 40 + tasks_done * 20 + viewings * 10 + conversations * 2
    hours = max(0.0, minutes_active_or_zero(minutes_active)) / 60.0
    score += min(hours, 160) / 160 * 10
    return round(score, 2)


def minutes_active_or_zero(v) -> float:
    return _finite_float(v)


async def _next(db, prefix: str) -> str:
    year = datetime.now(timezone.utc).year
    doc = await db.counters.find_one_and_update(
        {"_id": f"{prefix}_{year}"}, {"$inc": {"seq": 1}}, upsert=True, return_document=True
    )
    return f"{prefix}-{year}-{doc['seq']:04d}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean(doc: dict) -> dict:
    doc.pop("_id", None)
    return doc


# ── Payloads ────────────────────────────────────────────────────────────────
class CampaignIn(BaseModel):
    name: str
    platform: str = "meta"
    start_date: str = ""
    end_date: str = ""
    spend: float = 0
    leads_count: int = 0
    notes: str = ""


class CampaignUpdate(BaseModel):
    name: Optional[str] = None
    spend: Optional[float] = None
    leads_count: Optional[int] = None
    end_date: Optional[str] = None
    notes: Optional[str] = None
    decision: Optional[str] = None


class ConversationIn(BaseModel):
    channel: str
    external_user_id: str = ""
    client_phone: str = ""
    client_name: str = ""
    campaign_id: Optional[str] = None
    assigned_to: Optional[str] = None


class MessageIn(BaseModel):
    text: str
    direction: str = "out"  # out = team → client, in = client → team


class NoteIn(BaseModel):
    text: str


class EvalIn(BaseModel):
    rating: int  # 1..5
    note: str = ""


# p613-004: real calendar months only (same contract as payroll MONTH_RE)
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def create_crm_growth_routes(db, get_current_user, get_tenant_admin, require_tenant):
    router = APIRouter(prefix="/crm", tags=["crm-growth"])
    # p532: /crm is hidden from cashier in the UI — enforce the same on the API
    # (inbox conversations carry client phones and internal team notes).
    block_cashier = create_cashier_block(get_current_user)

    # ── Campaigns ───────────────────────────────────────────────────────────
    @router.get("/campaigns")
    async def list_campaigns(user: dict = Depends(require_tenant),
                             _cb: dict = Depends(block_cashier)):
        campaigns = [_clean(c) async for c in db.crm_campaigns.find({}).sort("created_at", -1).limit(200)]
        # p532: single $group aggregation for conversation stats (was 2 queries per campaign)
        stats = {}
        async for row in db.crm_conversations.aggregate([
            {"$match": {"campaign_id": {"$ne": None}}},
            {"$group": {"_id": "$campaign_id", "total": {"$sum": 1},
                        "converted": {"$sum": {"$cond": [{"$eq": ["$status", "converted"]}, 1, 0]}}}}
        ]):
            stats[row["_id"]] = row
        items = []
        for c in campaigns:
            s = stats.get(c["id"]) or {}
            m = campaign_metrics(c.get("spend"), c.get("leads_count"), s.get("converted", 0))
            items.append(c | {"conversations_count": s.get("total", 0),
                              "conversions": s.get("converted", 0), "metrics": m})
        return {"items": items}

    @router.post("/campaigns", status_code=201)
    async def create_campaign(payload: CampaignIn, user: dict = Depends(get_tenant_admin)):
        if not payload.name.strip():
            raise HTTPException(status_code=422, detail="name_required")
        if payload.platform not in CAMPAIGN_PLATFORMS:
            raise HTTPException(status_code=422, detail="bad_platform")
        if not math.isfinite(float(payload.spend or 0)) or payload.spend < 0 or payload.leads_count < 0:
            raise HTTPException(status_code=422, detail="bad_campaign_metrics")
        doc = payload.model_dump()
        doc.update({"id": new_id(), "code": await _next(db, "CMP"), "decision": "review",
                    "created_at": _now(), "created_by": user.get("id")})
        await db.crm_campaigns.insert_one(doc)
        return _clean(doc)

    @router.put("/campaigns/{cid}")
    async def update_campaign(cid: str, payload: CampaignUpdate, user: dict = Depends(get_tenant_admin)):
        data = {k: v for k, v in payload.model_dump().items() if v is not None}
        if ("spend" in data and (not math.isfinite(float(data["spend"])) or data["spend"] < 0)) or ("leads_count" in data and data["leads_count"] < 0):
            raise HTTPException(status_code=422, detail="bad_campaign_metrics")
        if "decision" in data and data["decision"] not in CAMPAIGN_DECISIONS:
            raise HTTPException(status_code=422, detail="bad_decision")
        data["updated_at"] = _now()
        r = await db.crm_campaigns.update_one({"id": cid}, {"$set": data})
        if not r.matched_count:
            raise HTTPException(status_code=404, detail="not_found")
        return {"message": "updated"}

    # ── Omnichannel inbox ───────────────────────────────────────────────────
    async def _identify_client(phone: str):
        ph = normalize_phone(phone)
        if not ph:
            return None
        return await db.crm_clients.find_one({"phones": ph}, {"_id": 0, "id": 1, "name": 1, "status": 1})

    @router.get("/inbox")
    async def inbox(status: Optional[str] = None, channel: Optional[str] = None,
                    assigned_to: Optional[str] = None, user: dict = Depends(require_tenant),
                    _cb: dict = Depends(block_cashier)):
        q = {}
        if status in CONV_STATUSES:
            q["status"] = status
        if channel in CHANNELS:
            q["channel"] = channel
        if assigned_to:
            q["assigned_to"] = assigned_to
        cursor = db.crm_conversations.find(q, {"messages": 0, "internal_notes": 0}).sort("last_message_at", -1).limit(200)
        return {"items": [_clean(d) async for d in cursor]}

    @router.post("/inbox/conversations", status_code=201)
    async def create_conversation(payload: ConversationIn, user: dict = Depends(get_tenant_admin)):
        if payload.channel not in CHANNELS:
            raise HTTPException(status_code=422, detail="bad_channel")
        client = await _identify_client(payload.client_phone)
        external_id = (payload.external_user_id or "").strip()
        if external_id:
            # Backward-compatible fast path for rows created before dedupe_key.
            existing = await db.crm_conversations.find_one(
                {"channel": payload.channel, "external_user_id": external_id,
                 "status": {"$nin": ["closed"]}})
            if existing:
                return _clean(existing) | {"deduplicated": True}
        doc = payload.model_dump()
        doc["external_user_id"] = external_id
        doc["client_phone"] = normalize_phone(payload.client_phone)
        doc.update({
            "id": new_id(), "code": await _next(db, "CNV"),
            "status": "open", "messages": [], "internal_notes": [],
            "evaluation": None,
            "client_id": (client or {}).get("id"),
            "client_name": payload.client_name or (client or {}).get("name") or "",
            "assigned_to": payload.assigned_to or user.get("id"),
            "created_at": _now(), "last_message_at": _now(),
        })
        if external_id:
            # Atomic cross-worker dedupe: a unique partial key makes concurrent
            # webhook imports collapse to one conversation instead of read-then-insert.
            doc["dedupe_key"] = f"{payload.channel}:{external_id}"
            await db.crm_conversations.create_index(
                "dedupe_key", unique=True,
                partialFilterExpression={"dedupe_key": {"$type": "string"}},
            )
            try:
                res = await db.crm_conversations.update_one(
                    {"dedupe_key": doc["dedupe_key"]}, {"$setOnInsert": doc}, upsert=True)
            except DuplicateKeyError:
                res = None
            if res is None or res.upserted_id is None:
                existing = await db.crm_conversations.find_one({"dedupe_key": doc["dedupe_key"]})
                if existing:
                    return _clean(existing) | {"deduplicated": True}
        else:
            await db.crm_conversations.insert_one(doc)
        return _clean(doc)

    @router.get("/inbox/conversations/{cid}")
    async def get_conversation(cid: str, user: dict = Depends(require_tenant),
                               _cb: dict = Depends(block_cashier)):
        doc = await db.crm_conversations.find_one({"id": cid})
        if not doc:
            raise HTTPException(status_code=404, detail="not_found")
        return _clean(doc)

    @router.post("/inbox/conversations/{cid}/messages", status_code=201)
    async def add_message(cid: str, payload: MessageIn, user: dict = Depends(require_tenant),
                          _cb: dict = Depends(block_cashier)):
        if payload.direction not in ("in", "out"):
            raise HTTPException(status_code=422, detail="bad_direction")
        if not payload.text.strip():
            raise HTTPException(status_code=422, detail="text_required")
        msg = {"id": new_id(), "direction": payload.direction, "text": payload.text.strip(),
               "at": _now(), "by": user.get("id")}
        r = await db.crm_conversations.update_one(
            {"id": cid},
            {"$push": {"messages": msg}, "$set": {"last_message_at": msg["at"]}})
        if not r.matched_count:
            raise HTTPException(status_code=404, detail="not_found")
        return msg

    @router.post("/inbox/conversations/{cid}/notes", status_code=201)
    async def add_note(cid: str, payload: NoteIn, user: dict = Depends(require_tenant),
                       _cb: dict = Depends(block_cashier)):
        if not payload.text.strip():
            raise HTTPException(status_code=422, detail="text_required")
        note = {"id": new_id(), "text": payload.text.strip(), "at": _now(), "by": user.get("id")}
        r = await db.crm_conversations.update_one({"id": cid}, {"$push": {"internal_notes": note}})
        if not r.matched_count:
            raise HTTPException(status_code=404, detail="not_found")
        return note

    @router.put("/inbox/conversations/{cid}")
    async def update_conversation(cid: str, payload: dict, user: dict = Depends(get_tenant_admin)):
        data = {}
        if (payload or {}).get("status") in CONV_STATUSES:
            data["status"] = payload["status"]
        if (payload or {}).get("assigned_to"):
            data["assigned_to"] = payload["assigned_to"]
        if (payload or {}).get("campaign_id"):
            data["campaign_id"] = payload["campaign_id"]
        if not data:
            raise HTTPException(status_code=422, detail="nothing_to_update")
        data["updated_at"] = _now()
        update = {"$set": data}
        if data.get("status") == "closed":
            update["$unset"] = {"dedupe_key": ""}
        elif data.get("status") and data["status"] != "closed":
            existing = await db.crm_conversations.find_one({"id": cid}, {"_id": 0, "channel": 1, "external_user_id": 1})
            if existing and existing.get("external_user_id"):
                update["$set"]["dedupe_key"] = f"{existing['channel']}:{existing['external_user_id']}"
        r = None
        try:
            r = await db.crm_conversations.update_one({"id": cid}, update)
        except DuplicateKeyError:
            # p532: reopening a conversation whose external key was re-claimed by
            # a newer conversation must be a clean conflict, not a 500
            raise HTTPException(status_code=409, detail="conversation_external_id_conflict")
        if not r.matched_count:
            raise HTTPException(status_code=404, detail="not_found")
        return {"message": "updated"}

    @router.post("/inbox/conversations/{cid}/evaluate")
    async def evaluate_conversation(cid: str, payload: EvalIn, user: dict = Depends(get_tenant_admin)):
        if not 1 <= payload.rating <= 5:
            raise HTTPException(status_code=422, detail="bad_rating")
        ev = {"rating": payload.rating, "note": payload.note, "at": _now(), "by": user.get("id")}
        r = await db.crm_conversations.update_one({"id": cid}, {"$set": {"evaluation": ev}})
        if not r.matched_count:
            raise HTTPException(status_code=404, detail="not_found")
        return ev

    @router.post("/inbox/conversations/{cid}/link-client")
    async def link_client(cid: str, payload: dict, user: dict = Depends(get_tenant_admin)):
        client_id = (payload or {}).get("client_id")
        client = await db.crm_clients.find_one({"id": client_id}, {"id": 1, "name": 1})
        if not client:
            raise HTTPException(status_code=404, detail="client_not_found")
        r = await db.crm_conversations.update_one(
            {"id": cid}, {"$set": {"client_id": client["id"], "client_name": client["name"]}})
        if not r.matched_count:
            raise HTTPException(status_code=404, detail="not_found")
        return {"message": "linked", "client_id": client["id"]}

    # ── Marketer performance ────────────────────────────────────────────────
    @router.get("/performance")
    async def performance(user: dict = Depends(require_tenant),
                          _cb: dict = Depends(block_cashier)):
        """Per-employee marketing scoreboard over all time (conversations,
        conversions, tasks done, viewings, tracked activity minutes)."""
        employees = [e async for e in db.employees.find({}, {"id": 1, "name": 1, "full_name": 1, "role": 1})]
        board = []
        for e in employees:
            eid = e["id"]
            convs = await db.crm_conversations.count_documents({"assigned_to": eid})
            convd = await db.crm_conversations.count_documents({"assigned_to": eid, "status": "converted"})
            tasks_done = await db.tasks.count_documents(
                {"assigned_to": eid, "status": {"$in": ["done", "completed"]}})
            viewings = await db.crm_viewings.count_documents({"created_by": eid})
            minutes = 0.0
            async for a in db.attendance.find({"employee_id": eid}, {"minutes_active": 1, "work_minutes": 1}):
                minutes += minutes_active_or_zero(a.get("minutes_active") or a.get("work_minutes"))
            board.append({
                "employee_id": eid,
                "name": e.get("name") or e.get("full_name") or eid,
                "conversations": convs, "conversions": convd,
                "tasks_done": tasks_done, "viewings": viewings,
                "minutes_active": round(minutes, 1),
                "score": performance_score(convs, convd, tasks_done, viewings, minutes),
            })
        board.sort(key=lambda x: -x["score"])
        for i, row in enumerate(board, 1):
            row["rank"] = i
        return {"generated_at": _now(), "items": board}

    # ── Matching-report snapshots (M13c) ────────────────────────────────────
    @router.get("/reports")
    async def list_reports(period: Optional[str] = None, user: dict = Depends(require_tenant),
                           _cb: dict = Depends(block_cashier)):
        q = {"period": period} if period in ("weekly", "monthly") else {}
        cursor = db.crm_reports.find(q).sort("generated_at", -1).limit(60)
        # p614-006: a legacy-poisoned snapshot (raw NaN price stored before
        # the write wall) reads as 0 — never a strict-JSON 500 on the list
        return _sft({"items": [_clean(d) async for d in cursor]})

    @router.post("/reports/generate")
    async def generate_report(payload: dict, user: dict = Depends(get_tenant_admin)):
        from services.crm_reports import generate_and_store
        period = (payload or {}).get("period", "weekly")
        if period not in ("weekly", "monthly"):
            raise HTTPException(status_code=422, detail="bad_period")
        doc = await generate_and_store(db, period, trigger="manual")
        return _sft(doc)  # p614-006

    # ── Performance → payroll commission link (M13c) ────────────────────────
    @router.post("/performance/apply-commissions")
    async def apply_commissions(payload: dict, user: dict = Depends(get_tenant_admin)):
        """Convert CRM conversions into payroll commissions for a month.

        Writes db.crm_commissions {employee_id, month} — payroll (M6) adds
        that amount to the employee's commission when generating the payslip.
        """
        # p613-004: rate/month walls — NaN was STORED then 500'd the
        # response (write-then-500), 1e308 stored finite-but-absurd (P592-001
        # class), float(dict) 500'd, and any 7-char month (incl. 2026-13)
        # passed. Real calendar months + finite positive rate only.
        month = (payload or {}).get("month") or ""
        if not isinstance(month, str) or not MONTH_RE.match(month):
            raise HTTPException(status_code=422, detail="month_required_YYYY-MM")
        try:
            rate = float((payload or {}).get("rate_per_conversion"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="rate_required") from None
        if not math.isfinite(rate) or rate <= 0:
            raise HTTPException(status_code=422, detail="rate_required")
        if rate > 1e12:
            raise HTTPException(status_code=422, detail="rate_exceeds_ceiling")
        # p532: unique (employee_id, month) makes concurrent applies collapse to
        # one commission doc instead of a duplicate pair double-paid by payroll
        try:
            await db.crm_commissions.create_index(
                [("employee_id", 1), ("month", 1)], unique=True)
        except Exception:  # noqa: BLE001 — pre-existing duplicates degrade gracefully
            pass
        start, end = f"{month}-01", f"{month}-32"
        applied = []
        # group converted conversations by assignee for the month
        pipeline = [
            {"$match": {"status": "converted", "updated_at": {"$gte": start, "$lt": end}}},
            {"$group": {"_id": "$assigned_to", "conversions": {"$sum": 1}}},
        ]
        async for row in db.crm_conversations.aggregate(pipeline):
            eid = row.get("_id")
            if not eid:
                continue
            amount = round(row["conversions"] * rate, 2)
            filt = {"employee_id": eid, "month": month}
            set_doc = {"employee_id": eid, "month": month, "conversions": row["conversions"],
                       "rate": rate, "amount": amount, "source": "crm_performance",
                       "applied_by": user.get("id"), "applied_at": _now()}
            try:
                await db.crm_commissions.update_one(filt, {"$set": set_doc}, upsert=True)
            except DuplicateKeyError:
                # lost the upsert race — merge into the winner's document instead
                await db.crm_commissions.update_one(filt, {"$set": set_doc})
            emp = await db.employees.find_one({"id": eid}, {"_id": 0, "name": 1, "full_name": 1})
            applied.append({"employee_id": eid, "name": (emp or {}).get("name") or (emp or {}).get("full_name"),
                            "conversions": row["conversions"], "amount": amount})
        return {"month": month, "rate": rate, "applied": applied}

    return router
