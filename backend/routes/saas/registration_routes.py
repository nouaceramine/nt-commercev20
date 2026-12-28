"""SaaS Registration Routes - Public registration + tenant login"""
from fastapi import APIRouter, HTTPException, Request
from datetime import datetime, timezone, timedelta
import os
import uuid
import bcrypt
from pymongo.errors import DuplicateKeyError

from config.database import db, client, init_tenant_database, get_tenant_db
from services.tenant_template import copy_template_to_tenant
from utils.auth import email_ci
from utils.ids import new_id
from .schemas import TenantCreate, AgentLoginRequest
from .helpers import create_access_token, next_tenant_short_id, real_tenants_q  # p621
from core.db_naming import build_db_name, register_db_name  # p347

# ── Sprint 1: Rate limiting on public endpoints (login, register) ─────────
from middleware.rate_limit import rate_limit as _rate_limited  # noqa: E402

router = APIRouter(tags=["SaaS Registration"])

# ── p156: email verification for new subscribers ──────────────────────────
from pydantic import BaseModel  # noqa: E402


class VerifyEmailRequest(BaseModel):
    email: str
    code: str


class ResendVerificationRequest(BaseModel):
    email: str


async def _send_verification_code(tenant_id: str, email: str, name: str = "") -> None:
    """p156: create a 6-digit verification code (10-min TTL) and email it."""
    import secrets as _sec
    now = datetime.now(timezone.utc)
    code = f"{_sec.randbelow(1000000):06d}"
    await db.email_verifications.delete_many({"email": email})
    await db.email_verifications.insert_one({
        "_id": str(uuid.uuid4()),
        "email": email,
        "tenant_id": tenant_id,
        "code": code,
        "attempts": 0,
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=30)).isoformat(),  # p157: 30-min window (email delays)
    })
    try:
        from services.email_service import send_email as _send_mail
        await _send_mail(
            email,
            "رمز تأكيد البريد — NT Commerce",
            html=(
                "<div dir='rtl' style='font-family:Arial,sans-serif;padding:24px;max-width:480px'>"
                "<h2 style='color:#1e40af;margin:0 0 12px'>أهلاً بك في NT Commerce</h2>"
                f"<p style='color:#334155'>مرحباً {name or ''} — أكّد بريدك الإلكتروني لتفعيل حسابك. الرمز صالح 30 دقيقة:</p>"
                f"<div style='font-size:32px;letter-spacing:8px;font-weight:bold;text-align:center;"
                f"background:#f1f5f9;border-radius:12px;padding:16px;margin:16px 0;direction:ltr'>{code}</div>"
                "<p style='color:#94a3b8;font-size:12px'>إن لم تنشئ حساباً تجاهل هذه الرسالة.</p>"
                "</div>"
            ),
        )
    except Exception as _exc:
        print(f"[REG] verification email send failed: {_exc}")


async def ensure_active_verification_code(tenant: dict) -> bool:
    """p157: send a fresh code only if no unexpired one exists. Returns True if sent."""
    now_iso = datetime.now(timezone.utc).isoformat()
    active = await db.email_verifications.find_one(
        {"email": tenant["email"], "expires_at": {"$gt": now_iso}}
    )
    if active:
        return False
    await _send_verification_code(tenant["id"], tenant["email"], tenant.get("name", ""))
    return True


def _max_tenants() -> int:
    """Return the configured ceiling for active tenants. Reads container env first then AppSettings (.env)."""
    raw = os.environ.get("MAX_TENANTS")
    if raw is not None and str(raw).strip() != "":
        try:
            return int(raw)
        except ValueError:
            pass
    try:
        from config.settings import get_app_settings
        _s = get_app_settings()
        if _s is not None and getattr(_s, "max_tenants", None) is not None:
            return int(_s.max_tenants)
    except Exception:
        pass
    return 0


# ── p622-002: the cap check was check-then-act — 4 concurrent registrations ──
# ── at cap-1 ALL passed the count and inserted (measured 503 > 500). ────────
# ── Atomic cross-worker claim (p618-004 idiom): one registration at a time ──
# ── re-counts inside the claim; the cap can never be exceeded. ──────────────
_REG_LOCK_ID = "__register_cap_lock__"
_REG_LOCK_TTL_S = 60


async def _claim_register_slot():
    """Atomic cross-worker claim on the cap decision. One winner; the loser's
    filter misses and its upsert hits DuplicateKeyError. None = busy/fail-closed."""
    token = uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    try:
        await db.platform_locks.find_one_and_update(
            {"_id": _REG_LOCK_ID,
             "$or": [{"expires_at": {"$lt": now.isoformat()}},
                     {"expires_at": {"$exists": False}}]},
            {"$set": {"expires_at": (now + timedelta(seconds=_REG_LOCK_TTL_S)).isoformat(),
                      "holder": token}},
            upsert=True)
        return token
    except DuplicateKeyError:
        return None
    except Exception:  # noqa: BLE001
        return None  # mongo hiccup — fail closed (409), never silently uncapped


async def _release_register_slot(token) -> None:
    try:
        await db.platform_locks.delete_one({"_id": _REG_LOCK_ID, "holder": token})
    except Exception:  # noqa: BLE001
        pass  # TTL sweeps a lost release


@router.post("/saas/register")
@_rate_limited(os.environ.get("RATE_LIMIT_REGISTER", "5/minute"))
async def register_tenant(request: Request, tenant: TenantCreate):
    # Enforce the platform-wide tenant cap when MAX_TENANTS > 0
    cap = _max_tenants()
    if cap > 0:
        current = await db.saas_tenants.count_documents(real_tenants_q())  # p621
        if current >= cap:
            raise HTTPException(
                status_code=400,
                detail=f"تم بلوغ الحدّ الأقصى للمستأجرين على المنصّة ({cap}). الرجاء التواصل مع الإدارة.",
            )

    # p622-001: the audit-fixture prefix is reserved on the PUBLIC path.
    # A registrant naming the business "TEST-*" is EXCLUDED from the cap count
    # (p621 real_tenants_q doctrine), so the cap never advanced for them and
    # unlimited registrations slipped under a full cap (measured: 200+200 at
    # 499/500 real). Admin/agent creation paths keep the prefix for fixtures.
    if (tenant.name or "").upper().startswith("TEST-"):
        raise HTTPException(
            status_code=400,
            detail="اسم محجوز — بادئة TEST- غير متاحة للتسجيل العام.")

    existing = await db.saas_tenants.find_one({"email": email_ci(tenant.email)})
    if existing:
        raise HTTPException(status_code=400, detail="البريد الإلكتروني مستخدم بالفعل")

    # p32: also reject emails owned by a main-DB user — such a user would
    # hijack /api/auth/login and shadow the tenant account (the p30 bug class)
    stale_user = await db.users.find_one({"email": email_ci(tenant.email)})
    if stale_user:
        raise HTTPException(
            status_code=400,
            detail="البريد الإلكتروني مستخدم بالفعل في حساب آخر. الرجاء استخدام بريد مختلف أو التواصل مع الإدارة.",
        )

    # p120: reject agent emails + any registered identity, then normalize
    stale_agent = await db.saas_agents.find_one({"email": email_ci(tenant.email)})
    if stale_agent:
        raise HTTPException(status_code=400, detail="البريد الإلكتروني مستخدم بالفعل في حساب وكيل")
    from utils.identity import assert_email_globally_free, reserve_identity, remove_identity
    # p500-001: free a stale owner identity (tenant deleted outside the cascade
    # path) so this email can register again. Fail-safe + audit-logged.
    try:
        from utils.identity import reap_stale_identity
        await reap_stale_identity(tenant.email, client)
    except Exception:
        pass
    await assert_email_globally_free(tenant.email)
    tenant.email = tenant.email.strip().lower()

    plan = await db.saas_plans.find_one({"id": tenant.plan_id}, {"_id": 0})
    if not plan:
        raise HTTPException(status_code=404, detail="الخطة غير موجودة")

    # p607-004: stored plan/agent numerics are part of the write contract on
    # the PUBLIC registration path too (P597-005 doctrine). A NaN
    # commission_rate used to make `commission > 0` False — the tenant was
    # created and the agent commission silently never written (measured 0
    # rows); a +Inf rate wrote an inf commission AND $inc-poisoned the
    # agent's earnings totals (measured inf). Fail closed BEFORE any write.
    if tenant.agent_id:
        _agent_chk = await db.saas_agents.find_one({"id": tenant.agent_id}, {"_id": 0})
        if _agent_chk:
            import math as _m
            _rate = plan.get("commission_rate")
            _nums = [
                plan.get("monthly_price", 0) or 0,
                plan.get("six_month_price", 0) or 0,
                plan.get("yearly_price", 0) or 0,
                10.0 if _rate is None else _rate,
                _agent_chk.get("commission_fixed", 0) or 0,
            ]
            if any(isinstance(v, bool) or not isinstance(v, (int, float))
                   or not _m.isfinite(v) or v < 0 for v in _nums):
                raise HTTPException(status_code=409,
                                    detail="بيانات الخطة/الوكيل تالفة — راجع الدعم")

    now = datetime.now(timezone.utc)
    trial_ends_at = now + timedelta(days=14)

    tenant_id = new_id()
    _short_id = await next_tenant_short_id()  # p347
    _db_name = build_db_name(_short_id, tenant.business_type if hasattr(tenant, 'business_type') else "retail")
    hashed_password = bcrypt.hashpw(tenant.password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')

    tenant_doc = {
        "id": tenant_id,
        "name": tenant.name,
        "email": tenant.email,
        "phone": tenant.phone or "",
        "company_name": tenant.company_name or "",
        "password": hashed_password,
        "plan_id": tenant.plan_id,
        "agent_id": tenant.agent_id if hasattr(tenant, 'agent_id') and tenant.agent_id else None,
        "is_active": True,
        "email_verified": False,  # p156: must confirm email before login
        "is_trial": True,
        "trial_ends_at": trial_ends_at.isoformat(),
        "subscription_type": "monthly",
        "subscription_starts_at": now.isoformat(),
        "subscription_ends_at": trial_ends_at.isoformat(),
        "features_override": {},
        "limits_override": {},
        "notes": "",
        "business_type": tenant.business_type if hasattr(tenant, 'business_type') else "retail",
        "short_id": _short_id,
        "db_name": _db_name,
        "database_initialized": False,
        "created_at": now.isoformat()
    }

    # Reserve first: concurrent public registrations cannot both create a tenant.
    await reserve_identity(tenant.email, "owner", tenant_id, tenant_id=tenant_id, name=tenant.name)
    try:
        # p622-002: authoritative cap decision under the atomic claim —
        # re-count INSIDE the lock, insert, release. The early check above
        # stays as a cheap fast-path rejection only.
        if cap > 0:
            _slot = await _claim_register_slot()
            if _slot is None:
                raise HTTPException(
                    status_code=409,
                    detail="تسجيل آخر قيد التنفيذ حالياً — أعد المحاولة بعد لحظات.")
            try:
                if await db.saas_tenants.count_documents(real_tenants_q()) >= cap:
                    raise HTTPException(
                        status_code=400,
                        detail=f"تم بلوغ الحدّ الأقصى للمستأجرين على المنصّة ({cap}). الرجاء التواصل مع الإدارة.")
                await db.saas_tenants.insert_one(tenant_doc)
            finally:
                await _release_register_slot(_slot)
        else:
            await db.saas_tenants.insert_one(tenant_doc)
        register_db_name(tenant_id, _db_name)  # p347
        # Golden template provisioning (p31): full collections/indexes/seeds;
        # legacy seeding kept as fallback if the template is missing/broken.
        try:
            await copy_template_to_tenant(tenant_id)
        except Exception as _tpl_err:
            print(f"[REG] template copy failed, legacy seeding: {_tpl_err}")
            await init_tenant_database(tenant_id)

        # A public subscriber needs the same real owner record as an admin-created
        # tenant; the identity registry alone is not a tenant user account.
        tenant_db = get_tenant_db(tenant_id)
        owner_user = await tenant_db.users.find_one({"email": email_ci(tenant.email)}, {"_id": 0, "id": 1})
        if not owner_user:
            await tenant_db.users.insert_one({
                "id": tenant_id,
                "name": tenant.name,
                "full_name": tenant.name,
                "email": tenant.email,
                "hashed_password": hashed_password,
                "role": "admin",
                "permissions": {},
                "is_active": True,
                "created_at": now.isoformat(),
            })
        await db.saas_tenants.update_one({"id": tenant_id}, {"$set": {"database_initialized": True}})
    except DuplicateKeyError:
        await db.saas_tenants.delete_one({"id": tenant_id})
        await remove_identity(user_id=tenant_id)
        await client.drop_database(_db_name)
        raise HTTPException(status_code=400, detail="البريد الإلكتروني مستخدم بالفعل")
    except Exception:
        # Public provisioning is all-or-nothing for its owned artifacts.
        await db.saas_tenants.delete_one({"id": tenant_id})
        await remove_identity(user_id=tenant_id)
        await client.drop_database(_db_name)
        raise

    # p183: apply the chosen business-activity profile — feature overrides on the
    # tenant doc (menus/routes adapt at first login) + starter product families
    # seeded only if the fresh tenant DB has none yet.
    try:
        from core.business_profiles import profile_features, profile_families
        from config.database import get_tenant_db as _get_tdb
        _bt = tenant_doc.get("business_type") or "retail"
        await db.saas_tenants.update_one(
            {"id": tenant_id},
            {"$set": {"features_override": {}, "plan_restrictions_enforced": True}},
        )
        _fams = profile_families(_bt)
        if _fams:
            _tdb = _get_tdb(tenant_id)
            if await _tdb.product_families.count_documents({}) == 0:
                _now_iso = now.isoformat()
                await _tdb.product_families.insert_many([
                    {"id": new_id(), "name_ar": _fn, "name_en": _fn, "name_fr": _fn,
                     "created_at": _now_iso}
                    for _fn in _fams
                ])
    except Exception as _bp_err:
        print(f"[REG] business profile apply failed (non-fatal): {_bp_err}")

    # p675: optional curated Pizzeria starter menu (non-fatal, never blocks registration)
    if getattr(tenant, "with_pizzeria_template", False):
        try:
            from services.pizzeria_template import apply_pizzeria_template as _apply_piz
            _tpl_res = await _apply_piz(tenant_id, apply_settings=True)
            print(f"[REG] pizzeria template applied for {tenant_id}: products={_tpl_res.get('products_added')}")
        except Exception as _tpl_err:
            print(f"[REG] pizzeria template apply failed (non-fatal): {_tpl_err}")

    if tenant_doc.get("agent_id"):
        agent = await db.saas_agents.find_one({"id": tenant_doc["agent_id"]})
        if agent:
            _plan_rate = plan.get("commission_rate")
            _commission_rate = 10.0 if _plan_rate is None else float(_plan_rate)
            commission = plan.get("monthly_price", 0) * (_commission_rate / 100)
            if commission > 0:
                transaction_doc = {
                    "id": str(uuid.uuid4()),
                    "agent_id": agent["id"],
                    "type": "commission",
                    "amount": commission,
                    "tenant_id": tenant_id,
                    "tenant_name": tenant.name,
                    "notes": f"عمولة تسجيل مشترك جديد: {tenant.name}",
                    "created_at": now.isoformat()
                }
                await db.saas_agent_transactions.insert_one(transaction_doc)
                await db.saas_agents.update_one({"id": agent["id"]}, {
                    "$inc": {"total_earnings": commission, "pending_earnings": commission}
                })

    # p156: email the verification code — login stays blocked until confirmed
    await _send_verification_code(tenant_id, tenant.email, tenant.name)

    # Never issue an access token before the subscriber proves email ownership.
    # The UI verifies the code and then authenticates through /saas/tenant-login.
    return {
        "tenant_id": tenant_id,
        "requires_email_verification": True,  # p156
        "message": "تم إنشاء حسابك بنجاح! أرسلنا رمز تأكيد إلى بريدك الإلكتروني.",
        "trial_ends_at": trial_ends_at.isoformat()
    }


@router.post("/saas/tenant-login")
@_rate_limited(os.environ.get("RATE_LIMIT_LOGIN", "10/minute"))
async def tenant_login(request: Request, login_data: AgentLoginRequest):
    tenant = await db.saas_tenants.find_one({"email": email_ci(login_data.email)})
    if not tenant:
        raise HTTPException(status_code=401, detail="بيانات الدخول غير صحيحة")

    if not bcrypt.checkpw(login_data.password.encode('utf-8'), tenant["password"].encode('utf-8')):
        raise HTTPException(status_code=401, detail="بيانات الدخول غير صحيحة")

    if not tenant.get("is_active", True):
        raise HTTPException(status_code=403, detail="الحساب معطل")

    # p156: block login until the signup email is verified (legacy accounts have no flag)
    if tenant.get("email_verified") is False:
        # p157: auto-send a fresh code when none is valid so the user is never stuck
        _sent = await ensure_active_verification_code(tenant)
        _msg = ("بريدك غير مؤكد — أرسلنا رمز تأكيد جديداً إلى بريدك، أدخله في صفحة /verify-email"
                if _sent else
                "بريدك غير مؤكد — أدخل الرمز المرسل إلى بريدك في صفحة /verify-email")
        raise HTTPException(status_code=403, detail=_msg)

    access_token = create_access_token({
        "sub": tenant["id"],
        "email": tenant["email"],
        "role": "admin",
        "type": "tenant",
        "tenant_id": tenant["id"],
        "pwv": tenant.get("password_version", 0),  # p560
        "jti": uuid.uuid4().hex,  # p566: revocable session
    })
    try:
        from utils.auth import record_login_session
        await record_login_session(access_token)
    except Exception:  # noqa: BLE001 — mirroring must never break login
        pass

    return {
        "access_token": access_token,
        "token_type": "bearer",
        "tenant_id": tenant["id"],
        "user": {
            "id": tenant["id"],
            "email": tenant["email"],
            "name": tenant.get("name", ""),
            "role": "admin",
            "tenant_id": tenant["id"],
            "company_name": tenant.get("company_name", "")
        }
    }


@router.post("/saas/verify-email")
@_rate_limited(os.environ.get("RATE_LIMIT_LOGIN", "10/minute"))
async def verify_email(request: Request, data: VerifyEmailRequest):
    """p156: confirm a new subscriber's email with the 6-digit code."""
    import secrets as _sec
    email = data.email.strip().lower()
    now_iso = datetime.now(timezone.utc).isoformat()
    doc = await db.email_verifications.find_one({"email": email, "expires_at": {"$gt": now_iso}})
    if not doc:
        raise HTTPException(status_code=400, detail="الرمز منتهي أو لم يُطلب — اطلب رمزاً جديداً")
    if doc.get("attempts", 0) >= 5:
        raise HTTPException(status_code=429, detail="تجاوزت عدد المحاولات — اطلب رمزاً جديداً")
    if not _sec.compare_digest(data.code.strip(), doc["code"]):
        # P584-006: atomic attempt accounting (the P560 doctrine — already on
        # login-2FA, reset-password and PIN). The old read-then-$inc let a
        # concurrent burst of wrong codes overrun the 5-attempt cap
        # (measured: 8 concurrent wrong codes -> attempts=6).
        from pymongo import ReturnDocument as _RD
        inc = await db.email_verifications.find_one_and_update(
            {"_id": doc["_id"], "attempts": {"$lt": 5}},
            {"$inc": {"attempts": 1}},
            return_document=_RD.AFTER)
        if inc is None:
            raise HTTPException(status_code=429, detail="تجاوزت عدد المحاولات — اطلب رمزاً جديداً")
        remaining = 5 - inc.get("attempts", 1)
        raise HTTPException(status_code=400, detail=f"رمز التحقق غير صحيح — تبقّى {remaining} من المحاولات")
    await db.saas_tenants.update_one(
        {"id": doc["tenant_id"]},
        {"$set": {"email_verified": True, "email_verified_at": now_iso}},
    )
    await db.email_verifications.delete_many({"email": email})
    return {"verified": True, "message": "تم تأكيد بريدك الإلكتروني بنجاح — يمكنك الآن استخدام حسابك"}


@router.post("/saas/resend-verification")
@_rate_limited("3/minute")
async def resend_verification(request: Request, data: ResendVerificationRequest):
    """p156: resend the verification code (generic response — anti-enumeration)."""
    email = data.email.strip().lower()
    tenant = await db.saas_tenants.find_one({"email": email_ci(email)})
    if tenant and tenant.get("email_verified") is False:
        await _send_verification_code(tenant["id"], tenant["email"], tenant.get("name", ""))
    return {"message": "إن كان الحساب بانتظار التأكيد فقد أرسلنا رمزاً جديداً إلى بريدك"}
