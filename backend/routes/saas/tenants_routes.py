"""SaaS Tenants Routes - Tenant management CRUD"""
from fastapi import APIRouter, HTTPException, Depends, Request
from typing import List, Optional
from datetime import datetime, timezone, timedelta
import uuid
import json
import math
import bcrypt
import ipaddress
import os
import socket
import httpx
import logging
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, OperationFailure
from urllib.parse import urlparse
from utils.auth import email_ci
from utils.ids import new_id

logger = logging.getLogger(__name__)


def _assert_safe_bridge_url(url: str) -> None:
    """Raise HTTPException 400 if url targets a private/internal network (SSRF guard)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise HTTPException(status_code=400, detail="رابط الجسر يجب أن يبدأ بـ http:// أو https://")
    hostname = parsed.hostname
    if not hostname:
        raise HTTPException(status_code=400, detail="رابط الجسر غير صالح")
    try:
        ip = ipaddress.ip_address(socket.gethostbyname(hostname))
    except socket.gaierror:
        raise HTTPException(status_code=400, detail="تعذّر التحقق من رابط الجسر — اسم المضيف غير صالح")
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified:
        raise HTTPException(status_code=400, detail="رابط الجسر يشير إلى عنوان شبكة داخلية غير مسموح")

from config.database import db, main_db, client, init_tenant_database, get_tenant_db
from core.db_naming import resolve_db_name, build_db_name, register_db_name  # p347
from services.tenant_template import copy_template_to_tenant
from .schemas import TenantCreate, TenantUpdate, TenantResponse, SubscriptionPayment
from .helpers import get_super_admin, create_access_token, next_tenant_short_id, real_tenants_q  # p621
from services.wallet_service import credit_wallet, get_or_create_wallet

router = APIRouter(tags=["SaaS Tenants"])

# Supported feature keys for per-tenant overrides.
# `ecommerce_hub` gates the unified E-Commerce Hub (multi-channel orders inbox,
# channels CRUD, shipping labels, AI insights). Disabled by default at the tenant
# level — super admin must manually enable it via the Subscribers → feature flags dialog.
SUPPORTED_FEATURES = {
    "pos", "inventory", "customers", "recharge", "iptv", "maintenance",
    "wallet", "commission", "reports", "backup", "ai_bots", "barcode",
    "thermal_print", "credit_sales", "loyalty_points",
    "ecommerce_hub",
    # p318: opt-in activity modules — without these, saving the flags dialog
    # silently WIPED them from features_override (NT-0025 lost restaurant mode)
    "restaurant", "production", "rental",
    # p341: full module-registry gates — every module is toggleable per tenant
    "accounting", "digital_services", "employees", "expenses", "partners",
    "promotions", "purchases", "screen_recording", "sms", "whatsapp",
    # p620: إدارة العملاء العقارية — opt-in يفعّله السوبر أدمن لمن يريد
    "real_estate_crm",
}


def _clean_features_override(value):
    """Generic tenant update must honor the same supported-keys filter as the
    dedicated features endpoint (p570). p626: strict bool wall — the raw
    bool() coercion inverted "false"/"0"/"no" to True (measured P626-003)."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise HTTPException(status_code=400, detail="features_override يجب أن يكون كائنًا")
    clean = {}
    for k, v in value.items():
        if k not in SUPPORTED_FEATURES:
            continue
        if not isinstance(v, bool):
            raise HTTPException(status_code=400,
                                detail=f"قيمة الميزة {k} يجب أن تكون منطقية (true/false)")
        clean[k] = v
    return clean


def _clean_limits_override(value):
    """Finite, non-negative numeric limits only (P569 NaN/Inf doctrine)."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise HTTPException(status_code=400, detail="limits_override يجب أن يكون كائنًا")
    clean = {}
    for key, val in value.items():
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val < 0:
            raise HTTPException(status_code=400, detail=f"قيمة الحد {key} يجب أن تكون رقمًا منتهيًا غير سالب")
        clean[key] = val
    return clean


async def _reverse_pending_commissions(tenant_id: str) -> None:
    """Reverse PENDING commissions still inside the chargeback window.
    Shared by toggle-status and the generic PUT so both deactivation paths
    behave identically (p570)."""
    try:
        now = datetime.now(timezone.utc).isoformat()
        await db.agent_commissions.update_many(
            {"tenant_id": tenant_id, "status": "pending", "chargeback_until": {"$gt": now}},
            {"$set": {"status": "reversed", "updated_at": now}},
        )
    except Exception as rev_err:
        logger.warning("Failed to reverse commissions for tenant %s: %s", tenant_id, rev_err)


@router.get("/saas/tenants", response_model=List[TenantResponse])
async def get_tenants(admin: dict = Depends(get_super_admin)):
    tenants = await db.saas_tenants.find({}, {"_id": 0}).sort("created_at", -1).to_list(1000)
    agents_list = await db.saas_agents.find({}, {"_id": 0, "id": 1, "name": 1}).to_list(1000)
    agents_map = {a["id"]: a["name"] for a in agents_list}

    for tenant in tenants:
        plan = await db.saas_plans.find_one({"id": tenant.get("plan_id")}, {"_id": 0, "name": 1, "name_ar": 1})
        tenant["plan_name"] = plan.get("name_ar", "") if plan else ""
        agent_id = tenant.get("agent_id")
        tenant["agent_name"] = agents_map.get(agent_id, "") if agent_id else ""
        # p622-003: a TEST- named row IS a test tenant even when the flag was
        # never written — the list used to answer is_test=False while the
        # monitoring endpoint answered True for the same row (measured).
        # Same doctrine as helpers.real_tenants_q / monitoring_routes.
        tenant["is_test"] = bool(
            tenant.get("is_test") or tenant.get("is_permanent_test")
        ) or str(tenant.get("name") or "").upper().startswith("TEST-")

        tenant_db = get_tenant_db(tenant['id'])
        products_count = await tenant_db.products.count_documents({})
        users_count = await tenant_db.users.count_documents({})
        sales_count = await tenant_db.sales.count_documents({})
        tenant["stats"] = {"products": products_count, "users": users_count, "sales": sales_count}

    return [TenantResponse(**t) for t in tenants]


@router.get("/saas/tenants/{tenant_id}", response_model=TenantResponse)
async def get_tenant(tenant_id: str, admin: dict = Depends(get_super_admin)):
    tenant = await db.saas_tenants.find_one({"id": tenant_id}, {"_id": 0})
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    plan = await db.saas_plans.find_one({"id": tenant.get("plan_id")}, {"_id": 0, "name_ar": 1})
    tenant["plan_name"] = plan.get("name_ar", "") if plan else ""

    tenant_db = get_tenant_db(tenant['id'])
    products_count = await tenant_db.products.count_documents({})
    users_count = await tenant_db.users.count_documents({})
    sales_count = await tenant_db.sales.count_documents({})
    tenant["stats"] = {"products": products_count, "users": users_count, "sales": sales_count}

    return TenantResponse(**tenant)


@router.post("/saas/impersonate/{tenant_id}")
async def impersonate_tenant(tenant_id: str, request: Request, admin: dict = Depends(get_super_admin)):
    tenant = await main_db.saas_tenants.find_one({"id": tenant_id}, {"_id": 0})
    if not tenant:
        raise HTTPException(status_code=404, detail="المشترك غير موجود")
    if not tenant.get("is_active"):
        raise HTTPException(status_code=400, detail="حساب المشترك معطل")

    # Make sure the tenant DB exists (lazy init like the unified-login flow).
    tenant_db = get_tenant_db(tenant_id)
    if not tenant.get("database_initialized", False):
        try:
            await copy_template_to_tenant(tenant_id)
            tenant_db = get_tenant_db(tenant_id)
        except Exception as _tpl_err:
            print(f"[TENANT] template copy failed, legacy seeding: {_tpl_err}")
            tenant_db = await init_tenant_database(tenant_id)
        await main_db.saas_tenants.update_one(
            {"id": tenant_id},
            {"$set": {
                "database_initialized": True,
                "first_login_at": datetime.now(timezone.utc).isoformat(),
            }},
        )

    # Resolve a *real* user inside the tenant DB so /auth/me can look it up.
    tenant_user = await tenant_db.users.find_one(
        {"email": tenant["email"]}, {"_id": 0, "id": 1, "role": 1, "name": 1, "password_version": 1}
    )
    if not tenant_user:
        tenant_user = await tenant_db.users.find_one(
            {"role": "admin"}, {"_id": 0, "id": 1, "role": 1, "name": 1, "password_version": 1}
        )
    if not tenant_user:
        # Last resort: create an admin user from the tenant record so impersonation can proceed.
        new_uid = str(uuid.uuid4())
        await tenant_db.users.insert_one({
            "id": new_uid,
            "name": tenant.get("name", tenant["email"]),
            "email": tenant["email"],
            "hashed_password": tenant.get("password", ""),  # p45: saas_tenants stores the bcrypt hash in `password`
            "role": "admin",
            "permissions": {},
            "created_at": datetime.now(timezone.utc).isoformat(),
        })
        tenant_user = {"id": new_uid, "role": "admin", "name": tenant.get("name", "")}

    actual_user_id = tenant_user["id"]
    session_id = str(uuid.uuid4())
    started_at = datetime.now(timezone.utc).isoformat()

    access_token = create_access_token({
        "sub": actual_user_id,           # <-- real user id in tenant_db.users
        "email": tenant["email"],
        "role": "tenant_admin",          # match the regular tenant login role
        "type": "tenant",
        "tenant_id": tenant_id,
        "impersonated_by": admin.get("id"),
        "impersonation_session_id": session_id,  # p551: stop must revoke this JWT
        "pwv": tenant_user.get("password_version", 0),  # p560: survive the pwv check
    })

    plan = await db.saas_plans.find_one({"id": tenant.get("plan_id")}, {"_id": 0})
    # p530-C1: override applies even without a plan (p513 canon) — was dropped
    features = {**((plan or {}).get("features") or {}), **(tenant.get("features_override") or {})}
    # ── Opt-in features default OFF when neither plan nor tenant set them ──
    for opt_key in ("ecommerce_hub",):
        if opt_key not in features:
            features[opt_key] = False
    limits = {**((plan or {}).get("limits") or {}), **(tenant.get("limits_override") or {})}

    # ── Impersonation Audit Log ──
    # Record who, when, where (IP), and on which tenant. The "stopped_at" + "duration_seconds"
    # are filled later by POST /saas/impersonate/{session_id}/stop or fall back to "open".
    client_host = (request.client.host if request.client else None) or "unknown"
    forwarded = request.headers.get("x-forwarded-for") or request.headers.get("x-real-ip")
    if forwarded:
        client_host = forwarded.split(",")[0].strip()
    log_doc = {
        "id": session_id,
        "tenant_id": tenant_id,
        "tenant_name": tenant.get("name", ""),
        "tenant_email": tenant.get("email", ""),
        "admin_id": admin.get("id"),
        "admin_email": admin.get("email", ""),
        "admin_name": admin.get("name", ""),
        "ip": client_host,
        "user_agent": request.headers.get("user-agent", "")[:300],
        "started_at": started_at,
        "stopped_at": None,
        "duration_seconds": None,
        "status": "active",
    }
    await main_db.impersonation_logs.insert_one(log_doc)

    return {
        "access_token": access_token,
        "token_type": "bearer",
        "email": tenant["email"],
        "name": tenant.get("name", ""),
        "company_name": tenant.get("company_name", ""),
        "tenant_id": tenant_id,
        "impersonation_session_id": session_id,
        "user_type": "tenant",
        "user": {
            "id": actual_user_id,
            "email": tenant["email"],
            "name": tenant.get("name", ""),
            "role": "tenant_admin",
            "user_type": "tenant",
            "tenant_id": tenant_id,
            "company_name": tenant.get("company_name", ""),
            "database_name": resolve_db_name(tenant_id),
            "features": features,
            "limits": limits,
        },
    }


@router.post("/saas/impersonate/{session_id}/stop")
async def stop_impersonation(session_id: str, admin: dict = Depends(get_super_admin)):
    """Close an impersonation audit-log entry. Idempotent."""
    log = await main_db.impersonation_logs.find_one({"id": session_id}, {"_id": 0})
    if not log:
        raise HTTPException(status_code=404, detail="جلسة الانتحال غير موجودة")
    if log.get("status") == "closed":
        return {"ok": True, "already_closed": True}
    stopped_at = datetime.now(timezone.utc)
    try:
        started_dt = datetime.fromisoformat(log["started_at"].replace("Z", "+00:00"))
        duration = max(0, int((stopped_at - started_dt).total_seconds()))
    except Exception:
        duration = None
    res = await main_db.impersonation_logs.update_one(
        {"id": session_id, "status": "active"},
        {"$set": {
            "stopped_at": stopped_at.isoformat(),
            "duration_seconds": duration,
            "status": "closed",
        }},
    )
    if res.matched_count == 0:  # p551: concurrent stop — the first writer owns the duration
        return {"ok": True, "already_closed": True}
    return {"ok": True, "duration_seconds": duration}


@router.get("/saas/impersonation-logs")
async def list_impersonation_logs(
    limit: int = 100,
    tenant_id: Optional[str] = None,
    admin_id: Optional[str] = None,
    admin: dict = Depends(get_super_admin),
):
    """List impersonation audit-log entries (most recent first). Super-admin only."""
    query: dict = {}
    if tenant_id:
        query["tenant_id"] = tenant_id
    if admin_id:
        query["admin_id"] = admin_id
    cursor = (
        main_db.impersonation_logs.find(query, {"_id": 0})
        .sort("started_at", -1)
        .limit(max(1, min(limit, 500)))
    )
    rows = await cursor.to_list(length=max(1, min(limit, 500)))
    active = await main_db.impersonation_logs.count_documents({"status": "active"})
    return {"total_active": active, "items": rows}


@router.post("/saas/tenants", response_model=TenantResponse)
async def create_tenant(tenant: TenantCreate, admin: dict = Depends(get_super_admin)):
    # Platform-wide cap (MAX_TENANTS env, 0 = unlimited). Applies even when
    # super-admin creates the tenant — easier policy enforcement.
    try:
        cap = int(os.environ.get("MAX_TENANTS", "0") or 0)
    except ValueError:
        cap = 0
    if cap > 0:
        current = await db.saas_tenants.count_documents(real_tenants_q())  # p621: الوهميون لا يستهلكون السعة
        if current >= cap:
            raise HTTPException(
                status_code=400,
                detail=f"تم بلوغ الحدّ الأقصى للمستأجرين على المنصّة ({cap}).",
            )

    existing = await db.saas_tenants.find_one({"email": email_ci(tenant.email)})
    if existing:
        raise HTTPException(status_code=400, detail="البريد الإلكتروني مستخدم بالفعل")
    from utils.identity import assert_email_globally_free
    await assert_email_globally_free(tenant.email)

    plan = await db.saas_plans.find_one({"id": tenant.plan_id}, {"_id": 0})
    if not plan:
        raise HTTPException(status_code=404, detail="الخطة غير موجودة")
    if tenant.agent_id:
        _agent = await db.saas_agents.find_one(
            {"id": tenant.agent_id}, {"_id": 0, "id": 1, "is_active": 1, "commission_fixed": 1})
        if not _agent:
            raise HTTPException(status_code=404, detail="الوكيل غير موجود")
        if _agent.get("is_active") is False:
            raise HTTPException(status_code=400, detail="الوكيل معطل")
        # p597-005: stored plan/agent numerics are part of the write contract
        # (P595 doctrine). A legacy NaN made `comm_amount > 0` False, so the
        # tenant WAS created but the agent's commission row was silently never
        # written; +Inf wrote a commission row with amount=inf. Fail CLOSED
        # before any document exists.
        def _poisoned_number(v):
            return v is not None and (
                isinstance(v, bool)
                or not isinstance(v, (int, float))
                or not math.isfinite(v)
                or v < 0)
        if any(_poisoned_number(plan.get(k)) for k in
               ("monthly_price", "six_month_price", "yearly_price", "commission_rate")):
            raise HTTPException(status_code=409, detail="بيانات الخطة تالفة — راجع الدعم")
        if _poisoned_number(_agent.get("commission_fixed")):
            raise HTTPException(status_code=409, detail="بيانات الوكيل تالفة — راجع الدعم")

    now = datetime.now(timezone.utc)
    if tenant.subscription_type == "monthly":
        ends_at = now + timedelta(days=30)
    elif tenant.subscription_type == "6months":
        ends_at = now + timedelta(days=180)
    else:
        ends_at = now + timedelta(days=365)

    tenant_id = str(uuid.uuid4())
    hashed_password = bcrypt.hashpw(tenant.password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')

    # p264: plan's business_type is the default when the form left it empty;
    # 'retail' (not 'retailer') is the valid BUSINESS_PROFILES fallback key.
    _plan_bt = ""
    if tenant.plan_id:
        _pl = await db.saas_plans.find_one({"id": tenant.plan_id}, {"_id": 0, "business_type": 1})
        _plan_bt = (_pl or {}).get("business_type") or ""
    _bt_create = (getattr(tenant, "business_type", "") or "").strip()
    if _bt_create == "retailer":
        _bt_create = "retail"
    _bt_create = _bt_create or _plan_bt or "retail"

    _short_id = await next_tenant_short_id()
    _db_name = build_db_name(_short_id, _bt_create)  # p347: readable activity-based DB name
    tenant_doc = {
        "id": tenant_id,
        "name": tenant.name,
        "email": tenant.email,
        "phone": tenant.phone or "",
        "company_name": tenant.company_name or "",
        "password": hashed_password,
        "plan_id": tenant.plan_id,
        "agent_id": tenant.agent_id if hasattr(tenant, 'agent_id') else None,
        "is_active": True,
        "is_trial": False,
        "trial_ends_at": None,
        "subscription_type": tenant.subscription_type,
        "subscription_starts_at": now.isoformat(),
        "subscription_ends_at": ends_at.isoformat(),
        "features_override": {},
        "limits_override": {},
        "notes": "",
        "business_type": _bt_create,
        "short_id": _short_id,
        "db_name": _db_name,
        "database_initialized": False,
        "recharge_mode": "owner_bridge",
        "self_bridge_url": "",
        "self_bridge_api_key": "",
        "created_at": now.isoformat()
    }

    from utils.identity import reserve_identity, remove_identity
    await reserve_identity(tenant.email, "owner", tenant_id, tenant_id=tenant_id, name=tenant.name)
    try:
        await db.saas_tenants.insert_one(tenant_doc)
        register_db_name(tenant_id, _db_name)  # p347: publish BEFORE any DB touch
        try:
            await copy_template_to_tenant(tenant_id)
        except Exception as _tpl_err:
            print(f"[TENANT] template re-init failed, legacy seeding: {_tpl_err}")
            await init_tenant_database(tenant_id)
        await db.saas_tenants.update_one({"id": tenant_id}, {"$set": {"database_initialized": True}})
    except DuplicateKeyError:
        await db.saas_tenants.delete_one({"id": tenant_id})
        await remove_identity(user_id=tenant_id)
        await client.drop_database(_db_name)
        raise HTTPException(status_code=400, detail="البريد الإلكتروني مستخدم بالفعل")
    except Exception:
        # Provisioning is all-or-nothing for the newly reserved identity and DB.
        await db.saas_tenants.delete_one({"id": tenant_id})
        await remove_identity(user_id=tenant_id)
        await client.drop_database(_db_name)
        raise

    # p183: apply the chosen business-activity profile (features + starter families)
    try:
        from core.business_profiles import profile_features, profile_families
        from config.database import get_tenant_db as _get_tdb
        from utils.ids import new_id as _new_id
        _bt = tenant_doc.get("business_type") or "retail"
        _feats = profile_features(_bt)
        if _feats:
            await db.saas_tenants.update_one({"id": tenant_id}, {"$set": {"features_override": _feats}})
        _fams = profile_families(_bt)
        if _fams:
            _tdb = _get_tdb(tenant_id)
            if await _tdb.product_families.count_documents({}) == 0:
                await _tdb.product_families.insert_many([
                    {"id": _new_id(), "name_ar": _fn, "name_en": _fn, "name_fr": _fn,
                     "created_at": now.isoformat()}
                    for _fn in _fams
                ])
    except Exception as _bp_err:
        print(f"[TENANT] business profile apply failed (non-fatal): {_bp_err}")

    # Create PENDING commission for the agent if this tenant has one
    agent_id = tenant_doc.get("agent_id")
    if agent_id:
        try:
            agent_doc = await db.saas_agents.find_one({"id": agent_id}, {"_id": 0})
            if agent_doc:
                _rate = plan.get("commission_rate")
                plan_commission_rate = 10.0 if _rate is None else float(_rate)
                commission_fixed = agent_doc.get("commission_fixed", 0) or 0
                price_map = {
                    "monthly": plan.get("monthly_price", plan.get("price_monthly", 0)) or 0,
                    "6months": plan.get("six_month_price", plan.get("price_6months", 0)) or 0,
                    "yearly": plan.get("yearly_price", plan.get("price_yearly", 0)) or 0,
                }
                subscription_price = price_map.get(tenant_doc["subscription_type"], 0) or 0
                comm_amount = (subscription_price * plan_commission_rate / 100) + commission_fixed
                if comm_amount > 0:
                    comm_rec = {
                        "id": str(uuid.uuid4()),
                        "agent_id": agent_id,
                        "tenant_id": tenant_id,
                        "tenant_name": tenant_doc["name"],
                        "amount": comm_amount,
                        "status": "pending",
                        "chargeback_until": (now + timedelta(days=7)).isoformat(),
                        "plan_name": plan.get("name_ar") or plan.get("name") or "",
                        "commission_rate": plan_commission_rate,
                        "commission_fixed": commission_fixed,
                        "subscription_type": tenant_doc["subscription_type"],
                        "note": f"عمولة اشتراك {tenant_doc['subscription_type']} — {plan_commission_rate}% (سعر الخطة) + {commission_fixed} ثابت",
                        "created_at": now.isoformat(),
                        "updated_at": now.isoformat(),
                    }
                    await db.agent_commissions.insert_one(comm_rec)
        except Exception as comm_err:
            logger.warning(
                "Failed to create commission record for agent %s / tenant %s: %s",
                agent_id, tenant_id, comm_err
            )

    tenant_doc["plan_name"] = plan.get("name_ar", "")
    tenant_doc["agent_name"] = ""
    tenant_doc["stats"] = {"products": 0, "users": 1, "sales": 0}
    tenant_doc["database_initialized"] = True

    return TenantResponse(**{k: v for k, v in tenant_doc.items() if k not in ["_id", "password"]})


@router.put("/saas/tenants/{tenant_id}", response_model=TenantResponse)
async def update_tenant(tenant_id: str, updates: TenantUpdate, admin: dict = Depends(get_super_admin)):
    tenant = await db.saas_tenants.find_one({"id": tenant_id})
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    update_data = {k: v for k, v in updates.model_dump().items() if v is not None}
    if "plan_id" in update_data:
        _plan = await db.saas_plans.find_one({"id": update_data["plan_id"]}, {"_id": 0, "id": 1})
        if not _plan:
            raise HTTPException(status_code=404, detail="الخطة غير موجودة")
    # p626: dot-notation atomic per-key writes instead of read-modify-write
    # merge — the merged map computed from a doc read at request start lost
    # concurrent partial PUTs (measured http losses 58/60 features and
    # 56/60 limits: P626-002). The merge doctrine (no wipe, false wins) is
    # preserved per key; per-key $set is atomic at the document level.
    _dot_sets = {}
    if "features_override" in update_data:
        _cleaned = _clean_features_override(update_data.pop("features_override"))
        if _cleaned:
            _dot_sets.update({f"features_override.{k}": v for k, v in _cleaned.items()})
    if "limits_override" in update_data:
        _cleaned_lim = _clean_limits_override(update_data.pop("limits_override"))
        if _cleaned_lim:
            _dot_sets.update({f"limits_override.{k}": v for k, v in _cleaned_lim.items()})
    # p626-004 doctrine: a legacy non-dict parent (null/string) breaks dot
    # writes ("cannot create field") — normalize it BEFORE the dot $set.
    _legacy_fix = {}
    # p626 patch2: a null parent IS the crashing case — `is not None` wrongly
    # excluded it (measured: dedicated PUT on null parent -> 500). The right
    # test is field-present-and-not-a-dict (covers null AND string).
    if any(k.startswith("features_override.") for k in _dot_sets) \
            and "features_override" in tenant \
            and not isinstance(tenant.get("features_override"), dict):
        _legacy_fix["features_override"] = {}
    if any(k.startswith("limits_override.") for k in _dot_sets) \
            and "limits_override" in tenant \
            and not isinstance(tenant.get("limits_override"), dict):
        _legacy_fix["limits_override"] = {}
    if _legacy_fix:
        await db.saas_tenants.update_one({"id": tenant_id}, {"$set": _legacy_fix})
    # p570: the generic PUT is a second deactivation path — it must reverse
    # in-window pending commissions exactly like toggle-status does.
    _will_deactivate = (update_data.get("is_active") is False
                        and tenant.get("is_active", True) is not False)
    update_data["updated_at"] = datetime.now(timezone.utc).isoformat()

    new_email = update_data.get("email")
    email_changed = bool(new_email and new_email != tenant.get("email"))
    if not email_changed:
        await db.saas_tenants.update_one({"id": tenant_id},
                                         {"$set": {**update_data, **_dot_sets}})
    else:
        existing_email = await db.saas_tenants.find_one({
            "id": {"$ne": tenant_id}, "email": email_ci(new_email),
        }, {"_id": 0, "id": 1})
        if existing_email:
            raise HTTPException(status_code=400, detail="البريد الإلكتروني مستخدم بالفعل")
        from utils.identity import assert_email_globally_free, reserve_identity
        old_email = (tenant.get("email") or "").strip().lower()
        await assert_email_globally_free(new_email, exclude_user_id=tenant_id)
        await reserve_identity(new_email, "owner", tenant_id, tenant_id=tenant_id, name=update_data.get("name", tenant.get("name", "")))
        claim_id = str(uuid.uuid4())
        try:
            # p551: the non-transactional claim is the single-winner gate. Two
            # concurrent email edits previously entered two transactions and
            # surfaced a raw 500/write-conflict (and could leave split identity
            # state); the loser now fails closed with a clean 409.
            claim = await db.saas_tenants.update_one(
                {"id": tenant_id, "email": email_ci(old_email),
                 "_email_change_claim": {"$exists": False}},
                {"$set": {"_email_change_claim": claim_id}},
            )
            if claim.matched_count != 1:
                await main_db.identity_registry.delete_one(
                    {"email": new_email, "kind": "owner", "user_id": tenant_id})
                raise HTTPException(status_code=409, detail="تم تعديل بريد المشترك بالفعل، أعد المحاولة")
            async with await client.start_session() as session:
                async with session.start_transaction():
                    moved = await db.saas_tenants.update_one(
                        {"id": tenant_id, "_email_change_claim": claim_id},
                        {"$set": {**update_data, **_dot_sets},
                         "$unset": {"_email_change_claim": ""}},
                        session=session,
                    )
                    if moved.matched_count != 1:
                        raise HTTPException(status_code=409, detail="تم تعديل بريد المشترك بالفعل، أعد المحاولة")
                    await get_tenant_db(tenant_id).users.update_many(
                        {"email": email_ci(old_email)},
                        {"$set": {"email": new_email}}, session=session,
                    )
                    await main_db.identity_registry.delete_one(
                        {"email": old_email, "kind": "owner", "user_id": tenant_id},
                        session=session,
                    )
        except DuplicateKeyError:
            await main_db.identity_registry.delete_one({"email": new_email, "kind": "owner", "user_id": tenant_id})
            await db.saas_tenants.update_one(
                {"id": tenant_id, "_email_change_claim": claim_id},
                {"$unset": {"_email_change_claim": ""}})
            raise HTTPException(status_code=400, detail="البريد الإلكتروني مستخدم بالفعل")
        except Exception:
            await main_db.identity_registry.delete_one({"email": new_email, "kind": "owner", "user_id": tenant_id})
            await db.saas_tenants.update_one(
                {"id": tenant_id, "_email_change_claim": claim_id},
                {"$unset": {"_email_change_claim": ""}})
            raise

    if _will_deactivate:
        await _reverse_pending_commissions(tenant_id)

    # p183: changing the activity re-adapts the tenant's features automatically
    if update_data.get("business_type") and update_data["business_type"] != tenant.get("business_type"):
        try:
            from core.business_profiles import apply_business_profile
            await apply_business_profile(db, tenant_id, update_data["business_type"])
        except Exception as _bp_err:
            print(f"[TENANTS] business profile apply failed (non-fatal): {_bp_err}")

    updated = await db.saas_tenants.find_one({"id": tenant_id}, {"_id": 0})

    plan = await db.saas_plans.find_one({"id": updated.get("plan_id")}, {"_id": 0, "name_ar": 1})
    updated["plan_name"] = plan.get("name_ar", "") if plan else ""
    updated["agent_name"] = ""
    updated["stats"] = {"products": 0, "users": 0, "sales": 0}

    return TenantResponse(**{k: v for k, v in updated.items() if k != "password"})


@router.get("/saas/tenants/{tenant_id}/features")
async def get_tenant_features(tenant_id: str, admin: dict = Depends(get_super_admin)):
    """Return resolved feature flags (plan defaults merged with tenant overrides)."""
    tenant = await db.saas_tenants.find_one({"id": tenant_id}, {"_id": 0, "plan_id": 1, "features_override": 1})
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    plan = await db.saas_plans.find_one({"id": tenant.get("plan_id")}, {"_id": 0, "features": 1}) or {}
    plan_features_raw = plan.get("features", {})

    # Normalise plan features to flat booleans — plans may store nested {enabled, subFeatures}
    # `ecommerce_hub` is opt-in (default disabled): super admin must explicitly toggle it on per tenant.
    OPT_IN_FEATURES = {"ecommerce_hub", "rental", "restaurant", "production", "real_estate_crm"}  # p341: aligned with main.py + p620
    plan_defaults: dict = {}
    for key in SUPPORTED_FEATURES:
        val = plan_features_raw.get(key)
        if isinstance(val, dict):
            plan_defaults[key] = bool(val.get("enabled", key not in OPT_IN_FEATURES))
        elif isinstance(val, bool):
            plan_defaults[key] = val
        else:
            # default: enabled when plan has no opinion, except for opt-in features
            plan_defaults[key] = key not in OPT_IN_FEATURES

    overrides = tenant.get("features_override") or {}
    resolved = {**plan_defaults, **{k: bool(v) for k, v in overrides.items() if k in SUPPORTED_FEATURES}}
    return {"resolved": resolved, "features_override": overrides}


@router.put("/saas/tenants/{tenant_id}/features")
async def update_tenant_features(tenant_id: str, body: dict, admin: dict = Depends(get_super_admin)):
    """Save per-tenant feature flag overrides (super admin only)."""
    tenant = await db.saas_tenants.find_one({"id": tenant_id})
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    # Accept only known feature keys; unknown keys are silently dropped.
    # p626: strict bool wall — the raw bool() coercion inverted string values
    # like "false"/"0"/"no" to True (measured P626-003).
    clean = {}
    for k, v in body.items():
        if k not in SUPPORTED_FEATURES:
            continue
        if not isinstance(v, bool):
            raise HTTPException(status_code=400,
                                detail=f"قيمة الميزة {k} يجب أن تكون منطقية (true/false)")
        clean[k] = v
    # p622: حماية من المسح بالسباق — الحوار كان يرسل {} أو خريطة جزئية إذا ضغط
    # المشرف «حفظ» قبل اكتمال تحميل الأعلام، فتمسح REPLACE كل التجاوزات (وقع
    # هذا فعلًا لمطعم GostoFood مرتين). الحوار يرسل الخريطة الكاملة دائمًا.
    # إزالة تجاوز مفتاح مقصودًا تكون عبر PUT /saas/features/bulk بقيمة null.
    if not clean:
        raise HTTPException(status_code=400, detail="empty_features_payload")
    # p626: dot-notation atomic per-key writes — the read-modify-write merge
    # computed from the doc read above lost concurrent partial PUTs (measured
    # http losses 56/60: P626-001). Per-key $set is atomic at the document
    # level, so concurrent partial PUTs can no longer erase each other.
    # A legacy non-dict parent (null/string) breaks dot writes — normalize
    # it first (P626-004 doctrine).
    if "features_override" in tenant \
            and not isinstance(tenant.get("features_override"), dict):
        await db.saas_tenants.update_one({"id": tenant_id},
                                         {"$set": {"features_override": {}}})
    await db.saas_tenants.update_one(
        {"id": tenant_id},
        {"$set": {f"features_override.{k}": v for k, v in clean.items()}})
    from core.business_profiles import invalidate_features_cache  # p341
    await invalidate_features_cache(tenant_id)
    # p626: response = the ACTUALLY-STORED map (honest contract after atomic
    # writes) instead of the map computed from the stale pre-write read.
    updated = await db.saas_tenants.find_one({"id": tenant_id},
                                             {"_id": 0, "features_override": 1})
    return {"features_override": (updated or {}).get("features_override") or {}}


@router.put("/saas/features/bulk")
async def bulk_update_features(body: dict, admin: dict = Depends(get_super_admin)):
    """p341: apply or clear one feature gate for many tenants at once.

    body: {"tenant_ids": [...], "gate": "<key>", "value": true|false|null}
    value=null clears the tenant override (falls back to the plan default)."""
    gate = body.get("gate")
    tenant_ids = body.get("tenant_ids") or []
    value = body.get("value")
    if gate not in SUPPORTED_FEATURES:
        raise HTTPException(status_code=400, detail="Unknown feature key")
    if not isinstance(tenant_ids, list) or not tenant_ids:
        raise HTTPException(status_code=400, detail="tenant_ids must be a non-empty list")
    # p626: P626-004 walls — 5000 ids were accepted before (measured). Cap the
    # fan-out and reject non-string ids; a legacy non-dict features_override
    # parent crashed the update_many mid-write with a 500 (measured), so
    # normalize those parents FIRST to keep the multi-tenant write clean.
    if len(tenant_ids) > 200:
        raise HTTPException(status_code=400,
                            detail="tenant_ids يتجاوز السقف المسموح (200)")
    if not all(isinstance(t, str) for t in tenant_ids):
        raise HTTPException(status_code=400, detail="tenant_ids يجب أن تكون نصوصًا")
    await db.saas_tenants.update_many(
        {"id": {"$in": tenant_ids},
         "features_override": {"$exists": True, "$not": {"$type": "object"}}},
        {"$set": {"features_override": {}}})

    if value is None:
        await db.saas_tenants.update_many(
            {"id": {"$in": tenant_ids}},
            {"$unset": {f"features_override.{gate}": ""}},
        )
    else:
        await db.saas_tenants.update_many(
            {"id": {"$in": tenant_ids}},
            {"$set": {f"features_override.{gate}": bool(value)}},
        )
    from core.business_profiles import invalidate_features_cache
    for tid in tenant_ids:
        await invalidate_features_cache(tid)
    return {"updated": len(tenant_ids), "gate": gate, "value": value}


# Collections that must NEVER be bulk-cleaned by tenant_id during cascade delete
_CASCADE_EXCLUDE = {"saas_tenants", "saas_plans", "users", "agent_commissions", "saas_tenant_lifecycle_locks"}


async def _cascade_delete_tenant(tenant: dict, admin: dict) -> dict:
    """Full cascade delete (p32): archive tenant DB to JSON, drop it, remove the
    hijack-class main user sharing the tenant email, clean every tenant_id
    reference in platform collections, reverse in-window pending commissions,
    and write an audit log entry. Returns a per-step report."""
    from config.database import client, main_db

    tenant_id = tenant["id"]
    email = (tenant.get("email") or "").strip()
    db_name = resolve_db_name(tenant_id)
    now = datetime.now(timezone.utc)
    ts = now.strftime("%Y%m%d_%H%M%S")
    steps = {}

    # 0) Kill identity/login routing before the slower archive phase. The
    # dynamic tenant_id sweep below cannot see malformed legacy rows whose
    # tenant_id is missing; the email predicate closes that residue class.
    from utils.identity import remove_identity
    await remove_identity(user_id=tenant_id)
    if email:
        await remove_identity(email=email)
        await main_db.tenant_user_directory.delete_many(
            {"$or": [{"tenant_id": tenant_id}, {"email": email.strip().lower()}]})
    steps["identity_removed"] = True

    # 1) Archive tenant DB to JSON files (volume-mounted /backups)
    tenant_db = client[db_name]
    cols = await tenant_db.list_collection_names()
    cols = [c for c in cols if not c.startswith("system.")]
    if cols:
        archive_dir = f"/backups/tenant_delete_{tenant_id}_{ts}"
        os.makedirs(archive_dir, exist_ok=True)
        total_docs = 0
        for col in cols:
            try:
                docs = await tenant_db[col].find({}).to_list(None)
            except Exception as exc:
                logger.warning(f"cascade archive skip {col}: {exc}")
                continue
            total_docs += len(docs)
            if docs:
                import asyncio as _aio
                from pathlib import Path as _P
                await _aio.to_thread(_P(f"{archive_dir}/{col}.json").write_text, json.dumps(docs, default=str, ensure_ascii=False), "utf-8")
        steps["archive"] = {"dir": archive_dir, "collections": len(cols), "docs": total_docs}
    else:
        steps["archive"] = {"skipped": "tenant db empty or missing"}

    # 2) Drop the tenant database
    await client.drop_database(db_name)
    steps["drop_db"] = db_name

    # 3) Delete main-DB users owning the same email (the p30 login-hijack class)
    if email:
        res = await main_db.users.delete_many({"email": email_ci(email)})
        steps["main_users_deleted"] = res.deleted_count

    # 4) Reverse PENDING commissions still inside the 7-day chargeback window.
    #    AVAILABLE commissions are earned agent income and must NOT be touched.
    now_iso = now.isoformat()
    comm = await main_db.agent_commissions.update_many(
        {"tenant_id": tenant_id, "status": "pending", "chargeback_until": {"$gt": now_iso}},
        {"$set": {"status": "reversed", "updated_at": now_iso}},
    )
    steps["commissions_reversed"] = comm.modified_count

    # 5) Clean tenant_id references across platform collections (dynamic scan —
    #    catches any collection, present or future, that carries tenant_id)
    cleaned = {}
    for col in await main_db.list_collection_names():
        if col in _CASCADE_EXCLUDE or col.startswith("system."):
            continue
        try:
            r = await main_db[col].delete_many({"tenant_id": tenant_id})
            if r.deleted_count:
                cleaned[col] = r.deleted_count
        except Exception as exc:
            logger.warning(f"cascade clean skip {col}: {exc}")
    steps["refs_cleaned"] = cleaned

    # 6) Remove the tenant record itself, then drop once more. Consumers reject
    # events whose tenant record is missing; this second drop also removes any
    # rows written by an event that raced the earlier cleanup phase.
    await main_db.saas_tenants.delete_one({"id": tenant_id})
    steps["tenant_record_deleted"] = True
    await client.drop_database(db_name)
    steps["final_drop_db"] = db_name

    # 7) Audit log
    await main_db.platform_audit_log.insert_one({
        "id": new_id(),
        "action": "tenant_cascade_delete",
        "tenant_id": tenant_id,
        "tenant_email": email,
        "performed_by": admin.get("email") or admin.get("id"),
        "at": now_iso,
        "report": steps,
    })
    return {"tenant_id": tenant_id, "db_name": db_name, "steps": steps}


@router.delete("/saas/tenants/{tenant_id}")
async def delete_tenant(tenant_id: str, admin: dict = Depends(get_super_admin)):
    tenant = await db.saas_tenants.find_one({"id": tenant_id})
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    # p551: one cascade writer per tenant. Concurrent deletes previously all
    # archived/dropped/audited the same tenant (and one lost with a raw 500
    # DatabaseDropPending). The lock is fail-closed and recoverable if stale.
    lock_id = "tenant-delete:" + tenant_id
    now = datetime.now(timezone.utc)
    lock_doc = {
        "_id": lock_id,
        "tenant_id": tenant_id,
        "action": "tenant_cascade_delete",
        "admin_id": admin.get("id", ""),
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=30)).isoformat(),
    }
    try:
        await main_db.saas_tenant_lifecycle_locks.insert_one(lock_doc)
    except DuplicateKeyError:
        existing = await main_db.saas_tenant_lifecycle_locks.find_one({"_id": lock_id}, {"_id": 1, "expires_at": 1})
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
    return {"message": "تم حذف المستأجر وكل بياناته المرتبطة بنجاح", "report": report}


@router.get("/saas/store-template/info")
async def store_template_info_ep(admin: dict = Depends(get_super_admin)):
    from services.store_template import store_template_info
    return await store_template_info()


@router.post("/saas/store-template/rebuild")
async def store_template_rebuild(admin: dict = Depends(get_super_admin)):
    from services.store_template import build_store_template
    return await build_store_template()


@router.post("/saas/store-template/copy/{tenant_id}")
async def store_template_copy(tenant_id: str, admin: dict = Depends(get_super_admin)):
    tenant = await db.saas_tenants.find_one({"id": tenant_id}, {"_id": 0, "id": 1})
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    from services.store_template import copy_store_to_tenant
    return await copy_store_to_tenant(tenant_id)


@router.get("/saas/db-tree")
async def db_tree_view(admin: dict = Depends(get_super_admin)):
    from services.db_tree import get_tree
    return await get_tree()


@router.post("/saas/db-tree/rebuild")
async def db_tree_rebuild(admin: dict = Depends(get_super_admin)):
    from services.db_tree import rebuild_tree
    return await rebuild_tree()


@router.post("/saas/template/snapshot")
async def template_snapshot_run(admin: dict = Depends(get_super_admin)):
    from services.template_snapshot import snapshot_template, enforce_snapshot_retention
    report = await snapshot_template()
    report["retention"] = enforce_snapshot_retention(keep=4)
    return report


@router.get("/saas/template/snapshot/latest")
async def template_snapshot_latest(admin: dict = Depends(get_super_admin)):
    from services.template_snapshot import latest_snapshot
    return await latest_snapshot() or {"message": "no snapshot yet"}


@router.post("/saas/restore-test")
async def restore_test_run(admin: dict = Depends(get_super_admin)):
    from services.restore_test import run_restore_test, enforce_archive_retention
    report = await run_restore_test()
    report["retention"] = enforce_archive_retention(keep=5)
    return report


@router.get("/saas/restore-test/latest")
async def restore_test_latest(admin: dict = Depends(get_super_admin)):
    from services.restore_test import latest_restore_test
    return await latest_restore_test() or {"message": "no restore test yet"}


@router.get("/saas/migrations/status")
async def migrations_status(admin: dict = Depends(get_super_admin)):
    from services.migrations_runner import status
    return await status()


@router.post("/saas/migrations/run")
async def migrations_run(admin: dict = Depends(get_super_admin)):
    from services.migrations_runner import run_migrations
    return await run_migrations()


@router.post("/saas/tenants/{tenant_id}/toggle-status")
async def toggle_tenant_status(tenant_id: str, admin: dict = Depends(get_super_admin)):
    tenant = await db.saas_tenants.find_one({"id": tenant_id})
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    # p551: invert atomically. Parallel toggles must interleave as real flips;
    # find-then-write let several requests return the same copied value.
    toggled = await db.saas_tenants.find_one_and_update(
        {"id": tenant_id},
        [{"$set": {
            "is_active": {"$not": [{"$ifNull": ["$is_active", True]}]},
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }}],
        return_document=ReturnDocument.AFTER,
    )
    if not toggled:
        raise HTTPException(status_code=404, detail="Tenant not found")
    new_status = toggled.get("is_active", True)
    # If deactivating a tenant, reverse PENDING commissions that are still inside
    # the 7-day chargeback window. Using chargeback_until > now is the canonical
    # check — it avoids re-doing a date calculation and handles edge cases where
    # the record's window has already expired (those must not be clawed back).
    if not new_status:
        await _reverse_pending_commissions(tenant_id)
    return {"is_active": new_status}


@router.put("/saas/tenants/{tenant_id}/recharge-mode")
async def set_recharge_mode(
    tenant_id: str,
    body: dict,
    admin: dict = Depends(get_super_admin)
):
    """Super admin: switch recharge mode and optionally set self-bridge URL/secret."""
    tenant = await db.saas_tenants.find_one({"id": tenant_id})
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    mode = body.get("recharge_mode", "owner_bridge")
    if mode not in ("owner_bridge", "self_bridge"):
        raise HTTPException(status_code=400, detail="Invalid recharge_mode")

    update: dict = {
        "recharge_mode": mode,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    if "self_bridge_url" in body:
        update["self_bridge_url"] = body["self_bridge_url"] or ""
    if "self_bridge_api_key" in body:
        _bk = body["self_bridge_api_key"] or ""
        if _bk:  # p226: encrypt at rest
            from services.crypto_fields import encrypt_field
            _bk = encrypt_field(_bk)
        update["self_bridge_api_key"] = _bk

    await db.saas_tenants.update_one({"id": tenant_id}, {"$set": update})
    return {"ok": True, "recharge_mode": mode}


@router.post("/saas/tenants/{tenant_id}/test-bridge")
async def test_tenant_bridge(
    tenant_id: str,
    body: Optional[dict] = None,
    admin: dict = Depends(get_super_admin)
):
    """Super admin: ping a tenant's self-bridge /health endpoint."""
    if body is None:
        body = {}
    tenant = await db.saas_tenants.find_one({"id": tenant_id}, {"_id": 0})
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    bridge_url = body.get("self_bridge_url") or tenant.get("self_bridge_url", "")
    bridge_api_key = body.get("self_bridge_api_key") or tenant.get("self_bridge_api_key", "")
    if bridge_api_key and not body.get("self_bridge_api_key"):  # p226: stored value is encrypted
        from services.crypto_fields import decrypt_field
        bridge_api_key = decrypt_field(bridge_api_key)

    if not bridge_url:
        raise HTTPException(status_code=400, detail="لم يُعدَّ رابط الجسر بعد")

    _assert_safe_bridge_url(bridge_url)
    bridge_url = bridge_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(
                f"{bridge_url}/health",
                headers={"X-Api-Key": bridge_api_key} if bridge_api_key else {},
            )
        return {"ok": resp.status_code < 400, "status_code": resp.status_code}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@router.post("/saas/tenants/{tenant_id}/wallet/credit")
async def admin_credit_tenant_wallet(
    tenant_id: str,
    body: dict,
    admin: dict = Depends(get_super_admin)
):
    """Super admin: credit (top-up) a tenant's platform wallet."""
    tenant = await db.saas_tenants.find_one({"id": tenant_id}, {"_id": 0})
    if not tenant:
        raise HTTPException(status_code=404, detail="المستأجر غير موجود")

    from utils.money import parse_amount
    amount = parse_amount(body.get("amount", 0))

    notes = body.get("notes", "").strip() or "شحن من المدير العام"
    admin_id = admin.get("id", "super_admin")
    ref_id = str(uuid.uuid4())

    new_balance, txn = await credit_wallet(
        main_db=main_db,
        entity_id=tenant_id,
        amount=amount,
        ref_type="admin_topup",
        ref_id=ref_id,
        description=notes,
        created_by=admin_id,
        entity_type="tenant",
    )
    return {
        "ok": True,
        "new_balance": new_balance,
        "transaction_code": txn.get("code"),
        "tenant_name": tenant.get("name", ""),
    }


@router.get("/saas/tenants/{tenant_id}/wallet")
async def get_tenant_wallet(
    tenant_id: str,
    admin: dict = Depends(get_super_admin)
):
    """Super admin: get a tenant's wallet info and recent transactions."""
    tenant = await db.saas_tenants.find_one({"id": tenant_id}, {"_id": 0})
    if not tenant:
        raise HTTPException(status_code=404, detail="المستأجر غير موجود")

    wallet = await get_or_create_wallet(main_db, tenant_id, "tenant")
    recent_txns = await main_db.wallet_transactions.find(
        {"entity_id": tenant_id},
        {"_id": 0}
    ).sort("created_at", -1).limit(20).to_list(20)

    # P584-002: this endpoint returns a raw dict (no response_model) — one
    # legacy NaN balance / transaction amount blinded the whole tenant
    # wallet view with a strict-JSON 500 (P579-001 sanitize-on-read doctrine).
    from utils.money import sanitize_finite_tree
    return {
        "wallet": sanitize_finite_tree(wallet),
        "transactions": sanitize_finite_tree(recent_txns),
    }


@router.post("/saas/tenants/{tenant_id}/extend-subscription")
async def extend_subscription(tenant_id: str, payment: SubscriptionPayment, admin: dict = Depends(get_super_admin)):
    transaction_id = (payment.transaction_id or "").strip()
    created_at = datetime.now(timezone.utc).isoformat()
    from services.code_generator import public_order_code as _poc
    payment_code = await _poc(db, "saas_payments", "PAY", 6, field="payment_code")

    # p551: current_end must be re-read INSIDE each transaction attempt. The
    # old flow calculated it before the transaction, so two different payments
    # racing from the same end date both wrote the same +30d result (one paid
    # month was silently lost). Write-conflict retries now extend the winner's
    # committed end date.
    try:
        for attempt in range(3):
            try:
                async with await client.start_session() as session:
                    async with session.start_transaction():
                        tenant_now = await db.saas_tenants.find_one({"id": tenant_id}, session=session)
                        if not tenant_now:
                            raise HTTPException(status_code=404, detail="Tenant not found")
                        current_end = datetime.fromisoformat(
                            tenant_now.get("subscription_ends_at", datetime.now(timezone.utc).isoformat()).replace("Z", "+00:00"))
                        if current_end.tzinfo is None:
                            current_end = current_end.replace(tzinfo=timezone.utc)
                        now = datetime.now(timezone.utc)
                        start_date = max(current_end, now)
                        if payment.subscription_type == "monthly":
                            new_end = start_date + timedelta(days=30)
                        elif payment.subscription_type == "6months":
                            new_end = start_date + timedelta(days=180)
                        else:  # schema-validated: monthly, 6months or yearly.
                            new_end = start_date + timedelta(days=365)

                        payment_doc = {
                            "id": str(uuid.uuid4()),
                            "tenant_id": tenant_id,
                            "tenant_name": tenant_now.get("name", ""),
                            "amount": payment.amount,
                            "payment_method": payment.payment_method,
                            "subscription_type": payment.subscription_type,
                            "period_start": start_date.isoformat(),
                            "period_end": new_end.isoformat(),
                            "notes": payment.notes or "",
                            "transaction_id": transaction_id,
                            "created_by": admin.get("id", ""),
                            "created_at": created_at,
                            "payment_code": payment_code,
                        }
                        if transaction_id:
                            import hashlib
                            claim_id = hashlib.sha256(f"{tenant_id}\0{transaction_id}".encode()).hexdigest()
                            await db.saas_payment_claims.insert_one({
                                "_id": claim_id,
                                "tenant_id": tenant_id,
                                "transaction_id": transaction_id,
                                "created_at": created_at,
                            }, session=session)
                        update_result = await db.saas_tenants.update_one(
                            {"id": tenant_id},
                            {"$set": {
                                "subscription_type": payment.subscription_type,
                                "subscription_ends_at": new_end.isoformat(),
                                "is_active": True,
                                "is_trial": False,
                            }},
                            session=session,
                        )
                        if update_result.matched_count != 1:
                            raise HTTPException(status_code=404, detail="Tenant not found")
                        await db.saas_payments.insert_one(payment_doc, session=session)
                return {"new_subscription_ends_at": new_end.isoformat()}
            except OperationFailure as exc:
                if exc.has_error_label("TransientTransactionError") and attempt < 2:
                    import asyncio
                    await asyncio.sleep(0.05 * (attempt + 1))
                    continue
                raise
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Duplicate payment transaction")


# ============ Golden Template management (p31) ============
from services.tenant_template import (
    build_template as _tpl_build,
    doctor_tenant as _tpl_doctor,
    doctor_all as _tpl_doctor_all,
    TEMPLATE_DB_NAME,
)


@router.get("/saas/template/info")
async def template_info(admin: dict = Depends(get_super_admin)):
    tpl = client[TEMPLATE_DB_NAME]
    cols = await tpl.list_collection_names()
    nidx = 0
    for c in cols:
        async for i in tpl[c].list_indexes():
            if i["name"] != "_id_":
                nidx += 1
    settings = await tpl.settings.find_one({"id": "general"}, {"_id": 0})
    return {
        "database": TEMPLATE_DB_NAME,
        "collections": len(cols),
        "indexes": nidx,
        "template_version": (settings or {}).get("template_version"),
        "built_at": (settings or {}).get("built_at"),
    }


@router.post("/saas/template/rebuild")
async def template_rebuild(admin: dict = Depends(get_super_admin)):
    return await _tpl_build()


@router.get("/saas/template/doctor/{tenant_id}")
async def template_doctor_one(tenant_id: str, fix: bool = False, admin: dict = Depends(get_super_admin)):
    tenant = await db.saas_tenants.find_one({"id": tenant_id}, {"_id": 0, "id": 1})
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return await _tpl_doctor(tenant_id, fix=fix)


@router.get("/saas/template/doctor-all")
async def template_doctor_all(fix: bool = False, admin: dict = Depends(get_super_admin)):
    return await _tpl_doctor_all(fix=fix)
