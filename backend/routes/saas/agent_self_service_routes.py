"""SaaS Agent Self-Service Routes - Agent portal + login"""
from fastapi import APIRouter, HTTPException, Depends
from datetime import datetime, timezone, timedelta
import uuid
import bcrypt
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, OperationFailure

from config.database import client, db, main_db
import math  # p579
from utils.auth import email_ci
from .schemas import TenantCreate, AgentLoginRequest
from .helpers import get_current_agent, create_access_token, next_tenant_short_id
from core.db_naming import build_db_name, register_db_name  # p347
from services.wallet_service import get_or_create_wallet, transfer_balance, DEFAULT_LOW_BALANCE, enrich_transfers
from utils.sale_sanitize import finite_or_zero  # p579: legacy-poison read defense
from typing import Optional

COMMISSION_CHARGEBACK_DAYS = 7


async def _create_agent_commission(agent: dict, tenant_id: str, tenant_name: str, plan: dict,
                                   subscription_type: str, session=None):
    """Create a PENDING commission record for an agent when they enroll a new tenant."""
    try:
        _rate = plan.get("commission_rate")
        plan_commission_rate = 10.0 if _rate is None else float(_rate)
        commission_fixed = agent.get("commission_fixed", 0) or 0
        price_map = {
            "monthly": plan.get("monthly_price", plan.get("price_monthly", 0)) or 0,
            "6months": plan.get("six_month_price", plan.get("price_6months", 0)) or 0,
            "yearly": plan.get("yearly_price", plan.get("price_yearly", 0)) or 0,
        }
        subscription_price = price_map.get(subscription_type, 0) or 0
        amount = (subscription_price * plan_commission_rate / 100) + commission_fixed
        import math as _math
        if not _math.isfinite(amount):
            import logging
            logging.getLogger(__name__).warning(
                "p574: skipped non-finite commission for plan %s (agent %s)",
                plan.get("id"), agent.get("id"))
            return
        if amount <= 0:
            return
        now = datetime.now(timezone.utc)
        rec = {
            "id": str(uuid.uuid4()),
            "agent_id": agent["id"],
            "tenant_id": tenant_id,
            "tenant_name": tenant_name,
            "amount": amount,
            "status": "pending",
            "chargeback_until": (now + timedelta(days=COMMISSION_CHARGEBACK_DAYS)).isoformat(),
            "plan_name": plan.get("name_ar") or plan.get("name") or "",
            "commission_rate": plan_commission_rate,
            "commission_fixed": commission_fixed,
            "subscription_type": subscription_type,
            "note": f"عمولة اشتراك {subscription_type} — {plan_commission_rate}% (سعر الخطة) + {commission_fixed} ثابت",
            "created_at": now.isoformat(),
            "updated_at": now.isoformat(),
        }
        await db.agent_commissions.insert_one(rec, session=session)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning(f"Failed to create commission record: {exc}")

router = APIRouter(tags=["SaaS Agent Self-Service"])

AGENT_LOGIN_MAX_ATTEMPTS = 5
AGENT_LOGIN_LOCK_MINUTES = 10


def _agent_login_key(email: str) -> str:
    return (email or "").strip().lower()


async def _agent_login_locked_minutes(email: str) -> int:
    doc = await main_db.agent_login_attempts.find_one(
        {"_id": _agent_login_key(email)}, {"_id": 0, "locked_until": 1})
    if doc and doc.get("locked_until"):
        try:
            until = datetime.fromisoformat(doc["locked_until"])
            if until > datetime.now(timezone.utc):
                return int((until - datetime.now(timezone.utc)).total_seconds() // 60) + 1
        except (TypeError, ValueError):
            pass
    return 0


async def _agent_login_failed(email: str) -> None:
    now = datetime.now(timezone.utc)
    att = await main_db.agent_login_attempts.find_one_and_update(
        {"_id": _agent_login_key(email)},
        {"$inc": {"count": 1}, "$set": {"last_at": now.isoformat()}},
        upsert=True, return_document=ReturnDocument.AFTER)
    if (att or {}).get("count", 1) >= AGENT_LOGIN_MAX_ATTEMPTS:
        await main_db.agent_login_attempts.update_one(
            {"_id": _agent_login_key(email)},
            {"$set": {"locked_until": (now + timedelta(minutes=AGENT_LOGIN_LOCK_MINUTES)).isoformat(),
                      "count": 0}})


async def _agent_login_clear(email: str) -> None:
    await main_db.agent_login_attempts.delete_one({"_id": _agent_login_key(email)})


async def _agent_email_otp_gate(agent: dict, payload: dict) -> dict:
    """Direct agent login must pass the same mandatory email-OTP gate as the
    unified login (p570) — a password alone never releases a token."""
    import secrets as _sec
    now = datetime.now(timezone.utc)
    await main_db.pending_2fa_logins.delete_many({"expires_at": {"$lt": now.isoformat()}})
    code = f"{_sec.randbelow(1000000):06d}"
    pending_id = str(uuid.uuid4())
    await main_db.pending_2fa_logins.insert_one({
        "_id": pending_id,
        "email_code": code,
        "uid": agent.get("id"),
        "tid": None,
        "payload": payload,
        "attempts": 0,
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=10)).isoformat(),
    })
    try:
        from services.email_service import send_email as _send_mail
        await _send_mail(
            agent.get("email", ""),
            "رمز الدخول — NT Commerce",
            html=(
                "<div dir='rtl' style='font-family:Arial,sans-serif;padding:24px;max-width:480px'>"
                "<h2 style='color:#1e40af;margin:0 0 12px'>رمز التحقق لتسجيل الدخول</h2>"
                "<p style='color:#334155'>محاولة دخول إلى حساب وكيل. الرمز صالح 10 دقائق:</p>"
                f"<div style='font-size:32px;letter-spacing:8px;font-weight:bold;text-align:center;"
                f"background:#f1f5f9;border-radius:12px;padding:16px;margin:16px 0;direction:ltr'>{code}</div>"
                "<p style='color:#94a3b8;font-size:12px'>إن لم تطلب هذا الرمز تجاهل الرسالة وغيّر كلمة المرور فوراً.</p>"
                "</div>"
            ),
        )
    except Exception as _exc:
        import logging as _lg
        _lg.getLogger(__name__).error("agent 2FA email send failed: %s", type(_exc).__name__)
    return {
        "requires_2fa": True,
        "pending_token": pending_id,
        "method": "email",
        "message": "أرسلنا رمز تحقق من 6 أرقام إلى بريدك الإلكتروني — صالح 10 دقائق",
    }


@router.get("/saas/agent/me")
async def get_agent_profile(agent: dict = Depends(get_current_agent)):
    tenants_count = await db.saas_tenants.count_documents({"agent_id": agent["id"]})
    assigned = agent.get("assigned_tenant_ids", [])
    if assigned:
        tenants_count = max(tenants_count, len(assigned))
    data = {k: v for k, v in agent.items() if k not in ["_id", "password"]}
    # p610-002: this surface returned the raw stored agent doc — one legacy
    # NaN (earnings/commission_fixed/credit_limit) blinded the agent's own
    # dashboard with a strict-JSON 500 (proven at baseline). Sanitize on
    # read: the poison is displayed as 0 and the surface stays alive.
    from utils.money import sanitize_finite_tree
    data = sanitize_finite_tree(data)
    data["tenants_count"] = tenants_count
    return data


@router.get("/saas/agent/my-tenants")
async def get_my_tenants(agent: dict = Depends(get_current_agent)):
    perms = agent.get("permissions", {})
    if not perms.get("can_view_tenants", True):
        raise HTTPException(status_code=403, detail="ليس لديك صلاحية عرض المستأجرين")
    assigned_ids = agent.get("assigned_tenant_ids", [])
    query = {"$or": [{"agent_id": agent["id"]}]}
    if assigned_ids:
        query["$or"].append({"id": {"$in": assigned_ids}})
    tenants = await db.saas_tenants.find(query, {"_id": 0, "password": 0}).to_list(1000)
    return tenants


@router.get("/saas/agent/my-stats")
async def get_my_stats(agent: dict = Depends(get_current_agent)):
    agent_id = agent["id"]
    assigned_ids = agent.get("assigned_tenant_ids", [])
    query = {"$or": [{"agent_id": agent_id}]}
    if assigned_ids:
        query["$or"].append({"id": {"$in": assigned_ids}})
    tenants = await db.saas_tenants.find(query, {"_id": 0}).to_list(1000)
    active_tenants = [t for t in tenants if t.get("is_active")]

    txns = await db.saas_agent_transactions.find({"agent_id": agent_id}, {"_id": 0}).to_list(500)
    # p579-001: one legacy NaN row poisoned the whole aggregate (strict JSON).
    total_commissions = sum(finite_or_zero(t.get("amount")) for t in txns if t.get("type") == "commission")
    total_payouts = sum(finite_or_zero(t.get("amount")) for t in txns if t.get("type") == "payout")

    return {
        "total_tenants": len(tenants),
        "active_tenants": len(active_tenants),
        "total_commissions": total_commissions,
        "total_payouts": total_payouts,
        "pending_earnings": finite_or_zero(agent.get("pending_earnings")),  # p579-001
        "agent_type": agent.get("agent_type", "assistant"),
        "permissions": agent.get("permissions", {}),
    }


@router.get("/saas/agent/transactions")
async def get_my_agent_transactions(agent: dict = Depends(get_current_agent)):
    """Return only the authenticated agent's commission/payout ledger."""
    rows = await db.saas_agent_transactions.find(
        {"agent_id": agent["id"]}, {"_id": 0}
    ).sort("created_at", -1).to_list(100)
    for _t in rows:  # p579-001
        _v = _t.get("amount")
        if isinstance(_v, float) and not math.isfinite(_v):
            _t["amount"] = 0
    return rows


@router.post("/saas/agent/create-tenant")
async def agent_create_tenant(tenant: TenantCreate, agent: dict = Depends(get_current_agent)):
    perms = agent.get("permissions", {})
    if not perms.get("can_create_tenants", False):
        raise HTTPException(status_code=403, detail="ليس لديك صلاحية إنشاء مستأجرين")

    existing = await db.saas_tenants.find_one({"email": email_ci(tenant.email)}, {"_id": 0, "id": 1})
    if existing:
        raise HTTPException(status_code=400, detail="البريد الإلكتروني مستخدم بالفعل")

    plan = await db.saas_plans.find_one({"id": tenant.plan_id}, {"_id": 0})
    if not plan:
        raise HTTPException(status_code=404, detail="الخطة غير موجودة")

    # p610-001: the THIRD sibling of the P597-005 (admin) / P607-004 (public)
    # stored-poison contract. This path had NO guard: a legacy NaN/Inf/TEXT/
    # negative plan price or commission_rate (or a poisoned agent
    # commission_fixed) made the commission amount non-finite, so
    # _create_agent_commission silently SKIPPED it — the tenant was created
    # (200) and the agent's earned commission was never written (proven at
    # baseline: 200 + tenant created + 0 commission rows). Fail CLOSED
    # before reserve_identity and any write, mirroring the two siblings.
    _rate = plan.get("commission_rate")
    _nums = [
        plan.get("monthly_price", 0) or 0,
        plan.get("six_month_price", 0) or 0,
        plan.get("yearly_price", 0) or 0,
        10.0 if _rate is None else _rate,
        agent.get("commission_fixed", 0) or 0,
    ]
    if any(isinstance(v, bool) or not isinstance(v, (int, float))
           or not math.isfinite(v) or v < 0 for v in _nums):
        raise HTTPException(status_code=409,
                            detail="بيانات الخطة/الوكيل تالفة — راجع الدعم")

    now = datetime.now(timezone.utc)
    trial_ends_at = now + timedelta(days=14)
    tenant_id = str(uuid.uuid4())
    _sid = await next_tenant_short_id()  # p347: agent-created tenants get short_id + named DB
    _btn = {"retailer": "retail", "wholesaler": "wholesale"}.get(
        (tenant.business_type or "").strip() or "retail",
        (tenant.business_type or "").strip() or "retail")
    _dbn = build_db_name(_sid, _btn)
    hashed_password = bcrypt.hashpw(tenant.password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')

    tenant_doc = {
        "id": tenant_id,
        "name": tenant.name,
        "email": tenant.email,
        "phone": tenant.phone or "",
        "company_name": tenant.company_name or "",
        "password": hashed_password,
        "plan_id": tenant.plan_id,
        "agent_id": agent["id"],
        "is_active": True,
        "is_trial": True,
        "trial_ends_at": trial_ends_at.isoformat(),
        "subscription_type": tenant.subscription_type or "monthly",
        "subscription_starts_at": now.isoformat(),
        "features_override": {},
        "limits_override": {},
        "business_type": _btn,  # p264/p347
        "short_id": _sid,
        "db_name": _dbn,
        "database_initialized": False,
        "created_at": now.isoformat()
    }

    # A globally reserved owner identity makes cross-kind duplicates and
    # concurrent requests fail before a tenant can be orphaned. The tenant,
    # reverse agent link and pending commission share one transaction.
    from utils.identity import remove_identity, reserve_identity
    await reserve_identity(tenant.email, "owner", tenant_id, tenant_id=tenant_id, name=tenant.name)
    try:
        for attempt in range(3):
            try:
                async with await client.start_session() as session:
                    async with session.start_transaction():
                        await db.saas_tenants.insert_one(tenant_doc, session=session)
                        result = await db.saas_agents.update_one(
                            {"id": agent["id"]},
                            {"$addToSet": {"assigned_tenant_ids": tenant_id}},
                            session=session,
                        )
                        if result.matched_count != 1:
                            raise HTTPException(status_code=404, detail="Agent not found")
                        await _create_agent_commission(
                            agent=agent, tenant_id=tenant_id, tenant_name=tenant.name,
                            plan=plan, subscription_type=tenant.subscription_type or "monthly",
                            session=session,
                        )
                break
            except OperationFailure as exc:
                if exc.has_error_label("TransientTransactionError") and attempt < 2:
                    import asyncio
                    await asyncio.sleep(0.05 * (attempt + 1))
                    continue
                raise
        register_db_name(tenant_id, _dbn)  # publish only after the transaction commits
    except DuplicateKeyError:
        await remove_identity(user_id=tenant_id)
        await client.drop_database(_dbn)
        raise HTTPException(status_code=400, detail="البريد الإلكتروني مستخدم بالفعل")
    except Exception:
        await remove_identity(user_id=tenant_id)
        await client.drop_database(_dbn)
        raise

    tenant_doc.pop("_id", None)
    tenant_doc.pop("password", None)
    return tenant_doc


@router.post("/saas/agent-login")
async def agent_login(login_data: AgentLoginRequest):
    email = (login_data.email or "").strip().lower()
    locked = await _agent_login_locked_minutes(email)
    if locked:
        raise HTTPException(status_code=429, detail=f"الحساب مقفل مؤقتاً — حاول بعد {locked} دقيقة")

    agent = await db.saas_agents.find_one({"email": email_ci(email)})
    if not agent or not bcrypt.checkpw(login_data.password.encode('utf-8'), agent["password"].encode('utf-8')):
        await _agent_login_failed(email)
        raise HTTPException(status_code=401, detail="بيانات الدخول غير صحيحة")

    if not agent.get("is_active", True):
        raise HTTPException(status_code=403, detail="الحساب معطل")

    await _agent_login_clear(email)
    access_token = create_access_token({
        "sub": agent["id"],
        "email": agent["email"],
        "role": "agent",
        "type": "agent",
        "agent_type": agent.get("agent_type", "assistant"),
        "pwv": agent.get("password_version", 0),  # p560
        "jti": uuid.uuid4().hex,  # p566: revocable agent session — recorded on OTP release
    })
    payload = {
        "access_token": access_token,
        "token_type": "bearer",
        "user_type": "agent",
        "redirect_to": "/agent/dashboard",
        "user": {k: v for k, v in agent.items() if k not in ["_id", "password"]},
    }
    return await _agent_email_otp_gate(agent, payload)


# ============================================================
# Distributor (agent) wallet — buys balance from صاحب النظام / parent agent
# and resells it to its own tenants (and sub-agents).
# Wallets live in the same platform store (db == main/platform db here).
# ============================================================

async def _agent_owns_request(agent: dict, req: dict) -> bool:
    """Whether this agent may approve the given top-up request."""
    if req.get("route_agent_id") == agent["id"]:
        return True
    if req.get("entity_type") == "tenant":
        t = await db.saas_tenants.find_one({"id": req["entity_id"]}, {"_id": 0, "agent_id": 1})
        if t and t.get("agent_id") == agent["id"]:
            return True
        if req["entity_id"] in agent.get("assigned_tenant_ids", []):
            return True
    return False


@router.get("/saas/agent/wallet")
async def get_agent_wallet(agent: dict = Depends(get_current_agent)):
    wallet = await get_or_create_wallet(db, agent["id"], "agent")
    # p579-001: legacy-poison defense — a NaN/Inf balance (pre-write-wall BSON)
    # blinded this surface (strict JSON) and poisoned the low_balance flag.
    wallet["balance"] = finite_or_zero(wallet.get("balance"))
    threshold = wallet.get("low_balance_threshold", DEFAULT_LOW_BALANCE)
    if not isinstance(threshold, (int, float)) or isinstance(threshold, bool) \
            or not math.isfinite(threshold):
        threshold = DEFAULT_LOW_BALANCE
    wallet["low_balance_threshold"] = threshold
    wallet["low_balance"] = wallet["balance"] < threshold
    return wallet


@router.get("/saas/agent/wallet/transactions")
async def get_agent_wallet_transactions(limit: int = 100, agent: dict = Depends(get_current_agent)):
    # p574: clamp — a negative limit crashed with 500 (pymongo) and an
    # unbounded one read the whole ledger (the P572 skip/limit doctrine).
    limit = max(1, min(limit, 500))
    wallet = await get_or_create_wallet(db, agent["id"], "agent")
    txns = await db.wallet_transactions.find(
        {"wallet_id": wallet["id"]}, {"_id": 0}
    ).sort("created_at", -1).limit(limit).to_list(limit)
    # p579-001: clamp legacy non-finite amounts for the read surface.
    for _t in txns:
        for _k in ("amount", "balance_after", "fee", "net_amount"):
            _v = _t.get(_k)
            if isinstance(_v, float) and not math.isfinite(_v):
                _t[_k] = 0
    return txns


@router.post("/saas/agent/wallet/request")
async def create_agent_wallet_request(data: dict, agent: dict = Depends(get_current_agent)):
    """Agent buys balance: requests a top-up from its parent agent (if any) or the super admin."""
    from utils.money import parse_amount
    amount = parse_amount(data.get("amount", 0))
    # p579-005: payload bounds — unbounded strings grew documents toward the
    # 16MB BSON cap (proven: 1MB note stored).
    method = str(data.get("method", "") or "")
    note = str(data.get("note", "") or "")
    if len(method) > 100 or len(note) > 1000:
        raise HTTPException(status_code=400, detail="الحقول النصية تتجاوز الحد المسموح")
    # p574: pending-request flood wall — an agent could open unlimited pending
    # top-ups (proven: 12/12 stored), burying the approver's queue. Cap the
    # open pendings per entity; processed requests never count.
    pending = await db.wallet_requests.count_documents(
        {"entity_id": agent["id"], "entity_type": "agent", "status": "pending"})
    if pending >= 10:
        raise HTTPException(
            status_code=400,
            detail="لديك طلبات شحن معلقة كثيرة — انتظر معالجتها قبل إرسال طلبات جديدة")
    await get_or_create_wallet(db, agent["id"], "agent")
    parent_id = agent.get("parent_agent_id") or ""
    req = {
        "id": str(uuid.uuid4()),
        "entity_id": agent["id"],
        "entity_type": "agent",
        "entity_name": agent.get("name") or agent.get("email", ""),
        "route_agent_id": parent_id,
        "request_type": "topup",
        "amount": amount,
        "method": method,
        "note": note,
        "status": "pending",
        "created_by": agent.get("name", agent.get("email", "")),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "processed_by": None,
        "processed_at": None,
    }
    from services.code_generator import public_order_code as _poc
    req["code"] = await _poc(db, "wallet_requests", "WR", 6, field="code")
    await db.wallet_requests.insert_one(dict(req))
    req.pop("_id", None)
    return req


@router.get("/saas/agent/wallet/requests")
async def list_agent_wallet_requests(agent: dict = Depends(get_current_agent)):
    """The agent's own top-up requests plus pending requests routed to this agent for approval."""
    my_requests = await db.wallet_requests.find(
        {"entity_id": agent["id"], "entity_type": "agent"}, {"_id": 0}
    ).sort("created_at", -1).limit(200).to_list(200)
    to_approve = await db.wallet_requests.find(
        {"route_agent_id": agent["id"], "status": "pending"}, {"_id": 0}
    ).sort("created_at", -1).limit(200).to_list(200)
    for _r in my_requests + to_approve:  # p579-001
        _v = _r.get("amount")
        if isinstance(_v, float) and not math.isfinite(_v):
            _r["amount"] = 0
    return {"my_requests": my_requests, "to_approve": to_approve}


@router.post("/saas/agent/wallet/requests/{request_id}/approve")
async def agent_approve_wallet_request(request_id: str, agent: dict = Depends(get_current_agent)):
    """Agent sells balance: approve a tenant/sub-agent top-up by transferring from the agent's wallet."""
    # Validate ownership/type while still pending (read-only checks).
    req = await db.wallet_requests.find_one({"id": request_id}, {"_id": 0})
    if not req:
        raise HTTPException(status_code=404, detail="الطلب غير موجود")
    if req.get("status") != "pending":
        raise HTTPException(status_code=400, detail="تمت معالجة الطلب مسبقاً")
    if req.get("request_type") != "topup":
        raise HTTPException(status_code=400, detail="لا يمكن للموزّع معالجة هذا النوع من الطلبات")
    if not await _agent_owns_request(agent, req):
        raise HTTPException(status_code=403, detail="هذا الطلب ليس ضمن مستأجريك")
    # Atomically claim the request so two concurrent approvals can't both move money.
    req = await db.wallet_requests.find_one_and_update(
        {"id": request_id, "status": "pending"},
        {"$set": {"status": "processing"}},
        projection={"_id": 0},
    )
    if not req:
        raise HTTPException(status_code=400, detail="تمت معالجة الطلب مسبقاً")
    by_label = agent.get("name", agent.get("email", ""))
    try:
        result = await transfer_balance(
            db, agent["id"], req["entity_id"], req["amount"], "topup_request", request_id,
            req.get("note") or "شحن رصيد المحفظة", by_label,
            from_type="agent", to_type=req.get("entity_type", "tenant"),
            insufficient_message="رصيدك غير كافٍ لإتمام البيع، يرجى شحن محفظتك أولاً",
        )
    except Exception:
        await db.wallet_requests.update_one(
            {"id": request_id, "status": "processing"}, {"$set": {"status": "pending"}},
        )
        raise
    await db.wallet_requests.update_one({"id": request_id}, {"$set": {
        "status": "approved",
        "processed_by": by_label,
        "processed_at": datetime.now(timezone.utc).isoformat(),
    }})
    return {"message": "تمت الموافقة على الطلب", "new_balance": result["from_balance"]}


@router.get("/saas/agent/wallet/transfers")
async def agent_get_wallet_transfers(
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    ref_type: Optional[str] = None,
    page: int = 1,
    page_size: int = 30,
    agent: dict = Depends(get_current_agent),
):
    """Paginated ledger of transfers involving this agent, their tenants, and sub-agents."""
    # p574: clamp pagination — page_size was echoed unbounded (100000 proven).
    page = max(1, page)
    page_size = max(1, min(page_size, 100))
    agent_id = agent["id"]
    # Collect all entity IDs this agent can see transfers for.
    tenant_ids = await db.saas_tenants.distinct("id", {"agent_id": agent_id})
    sub_agent_ids = await db.saas_agents.distinct("id", {"parent_agent_id": agent_id})
    all_ids = list({agent_id} | set(tenant_ids) | set(sub_agent_ids))
    query: dict = {"$or": [{"from_entity_id": {"$in": all_ids}}, {"to_entity_id": {"$in": all_ids}}]}
    if ref_type:
        query["reference_type"] = ref_type
    if from_date or to_date:
        dq: dict = {}
        if from_date:
            dq["$gte"] = from_date
        if to_date:
            dq["$lte"] = to_date + "T23:59:59"
        query["created_at"] = dq
    total = await db.wallet_transfers.count_documents(query)
    skip = max(0, (page - 1) * page_size)
    rows = await db.wallet_transfers.find(query, {"_id": 0}).sort("created_at", -1).skip(skip).limit(page_size).to_list(page_size)
    rows = await enrich_transfers(db, rows)
    return {
        "items": rows,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max(1, (total + page_size - 1) // page_size),
    }


@router.post("/saas/agent/wallet/requests/{request_id}/reject")
async def agent_reject_wallet_request(request_id: str, data: dict = None, agent: dict = Depends(get_current_agent)):
    req = await db.wallet_requests.find_one({"id": request_id}, {"_id": 0})
    if not req:
        raise HTTPException(status_code=404, detail="الطلب غير موجود")
    if not await _agent_owns_request(agent, req):
        raise HTTPException(status_code=403, detail="هذا الطلب ليس ضمن مستأجريك")
    # p574: atomic claim — the p495c admin-side doctrine. The old read-check-
    # then-write let a racing reject overwrite a request AFTER its approve had
    # already moved the money (state/money divergence).
    claimed = await db.wallet_requests.find_one_and_update(
        {"id": request_id, "status": "pending"},
        {"$set": {
            "status": "rejected",
            "reject_reason": (data or {}).get("reason", ""),
            "processed_by": agent.get("name", agent.get("email", "")),
            "processed_at": datetime.now(timezone.utc).isoformat(),
        }},
        projection={"_id": 0},
    )
    if not claimed:
        raise HTTPException(status_code=400, detail="تمت معالجة الطلب مسبقاً")
    return {"message": "تم رفض الطلب"}
