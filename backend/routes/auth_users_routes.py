"""
Auth Users Routes - Extracted from legacy_inline_routes.py
"""
from fastapi import APIRouter, HTTPException, Depends, Request
from pydantic import BaseModel
from typing import List
from datetime import datetime, timezone, timedelta
import uuid
import os
import logging
import pyotp
from core.db_naming import resolve_db_name  # p347
import qrcode
import io
import base64
import bcrypt
import secrets

from utils.auth import email_ci, tfa_clear, tfa_locked_minutes, tfa_register_failure, tenant_access_expired
from pymongo import ReturnDocument

logger = logging.getLogger(__name__)


def _odict(v):
    # p644: a legacy-poisoned non-dict (string/list) features/limits map used
    # to crash the {**...} login merge — read it as empty instead.
    return v if isinstance(v, dict) else {}


# ── p53: login-package request models ────────────────────────────────────────
class TwoFALoginVerifyRequest(BaseModel):
    pending_token: str
    code: str

class ForgotPasswordRequest(BaseModel):
    email: str

class ResetPasswordRequest(BaseModel):
    email: str
    code: str
    new_password: str


def create_auth_users_routes(db, main_db, get_current_user, get_admin_user, get_tenant_admin, require_tenant, get_tenant_db, hash_password, verify_password, create_access_token, init_tenant_database, init_default_data, init_cash_boxes, SECRET_KEY, ALGORITHM, ACCESS_TOKEN_EXPIRE_HOURS, security, UserCreate, UserLogin, UserUpdate, UserResponse, TokenResponse, PasswordUpdate, limiter=None) -> dict:
    """Create auth users routes"""
    router = APIRouter()

    @router.post("/init-default-data")
    async def api_init_default_data(admin: dict = Depends(get_tenant_admin)):
        """Initialize default data for existing tenant"""
        tenant_id = admin.get("tenant_id")
        if not tenant_id:
            raise HTTPException(status_code=403, detail="هذا المسار مخصص لحسابات المتاجر فقط")
        tenant_db = get_tenant_db(tenant_id)
        await init_default_data(tenant_db)
        return {"message": "تم تهيئة البيانات الافتراضية بنجاح", "status": "success"}

    # ============ AUTH ROUTES ============

    # Brute-force protection state (p45: restored — accidentally removed by p11 dead-code dedup)
    # p53b: shared across the 4 uvicorn workers via Redis (in-memory fallback).
    _login_attempts = {}  # {email: {"count": int, "locked_until": str}} — fallback only
    MAX_LOGIN_ATTEMPTS = 5
    LOCKOUT_MINUTES = 15

    _bf_redis = None
    try:
        import redis as _redis_mod
        _bf_redis = _redis_mod.from_url(
            os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
            decode_responses=True, socket_connect_timeout=2,
        )
        _bf_redis.ping()
    except Exception:  # noqa: BLE001
        _bf_redis = None

    def _bf_keys(email: str):
        e = (email or "").strip().lower()
        return f"bf_cnt:{e}", f"bf_lock:{e}"

    def _bf_locked_minutes(email: str) -> int:
        """Minutes left on the lockout (0 = not locked)."""
        if _bf_redis:
            try:
                ttl = _bf_redis.ttl(_bf_keys(email)[1])
                return (ttl + 59) // 60 if ttl and ttl > 0 else 0
            except Exception:  # noqa: BLE001
                pass
        e = (email or "").strip().lower()
        info = _login_attempts.get(e)
        if info and info.get("locked_until"):
            locked = datetime.fromisoformat(info["locked_until"])
            if datetime.now(timezone.utc) < locked:
                return int((locked - datetime.now(timezone.utc)).total_seconds() / 60) + 1
            _login_attempts.pop(e, None)
        return 0

    def _check_brute_force(email: str) -> None:
        """Check if account is locked due to too many failed attempts"""
        remaining = _bf_locked_minutes(email)
        if remaining:
            raise HTTPException(status_code=429, detail=f"الحساب مقفل. حاول بعد {remaining} دقيقة")

    async def _persist_login_attempt(email: str, success: bool, request=None) -> None:
        """p514-003: persist every login attempt — GET /api/security/login-attempts
        (and the security stats counters) read main_db.login_attempts, but no
        writer existed, so the dashboard was permanently empty."""
        try:
            await main_db.login_attempts.insert_one({
                "id": str(uuid.uuid4()),
                "email": (email or "").strip().lower(),
                "success": bool(success),
                "ip": (request.client.host if request and request.client else ""),
                "user_agent": (request.headers.get("user-agent", "")[:200] if request else ""),
                "created_at": datetime.now(timezone.utc).isoformat(),
            })
        except Exception:  # noqa: BLE001 — telemetry must never break login
            pass

    async def _record_failed_login(email: str, request=None) -> None:
        await _persist_login_attempt(email, False, request)
        if _bf_redis:
            try:
                cnt_key, lock_key = _bf_keys(email)
                count = _bf_redis.incr(cnt_key)
                _bf_redis.expire(cnt_key, 30 * 60)
                if count >= MAX_LOGIN_ATTEMPTS:
                    _bf_redis.set(lock_key, "1", ex=LOCKOUT_MINUTES * 60)
                    _bf_redis.delete(cnt_key)
                return
            except Exception:  # noqa: BLE001
                pass
        e = (email or "").strip().lower()
        info = _login_attempts.get(e, {"count": 0})
        info["count"] = info.get("count", 0) + 1
        if info["count"] >= MAX_LOGIN_ATTEMPTS:
            info["locked_until"] = (datetime.now(timezone.utc) + timedelta(minutes=LOCKOUT_MINUTES)).isoformat()
        _login_attempts[e] = info

    async def _clear_failed_login(email: str, request=None, persist: bool = True) -> None:
        if persist:
            await _persist_login_attempt(email, True, request)
        if _bf_redis:
            try:
                _bf_redis.delete(*_bf_keys(email))
            except Exception:  # noqa: BLE001
                pass
        _login_attempts.pop((email or "").strip().lower(), None)

    def _bf_attempts_used(email: str) -> int:
        if _bf_redis:
            try:
                v = _bf_redis.get(_bf_keys(email)[0])
                return int(v) if v else 0
            except Exception:  # noqa: BLE001
                pass
        return _login_attempts.get((email or "").strip().lower(), {}).get("count", 0)

    # ── p53: pending-2FA gate ────────────────────────────────────────────────
    PENDING_2FA_TTL_MINUTES = 5
    RESET_CODE_TTL_MINUTES = 15

    def _mint_login_token(claims: dict) -> str:
        # p566: jti makes the session addressable by the security panel
        # (terminate = tombstone the jti).
        claims["jti"] = uuid.uuid4().hex
        return create_access_token(claims)

    async def _record_session_delivery(final_payload: dict, request=None) -> None:
        # p566: record only DELIVERED tokens — 2FA-gated payloads are stashed
        # server-side and recorded at login-verify when actually released.
        try:
            from utils.auth import record_login_session
            token = (final_payload or {}).get("access_token")
            if token:
                await record_login_session(token, request)
        except Exception:  # noqa: BLE001 — session mirroring must never break login
            pass

    async def _2fa_gate(user_record: dict, final_payload: dict, request=None) -> dict:
        """If the account has TOTP 2FA enabled, stash the minted login payload
        server-side (5 min TTL, single use) and ask the client for the
        authenticator code instead of returning the token directly."""
        now = datetime.now(timezone.utc)
        # p154: email OTP branch — 6-digit code sent to the account email
        if user_record.get("two_fa_email_enabled") and user_record.get("email"):
            import secrets as _sec2
            await main_db.pending_2fa_logins.delete_many({"expires_at": {"$lt": now.isoformat()}})
            _code = f"{_sec2.randbelow(1000000):06d}"
            pending_id = str(uuid.uuid4())
            await main_db.pending_2fa_logins.insert_one({
                "_id": pending_id,
                "email_code": _code,
                "uid": user_record.get("id"),
                "tid": user_record.get("_tid") or user_record.get("tenant_id"),
                "payload": final_payload,
                "attempts": 0,
                "created_at": now.isoformat(),
                "expires_at": (now + timedelta(minutes=10)).isoformat(),
            })
            try:
                from services.email_service import send_email as _send_2fa_email
                await _send_2fa_email(
                    user_record["email"],
                    "رمز الدخول — NT Commerce",
                    html=(
                        "<div dir='rtl' style='font-family:Arial,sans-serif;padding:24px;max-width:480px'>"
                        "<h2 style='color:#1e40af;margin:0 0 12px'>رمز التحقق لتسجيل الدخول</h2>"
                        "<p style='color:#334155'>محاولة دخول إلى حساب مالك المنصة. الرمز صالح 10 دقائق:</p>"
                        f"<div style='font-size:32px;letter-spacing:8px;font-weight:bold;text-align:center;"
                        f"background:#f1f5f9;border-radius:12px;padding:16px;margin:16px 0;direction:ltr'>{_code}</div>"
                        "<p style='color:#94a3b8;font-size:12px'>إن لم تطلب هذا الرمز تجاهل الرسالة وغيّر كلمة المرور فوراً.</p>"
                        "</div>"
                    ),
                )
            except Exception as _exc:
                import logging as _lg
                _lg.getLogger(__name__).error("2FA email send failed: %s", _exc)
            return {
                "requires_2fa": True,
                "pending_token": pending_id,
                "method": "email",
                "message": "أرسلنا رمز تحقق من 6 أرقام إلى بريدك الإلكتروني — صالح 10 دقائق",
            }
        secret = user_record.get("two_fa_secret")
        if not (user_record.get("two_fa_enabled") and secret):
            await _record_session_delivery(final_payload, request)
            return final_payload
        # lazy cleanup of expired pending logins (ISO strings compare lexically in UTC)
        await main_db.pending_2fa_logins.delete_many({"expires_at": {"$lt": now.isoformat()}})
        pending_id = str(uuid.uuid4())
        await main_db.pending_2fa_logins.insert_one({
            "_id": pending_id,
            "secret": secret,
            "uid": user_record.get("id"),
            "tid": user_record.get("_tid") or user_record.get("tenant_id"),
            "payload": final_payload,
            "attempts": 0,
            "created_at": now.isoformat(),
            "expires_at": (now + timedelta(minutes=PENDING_2FA_TTL_MINUTES)).isoformat(),
        })
        return {
            "requires_2fa": True,
            "pending_token": pending_id,
            "message": "أدخل رمز التحقق المكوّن من 6 أرقام من تطبيق المصادقة",
        }


    @router.post("/auth/unified-login")
    @limiter.limit("20/minute")
    async def unified_login(request: Request, credentials: UserLogin):
        """
        Unified login endpoint that auto-detects user type:
        1. Check if user is an admin/employee
        2. Check if user is an agent
        3. Check if user is a tenant
        """
        email = credentials.email
        password = credentials.password

        # Brute force protection
        _check_brute_force(email)

        # 1. Check Admin/Employee users first
        user = await db.users.find_one({"email": email_ci(email)}, {"_id": 0})
        if user:
            stored_password = user.get("hashed_password") or user.get("password")
            if stored_password and verify_password(password, stored_password):
                await _clear_failed_login(email, locals().get("request"))
                access_token = _mint_login_token({"sub": user["id"], "role": user["role"],
                                                  "pwv": user.get("password_version", 0)})
                return await _2fa_gate(user, {
                    "access_token": access_token,
                    "user_type": "admin",
                    "redirect_to": "/saas-admin",
                    "user": {
                        "id": user["id"],
                        "email": user["email"],
                        "name": user["name"],
                        "role": user["role"],
                        "permissions": user.get("permissions", {}),
                        "features": user.get("features")
                    }
                }, request)

        # 2. Check Agents
        agent = await db.saas_agents.find_one({"email": email_ci(email)}, {"_id": 0})
        if agent:
            stored_password = agent.get("password", "")
            try:
                if bcrypt.checkpw(password.encode('utf-8'), stored_password.encode('utf-8')):
                    if not agent.get("is_active", True):
                        raise HTTPException(status_code=403, detail="الحساب معطل")
                    await _clear_failed_login(email, locals().get("request"))

                    token_data = {
                        "sub": agent["id"],
                        "email": agent["email"],
                        "role": "agent",
                        "type": "agent",
                        "pwv": agent.get("password_version", 0)
                    }
                    access_token = _mint_login_token(token_data)
                    agent["two_fa_email_enabled"] = True  # p155: email OTP enforced for all agents
                    return await _2fa_gate(agent, {
                        "access_token": access_token,
                        "user_type": "agent",
                        "redirect_to": "/agent/dashboard",
                        "user": {
                            "id": agent["id"],
                            "email": agent["email"],
                            "name": agent["name"],
                            "company_name": agent.get("company_name", ""),
                            "current_balance": agent.get("current_balance", 0),
                            "credit_limit": agent.get("credit_limit", 0)
                        }
                    }, request)
            except HTTPException:
                # P584-007: the disabled-account 403 was swallowed by the
                # generic handler below — a disabled agent's CORRECT password
                # fell through to "401 بيانات الدخول غير صحيحة" AND was
                # recorded as a FAILED login (counter pollution; five correct
                # passwords locked the account). The tenant branch already
                # re-raises; mirror it.
                raise
            except Exception:
                pass

        # 2.5 Check tenant employees (main_db directory maps email → tenant)
        directory = await main_db.identity_registry.find_one({"email": email.strip().lower(), "kind": "employee"}, {"_id": 0})
        if not directory:
            directory = await main_db.tenant_user_directory.find_one({"email": email.strip().lower()}, {"_id": 0})  # legacy fallback
        if directory:
            tenant = await main_db.saas_tenants.find_one({"id": directory["tenant_id"]}, {"_id": 0})
            if tenant:
                if not tenant.get("is_active", True):
                    raise HTTPException(status_code=403, detail="حساب المتجر معطل")
                if tenant_access_expired(tenant):
                    raise HTTPException(status_code=403, detail="انتهت صلاحية اشتراك المتجر")
                tenant_db_conn = get_tenant_db(directory["tenant_id"])
                emp_user = await tenant_db_conn.users.find_one({"id": directory["user_id"]}, {"_id": 0})
                if emp_user:
                    stored = emp_user.get("hashed_password") or emp_user.get("password")
                    if stored and verify_password(password, stored):
                        if emp_user.get("is_active", True) is False:
                            raise HTTPException(status_code=403, detail="الحساب معطل")
                        await _clear_failed_login(email, locals().get("request"))
                        token_data = {
                            "sub": emp_user["id"],
                            "email": emp_user["email"],
                            "role": emp_user.get("role", "seller"),
                            "type": "tenant",
                            "tenant_id": directory["tenant_id"],
                            "pwv": emp_user.get("password_version", 0),
                        }
                        access_token = _mint_login_token(token_data)
                        # p513: employees receive the same plan ⊕ override features as
                        # the tenant owner (canon: get_effective_features); previously
                        # absent → opt-in UI gates stayed shut until a /me refresh.
                        _plan = await db.saas_plans.find_one({"id": tenant.get("plan_id")}, {"_id": 0})
                        from core.business_profiles import get_effective_features as _get_eff
                        from core.feature_catalog import resolve_limits_sync as _resolve_lim
                        _feats = await _get_eff(db, directory["tenant_id"])
                        _lims = _resolve_lim(_plan, tenant)
                        emp_user["_tid"] = directory["tenant_id"]  # p560: backup-code lookup
                        # p583: restaurant/pizzeria tenants — POS roles land on the
                        # restaurant POS, and business_type rides along so the
                        # frontend can simplify the sidebar.
                        _btype = (tenant.get("business_type") or "").lower()
                        _is_resto = _btype in ("restaurant", "pizzeria")
                        return await _2fa_gate(emp_user, {
                            "access_token": access_token,
                            "user_type": "tenant",
                            # p530-B2: POS-facing roles land directly on /pos
                            # p597: الطباخ يدخل مباشرة على شاشة المطبخ المعزولة
                            "redirect_to": (
                                "/kitchen" if emp_user.get("role") == "cook"
                                else (("/restaurant-pos" if _is_resto else "/pos")
                                      if emp_user.get("role") in ("seller", "cashier")
                                      else "/tenant/dashboard")
                            ),
                            "user": {
                                "id": emp_user["id"],
                                "email": emp_user["email"],
                                "name": emp_user.get("name", ""),
                                "role": emp_user.get("role", "seller"),
                                "company_name": tenant.get("company_name", ""),
                                "business_type": tenant.get("business_type", ""),
                                "permissions": emp_user.get("permissions", {}),
                                "is_employee": True,
                                "features": _feats,
                                "limits": _lims,
                            },
                        }, request)

        # 3. Check Tenants
        tenant = await db.saas_tenants.find_one({"email": email_ci(email)}, {"_id": 0})
        if tenant:
            stored_password = tenant.get("password", "")
            try:
                if bcrypt.checkpw(password.encode('utf-8'), stored_password.encode('utf-8')):
                    if not tenant.get("is_active", True):
                        raise HTTPException(status_code=403, detail="الحساب معطل")
                    # p156: block unverified subscribers (legacy tenants have no flag)
                    if tenant.get("email_verified") is False:
                        # p157: auto-send a fresh code when none is valid
                        from routes.saas.registration_routes import ensure_active_verification_code
                        _sent = await ensure_active_verification_code(tenant)
                        _msg = ("بريدك غير مؤكد — أرسلنا رمز تأكيد جديداً إلى بريدك، أدخله في صفحة /verify-email"
                                if _sent else
                                "بريدك غير مؤكد — أدخل الرمز المرسل إلى بريدك في صفحة /verify-email")
                        raise HTTPException(status_code=403, detail=_msg)
                    await _clear_failed_login(email, locals().get("request"))

                    # Check subscription/trial expiry (p570: trials expire too)
                    if tenant_access_expired(tenant):
                        raise HTTPException(status_code=403, detail="انتهت صلاحية الاشتراك")

                    # Check if this is the first login - create database if not initialized
                    tenant_id = tenant['id']
                    tenant_db_conn = get_tenant_db(tenant_id)
                    if not tenant.get("database_initialized", False):
                        logger.info(f"First login (unified) for tenant {tenant_id} - initializing database...")
                        # p60: try golden-template provisioning first (same as registration/saas paths)
                        try:
                            from services.tenant_template import copy_template_to_tenant
                            await copy_template_to_tenant(tenant_id)
                            tenant_db_conn = get_tenant_db(tenant_id)
                        except Exception as _tpl_err:
                            logger.warning(f"template copy failed on first login, legacy seeding: {_tpl_err}")
                            tenant_db_conn = await init_tenant_database(tenant_id)

                        # Create admin user in tenant's database
                        admin_user_id = str(uuid.uuid4())
                        admin_user = {
                            "id": admin_user_id,
                            "name": tenant["name"],
                            "email": tenant["email"],
                            "hashed_password": stored_password,
                            "role": "admin",
                            "permissions": {},
                            "created_at": datetime.now(timezone.utc).isoformat()
                        }
                        await tenant_db_conn.users.insert_one(admin_user)

                        # Initialize default data (customers, suppliers, families, products)
                        await init_default_data(tenant_db_conn)

                        # Mark database as initialized
                        await db.saas_tenants.update_one(
                            {"id": tenant_id},
                            {"$set": {
                                "database_initialized": True,
                                "first_login_at": datetime.now(timezone.utc).isoformat()
                            }}
                        )
                        logger.info(f"Database initialized successfully for tenant {tenant_id}")

                    # Look up the actual user record in the tenant DB to get the correct user_id
                    tenant_user_projection = {
                        "_id": 0, "id": 1, "role": 1, "name": 1, "email": 1,
                        "two_fa_enabled": 1, "two_fa_secret": 1, "two_fa_email_enabled": 1,
                        "password_version": 1,
                    }
                    tenant_user = await tenant_db_conn.users.find_one(
                        {"email": email}, tenant_user_projection
                    )
                    if not tenant_user:
                        # Fallback: find by role admin
                        tenant_user = await tenant_db_conn.users.find_one(
                            {"role": "admin"}, tenant_user_projection
                        )
                    # If still missing (db was initialized but admin user was never seeded),
                    # create one on-the-fly so tenant-scoped endpoints can locate the user.
                    if not tenant_user:
                        new_uid = str(uuid.uuid4())
                        await tenant_db_conn.users.insert_one({
                            "id": new_uid,
                            "name": tenant.get("name", email),
                            "email": email,
                            "hashed_password": stored_password,
                            "role": "admin",
                            "permissions": {},
                            "created_at": datetime.now(timezone.utc).isoformat(),
                        })
                        tenant_user = {"id": new_uid, "role": "admin", "name": tenant.get("name", "")}

                    # Use the tenant user's id as sub so get_current_user can find them
                    actual_user_id = tenant_user["id"]

                    token_data = {
                        "sub": actual_user_id,
                        "email": tenant["email"],
                        "role": "tenant_admin",
                        "type": "tenant",
                        "tenant_id": tenant["id"],
                        "pwv": tenant_user.get("password_version", 0),
                    }
                    access_token = _mint_login_token(token_data)

                    # Get plan info with features and limits
                    # p513: plan-less tenants keep their explicit overrides (canon:
                    # core.business_profiles.get_effective_features merges regardless of plan)
                    plan = await db.saas_plans.find_one({"id": tenant.get("plan_id")}, {"_id": 0})
                    from core.business_profiles import get_effective_features as _get_eff
                    from core.feature_catalog import resolve_limits_sync as _resolve_lim
                    features = await _get_eff(db, tenant["id"])
                    limits = _resolve_lim(plan, tenant)

                    # 2FA is enrolled on the tenant DB user, not on saas_tenants.
                    # Preserve legacy tenant-level flags only when the user has none.
                    gate_user = dict(tenant_user)
                    for flag in ("two_fa_enabled", "two_fa_secret", "two_fa_email_enabled"):
                        if flag not in gate_user and tenant.get(flag) is not None:
                            gate_user[flag] = tenant[flag]
                    gate_user["_tid"] = tenant["id"]  # p560: backup-code lookup
                    return await _2fa_gate(gate_user, {
                        "access_token": access_token,
                        "user_type": "tenant",
                        "redirect_to": "/tenant/dashboard",
                        "user": {
                            "id": tenant["id"],
                            "email": tenant["email"],
                            "name": tenant["name"],
                            "company_name": tenant.get("company_name", ""),
                            "business_type": tenant.get("business_type", ""),  # p583
                            "plan_name": plan.get("name_ar", "") if plan else "",
                            "is_trial": tenant.get("is_trial", False),
                            "subscription_ends_at": tenant.get("subscription_ends_at"),
                            "database_name": resolve_db_name(tenant["id"]),
                            "is_first_login": not tenant.get("database_initialized", False),
                            "features": features,
                            "limits": limits
                        }
                    }, request)
            except HTTPException:
                raise
            except Exception:
                pass

        # No user found
        await _record_failed_login(email, locals().get("request"))
        if _bf_locked_minutes(email):
            raise HTTPException(status_code=429, detail=f"تم قفل الحساب مؤقتاً لمدة {LOCKOUT_MINUTES} دقيقة بسبب تكرار محاولات الدخول الخاطئة")
        _remaining = MAX_LOGIN_ATTEMPTS - _bf_attempts_used(email)
        raise HTTPException(status_code=401, detail=f"بيانات الدخول غير صحيحة — تبقّى {_remaining} من المحاولات قبل قفل الحساب مؤقتاً")

    @router.post("/auth/2fa/login-verify")
    @limiter.limit("10/minute")
    async def login_verify_2fa(request: Request, body: TwoFALoginVerifyRequest):
        """p53: second step of login — validate the TOTP code against the
        pending login and release the stashed payload (single use)."""
        doc = await main_db.pending_2fa_logins.find_one({"_id": body.pending_token})
        if not doc:
            raise HTTPException(status_code=401, detail="انتهت صلاحية طلب التحقق — أعد تسجيل الدخول")
        if datetime.fromisoformat(doc["expires_at"]) < datetime.now(timezone.utc):
            await main_db.pending_2fa_logins.delete_one({"_id": body.pending_token})
            raise HTTPException(status_code=401, detail="انتهت صلاحية طلب التحقق — أعد تسجيل الدخول")
        code = (body.code or "").strip().replace(" ", "")
        if doc.get("email_code"):
            # p154: email OTP — constant-time compare, same attempts policy
            import secrets as _sec3
            _ok = _sec3.compare_digest(code, doc["email_code"])
        else:
            _secret = doc.get("secret")
            try:
                # p644: a corrupted legacy base32 secret raised binascii.Error
                # and 500'd the second step — fail closed as a bad code.
                _ok = bool(_secret) and pyotp.TOTP(_secret).verify(code, valid_window=1)
            except ValueError:
                _ok = False
        if not _ok and doc.get("uid"):
            # p560: backup codes shown at setup are real — sha256 at rest,
            # single-use via an atomic $pull claim on the user record.
            import hashlib as _hl
            _h = _hl.sha256(code.encode()).hexdigest()
            _ucoll = get_tenant_db(doc["tid"]).users if doc.get("tid") else main_db.users
            _res = await _ucoll.update_one(
                {"id": doc["uid"], "two_fa_backup_hashes": _h},
                {"$pull": {"two_fa_backup_hashes": _h}})
            _ok = _res.modified_count == 1
        if not _ok:
            # p560: atomic attempt accounting — concurrent wrong codes can't
            # overrun the 5-try cap (read-modify-write race before).
            inc = await main_db.pending_2fa_logins.find_one_and_update(
                {"_id": body.pending_token, "attempts": {"$lt": 5}},
                {"$inc": {"attempts": 1}},
                return_document=ReturnDocument.AFTER)
            if inc is None:
                await main_db.pending_2fa_logins.delete_one({"_id": body.pending_token})
                raise HTTPException(status_code=429, detail="محاولات كثيرة خاطئة — أعد تسجيل الدخول من جديد")
            remaining = 5 - inc.get("attempts", 1)
            raise HTTPException(status_code=401, detail=f"رمز التحقق غير صحيح — تبقّى {remaining} من المحاولات")
        # p560: atomic single-use claim — concurrent correct codes can't both win
        claimed = await main_db.pending_2fa_logins.find_one_and_delete({"_id": body.pending_token})
        if not claimed:
            raise HTTPException(status_code=401, detail="انتهت صلاحية طلب التحقق — أعد تسجيل الدخول")
        await _record_session_delivery(claimed["payload"], request)
        return claimed["payload"]

    @router.post("/auth/forgot-password")
    @limiter.limit("5/minute")
    async def forgot_password(request: Request, body: ForgotPasswordRequest):
        """p53: issue a 6-digit reset code (15 min TTL). The code is emailed
        when a real provider is configured; while email runs in mock mode the
        super admin relays it from /saas-admin/alerts. Response is generic to
        avoid account enumeration."""
        generic = {"message": "إذا كان البريد مسجلاً لدينا، فستصلك تعليمات إعادة تعيين كلمة المرور."}
        email = (body.email or "").strip().lower()
        if not email or "@" not in email:
            return generic

        account = None  # (kind, account_id, tenant_id)
        u = await db.users.find_one({"email": email_ci(email)}, {"_id": 0, "id": 1})
        if u:
            account = ("main_user", u["id"], None)
        if not account:
            t = await db.saas_tenants.find_one({"email": email_ci(email)}, {"_id": 0, "id": 1})
            if t:
                account = ("tenant_owner", t["id"], t["id"])
        if not account:
            a = await db.saas_agents.find_one({"email": email_ci(email)}, {"_id": 0, "id": 1})
            if a:
                account = ("agent", a["id"], None)
        if not account:
            d = await main_db.identity_registry.find_one({"email": email, "kind": "employee"}, {"_id": 0})
            if not d:
                d = await main_db.tenant_user_directory.find_one({"email": email}, {"_id": 0})
            if d:
                account = ("employee", d["user_id"], d["tenant_id"])
        if not account:
            return generic

        code = f"{secrets.randbelow(1000000):06d}"
        now = datetime.now(timezone.utc)
        await main_db.password_reset_requests.update_one(
            {"email": email},
            {"$set": {
                "email": email,
                # plaintext on purpose (15-min TTL): the super admin relays it
                # while the email provider is in mock mode.
                "code": code,
                "account_kind": account[0],
                "account_id": account[1],
                "tenant_id": account[2],
                "created_at": now.isoformat(),
                "expires_at": (now + timedelta(minutes=RESET_CODE_TTL_MINUTES)).isoformat(),
                "used": False,
                "attempts": 0,
                "delivered": False,
            }},
            upsert=True,
        )
        html = (
            "<div dir='rtl' style='font-family:Arial,sans-serif'>"
            "<h3>إعادة تعيين كلمة المرور — NT Commerce</h3>"
            f"<p>رمز إعادة التعيين الخاص بك: <b style='font-size:20px'>{code}</b></p>"
            "<p>الرمز صالح لمدة 15 دقيقة. إذا لم تطلب إعادة التعيين، تجاهل هذه الرسالة.</p>"
            "</div>"
        )
        try:
            from services.email_service import send_email as _send_mail
            delivered = await _send_mail(email, "إعادة تعيين كلمة المرور — NT Commerce", html=html)
            if delivered:
                await main_db.password_reset_requests.update_one({"email": email}, {"$set": {"delivered": True}})
        except Exception as exc:  # noqa: BLE001 — best effort, never leak
            # Provider exception messages can contain sensitive details; log only the type.
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
            logger.warning("forgot-password email send failed: %s", type(exc).__name__)
        return generic

    @router.post("/auth/reset-password")
    @limiter.limit("10/minute")
    async def reset_password(request: Request, body: ResetPasswordRequest):
        """p53: validate the code and set the new password in the right store."""
        email = (body.email or "").strip().lower()
        req = await main_db.password_reset_requests.find_one({"email": email})
        now = datetime.now(timezone.utc)
        if not req or req.get("used") or req.get("expires_at", "") < now.isoformat():
            raise HTTPException(status_code=400, detail="الرمز غير صالح أو منتهي الصلاحية — اطلب رمزاً جديداً")
        if (body.code or "").strip() != req.get("code"):
            # p560: atomic attempt accounting — concurrent wrong codes can't
            # overrun the 5-attempt cap (read-modify-write race before).
            inc = await main_db.password_reset_requests.find_one_and_update(
                {"email": email, "used": False, "attempts": {"$lt": 5}},
                {"$inc": {"attempts": 1}},
                return_document=ReturnDocument.AFTER)
            if inc is None:
                await main_db.password_reset_requests.update_one(
                    {"email": email}, {"$set": {"used": True}})
                raise HTTPException(status_code=429, detail="محاولات كثيرة خاطئة — اطلب رمزاً جديداً")
            remaining = 5 - inc.get("attempts", 1)
            raise HTTPException(status_code=400, detail=f"الرمز غير صحيح — تبقّى {remaining} من المحاولات")
        new_pw = body.new_password or ""
        if len(new_pw) < 6:
            raise HTTPException(status_code=400, detail="كلمة المرور يجب أن تكون 6 أحرف على الأقل")

        # p560: atomic single-use claim — a concurrent pair of correct-code
        # requests can no longer both pass the used=False check.
        claim = await main_db.password_reset_requests.find_one_and_update(
            {"email": email, "used": False, "code": (body.code or "").strip(),
             "expires_at": {"$gte": now.isoformat()}},
            {"$set": {"used": True, "used_at": now.isoformat()}, "$unset": {"code": ""}})
        if not claim:
            raise HTTPException(status_code=400, detail="الرمز غير صالح أو منتهي الصلاحية — اطلب رمزاً جديداً")

        new_hash = bcrypt.hashpw(new_pw.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
        kind = req.get("account_kind")
        # p560: every password write lands in BOTH fields (login prefers
        # hashed_password) and bumps password_version so live JWTs die.
        if kind == "main_user":
            await db.users.update_one({"id": req["account_id"]}, {
                "$set": {"hashed_password": new_hash, "password": new_hash},
                "$inc": {"password_version": 1}})
        elif kind == "tenant_owner":
            await db.saas_tenants.update_one({"id": req["account_id"]}, {
                "$set": {"password": new_hash}, "$inc": {"password_version": 1}})
            tenant_db_conn = get_tenant_db(req["tenant_id"])
            await tenant_db_conn.users.update_many({"email": email}, {
                "$set": {"hashed_password": new_hash, "password": new_hash},
                "$inc": {"password_version": 1}})
        elif kind == "agent":
            await db.saas_agents.update_one({"id": req["account_id"]}, {
                "$set": {"password": new_hash}, "$inc": {"password_version": 1}})
        elif kind == "employee":
            tenant_db_conn = get_tenant_db(req["tenant_id"])
            await tenant_db_conn.users.update_one({"id": req["account_id"]}, {
                "$set": {"hashed_password": new_hash, "password": new_hash},
                "$inc": {"password_version": 1}})
        else:
            raise HTTPException(status_code=400, detail="طلب غير صالح — اطلب رمزاً جديداً")

        await _clear_failed_login(email, persist=False)
        return {"message": "تم تغيير كلمة المرور بنجاح — يمكنك تسجيل الدخول الآن"}

    @router.get("/auth/password-reset-requests")
    async def list_password_reset_requests(admin: dict = Depends(get_admin_user)):
        """p53: super-admin visibility into pending reset requests (needed while
        the email provider is in mock mode and codes are relayed manually)."""
        # p514-001: get_admin_user also passes TENANT admins (role=admin inside
        # their own tenant DB) — they could read live reset codes for every
        # account platform-wide. Restrict to the super admin, as p53 intended.
        if admin.get("user_type") != "super_admin" and admin.get("role") != "super_admin":
            raise HTTPException(status_code=403, detail="Super admin access required")
        now_iso = datetime.now(timezone.utc).isoformat()
        items = []
        async for r in main_db.password_reset_requests.find({}, {"_id": 0}).sort("created_at", -1).limit(50):
            _exp = r.get("expires_at")  # p644: legacy docs may carry BSON datetime
            if hasattr(_exp, "isoformat"):
                _exp = _exp.isoformat()
            expired = str(_exp or "") < now_iso
            r["expired"] = expired
            if r.get("used") or expired:
                r.pop("code", None)
            items.append(r)
        provider = "mock"
        try:
            from services.email_service import get_active_provider
            provider = await get_active_provider()
        except Exception:  # noqa: BLE001
            pass
        return {"items": items, "email_provider": provider}

    # p584: the 2FA management endpoints looked up main_db.users (platform
    # users), db.users (the SAME handle — db is the main db here), and
    # main_db.tenants (a collection that does not exist — the real one is
    # saas_tenants). Tenant accounts were therefore never found: setup saved
    # nothing silently, verify/disable 404'd, status always said disabled.
    # The login 2FA gate reads the TENANT-DB user record (saas_tenants is only
    # a legacy fallback), so these endpoints must target the same record.
    async def _find_2fa_account(current_user: dict):
        """Return (record, collection) for the account the login 2FA gate reads."""
        u = await main_db.users.find_one({"id": current_user["id"]}, {"_id": 0})
        if u:
            return u, main_db.users
        tid = current_user.get("tenant_id")
        if tid:
            tdb = get_tenant_db(tid)
            tu = await tdb.users.find_one({"id": current_user["id"]}, {"_id": 0})
            if tu:
                return tu, tdb.users
        t = await main_db.saas_tenants.find_one({"id": current_user["id"]}, {"_id": 0})
        if t:
            return t, main_db.saas_tenants
        return None, None

    @router.post("/auth/2fa/setup")
    async def setup_2fa(current_user: dict = Depends(get_current_user)):
        """Generate 2FA secret and QR code for user"""
        secret = pyotp.random_base32()
        totp = pyotp.TOTP(secret)
        uri = totp.provisioning_uri(name=current_user.get("email", ""), issuer_name="NT Commerce")
        # Generate QR code as base64
        qr = qrcode.make(uri)
        buffer = io.BytesIO()
        qr.save(buffer, format="PNG")
        qr_base64 = base64.b64encode(buffer.getvalue()).decode()
        # p560: backup codes are hashed at rest and consumed at login-verify
        import hashlib as _hl2
        backup_codes = [pyotp.random_base32()[:8] for _ in range(6)]
        _hashes = [_hl2.sha256(c.encode()).hexdigest() for c in backup_codes]
        # p584: save on the record the login gate actually reads
        user, coll = await _find_2fa_account(current_user)
        if not user:
            raise HTTPException(status_code=404, detail="المستخدم غير موجود")
        await coll.update_one(
            {"id": current_user["id"]},
            {"$set": {"two_fa_secret_pending": secret,
                      "two_fa_backup_hashes_pending": _hashes}}
        )
        return {
            "secret": secret,
            "qr_code": f"data:image/png;base64,{qr_base64}",
            "uri": uri,
            "backup_codes": backup_codes,
        }

    @router.post("/auth/2fa/verify")
    async def verify_2fa(data: dict, current_user: dict = Depends(get_current_user)):
        """Verify and activate 2FA with a code"""
        code = data.get("code", "")
        # p584: same record the login gate reads
        user, user_coll = await _find_2fa_account(current_user)
        if not user:
            raise HTTPException(status_code=404, detail="المستخدم غير موجود")
        secret = user.get("two_fa_secret_pending") or user.get("two_fa_secret")
        if not secret:
            raise HTTPException(status_code=400, detail="قم بإعداد 2FA أولا")
        _lock = await tfa_locked_minutes(current_user["id"])
        if _lock:
            raise HTTPException(status_code=429, detail=f"محاولات كثيرة خاطئة — حاول بعد {_lock} دقيقة")
        try:
            _ok2fa = pyotp.TOTP(secret).verify(code)  # p644: corrupted legacy secret fails closed
        except ValueError:
            _ok2fa = False
        if _ok2fa:
            await tfa_clear(current_user["id"])
            await user_coll.update_one(
                {"id": current_user["id"]},
                {"$set": {"two_fa_secret": secret, "two_fa_enabled": True,
                          "two_fa_backup_hashes": user.get("two_fa_backup_hashes_pending") or []},
                 "$unset": {"two_fa_secret_pending": "", "two_fa_backup_hashes_pending": ""}}
            )
            return {"message": "تم تفعيل المصادقة الثنائية بنجاح", "enabled": True}
        if await tfa_register_failure(current_user["id"]):
            raise HTTPException(status_code=429, detail="محاولات كثيرة خاطئة — حاول لاحقاً")
        raise HTTPException(status_code=400, detail="الرمز غير صحيح")

    @router.post("/auth/2fa/disable")
    async def disable_2fa(data: dict, current_user: dict = Depends(get_current_user)):
        """Disable 2FA"""
        code = data.get("code", "")
        user, user_coll = await _find_2fa_account(current_user)  # p584
        if not user or not user.get("two_fa_secret"):
            raise HTTPException(status_code=400, detail="2FA غير مفعل")
        _lock = await tfa_locked_minutes(current_user["id"])
        if _lock:
            raise HTTPException(status_code=429, detail=f"محاولات كثيرة خاطئة — حاول بعد {_lock} دقيقة")
        try:
            _ok2fa = pyotp.TOTP(user["two_fa_secret"]).verify(code)  # p644: fail closed
        except ValueError:
            _ok2fa = False
        if _ok2fa:
            await tfa_clear(current_user["id"])
            await user_coll.update_one(
                {"id": current_user["id"]},
                {"$set": {"two_fa_enabled": False},
                 "$unset": {"two_fa_secret": "", "two_fa_secret_pending": "",
                            "two_fa_backup_hashes": "", "two_fa_backup_hashes_pending": ""}}
            )
            return {"message": "تم إلغاء تفعيل المصادقة الثنائية", "enabled": False}
        if await tfa_register_failure(current_user["id"]):
            raise HTTPException(status_code=429, detail="محاولات كثيرة خاطئة — حاول لاحقاً")
        raise HTTPException(status_code=400, detail="الرمز غير صحيح")

    @router.get("/auth/2fa/status")
    async def get_2fa_status(current_user: dict = Depends(get_current_user)):
        """Check if 2FA is enabled for current user"""
        user, _coll = await _find_2fa_account(current_user)  # p584
        return {"enabled": bool(user.get("two_fa_enabled")) if user else False}

    # ============ USER MANAGEMENT ============

    @router.get("/users", response_model=List[UserResponse])
    async def get_all_users(admin: dict = Depends(get_admin_user)):
        # Hide super_admin users from everyone except super_admin itself
        query = {"role": {"$ne": "super_admin"}, "user_type": {"$ne": "super_admin"}}
        if admin.get("role") == "super_admin" or admin.get("user_type") == "super_admin":
            query = {}
        users = await db.users.find(query, {"_id": 0, "password": 0}).to_list(5000)  # p644: cap x5 (p643-014 family)
        # Legacy accounts may only have full_name; normalize the response
        # without rewriting or reactivating any existing account.
        # p644: one legacy-poisoned doc (role=None, non-dict permissions...)
        # failed UserResponse validation and blinded the WHOLE list (P636-002
        # class) — skip the broken row, keep serving the sound ones.
        out = []
        skipped = 0
        for u in users:
            try:
                out.append(UserResponse(**{**u, "name": u.get("name") or u.get("full_name") or ""}))
            except Exception:  # noqa: BLE001
                skipped += 1
        if skipped:
            logger.warning("/users: skipped %d legacy-poisoned user docs", skipped)
        return out

    class UserCreateLocal(BaseModel):
        name: str
        email: str
        password: str
        role: str = "user"

    @router.post("/users", response_model=UserResponse)
    async def create_user(user_data: UserCreateLocal, admin: dict = Depends(get_admin_user)):
        """Create a new user (admin only)"""
        if admin.get("tenant_id") and admin.get("user_type") != "super_admin":
            from utils.plan_limits import enforce_plan_limit as _enforce_lim
            await _enforce_lim(admin.get("tenant_id"), "max_users", "users", "المستخدمين")
        # SECURITY: Prevent creating super_admin or saas_admin roles
        forbidden_roles = ["super_admin", "saas_admin", "superadmin"]
        if user_data.role and user_data.role.lower() in [r.lower() for r in forbidden_roles]:
            # Only super_admin can create super_admin users
            if admin.get("role") != "super_admin":
                raise HTTPException(
                    status_code=403, 
                    detail="لا يمكن إنشاء حساب بصلاحية سوبر أدمين - Creating super_admin accounts is not allowed"
                )

        # Check if email already exists (case-insensitive, stored normalized)
        norm_email = user_data.email.strip().lower()
        existing = await db.users.find_one({"email": email_ci(norm_email)})
        if existing:
            raise HTTPException(status_code=400, detail="البريد الإلكتروني مستخدم بالفعل")
        # p120: platform-wide uniqueness (owner/agent/employee/platform)
        from utils.identity import assert_email_globally_free, reserve_identity, remove_identity
        await assert_email_globally_free(norm_email)

        if len(user_data.password) < 4:
            raise HTTPException(status_code=400, detail="كلمة المرور يجب أن تكون 4 أحرف على الأقل")

        now = datetime.now(timezone.utc).isoformat()
        _pw_hash = hash_password(user_data.password)
        new_user = {
            "id": str(uuid.uuid4()),
            "name": user_data.name,
            "email": norm_email,
            "password": _pw_hash,
            "hashed_password": _pw_hash,  # p560: single source of truth, both fields
            "role": user_data.role,
            "tenant_id": admin.get("tenant_id"),
            "permissions": {},
            "created_at": now
        }

        await reserve_identity(norm_email, "employee", new_user["id"], tenant_id=admin.get("tenant_id"), name=user_data.name)
        try:
            await db.users.insert_one(new_user)
        except Exception:
            await remove_identity(user_id=new_user["id"])
            raise

        # Return without password
        del new_user["password"]
        return UserResponse(**new_user)

    @router.put("/users/{user_id}", response_model=UserResponse)
    async def update_user(user_id: str, updates: UserUpdate, admin: dict = Depends(get_admin_user)):
        user = await db.users.find_one({"id": user_id})
        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        # SECURITY: Prevent changing role to super_admin or saas_admin
        forbidden_roles = ["super_admin", "saas_admin", "superadmin"]
        if updates.role and updates.role.lower() in [r.lower() for r in forbidden_roles]:
            # Only super_admin can assign super_admin role
            if admin.get("role") != "super_admin":
                raise HTTPException(
                    status_code=403, 
                    detail="لا يمكن تعيين صلاحية سوبر أدمين - Cannot assign super_admin role"
                )

        # SECURITY: Prevent non-super_admin from modifying super_admin users
        if user.get("role") == "super_admin" and admin.get("role") != "super_admin":
            raise HTTPException(
                status_code=403, 
                detail="لا يمكن تعديل حساب سوبر أدمين - Cannot modify super_admin account"
            )

        update_data = {k: v for k, v in updates.model_dump().items() if v is not None}
        old_email = (user.get("email") or "").strip().lower()
        new_email = (updates.email or "").strip().lower() if updates.email is not None else None
        email_changed = bool(new_email and new_email != old_email)
        if updates.email is not None:
            if not new_email or "@" not in new_email:
                raise HTTPException(status_code=400, detail="البريد الإلكتروني غير صالح")
            update_data["email"] = new_email

        if update_data and not email_changed:
            await db.users.update_one({"id": user_id}, {"$set": update_data})
            if update_data.get("name"):
                await main_db.identity_registry.update_many(
                    {"user_id": user_id}, {"$set": {"name": update_data["name"]}})
        elif update_data:
            # Reserve the new global identity first, then atomically move the
            # user/directory/old identity. The old-email predicate makes
            # concurrent edits fail closed instead of leaving a stale identity.
            existing_email = await db.users.find_one({
                "id": {"$ne": user_id}, "email": email_ci(new_email)}, {"_id": 0, "id": 1})
            if existing_email:
                raise HTTPException(status_code=400, detail="البريد الإلكتروني مستخدم بالفعل")
            from pymongo.errors import DuplicateKeyError
            from utils.identity import assert_email_globally_free, reserve_identity
            await assert_email_globally_free(new_email, exclude_user_id=user_id)
            tenant_id = admin.get("tenant_id")
            kind = "employee" if tenant_id else "platform"
            identity_name = update_data.get("name") or user.get("name") or user.get("full_name") or ""
            claim_id = str(uuid.uuid4())
            claimed = await db.users.find_one_and_update(
                {"id": user_id, "email": email_ci(old_email)},
                {"$set": {"_email_change_claim": claim_id}})
            if not claimed:
                raise HTTPException(status_code=409, detail="تم تعديل الحساب بالفعل، أعد المحاولة")
            try:
                await reserve_identity(new_email, kind, user_id, tenant_id=tenant_id, name=identity_name)
            except Exception:
                await db.users.update_one(
                    {"id": user_id, "_email_change_claim": claim_id},
                    {"$unset": {"_email_change_claim": ""}})
                raise
            try:
                async with await main_db.client.start_session() as session:
                    async with session.start_transaction():
                        result = await db.users.update_one(
                            {"id": user_id, "email": email_ci(old_email),
                             "_email_change_claim": claim_id},
                            {"$set": update_data, "$unset": {"_email_change_claim": ""}}, session=session)
                        if result.matched_count != 1:
                            raise HTTPException(status_code=409, detail="تم تعديل الحساب بالفعل، أعد المحاولة")
                        await main_db.identity_registry.delete_one(
                            {"email": old_email, "user_id": user_id}, session=session)
                        await main_db.tenant_user_directory.update_one(
                            {"user_id": user_id, "email": old_email},
                            {"$set": {"email": new_email}}, session=session)
            except DuplicateKeyError:
                await main_db.identity_registry.delete_one({"email": new_email, "user_id": user_id})
                await db.users.update_one(
                    {"id": user_id, "_email_change_claim": claim_id},
                    {"$unset": {"_email_change_claim": ""}})
                raise HTTPException(status_code=400, detail="البريد الإلكتروني مستخدم بالفعل")
            except Exception:
                await main_db.identity_registry.delete_one({"email": new_email, "user_id": user_id})
                await db.users.update_one(
                    {"id": user_id, "_email_change_claim": claim_id},
                    {"$unset": {"_email_change_claim": ""}})
                raise

        updated = await db.users.find_one({"id": user_id}, {"_id": 0, "password": 0})
        return UserResponse(**{**updated, "name": updated.get("name") or updated.get("full_name") or ""})

    @router.delete("/users/{user_id}")
    async def delete_user(user_id: str, admin: dict = Depends(get_admin_user)):
        if admin["id"] == user_id:
            raise HTTPException(status_code=400, detail="Cannot delete your own account")
        # p560: mirror update_user's guard — a platform admin must not delete
        # super-admin accounts (the list endpoint hides them, but DELETE
        # trusted the caller).
        _target = await db.users.find_one({"id": user_id}, {"_id": 0, "role": 1})
        if (_target and _target.get("role") in ("super_admin", "saas_admin")
                and admin.get("role") != "super_admin"):
            raise HTTPException(status_code=403, detail="لا يمكن حذف حساب سوبر أدمين - Cannot delete super_admin account")
        result = await db.users.delete_one({"id": user_id})
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="User not found")
        from utils.identity import remove_identity
        await remove_identity(user_id=user_id)
        return {"message": "User deleted successfully"}

    @router.put("/users/{user_id}/password")
    async def update_user_password(user_id: str, password_data: PasswordUpdate, admin: dict = Depends(get_admin_user)):
        """Update user password (admin only)"""
        user = await db.users.find_one({"id": user_id})
        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        if len(password_data.new_password) < 4:
            raise HTTPException(status_code=400, detail="كلمة المرور يجب أن تكون 4 أحرف على الأقل")

        from utils.password_validator import validate_password
        pw_check = validate_password(password_data.new_password)
        if not pw_check["is_valid"]:
            raise HTTPException(status_code=400, detail={"message": "كلمة المرور ضعيفة", "errors": pw_check["errors"]})

        hashed = hash_password(password_data.new_password)
        # p560: write BOTH password fields (login prefers hashed_password —
        # writing only `password` left the old hash authoritative) and bump
        # password_version so the target's live JWTs die immediately.
        await db.users.update_one(
            {"id": user_id},
            {"$set": {"password": hashed, "hashed_password": hashed},
             "$inc": {"password_version": 1}})
        # If the target is the tenant owner's login identity, keep
        # saas_tenants (the unified-login credential store) in sync too.
        _tid = admin.get("tenant_id")
        if _tid and user.get("email"):
            await main_db.saas_tenants.update_one(
                {"id": _tid, "email": email_ci(user["email"])},
                {"$set": {"password": hashed}, "$inc": {"password_version": 1}})

        return {"message": "تم تحديث كلمة المرور بنجاح"}


    return router

