"""M13a: Real-estate CRM core — clients, follow-ups, viewings, projects, units,
and budget/area/type matching between clients and units.

Tenant-scoped (tenant db). Codes: CLT_YYYY / PRJ_YYYY / UNT_YYYY counters.
"""
from datetime import datetime, timezone
from typing import Optional, List
import math
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from utils.ids import new_id
from utils.permissions import create_cashier_block

CLIENT_STATUSES = ["new", "contacted", "interested", "viewing", "negotiation", "won", "lost"]
UNIT_TYPES = ["apartment", "villa", "land", "office", "shop", "studio", "other"]
UNIT_STATUSES = ["available", "reserved", "sold"]
FOLLOWUP_KINDS = ["call", "whatsapp", "visit", "viewing", "other"]


# ── Pure helpers (unit-tested) ──────────────────────────────────────────────
def normalize_phone(raw: str) -> str:
    """Algerian-style normalization: digits only, 00213/+213 → leading 0."""
    digits = "".join(c for c in (raw or "") if c.isdigit())
    if digits.startswith("00213"):
        digits = "0" + digits[5:]
    elif digits.startswith("213") and len(digits) == 12:
        digits = "0" + digits[3:]
    return digits


def client_status_transition(current: str, target: str) -> bool:
    """Lost/won are terminal; anything else can move freely within the pipeline."""
    if current in ("won", "lost"):
        return False
    return target in CLIENT_STATUSES and target != current


def _finite_float(value, default=0.0) -> float:
    """Finite numeric coercion — legacy NaN/inf docs must not break matching/JSON."""
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


CRM_MONEY_CEILING = 1e12  # P621-002: catalog money ceiling (P604-001) reaches CRM


def _finite_or_422(value, field_name: str, ceiling: float = CRM_MONEY_CEILING) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = float("nan")
    if not math.isfinite(number):
        raise HTTPException(status_code=422, detail=f"{field_name}_must_be_finite")
    if abs(number) > ceiling:  # P621-002: finite-but-absurd (1e308) was stored
        raise HTTPException(status_code=422, detail=f"{field_name}_above_ceiling")
    return number


def _iso_date_or_422(value, field_name: str = "date") -> str:
    """P621-004: honest rejection of unparseable dates — garbage used to be
    stored silently, then string-compared against ISO horizons (invisible)."""
    try:
        datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail=f"{field_name}_must_be_iso8601")
    return value


def score_unit_for_client(unit: dict, client: dict) -> int:
    """0–100 match score: budget fit 50, wilaya 25, unit type 25."""
    score = 0
    price = _finite_float(unit.get("price"))
    bmin = _finite_float(client.get("budget_min"))
    bmax = _finite_float(client.get("budget_max"))
    if price > 0 and bmin >= 0 and bmax > 0:
        if bmin <= price <= bmax:
            score += 50
        elif price < bmin:
            score += 35  # cheaper than budget — still a fit
        else:
            over = (price - bmax) / bmax
            if over <= 0.15:
                score += 20  # slightly above budget
    u_wil = (unit.get("wilaya") or "").strip().lower()
    c_wil = (client.get("wilaya") or "").strip().lower()
    if u_wil and c_wil and u_wil == c_wil:
        score += 25
    u_type = unit.get("unit_type")
    c_pref = client.get("unit_type_pref")
    if u_type_match(u_type, c_pref):
        score += 25
    return score


def u_type_match(unit_type: str, pref) -> bool:
    if not unit_type or not pref:
        return False
    if isinstance(pref, list):
        return unit_type in pref
    return unit_type == pref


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
class ClientIn(BaseModel):
    name: str
    phones: List[str] = Field(default_factory=list)
    budget_min: Optional[float] = None
    budget_max: Optional[float] = None
    wilaya: str = ""
    unit_type_pref: Optional[str] = None
    source: str = ""
    campaign_id: Optional[str] = None
    notes: str = ""


class ClientUpdate(BaseModel):
    name: Optional[str] = None
    phones: Optional[List[str]] = None
    budget_min: Optional[float] = None
    budget_max: Optional[float] = None
    wilaya: Optional[str] = None
    unit_type_pref: Optional[str] = None
    source: Optional[str] = None
    campaign_id: Optional[str] = None
    notes: Optional[str] = None
    status: Optional[str] = None


class FollowUpIn(BaseModel):
    date: str  # ISO
    kind: str = "call"
    note: str = ""


class ViewingIn(BaseModel):
    unit_id: str
    date: str
    feedback: str = ""
    result: str = ""  # e.g. interested / not_interested / negotiation


class ProjectIn(BaseModel):
    name: str
    location: str = ""
    wilaya: str = ""
    developer: str = ""
    notes: str = ""


class UnitIn(BaseModel):
    project_id: Optional[str] = None
    unit_type: str = "apartment"
    area_m2: Optional[float] = None
    price: float
    wilaya: str = ""
    address: str = ""
    payment_plan: Optional[dict] = None  # {down_payment, months, monthly}
    photos: List[str] = Field(default_factory=list)  # base64 or URLs
    notes: str = ""


def create_crm_routes(db, get_current_user, get_tenant_admin, require_tenant):
    router = APIRouter(prefix="/crm", tags=["crm"])
    # p532: /crm is hidden from cashier in the UI — the API must enforce the
    # same boundary (client phones/budgets and pipeline data are not POS data).
    block_cashier = create_cashier_block(get_current_user)

    # ── Clients ─────────────────────────────────────────────────────────────
    @router.get("/clients")
    async def list_clients(status: Optional[str] = None, q: Optional[str] = None,
                           user: dict = Depends(require_tenant),
                           _cb: dict = Depends(block_cashier)):
        query = {}
        if status in CLIENT_STATUSES:
            query["status"] = status
        if q:
            # p532: escape user input — raw regex allowed ReDoS / pattern injection
            safe_q = re.escape(q)
            query["$or"] = [{"name": {"$regex": safe_q, "$options": "i"}},
                            {"phones": {"$regex": re.escape(normalize_phone(q) or q)}}]
        cursor = db.crm_clients.find(query).sort("created_at", -1).limit(500)
        return {"items": [_clean(d) async for d in cursor]}

    @router.post("/clients", status_code=201)
    async def create_client(payload: ClientIn, user: dict = Depends(get_tenant_admin)):
        if not payload.name.strip():
            raise HTTPException(status_code=422, detail="name_required")
        if payload.unit_type_pref and payload.unit_type_pref not in UNIT_TYPES:
            raise HTTPException(status_code=422, detail="bad_unit_type")
        if payload.budget_min is not None:
            _finite_or_422(payload.budget_min, "budget_min")
        if payload.budget_max is not None:
            _finite_or_422(payload.budget_max, "budget_max")
        if (payload.budget_min is not None and payload.budget_max is not None
                and payload.budget_min > payload.budget_max):
            raise HTTPException(status_code=422, detail="budget_min_above_max")
        doc = payload.model_dump()
        doc["phones"] = [normalize_phone(p) for p in doc["phones"] if normalize_phone(p)]
        doc.update({
            "id": new_id(), "code": await _next(db, "CLT"),
            "status": "new", "created_at": _now(), "created_by": user.get("id"),
            "assigned_to": user.get("id"),
        })
        await db.crm_clients.insert_one(doc)
        return _clean(doc)

    @router.get("/clients/{cid}")
    async def get_client(cid: str, user: dict = Depends(require_tenant),
                         _cb: dict = Depends(block_cashier)):
        doc = await db.crm_clients.find_one({"id": cid})
        if not doc:
            raise HTTPException(status_code=404, detail="not_found")
        followups = [f async for f in db.crm_followups.find({"client_id": cid}).sort("date", 1)]
        viewings = [v async for v in db.crm_viewings.find({"client_id": cid}).sort("date", -1)]
        out = _clean(doc)
        out["followups"] = [_clean(f) for f in followups]
        out["viewings"] = [_clean(v) for v in viewings]
        return out

    @router.put("/clients/{cid}")
    async def update_client(cid: str, payload: ClientUpdate, user: dict = Depends(get_tenant_admin)):
        doc = await db.crm_clients.find_one({"id": cid})
        if not doc:
            raise HTTPException(status_code=404, detail="not_found")
        data = {k: v for k, v in payload.model_dump().items() if v is not None}
        if "status" in data:
            if not client_status_transition(doc.get("status", "new"), data["status"]):
                raise HTTPException(status_code=409, detail="bad_status_transition")
        if "phones" in data:
            data["phones"] = [normalize_phone(p) for p in data["phones"] if normalize_phone(p)]
        if data.get("unit_type_pref") and data["unit_type_pref"] not in UNIT_TYPES:
            raise HTTPException(status_code=422, detail="bad_unit_type")
        for _field in ("budget_min", "budget_max"):
            if _field in data:
                _finite_or_422(data[_field], _field)
        _new_min = data.get("budget_min", doc.get("budget_min"))
        _new_max = data.get("budget_max", doc.get("budget_max"))
        if _new_min is not None and _new_max is not None and _new_min > _new_max:
            raise HTTPException(status_code=422, detail="budget_min_above_max")
        data["updated_at"] = _now()
        await db.crm_clients.update_one({"id": cid}, {"$set": data})
        return {"message": "updated"}

    # ── Follow-ups (reminders) ──────────────────────────────────────────────
    @router.post("/clients/{cid}/followups", status_code=201)
    async def add_followup(cid: str, payload: FollowUpIn, user: dict = Depends(get_tenant_admin)):
        if not await db.crm_clients.find_one({"id": cid}):
            raise HTTPException(status_code=404, detail="client_not_found")
        if payload.kind not in FOLLOWUP_KINDS:
            raise HTTPException(status_code=422, detail="bad_kind")
        _iso_date_or_422(payload.date)
        doc = {"id": new_id(), "client_id": cid, "date": payload.date, "kind": payload.kind,
               "note": payload.note, "done": False, "created_by": user.get("id"), "created_at": _now()}
        await db.crm_followups.insert_one(doc)
        return _clean(doc)

    @router.put("/followups/{fid}/done")
    async def followup_done(fid: str, user: dict = Depends(require_tenant),
                            _cb: dict = Depends(block_cashier)):
        r = await db.crm_followups.update_one({"id": fid}, {"$set": {"done": True, "done_at": _now()}})
        if not r.matched_count:
            raise HTTPException(status_code=404, detail="not_found")
        return {"message": "done"}

    @router.get("/followups/upcoming")
    async def upcoming_followups(days: int = 7, user: dict = Depends(require_tenant),
                                 _cb: dict = Depends(block_cashier)):
        """Reminders due within `days` (or overdue), not yet done."""
        if days < 0 or days > 3650:  # P621-001: unbounded days -> datetime overflow -> 500
            raise HTTPException(status_code=400, detail="days_out_of_range")
        horizon = datetime.fromtimestamp(
            datetime.now(timezone.utc).timestamp() + days * 86400, timezone.utc
        ).isoformat()
        cursor = db.crm_followups.find({"done": False, "date": {"$lte": horizon}}).sort("date", 1).limit(200)
        items = [_clean(f) async for f in cursor]
        # p532: batch the client-name lookup (was one query per follow-up)
        client_ids = list({f["client_id"] for f in items})
        names = {}
        if client_ids:
            async for c in db.crm_clients.find({"id": {"$in": client_ids}}, {"id": 1, "name": 1}):
                names[c["id"]] = c.get("name")
        for f in items:
            f["client_name"] = names.get(f["client_id"])
        return {"items": items}

    # ── Viewings (معاينات) ──────────────────────────────────────────────────
    @router.post("/clients/{cid}/viewings", status_code=201)
    async def add_viewing(cid: str, payload: ViewingIn, user: dict = Depends(get_tenant_admin)):
        if not await db.crm_clients.find_one({"id": cid}):
            raise HTTPException(status_code=404, detail="client_not_found")
        _iso_date_or_422(payload.date)
        unit = await db.crm_units.find_one({"id": payload.unit_id})
        if not unit:
            raise HTTPException(status_code=404, detail="unit_not_found")
        doc = {"id": new_id(), "client_id": cid, "unit_id": payload.unit_id,
               "unit_code": unit.get("code"), "date": payload.date,
               "feedback": payload.feedback, "result": payload.result,
               "created_by": user.get("id"), "created_at": _now()}
        await db.crm_viewings.insert_one(doc)
        return _clean(doc)

    # ── Projects ────────────────────────────────────────────────────────────
    @router.get("/projects")
    async def list_projects(user: dict = Depends(require_tenant),
                            _cb: dict = Depends(block_cashier)):
        projects = [_clean(p) async for p in db.crm_projects.find({}).sort("created_at", -1)]
        # p532: single $group aggregation for unit counts (was 2 queries per project)
        counts = {}
        async for row in db.crm_units.aggregate([
            {"$group": {"_id": "$project_id", "total": {"$sum": 1},
                        "available": {"$sum": {"$cond": [{"$eq": ["$status", "available"]}, 1, 0]}}}}
        ]):
            counts[row["_id"]] = row
        items = []
        for p in projects:
            c = counts.get(p["id"]) or {}
            items.append(p | {"units_count": c.get("total", 0), "available_count": c.get("available", 0)})
        return {"items": items}

    @router.post("/projects", status_code=201)
    async def create_project(payload: ProjectIn, user: dict = Depends(get_tenant_admin)):
        if not payload.name.strip():
            raise HTTPException(status_code=422, detail="name_required")
        doc = payload.model_dump()
        doc.update({"id": new_id(), "code": await _next(db, "PRJ"), "created_at": _now()})
        await db.crm_projects.insert_one(doc)
        return _clean(doc)

    # ── Units ───────────────────────────────────────────────────────────────
    @router.get("/units")
    async def list_units(status: Optional[str] = None, project_id: Optional[str] = None,
                         user: dict = Depends(require_tenant),
                         _cb: dict = Depends(block_cashier)):
        query = {}
        if status in UNIT_STATUSES:
            query["status"] = status
        if project_id:
            query["project_id"] = project_id
        cursor = db.crm_units.find(query, {"photos": 0}).sort("created_at", -1).limit(500)
        return {"items": [_clean(d) async for d in cursor]}

    @router.post("/units", status_code=201)
    async def create_unit(payload: UnitIn, user: dict = Depends(get_tenant_admin)):
        if payload.unit_type not in UNIT_TYPES:
            raise HTTPException(status_code=422, detail="bad_unit_type")
        if payload.price is None or not math.isfinite(float(payload.price)) or payload.price <= 0:
            raise HTTPException(status_code=422, detail="price_required")
        if payload.price > CRM_MONEY_CEILING:  # P621-002
            raise HTTPException(status_code=422, detail="price_above_ceiling")
        if payload.area_m2 is not None:
            _finite_or_422(payload.area_m2, "area_m2")
        if payload.project_id and not await db.crm_projects.find_one({"id": payload.project_id}):
            raise HTTPException(status_code=404, detail="project_not_found")
        if len(payload.photos or []) > 20:
            # p532: base64 photos are unbounded — cap the list so a single unit
            # document can never approach the 16MB BSON limit (500 on insert)
            raise HTTPException(status_code=422, detail="too_many_photos")
        # P621-003: the count cap alone let 20 multi-MB photos blow past the
        # 16MB BSON limit (500 on insert, measured) — cap bytes too.
        if any(not isinstance(p, str) or len(p) > 1_000_000 for p in payload.photos or []):
            raise HTTPException(status_code=422, detail="photo_too_large")
        if sum(len(p) for p in payload.photos or []) > 10_000_000:
            raise HTTPException(status_code=422, detail="photos_total_too_large")
        doc = payload.model_dump()
        doc.update({"id": new_id(), "code": await _next(db, "UNT"), "status": "available",
                    "created_at": _now(), "created_by": user.get("id")})
        await db.crm_units.insert_one(doc)
        doc.pop("_id", None)
        return {k: v for k, v in doc.items() if k != "photos"} | {"photos_count": len(doc.get("photos") or [])}

    @router.get("/units/{uid}")
    async def get_unit(uid: str, user: dict = Depends(require_tenant),
                       _cb: dict = Depends(block_cashier)):
        doc = await db.crm_units.find_one({"id": uid})
        if not doc:
            raise HTTPException(status_code=404, detail="not_found")
        return _clean(doc)

    @router.put("/units/{uid}/status")
    async def set_unit_status(uid: str, payload: dict, user: dict = Depends(get_tenant_admin)):
        target = (payload or {}).get("status")
        if target not in UNIT_STATUSES:
            raise HTTPException(status_code=422, detail="bad_status")
        r = await db.crm_units.update_one({"id": uid}, {"$set": {"status": target, "updated_at": _now()}})
        if not r.matched_count:
            raise HTTPException(status_code=404, detail="not_found")
        return {"message": "updated", "status": target}

    # ── Matching ────────────────────────────────────────────────────────────
    @router.get("/units/{uid}/matches")
    async def clients_for_unit(uid: str, limit: int = 10, user: dict = Depends(require_tenant),
                               _cb: dict = Depends(block_cashier)):
        unit = await db.crm_units.find_one({"id": uid})
        if not unit:
            raise HTTPException(status_code=404, detail="not_found")
        scored = []
        async for c in db.crm_clients.find({"status": {"$nin": ["won", "lost"]}}):
            s = score_unit_for_client(unit, c)
            if s > 0:
                scored.append({"client": _clean(c), "score": s})
        scored.sort(key=lambda x: -x["score"])
        return {"unit": _clean(unit) | {"photos": len(unit.get("photos") or [])}, "matches": scored[:limit]}

    @router.get("/clients/{cid}/matches")
    async def units_for_client(cid: str, limit: int = 10, user: dict = Depends(require_tenant),
                               _cb: dict = Depends(block_cashier)):
        client = await db.crm_clients.find_one({"id": cid})
        if not client:
            raise HTTPException(status_code=404, detail="not_found")
        scored = []
        async for u in db.crm_units.find({"status": "available"}, {"photos": 0}):
            s = score_unit_for_client(u, client)
            if s > 0:
                scored.append({"unit": _clean(u), "score": s})
        scored.sort(key=lambda x: -x["score"])
        return {"client": _clean(client), "matches": scored[:limit]}

    @router.get("/matching-report")
    async def matching_report(user: dict = Depends(require_tenant),
                              _cb: dict = Depends(block_cashier)):
        """Cross matching snapshot: best client per available unit + best unit per active client."""
        units = [_clean(u) async for u in db.crm_units.find({"status": "available"}, {"photos": 0})]
        clients = [_clean(c) async for c in db.crm_clients.find({"status": {"$nin": ["won", "lost"]}})]
        unit_matches = []
        for u in units:
            best = max(((score_unit_for_client(u, c), c) for c in clients), key=lambda x: x[0], default=(0, None))
            if best[0] > 0:
                unit_matches.append({"unit_code": u.get("code"), "unit_id": u["id"], "price": u.get("price"),
                                     "client_name": best[1]["name"], "client_id": best[1]["id"], "score": best[0]})
        client_matches = []
        for c in clients:
            best = max(((score_unit_for_client(u, c), u) for u in units), key=lambda x: x[0], default=(0, None))
            if best[0] > 0:
                client_matches.append({"client_name": c["name"], "client_id": c["id"],
                                       "unit_code": best[1].get("code"), "unit_id": best[1]["id"], "score": best[0]})
        return {"generated_at": _now(), "available_units": len(units), "active_clients": len(clients),
                "unit_matches": unit_matches, "client_matches": client_matches}

    return router
