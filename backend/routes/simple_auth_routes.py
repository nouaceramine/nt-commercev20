from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPBearer
from pydantic import BaseModel, EmailStr
from middleware.rate_limiter import limiter
from services.auth_service import AuthService
import logging

logger = logging.getLogger(__name__)
security = HTTPBearer(auto_error=False)

class LoginRequest(BaseModel):
    email: EmailStr
    password: str

class RegisterRequest(BaseModel):
    email: EmailStr
    password: str
    name: str | None = None
    full_name: str | None = None
    role: str = "user"

def create_auth_routes(db, get_current_user, get_admin_user):
    auth_service = AuthService(db)
    router = APIRouter(prefix="/auth", tags=["Authentication"])

    @router.post("/login")
    @limiter.limit("10/minute")
    async def login(request: Request, body: LoginRequest):
        user = await auth_service.authenticate(body.email, body.password)
        if not user:
            raise HTTPException(status_code=401, detail="Invalid credentials")
        if user.get("is_active") is False or user.get("active") is False:
            raise HTTPException(status_code=403, detail="Account is deactivated")
        token = auth_service.create_access_token({"sub": user["id"], "email": user["email"],
                                                   "role": user.get("role", "user"),
                                                   "pwv": user.get("password_version", 0)})  # p560
        return {"access_token": token, "token_type": "bearer", "user": {"id": user["id"], "email": user["email"], "full_name": user.get("full_name", ""), "role": user.get("role", "user"), "features": user.get("features")}}

    @router.post("/register")
    @limiter.limit("5/minute")
    async def register(request: Request, body: RegisterRequest, admin=Depends(get_admin_user)):
        """Admin-only compatibility alias for user creation; never logs in the new user."""
        full_name = (body.name or body.full_name or "").strip()
        if not full_name:
            raise HTTPException(status_code=400, detail="الاسم مطلوب")
        if len(body.password) < 4:
            raise HTTPException(status_code=400, detail="كلمة المرور يجب أن تكون 4 أحرف على الأقل")
        role = (body.role or "user").strip().lower()
        if role in {"super_admin", "saas_admin", "superadmin"} and admin.get("role") != "super_admin":
            raise HTTPException(status_code=403, detail="لا يمكن إنشاء حساب بصلاحية سوبر أدمين")

        norm_email = body.email.strip().lower()
        existing = await auth_service.get_user_by_email(norm_email)
        if existing:
            raise HTTPException(status_code=400, detail="البريد الإلكتروني مستخدم بالفعل")

        import uuid
        from utils.identity import assert_email_globally_free, remove_identity, reserve_identity
        await assert_email_globally_free(norm_email)
        user_id = str(uuid.uuid4())
        tenant_id = admin.get("tenant_id")
        kind = "employee" if tenant_id else "platform"
        await reserve_identity(norm_email, kind, user_id, tenant_id=tenant_id, name=full_name)
        try:
            user = await auth_service.create_user(
                norm_email, body.password, full_name, role=role, user_id=user_id,
            )
        except Exception:
            await remove_identity(user_id=user_id)
            raise
        return {"user": {
            "id": user["id"], "email": user["email"], "name": full_name,
            "full_name": full_name, "role": user.get("role", "user"),
            "tenant_id": tenant_id, "features": user.get("features"),
        }}

    @router.get("/me")
    async def me(user=Depends(get_current_user)):
        # Return the FULL session shape — the previous thin dict dropped
        # tenant_id/features/limits, so feature-gated pages disappeared
        # after a page refresh (AuthContext restores from /auth/me).
        out = {
            "id": user["id"],
            "email": user["email"],
            "full_name": user.get("full_name") or user.get("name", ""),
            "name": user.get("name") or user.get("full_name", ""),
            "role": user.get("role", "user"),
            "user_type": user.get("user_type"),
            "tenant_id": user.get("tenant_id"),
            "company_name": user.get("company_name"),
            "permissions": user.get("permissions") or {},
            "features": user.get("features"),
            "limits": user.get("limits"),
        }
        # Tenant users authenticated via utils/auth.get_current_user arrive
        # WITHOUT plan features (that variant doesn't inject them). Enrich
        # from the tenant's plan so feature-gated UI works on session restore.
        if out["tenant_id"] and not out["features"]:
            from config.database import main_db as _mdb
            tenant = await _mdb.saas_tenants.find_one({"id": out["tenant_id"]}, {"_id": 0, "password": 0})
            if tenant:
                # p513: merge plan ⊕ overrides even without a plan (canon:
                # core.business_profiles.get_effective_features) — the previous
                # `if plan:` gate silently dropped explicit overrides.
                plan = await _mdb.saas_plans.find_one({"id": tenant.get("plan_id")}, {"_id": 0}) or {}
                feats = {**(plan.get("features") or {}), **(tenant.get("features_override") or {})}
                feats.setdefault("ecommerce_hub", False)
                out["features"] = feats
                lims = {**(plan.get("limits") or {}), **(tenant.get("limits_override") or {})}
                if lims:
                    out["limits"] = lims
                out["company_name"] = out["company_name"] or tenant.get("company_name")
        # p56: surface subscription/trial state so the expiry banner survives
        # session restore (AuthContext rebuilds the user from /auth/me).
        if out["tenant_id"]:
            from config.database import main_db as _mdb2
            _t = await _mdb2.saas_tenants.find_one({"id": out["tenant_id"]}, {"_id": 0, "is_trial": 1, "subscription_ends_at": 1, "business_type": 1})
            if _t:
                out["is_trial"] = _t.get("is_trial", False)
                out["subscription_ends_at"] = _t.get("subscription_ends_at")
                out["business_type"] = _t.get("business_type", "")  # p583: sidebar simplification / resto POS routing
        return out

    return router
