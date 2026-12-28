"""
NT Commerce 12.0 - Legendary Build
Main application entry point with modular architecture
"""
from fastapi import FastAPI, APIRouter, HTTPException, Depends, Request, Query
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.staticfiles import StaticFiles
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
import os
import logging
import math
from importlib.util import find_spec

logger = logging.getLogger(__name__)
from pathlib import Path
import uuid
from datetime import datetime, timezone, timedelta
import jwt
import bcrypt
import asyncio
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

# Load environment variables from .env file
load_dotenv()

# Try to import resend
try:
    import resend
    RESEND_AVAILABLE = True
except ImportError:
    RESEND_AVAILABLE = False

# SendGrid is optional; detect availability without importing unused client classes.
SENDGRID_AVAILABLE = (
    find_spec("sendgrid") is not None
    and find_spec("sendgrid.helpers.mail") is not None
)

# Stripe is implemented with the official SDK in routes.stripe_routes.

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

# Initialize resend if available
if RESEND_AVAILABLE:
    resend.api_key = os.environ.get('RESEND_API_KEY', '')

# MongoDB connection — canonical definitions live in config/database.py.
from config.database import (
    client,
    main_db,
    db,
    get_tenant_db,
    init_tenant_database,
)

# JWT Settings
from utils.jwt_config import SECRET_KEY, ALGORITHM
from utils.auth import (ensure_active_account, ensure_active_impersonation,
                        ensure_token_not_revoked, ensure_token_pwv,
                        expired_subscription_allowed)
ACCESS_TOKEN_EXPIRE_HOURS = 24

# Currency
CURRENCY = "دج"  # Algerian Dinar

# Create the main app
from contextlib import asynccontextmanager as _asynccontextmanager

@_asynccontextmanager
async def _app_lifespan(_app: FastAPI):
    await _apm_flush_task()
    await startup_event()
    yield
    await shutdown_db_client()

app = FastAPI(title="NT API", lifespan=_app_lifespan)

# Request Context Middleware
from middleware.request_context import RequestContextMiddleware
app.add_middleware(RequestContextMiddleware)

# p341: per-tenant feature-gate enforcement (registry-based, fail-closed)
from middleware.feature_gate import FeatureGateMiddleware
app.add_middleware(FeatureGateMiddleware)

# p135: APM-lite middleware
from middleware.apm import APMMiddleware
app.add_middleware(APMMiddleware)
# CORS Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://nt-commerce.net", "https://www.nt-commerce.net", "http://168.231.81.154", "http://168.231.81.154:8001"],
    allow_origin_regex=r"^https://([a-zA-Z0-9-]+\.)*nt-commerce\.net$",  # audit P0: restrict credentials CORS to platform domain
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Structured logging
from utils.logging_setup import setup_logging
setup_logging(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    force_json=(os.environ.get("LOG_FORMAT", "text").lower() == "json"),
)

# Rate limiter
from middleware.rate_limit import limiter
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# p135: APM stats router
from middleware.apm import create_apm_router, flush_apm
try:
    from routes.saas.helpers import get_super_admin as _apm_admin
    app.include_router(create_apm_router(main_db, _apm_admin), prefix="/api")
except Exception as _apm_exc:
    logger.warning(f"APM router not registered: {_apm_exc}")

async def _apm_flush_task():
    import asyncio
    asyncio.create_task(flush_apm(main_db))

# Error handlers
from utils.errors import AppException, app_exception_handler, general_exception_handler
app.add_exception_handler(AppException, app_exception_handler)
app.add_exception_handler(Exception, general_exception_handler)

# Pydantic ValidationError raised manually inside routes (XCreate(**dict) pattern)
# must become 422 with the Arabic validator messages — not a masked 500.
from fastapi.responses import JSONResponse as _JSONResponse
from pydantic import ValidationError as _PydanticValidationError

@app.exception_handler(_PydanticValidationError)
async def pydantic_validation_exception_handler(request, exc):
    details = []
    for e in exc.errors():
        msg = e.get('msg', '')
        if msg.startswith('Value error, '):
            msg = msg[len('Value error, '):]
        loc = '.'.join(str(x) for x in e.get('loc', []) if x is not None)
        details.append({'field': loc, 'message': msg})
    return _JSONResponse(status_code=422, content={'detail': details})

# Create a router with the /api prefix
api_router = APIRouter(prefix="/api")

security = HTTPBearer()
logger = logging.getLogger(__name__)

UPLOAD_DIR = ROOT_DIR / "static" / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

# ============ IMPORT ROBOT & SERVICES ============
from robots.robot_manager import RobotManager
from services.notification_service import NotificationService
from services.sms_service import SMSService
from services.email_service import EmailService
from core.diagnostics import set_robot_manager as _set_robot_manager_in_diagnostics
from core.feature_flags import (
    PLATFORM_FEATURES, CATEGORY_LABELS,
    set_feature_flag_manager, get_feature_flag_manager,
)

# ============ IMPORT REFACTORED ROUTES ============
from routes.saas_routes import get_super_admin
from routes.auth_routes import router as auth_router
from routes.audit_routes import router as audit_router
from utils.permissions import create_cashier_block
from utils.money import FINITE_BAND, sanitize_finite_tree  # p633

# ============ IMPORT MODELS FROM MODULES ============
from models.schemas import (
    UserCreate, UserLogin, UserUpdate, PasswordUpdate, UserResponse,
    TokenResponse,
    PriceHistoryResponse,
    ApiKeyCreate, ApiKeyResponse,
    RechargeCreate, RechargeResponse,
    OCRResponse,
    DEFAULT_PERMISSIONS, RECHARGE_CONFIG,
)

# ============ INITIALIZE SERVICES & ROBOT MANAGER ============
notification_service = NotificationService(main_db)
sms_service = SMSService(main_db)
email_service = EmailService()
robot_manager = RobotManager(main_db, client, notification_service, sms_service, email_service)
_set_robot_manager_in_diagnostics(robot_manager)

# ============ IMPORT EXTRA MODELS ============
from models.extra_schemas import (
    ImageOCRRequest,
)

from utils.enhanced_indexes import create_all_enhanced_indexes

# ============ HELPER FUNCTIONS ============

def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')

def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode('utf-8'), hashed.encode('utf-8'))
    except Exception:
        return False

def create_access_token(data: dict) -> str:
    to_encode = data.copy()
    to_encode.setdefault("jti", uuid.uuid4().hex)
    expire = datetime.now(timezone.utc) + timedelta(hours=ACCESS_TOKEN_EXPIRE_HOURS)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)

async def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security), request: Request = None) -> dict:
    try:
        payload = jwt.decode(credentials.credentials, SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("type") == "kitchen_agent":
            raise HTTPException(status_code=403, detail="Agent token restricted to printer endpoints")
        await ensure_active_impersonation(payload)
        await ensure_token_not_revoked(payload)
        allow_expired = expired_subscription_allowed(request) or bool(payload.get('impersonation_session_id'))
        user_id = payload.get("sub")
        user_type = payload.get("type")
        role = payload.get("role")
        tenant_id = payload.get("tenant_id")

        try:
            from middleware.request_context import set_tenant_context
            set_tenant_context(tenant_id=tenant_id, user_id=user_id)
        except Exception:
            pass

        # CRITICAL multi-tenancy: route the modular routers' `db` proxy to the
        # tenant database. The logging context above only tags logs — without
        # this, every auto-registered route ran tenant requests against
        # main_db (cross-tenant data leak, e.g. /store/settings).
        if tenant_id:
            # aliased import: the name `set_tenant_context` is shadowed above
            # by middleware.request_context's logging-only variant
            from config.database import set_tenant_context as _set_db_tenant_ctx
            _set_db_tenant_ctx(get_tenant_db(tenant_id))

        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")

        if user_type == "tenant" and tenant_id:
            tenant_db = get_tenant_db(tenant_id)
            user = await tenant_db.users.find_one({"id": user_id}, {"_id": 0, "password": 0, "hashed_password": 0})
            tenant = await main_db.saas_tenants.find_one({"id": tenant_id}, {"_id": 0, "password": 0})
            if not tenant:
                raise HTTPException(status_code=401, detail="Tenant not found")
            ensure_active_account({"id": tenant_id}, tenant, allow_expired=allow_expired)

            if user is None:
                # p293 security: البديل لرموز قديمة sub==tenant_id فقط — كان أي sub
                # غير معروف مع tenant_id صحيح يتحول لمدير المستأجر (تصعيد صلاحيات)
                if tenant and user_id == tenant_id:
                    user = {
                        "id": tenant["id"],
                        "email": tenant["email"],
                        "name": tenant["name"],
                        "role": "admin",
                        "tenant_id": tenant_id,
                        "user_type": "tenant",
                        "company_name": tenant.get("company_name", ""),
                        "created_at": tenant.get("created_at", datetime.now(timezone.utc).isoformat()),
                    }
                    ensure_token_pwv(payload, tenant)
                else:
                    raise HTTPException(status_code=401, detail="User not found")
            else:
                user["tenant_id"] = tenant_id
                user["user_type"] = "tenant"
                if not user.get("created_at"):
                    user["created_at"] = datetime.now(timezone.utc).isoformat()
                ensure_token_pwv(payload, user)

            if tenant:
                plan = await main_db.saas_plans.find_one({"id": tenant.get("plan_id")}, {"_id": 0})
                # p676: canonical resolver (live profile + manual overrides + mapped plan when enforced)
                try:
                    from core.business_profiles import get_effective_features as _get_eff
                    from core.feature_catalog import resolve_limits_sync as _resolve_lim
                    user["features"] = await _get_eff(main_db, tenant_id)
                    user["limits"] = _resolve_lim(plan, tenant)
                except Exception as _fe:
                    user["features"] = {**((plan or {}).get("features", {})), **(tenant.get("features_override") or {})}
                user["company_name"] = tenant.get("company_name", "")
            return ensure_active_account(user, tenant, allow_expired=allow_expired)

        if user_type == "agent" or role == "agent":
            agent = await main_db.saas_agents.find_one(
                {"id": user_id}, {"_id": 0, "password": 0, "hashed_password": 0}
            )
            if not agent:
                raise HTTPException(status_code=401, detail="Agent not found")
            agent["user_type"] = "agent"
            agent["role"] = "agent"
            ensure_token_pwv(payload, agent)
            return ensure_active_account(agent)

        user = await main_db.users.find_one(
            {"id": user_id}, {"_id": 0, "password": 0, "hashed_password": 0}
        )
        if user is None:
            user = await main_db.super_admins.find_one(
                {"id": user_id}, {"_id": 0, "password": 0, "hashed_password": 0}
            )
        if user is None:
            raise HTTPException(status_code=401, detail="User not found")
        user["user_type"] = user_type or "admin"
        ensure_token_pwv(payload, user)
        tenant = None
        if tenant_id:
            tenant = await main_db.saas_tenants.find_one({"id": tenant_id}, {"_id": 0, "password": 0})
            if not tenant:
                raise HTTPException(status_code=401, detail="Tenant not found")
            user["tenant_id"] = tenant_id
        return ensure_active_account(user, tenant, allow_expired=allow_expired)
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")

async def get_tenant_user(credentials: HTTPAuthorizationCredentials = Depends(security), request: Request = None) -> dict:
    try:
        payload = jwt.decode(credentials.credentials, SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("type") == "kitchen_agent":
            raise HTTPException(status_code=403, detail="Agent token restricted to printer endpoints")
        await ensure_active_impersonation(payload)
        await ensure_token_not_revoked(payload)
        allow_expired = expired_subscription_allowed(request) or bool(payload.get('impersonation_session_id'))
        user_id = payload.get("sub")
        user_type = payload.get("type")
        tenant_id = payload.get("tenant_id")
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        if user_type == "tenant" and tenant_id:
            tenant_db = get_tenant_db(tenant_id)
        else:
            tenant_db = main_db
            tenant_id = None
        user = await tenant_db.users.find_one({"id": user_id}, {"_id": 0, "password": 0, "hashed_password": 0})
        tenant = None
        if tenant_id:
            tenant = await main_db.saas_tenants.find_one({"id": tenant_id}, {"_id": 0, "password": 0})
            if not tenant:
                raise HTTPException(status_code=401, detail="Tenant not found")
            ensure_active_account({"id": tenant_id}, tenant, allow_expired=allow_expired)
        if user is None and tenant_id:
            if tenant and user_id == tenant_id:
                user = {"id": tenant["id"], "email": tenant["email"], "name": tenant["name"], "role": "admin"}
        if user is None:
            user = await main_db.users.find_one({"id": user_id}, {"_id": 0, "password": 0, "hashed_password": 0})
        if user is None:
            raise HTTPException(status_code=401, detail="User not found")
        # p560: revoke pre-change tokens; the synthesized owner fallback
        # (user_id == tenant_id) is checked against the tenant record.
        if "password_version" in user:
            ensure_token_pwv(payload, user)
        elif tenant:
            ensure_token_pwv(payload, tenant)
        ensure_active_account(user, tenant, allow_expired=allow_expired)
        return {"user": user, "db": tenant_db, "tenant_id": tenant_id}
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")

async def get_admin_user(current_user: dict = Depends(get_current_user)) -> dict:
    if current_user.get("role") not in ["admin", "super_admin"]:
        raise HTTPException(status_code=403, detail="Admin access required")
    if not current_user.get("id"):
        raise HTTPException(status_code=403, detail="Invalid admin identity")
    if current_user.get("is_active") is False:
        raise HTTPException(status_code=403, detail="Account is deactivated")
    return current_user

async def get_tenant_admin(current_user: dict = Depends(get_current_user)) -> dict:
    ensure_active_account(current_user)
    # Platform-level admins (main_db users) act on the main DB
    if not current_user.get("tenant_id") and current_user.get("role") not in ["admin", "super_admin"]:
        raise HTTPException(status_code=403, detail="هذا الإجراء متاح فقط لمشتركي المنصة")
    if current_user.get("role") not in ["admin", "manager", "tenant_admin", "super_admin"]:
        raise HTTPException(status_code=403, detail="صلاحيات غير كافية")
    return current_user

async def require_tenant(current_user: dict = Depends(get_current_user)) -> dict:
    ensure_active_account(current_user)
    # Platform-level users (admin/cashier/agent in main_db) operate on the main DB
    if not current_user.get("tenant_id") and current_user.get("user_type") not in ("super_admin", "admin", "cashier", "agent"):
        raise HTTPException(status_code=403, detail="هذا الإجراء متاح فقط لمشتركي المنصة")
    return current_user

async def generate_invoice_number(prefix: str) -> str:
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    count = await db.counters.find_one_and_update(
        {"_id": f"{prefix}_{today}"},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=True
    )
    return f"{prefix}-{today}-{count['seq']:04d}"

async def init_cash_boxes() -> dict:
    boxes = [
        {"id": "cash", "name": "الصندوق النقدي", "name_fr": "Caisse", "type": "cash", "balance": 0},
        {"id": "bank", "name": "الحساب البنكي", "name_fr": "Compte bancaire", "type": "bank", "balance": 0},
        {"id": "wallet", "name": "المحفظة الإلكترونية", "name_fr": "Portefeuille électronique", "type": "wallet", "balance": 0},
        {"id": "safe", "name": "الخزنة", "name_fr": "Coffre-fort", "type": "safe", "balance": 0},
        {"id": "personal", "name": "المال الخاص", "name_fr": "Argent personnel", "type": "personal", "balance": 0},  # p68
        {"id": "ecom_store", "name": "محفظة المتجر الإلكتروني", "name_fr": "Boutique en ligne", "type": "ecom", "balance": 0}  # p86: COD money held by the courier until payout
    ]
    for box in boxes:
        existing = await db.cash_boxes.find_one({"id": box["id"]})
        if not existing:
            await db.cash_boxes.insert_one(box)
    return {"status": "initialized", "boxes": len(boxes)}

from utils.permissions import require_permission

@app.get("/")
async def root():
    return {
        "message": "NT Commerce API",
        "version": "16.0.0",
        "status": "operational",
        "environment": os.getenv("ENVIRONMENT", "production"),
    }

@app.get("/health")
async def health_check():
    try:
        await main_db.command("ping")
        db_status = "connected"
    except Exception:
        db_status = "disconnected"
    return {"status": "healthy", "database": db_status, "version": "16.0.0"}

async def startup_event():
    logger.info("NT Commerce 16.0 starting up...")
    from core.db_naming import drop_db_if_tenant_deleted
    try:
        await init_cash_boxes()
    except Exception as e:
        logger.warning("Cash box init: %s", e)

    try:
        # p47: create_all_enhanced_indexes(db) requires a db arg — the bare call
        # always raised TypeError (caught by the warning below) so these indexes
        # were never created. Loop main + all tenant DBs (data lives per-tenant),
        # mirroring the barcode-index pattern below; per-db guard so one failing
        # database never blocks the rest.
        from config.database import get_tenant_db as _get_tenant_db, main_db as _main_db
        _idx_dbs = [_main_db]
        async for _t in _main_db.saas_tenants.find({}, {"_id": 0, "id": 1}):
            if _t.get("id"):
                try:
                    _idx_dbs.append(_get_tenant_db(_t["id"]))
                except Exception:
                    pass
        _idx_ok = 0
        for _d in _idx_dbs:
            try:
                await create_all_enhanced_indexes(_d)
                _idx_ok += 1
            except Exception as _ie:
                logger.warning("Enhanced indexes on %s: %s", getattr(_d, "name", "?"), _ie)
            await drop_db_if_tenant_deleted(_main_db, client, _d.name)
        logger.info("Enhanced indexes created on %d/%d databases", _idx_ok, len(_idx_dbs))
    except Exception as e:
        logger.warning("Enhanced indexes: %s", e)

    # Unique barcode per tenant (partial: ignores empty/missing) — idempotent
    try:
        from config.database import get_tenant_db as _get_tenant_db, main_db as _main_db
        _dbs = [_main_db]
        async for t in _main_db.saas_tenants.find({}, {"_id": 0, "id": 1}):
            if t.get("id"):
                try:
                    _dbs.append(_get_tenant_db(t["id"]))
                except Exception:
                    pass
        for _d in _dbs:
            await _d.products.create_index(
                [("barcode", 1)],
                unique=True, name="barcode_unique_partial",
                partialFilterExpression={"barcode": {"$gt": ""}},
            )
        for _d in _dbs:
            # p193: one auto journal entry per (reference_id, source_tag) —
            # blocks duplicate entries under multi-worker consumption
            await _d.journal_entries.create_index(
                [("reference_id", 1), ("source_tag", 1)],
                unique=True, sparse=True, name="auto_entry_unique",
            )
            await drop_db_if_tenant_deleted(_main_db, client, _d.name)
        logger.info("Barcode unique partial indexes ensured on %d databases", len(_dbs))
    except Exception as e:
        logger.warning("Barcode index ensure: %s", e)

    # p494: one customer per phone per tenant (partial: empty phones ignored) —
    # the create-time duplicate check was check-then-insert, so two concurrent
    # creates with the same phone both succeeded. Idempotent; a tenant with
    # pre-existing duplicate phones only skips its own index (logged).
    try:
        from config.database import get_tenant_db as _get_tenant_db3, main_db as _main_db3
        _dbs3 = [_main_db3, client["template_tenant"]]
        async for t in _main_db3.saas_tenants.find({}, {"_id": 0, "id": 1}):
            if t.get("id"):
                try:
                    _dbs3.append(_get_tenant_db3(t["id"]))
                except Exception:
                    pass
        for _d in _dbs3:
            try:
                await _d.customers.create_index(
                    [("phone", 1)], name="uniq_phone_nonempty", unique=True,
                    partialFilterExpression={"phone": {"$type": "string", "$gt": ""}})
            except Exception as _pe:
                logger.warning("customers uniq_phone_nonempty on %s: %s", getattr(_d, "name", "?"), _pe)
            await drop_db_if_tenant_deleted(_main_db3, client, _d.name)
        logger.info("Customer phone unique partial indexes ensured on %d databases", len(_dbs3))
    except Exception as e:
        logger.warning("Customer phone index ensure: %s", e)

    # p257: unique entity codes per tenant DB (safety net behind the atomic
    # counters). Sparse: legacy docs without the field are ignored. Each index
    # is attempted independently — a pre-existing duplicate in one collection
    # (e.g. sales.code MP00001 on NT-0004) only skips that one index.
    try:
        from config.database import get_tenant_db as _get_tenant_db2, main_db as _main_db2
        _dbs2 = [client["template_tenant"]]
        async for t in _main_db2.saas_tenants.find({}, {"_id": 0, "id": 1}):
            if t.get("id"):
                try:
                    _dbs2.append(_get_tenant_db2(t["id"]))
                except Exception:
                    pass
        _CODE_INDEXES = [
            ("purchases", "code"), ("customers", "code"),
            ("products", "article_code"), ("products", "sku"),
            ("expenses", "code"), ("repair_tickets", "code"),
            ("suppliers", "code"), ("employees", "code"),
            ("warehouses", "code"), ("inventory_sessions", "code"),
            ("price_update_logs", "code"), ("daily_sessions", "code"),
            ("product_families", "code"), ("recharges", "code"),
            ("sales", "code"),  # p283: unique now — MP00001x2 test residue removed
        ]
        for _d in _dbs2:
            for _coll, _field in _CODE_INDEXES:
                try:
                    # p536: idempotent ensure. The previous drop-then-create ran
                    # unconditionally on EVERY boot in EACH of the 4 uvicorn
                    # workers — the workers raced (one worker's dropIndexes
                    # aborted another's in-flight build ⇒ "Index build failed"
                    # warnings on every restart, e.g. nt_rt_2326), and every
                    # drop opened a uniqueness-enforcement gap between drop and
                    # recreate. Now: read the current spec; skip entirely when
                    # it already matches (steady state = zero DDL, zero race);
                    # drop only on real spec drift, then create.
                    _name = f"p257_unique_{_field}"
                    _want_partial = {_field: {"$gt": ""}}
                    _existing = None
                    try:
                        async for _ix in _d[_coll].list_indexes():
                            if _ix.get("name") == _name:
                                _existing = _ix
                                break
                    except Exception:
                        _existing = None
                    if _existing is not None:
                        _same_spec = (
                            bool(_existing.get("unique"))
                            and list((_existing.get("key") or {}).keys()) == [_field]
                            and dict(_existing.get("partialFilterExpression") or {}) == _want_partial
                        )
                        if _same_spec:
                            continue  # steady state — no DDL at all
                        await _d[_coll].drop_index(_name)  # spec drift only
                    await _d[_coll].create_index(
                        [(_field, 1)], unique=True,
                        partialFilterExpression=_want_partial,
                        name=_name)
                except Exception as _ie:
                    logger.warning("p257 index %s.%s on %s: %s",
                                   _coll, _field, getattr(_d, "name", "?"), str(_ie)[:200])
            # p283: sales.code now unique (in _CODE_INDEXES); keep plain index only
            # if the unique build failed on this DB (e.g. legacy dup) so search stays fast.
            try:
                await _d.sales.create_index([("code", 1)], sparse=True, name="p257_sales_code")
            except Exception:
                pass
            # p504: offline-POS idempotency key — unique when present (new tenants
            # inherit it via the template DB copy in services/tenant_template.py)
            try:
                await _d.sales.create_index(
                    [("client_ref", 1)], unique=True,
                    partialFilterExpression={"client_ref": {"$type": "string"}},
                    name="p504_client_ref")
            except Exception:
                pass
            # p547: e-commerce money/stock race guards (P547-003/004/005).
            # Manual orders carry external_id "" — the partial filter keeps
            # them out; legacy duplicates only skip the DDL (code-level dedup
            # still applies), same doctrine as p257/p504.
            try:
                await _d.ecom_orders.create_index(
                    [("channel", 1), ("external_id", 1)], unique=True,
                    partialFilterExpression={"external_id": {"$type": "string", "$gt": ""}},
                    name="p547_ecom_channel_ext")
            except Exception:
                pass
            try:
                await _d.ecom_referral_rewards.create_index(
                    [("order_id", 1)], unique=True,
                    partialFilterExpression={"order_id": {"$type": "string"}},
                    name="p547_referral_order")
            except Exception:
                pass
            try:
                await _d.cash_boxes.create_index(
                    [("id", 1)], unique=True, name="p547_cashbox_id")
            except Exception:
                pass
            # p557: external-ingress replay guards. Partial filters keep legacy
            # blank external ids / closed conversations out; a legacy duplicate
            # in one DB only skips that DB's DDL while the writers still dedup.
            try:
                await _d.ecom_social_messages.create_index(
                    [("source_id", 1), ("external_message_id", 1)], unique=True,
                    partialFilterExpression={"external_message_id": {"$type": "string", "$gt": ""}},
                    name="p557_social_message_ext")
            except Exception:
                pass
            try:
                await _d.ecom_social_conversations.create_index(
                    [("source_id", 1), ("external_user_id", 1)], unique=True,
                    partialFilterExpression={"status": {"$in": ["open", "converted", "converting"]}},
                    name="p557_social_active_conv")
            except Exception:
                pass
            try:
                await _d.leads.create_index(
                    [("source", 1), ("lead_id", 1)], unique=True,
                    partialFilterExpression={"lead_id": {"$type": "string", "$gt": ""}},
                    name="p557_ad_lead_ext")
            except Exception:
                pass
            # p558: repair the pre-p196 non-sparse unique expense_number index —
            # template-copied DBs inherited it, so every SECOND unnumbered
            # expense (defective-goods loss, ecom/worker expense) died on
            # E11000 null. Spec drift only: drop + recreate sparse.
            try:
                _ex558 = None
                async for _ix in _d.expenses.list_indexes():
                    if _ix.get("name") == "expense_number_1":
                        _ex558 = _ix
                        break
                if _ex558 is not None and not _ex558.get("sparse"):
                    await _d.expenses.drop_index("expense_number_1")
                    await _d.expenses.create_index(
                        "expense_number", unique=True, sparse=True)
            except Exception:
                pass
            # p558: exactly one main warehouse per tenant — reconcile legacy
            # double-mains deterministically (keep the earliest), then a
            # partial unique index makes the create/update swap race-safe.
            try:
                _mains558 = await _d.warehouses.find(
                    {"is_main": True}, {"_id": 0, "id": 1, "created_at": 1}
                ).sort("created_at", 1).to_list(None)
                if len(_mains558) > 1:
                    await _d.warehouses.update_many(
                        {"is_main": True, "id": {"$ne": _mains558[0]["id"]}},
                        {"$set": {"is_main": False}})
                await _d.warehouses.create_index(
                    [("is_main", 1)], unique=True,
                    partialFilterExpression={"is_main": True},
                    name="p558_single_main_warehouse")
            except Exception:
                pass
            # p266: tenant wallets — atomic codes + no entity duplicates
            try:
                await _d.wallets.create_index(
                    [("code", 1)], unique=True,
                    partialFilterExpression={"code": {"$gt": ""}}, name="p266_wallet_code")
                await _d.wallets.create_index(
                    [("entity_type", 1), ("entity_id", 1)], unique=True, sparse=True,
                    name="p266_wallet_entity")
            except Exception:
                pass
            # p549: digital code inventory — one live copy per code. The
            # uploaders were check-then-insert; concurrent uploads duplicated a
            # live code and the same code could be sold twice. Unique indexes
            # close the race (writers tolerate DuplicateKeyError); a legacy
            # duplicate in one DB only skips that DB's DDL (p547 doctrine).
            try:
                await _d.idoom_codes.create_index(
                    [("code", 1)], unique=True, name="p549_idoom_code")
            except Exception:
                pass
            try:
                await _d.digital_codes.create_index(
                    [("product_id", 1), ("code_hash", 1)], unique=True,
                    partialFilterExpression={"is_used": False}, name="p549_digital_code")
            except Exception:
                pass
            # p260: invoice_number lookup indexes for global search prefix scans
            for _coll in ("sales", "purchases"):
                try:
                    await _d[_coll].create_index(
                        [("invoice_number", 1)], sparse=True,
                        name="p260_invoice_number")
                except Exception:
                    pass
            await drop_db_if_tenant_deleted(_main_db2, client, _d.name)
        logger.info("p257 unique code indexes ensured on %d tenant databases", len(_dbs2))
    except Exception as e:
        logger.warning("p257 index ensure: %s", e)

    # p190: actually START the bus — register handlers, bind Mongo, run consumer.
    # Previously `event_bus.start()` was called without await/args: a dead
    # coroutine, so no handler was ever registered and nothing was consumed.
    try:
        from services.event_bus import event_bus
        from services.event_consumers import register_handlers
        register_handlers(event_bus)
        await event_bus.start(main_db)
        asyncio.create_task(event_bus.consume_loop())
        logger.info("Event bus started with consumers")
    except Exception as e:
        logger.warning("Event bus start: %s", e)

    # p189: transactional outbox relay — drains main_db.outbox to the Redis bus
    try:
        from services.outbox import start_outbox_relay
        start_outbox_relay(main_db)
        logger.info("Outbox relay started")
    except Exception as e:
        logger.warning("Outbox relay start: %s", e)

    # Start background robots (restored — removed during the Sections refactor)
    try:
        robot_manager.initialize()
        asyncio.create_task(robot_manager.start_all())
        logger.info("Robots initialized and starting")
    except Exception as e:
        logger.warning("Robots start: %s", e)

    # p80: Yalidine periodic auto-sync (every 2h, all tenants with active integration)
    try:
        from config.database import get_tenant_db as _yal_get_tenant_db, main_db as _yal_main_db
        from services.ecom.yalidine_scheduler import start_yalidine_scheduler
        start_yalidine_scheduler(_yal_main_db, _yal_get_tenant_db)
    except Exception as e:
        logger.warning("Yalidine scheduler start: %s", e)

    # p84: Telegram daily summary (21:00 Africa/Algiers, per-tenant opt-in)
    try:
        from config.database import get_tenant_db as _tg_get_tenant_db, main_db as _tg_main_db
        from services.telegram_daily import start_telegram_daily
        start_telegram_daily(_tg_main_db, _tg_get_tenant_db)
    except Exception as e:
        logger.warning("Telegram daily scheduler start: %s", e)

    # M13c: CRM weekly/monthly matching reports (08:00 Algiers, per-tenant)
    try:
        from config.database import get_tenant_db as _crm_get_tenant_db, main_db as _crm_main_db
        from services.crm_reports import start_crm_reports_scheduler
        start_crm_reports_scheduler(_crm_main_db, _crm_get_tenant_db)
    except Exception as e:
        logger.warning("CRM reports scheduler start: %s", e)

    # p54: AutoHeal self-healing scanner (scheduled every 5 min)
    try:
        from services.autoheal_service import start_autoheal_scheduler, get_engine as _ah_engine
        start_autoheal_scheduler()
        # p513: the unique signature index must exist before any real-time emit
        # (the scheduler's first leader scan only runs after first_delay).
        await _ah_engine().ensure_indexes()
    except Exception as e:
        logger.warning("AutoHeal scheduler: %s", e)

    try:
        from services.module_watchdog import start_module_watchdog  # p343
        start_module_watchdog()
    except Exception as e:
        logger.warning("Module watchdog: %s", e)

    # p500-001: periodic orphan-identity reaper (every 6h) — frees owner
    # identities whose tenant was deleted outside the cascade path.
    try:
        from utils.identity import reap_orphan_identities

        async def _identity_reaper_loop():
            while True:
                try:
                    _reaped = await reap_orphan_identities(client)
                    if _reaped:
                        logger.info("identity reaper freed %d stale identities", _reaped)
                except Exception as _reap_err:
                    logger.warning("identity reaper: %s", _reap_err)
                await asyncio.sleep(6 * 3600)

        asyncio.create_task(_identity_reaper_loop())
        logger.info("Identity orphan reaper scheduled (every 6h)")
    except Exception as e:
        logger.warning("Identity reaper start: %s", e)

    try:
        from core.db_naming import load_all_db_names  # p347
        _n = await load_all_db_names(main_db)
        if _n:
            logger.info("Tenant DB names loaded: %s", _n)
    except Exception as e:
        logger.warning("db_naming loader: %s", e)

    try:
        from core.feature_flags import FeatureFlagManager
        from utils.super_admin_seed import ensure_super_admin
        await ensure_super_admin()
        ffm = FeatureFlagManager(main_db)
        # p49: removed vestigial `await ffm.ensure_defaults(...)` — the method no longer
        # exists on FeatureFlagManager (_load() self-seeds from PLATFORM_FEATURES), and
        # its AttributeError aborted this block so set_feature_flag_manager never ran.
        set_feature_flag_manager(ffm)
    except Exception as e:
        logger.warning("Feature flags: %s", e)

    # Seed default data (customers/products/suppliers/employees/plans) on first run
    try:
        # قيد فريد على المحافظ لمنع تكرار (entity_type, entity_id)
        try:
            await main_db.wallets.create_index(
                [("entity_type", 1), ("entity_id", 1)], unique=True, sparse=True
            )
            # p205: platform commission ledger — one row per mediated transaction
            await main_db.platform_commissions.create_index(
                [("reference_type", 1), ("reference_id", 1)],
                unique=True, sparse=True, name="platform_commission_unique",
            )
            # p224: AI usage metering + one invoice per tenant per month
            await main_db.usage_records.create_index(
                [("tenant_id", 1), ("month", 1)], name="usage_tenant_month",
            )
            await main_db.ai_invoices.create_index(
                [("tenant_id", 1), ("month", 1)],
                unique=True, sparse=True, name="ai_invoice_unique",
            )
            # p246: support tickets
            await main_db.support_tickets.create_index("id", unique=True)
            await main_db.support_tickets.create_index("code", unique=True)
            await main_db.support_tickets.create_index([("tenant_id", 1), ("status", 1)])
            await main_db.support_tickets.create_index("platform_unread")
            # p227: one catalog row per (tenant, product)
            await main_db.marketplace_catalog.create_index(
                [("tenant_id", 1), ("product_id", 1)],
                unique=True, name="marketplace_catalog_unique",
            )
            # p259: globally unique public listing code (tolerant of legacy
            # rows without one)
            # p266: atomic human codes — one per wallet / request / agent / payment
            await main_db.wallets.create_index(
                [("code", 1)], unique=True,
                partialFilterExpression={"code": {"$gt": ""}}, name="p266_wallet_code")
            await main_db.wallet_requests.create_index(
                [("code", 1)], unique=True,
                partialFilterExpression={"code": {"$gt": ""}}, name="p266_wreq_code")
            await main_db.saas_agents.create_index(
                [("agent_code", 1)], unique=True,
                partialFilterExpression={"agent_code": {"$gt": ""}}, name="p266_agent_code")
            # p268: data-browser access log
            await main_db.saas_data_access_log.create_index(
                [("tenant_id", 1), ("created_at", -1)], name="p268_access_log")
            await main_db.saas_payments.create_index(
                [("payment_code", 1)], unique=True,
                partialFilterExpression={"payment_code": {"$gt": ""}}, name="p266_payment_code")
            await main_db.supplier_payments.create_index(
                [("payment_code", 1)], unique=True,
                partialFilterExpression={"payment_code": {"$gt": ""}}, name="p266_sp_code")
            await main_db.marketplace_catalog.create_index(
                [("listing_code", 1)], unique=True,
                partialFilterExpression={"listing_code": {"$gt": ""}},
                name="marketplace_listing_code_unique",
            )
        except Exception as wal_exc:
            logger.warning("wallets unique index: %s", wal_exc)

        from seed_defaults import seed_default_data, seed_whatsapp_templates
        seeded = await seed_default_data(main_db)
        tpl_seeded = await seed_whatsapp_templates(main_db)
        logger.info("Default data seed result: %s records, %s templates", seeded, tpl_seeded)
    except Exception as exc:
        logger.warning("Default data seed skipped: %s", exc)

    try:
        from services.sim_catalog_seed import seed_sim_catalog
        seed_result = await seed_sim_catalog(main_db)
        logger.info("SIM catalog seed result: %s", seed_result)
    except Exception as exc:
        logger.warning("SIM catalog seed skipped: %s", exc)

    try:
        from services.sim_catalog_seed import seed_sim_catalog
        seed_result = await seed_sim_catalog(main_db)
        logger.info("SIM catalog seed result: %s", seed_result)
    except Exception as exc:
        logger.warning("SIM catalog seed skipped: %s", exc)

    try:
        await db.products.create_index("id", unique=True)
        await db.products.create_index("family_id")
        await db.products.create_index("barcode")
        await db.products.create_index("article_code")
        await db.customers.create_index("id", unique=True)
        await db.customers.create_index("phone")
        try:
            # p494: one customer per phone — partial (non-empty phones only);
            # turns the create-time duplicate check into an atomic claim
            await db.customers.create_index(
                [("phone", 1)], name="uniq_phone_nonempty", unique=True,
                partialFilterExpression={"phone": {"$type": "string", "$gt": ""}})
        except Exception as exc:
            logger.warning("customers uniq_phone_nonempty index skipped: %s", exc)
        await db.suppliers.create_index("id", unique=True)
        await db.sales.create_index("id", unique=True)
        await db.sales.create_index("created_at")
        await db.sales.create_index("customer_id")
        await db.purchases.create_index("id", unique=True)
        await db.purchases.create_index("created_at")
        await db.purchases.create_index("items.product_id")
        await db.daily_sessions.create_index("id", unique=True)
        await db.daily_sessions.create_index("status")
        await db.transactions.create_index("created_at")
        await db.transactions.create_index("cash_box_id")
        await db.accounts.create_index("id", unique=True)
        await db.accounts.create_index("code", unique=True)
        await db.accounts.create_index("account_type")
        await db.journal_entries.create_index("id", unique=True)
        await db.journal_entries.create_index("entry_number", unique=True)
        await db.journal_entries.create_index("date")
        await db.journal_entries.create_index("status")
        await db.invoices.create_index("id", unique=True)
        await db.invoices.create_index("invoice_number", unique=True)
        await db.invoices.create_index("invoice_type")
        await db.invoices.create_index("status")
        await db.invoices.create_index("issue_date")
        await db.invoices.create_index("due_date")
        await db.invoices.create_index("customer_id")
        await db.invoices.create_index("supplier_id")
        await db.payments.create_index("id", unique=True)
        await db.payments.create_index("payment_number", unique=True)
        await db.payments.create_index("payment_type")
        await db.payments.create_index("payment_date")
        await db.expenses.create_index("id", unique=True)
        await db.expenses.create_index("expense_number", unique=True, sparse=True)  # p196: docs without the field (tenant UI expenses) must not collide on null
        await db.expenses.create_index("category")
        await db.expenses.create_index("expense_date")
        await db.expenses.create_index("date")  # p273: actual query field (daily-full / profit-stats)
        await db.ai_insights.create_index("id", unique=True)
        await db.ai_insights.create_index("insight_type")
        await db.ai_insights.create_index("priority")
        await db.ai_insights.create_index("is_dismissed")
        await db.chat_sessions.create_index("id", unique=True)
        await db.chat_sessions.create_index("user_id")
        await db.agent_tasks.create_index("id", unique=True)
        await db.agent_tasks.create_index("agent_type")
        await db.fraud_alerts.create_index("id", unique=True)
        await db.fraud_alerts.create_index("is_resolved")
        await db.daily_reports.create_index("id", unique=True)
        await db.daily_reports.create_index("date", unique=True)
        await db.audit_logs.create_index("id", unique=True)
        await db.audit_logs.create_index("entity_type")
        await db.audit_logs.create_index("entity_id")
        await db.audit_logs.create_index("created_at")
        await db.whatsapp_messages.create_index("id", unique=True)
        await db.whatsapp_messages.create_index("from_number")
        await db.whatsapp_messages.create_index("processed")
        await db.whatsapp_messages.create_index("tenant_id")
        await db.whatsapp_config.create_index("tenant_id", unique=True)
        await db.tax_rates.create_index("id", unique=True)
        await db.tax_rates.create_index("type")
        await db.tax_declarations.create_index("id", unique=True)
        await db.tax_declarations.create_index("year")
        await db.push_notifications.create_index("id", unique=True)
        await db.push_notifications.create_index("tenant_id")
        await db.push_notifications.create_index("created_at")
        await db.notification_preferences.create_index("user_id", unique=True)
        await db.currencies.create_index("code", unique=True)
        await db.currency_settings.create_index("tenant_id")
        await db.currency_rate_history.create_index("code")
        await db.ecom_orders.create_index("id", unique=True)
        await db.ecom_orders.create_index("order_code", unique=True)
        await db.ecom_orders.create_index("created_at")
        await db.ecom_orders.create_index([("channel", 1), ("status", 1)])
        await db.ecom_orders.create_index("customer.phone")
        await db.ecom_orders.create_index("integration_id")
        await db.ecom_integrations.create_index("id", unique=True)
        await db.ecom_integrations.create_index("channel")
        await db.ecom_leads.create_index("id", unique=True)
        await db.ecom_leads.create_index("created_at")
        await db.ecom_leads.create_index([("channel", 1), ("status", 1)])
        await db.ecom_leads.create_index("ai_category")
        # p240: partial — empty external_id (manual leads) must not collide
        # p348: الفهرس القديم بنفس الاسم (sparse) يمنع إنشاء الجزئي — احذفه إن خالف المواصفة
        _le_idx = (await db.ecom_leads.index_information()).get("channel_1_external_id_1")
        if _le_idx and "partialFilterExpression" not in _le_idx:
            await db.ecom_leads.drop_index("channel_1_external_id_1")
        await db.ecom_leads.create_index([("channel", 1), ("external_id", 1)], unique=True,
                                         partialFilterExpression={"external_id": {"$gt": ""}})
        await db.ecom_import_batches.create_index("id", unique=True)
        await db.ecom_import_batches.create_index("created_at")
        await db.ecom_orders.create_index("import_batch_id")
        await db.ecom_referrals.create_index("id", unique=True)
        await db.ecom_referrals.create_index("code", unique=True)
        await db.ecom_referral_rewards.create_index("id", unique=True)
        await db.ecom_referral_rewards.create_index("order_id", unique=True)
        await db.ecom_referral_rewards.create_index([("referral_id", 1), ("status", 1)])
        await db.ecom_referral_payouts.create_index("id", unique=True)
        await db.ecom_drivers.create_index("id", unique=True)
        await db.ecom_drivers.create_index("token", unique=True)
        await db.ecom_orders.create_index("driver_id")
        await db.ecom_intake_sources.create_index("id", unique=True)
        await db.ecom_intake_sources.create_index("token", unique=True)
        await db.ecom_social_sources.create_index("id", unique=True)
        await db.ecom_social_sources.create_index("token", unique=True)
        await db.ecom_social_conversations.create_index("id", unique=True)
        await db.ecom_social_conversations.create_index([("source_id", 1), ("external_user_id", 1)])
        await db.ecom_social_messages.create_index("id", unique=True)
        await db.ecom_social_messages.create_index([("conversation_id", 1), ("at", 1)])
        await db.stores.create_index("id", unique=True)
        await db.stores.create_index("slug", unique=True)
        await db.store_products.create_index([("store_id", 1), ("product_id", 1)])
        await db.ecom_orders.create_index("assigned_to")
        await db.ecom_leads.create_index("assigned_to")
        await db.ecom_sms_logs.create_index("id", unique=True)
        await db.ecom_sms_logs.create_index([("order_id", 1), ("status", 1)])
        await db.ecom_sms_logs.create_index("created_at")
        await db.ecom_shipping_labels.create_index("id", unique=True)
        await db.ecom_shipping_labels.create_index("order_id")
        # p348: الفهرس القديم بنفس الاسم (غير فريد) يمنع إنشاء الفريد — احذفه إن خالف المواصفة
        _tn_idx = (await db.ecom_shipping_labels.index_information()).get("tracking_number_1")
        if _tn_idx and not _tn_idx.get("unique"):
            await db.ecom_shipping_labels.drop_index("tracking_number_1")
        await db.ecom_shipping_labels.create_index("tracking_number", unique=True, sparse=True)
        await db.ecom_external_products.create_index([("channel", 1), ("integration_id", 1), ("external_id", 1)], unique=True)
        await db.ecom_external_products.create_index("updated_at")
        try:
            print("Enhanced modules indexes created")
        except Exception as enh_err:
            print(f"Enhanced modules indexes warning: {enh_err}")
        print("Database indexes created successfully")
    except Exception as e:
        print(f"Index creation warning: {e}")

    try:
        from routes.saas.commission_routes import backfill_legacy_commissions
        backfilled = await backfill_legacy_commissions()
        if backfilled:
            logger.info("Commission backfill: %d legacy records set to 'available'", backfilled)
    except Exception as bf_err:
        logger.warning("Commission backfill failed (non-fatal): %s", bf_err)

async def shutdown_db_client():
    await robot_manager.stop_all()
    try:
        from services.event_bus import event_bus
        event_bus.stop()
    except Exception:
        pass
    client.close()

# Motherboard Core
from core import install_motherboard
install_motherboard(app, get_super_admin)

# Phase 20-30 Routes
try:
    from routes.health_routes import router as health_router
    app.include_router(health_router, prefix="/api", tags=["Health"])
    app.include_router(auth_router, prefix="/api", tags=["Auth"])
except ImportError:
    pass

try:
    from routes.monitoring_routes import router as monitoring_router
    app.include_router(monitoring_router, prefix="/api", tags=["Monitoring"])
except ImportError:
    pass

app.include_router(audit_router, prefix="/api", tags=["Audit"])  # p331: كان يعيد الاستيراد دون داعٍ (موجود في أعلى الملف)

try:
    from routes.export_routes import router as export_router
    app.include_router(export_router, prefix="/api", tags=["Export"])
except ImportError:
    pass

try:
    from routes.webhook_routes import router as webhook_router
    app.include_router(webhook_router, prefix="/api", tags=["Webhooks"])
except ImportError:
    pass

try:
    # p581-004: the bare module-level router was included EMPTY — the
    # /analytics/dashboard & /analytics/summary handlers only exist inside
    # the factory, which nothing called (both paths 404'd in production).
    from routes.analytics_routes import create_analytics_routes
    analytics_router = create_analytics_routes(db, get_current_user, require_tenant)
    app.include_router(analytics_router, prefix="/api", tags=["Analytics"])
    print("[INIT] Analytics routes registered")
except Exception as _e:
    print(f"[INIT] Analytics routes: {_e}")

try:
    from routes.migration_routes import router as migration_router
    app.include_router(migration_router, prefix="/api", tags=["Migrations"])
except ImportError:
    pass

# Fixes for missing routes
try:
    from fastapi import APIRouter
    config_router = APIRouter(prefix="/config", tags=["Config"])

    @config_router.get("")
    async def get_config():
        import os
        return {
            "environment": os.getenv("ENVIRONMENT", "production"),
            "version": "16.0.0",
            "features": {
                "saas": True, "multi_tenant": True, "recharge": True, "ai_agents": True,
                "analytics": True, "2fa": True, "rbac": True, "audit_log": True,
                "backup": True, "export": True, "search": True, "webhooks": True,
            },
            "currencies": ["DZD"],
            "languages": ["ar", "fr"],
            "timezone": "Africa/Algiers",
        }

    app.include_router(config_router, prefix="/api", tags=["Config"])
    print("[INIT] Config route registered at /api/config")
except Exception as e:
    print(f"[INIT] Config route error: {e}")

try:
    from fastapi import Request
    from fastapi.responses import RedirectResponse

    @app.get("/api/saas/subscribers", tags=["SaaS"])
    async def subscribers_alias(request: Request):
        return RedirectResponse(url="/api/saas/tenants", status_code=307)
    print("[INIT] Subscribers alias registered")
except Exception as e:
    print(f"[INIT] Subscribers alias error: {e}")

# recharge_fallback removed: it shadowed the real auto-registered GET /recharge list

# Payment gateways are owned by routes.shipping_loyalty_routes (authenticated).

print("[INIT] All fixes applied successfully")

# ============ LEGACY / SAAS ADMIN ROUTES (restored 2026-08-07) ============
# These route modules existed in the codebase but were never registered after
# the Sections refactor — causing 404s across the super-admin panel.
try:
    from routes.saas_routes import router as saas_admin_router
    app.include_router(saas_admin_router, prefix="/api", tags=["SaaS Admin"])
    print("[INIT] SaaS admin routes registered")
except Exception as _e:
    print(f"[INIT] SaaS admin routes: {_e}")

try:
    from routes.saas.commission_routes import router as saas_commission_router
    app.include_router(saas_commission_router, prefix="/api", tags=["SaaS Commissions"])
    print("[INIT] SaaS commission routes registered")
except Exception as _e:
    print(f"[INIT] SaaS commission routes: {_e}")

try:
    from routes.saas.ai_billing_routes import router as saas_ai_billing_router
    app.include_router(saas_ai_billing_router, prefix="/api", tags=["SaaS AI Billing"])
    print("[INIT] SaaS AI billing routes registered")
except Exception as _e:
    print(f"[INIT] SaaS AI billing routes: {_e}")

try:
    from routes.saas.security_routes import router as saas_security_router
    app.include_router(saas_security_router, prefix="/api", tags=["SaaS Security"])
    print("[INIT] SaaS security routes registered")
except Exception as _e:
    print(f"[INIT] SaaS security routes: {_e}")

try:
    from routes.system_logs_routes import router as system_logs_router
    app.include_router(system_logs_router, prefix="/api", tags=["System Logs"])
    print("[INIT] System logs routes registered")
except Exception as _e:
    print(f"[INIT] System logs routes: {_e}")

try:
    from routes.system_sync_routes import router as system_sync_router
    app.include_router(system_sync_router, prefix="/api", tags=["System Sync"])
    print("[INIT] System sync routes registered (tenant-branding, system-updates)")
except Exception as _e:
    print(f"[INIT] System sync routes: {_e}")

try:
    from routes.families_permissions_routes import router as families_router
    app.include_router(families_router, prefix="/api", tags=["Families"])
    print("[INIT] Families routes registered")
except Exception as _e:
    print(f"[INIT] Families routes: {_e}")

try:
    from routes.products_routes import create_products_routes
    legacy_products_router = create_products_routes(db, get_current_user, get_tenant_admin, require_tenant)
    app.include_router(legacy_products_router, prefix="/api", tags=["Products"])
    print("[INIT] Legacy products routes registered")
except Exception as _e:
    print(f"[INIT] Legacy products routes: {_e}")

# Platform feature flags (restored from pre-Section-11 main.py)
@app.get("/api/platform/features")
async def list_platform_features(admin: dict = Depends(get_super_admin)) -> dict:
    mgr = get_feature_flag_manager()
    if mgr is None:
        return {"features": [{**f, "enabled": f["default"]} for f in PLATFORM_FEATURES], "categories": CATEGORY_LABELS}
    features = await mgr.get_all()
    enabled = sum(1 for f in features if f["enabled"])
    return {"features": features, "categories": CATEGORY_LABELS, "enabled_count": enabled, "total": len(features)}

@app.post("/api/platform/features/{key}/toggle")
async def toggle_platform_feature(key: str, admin: dict = Depends(get_super_admin)) -> dict:
    mgr = get_feature_flag_manager()
    if mgr is None:
        raise HTTPException(status_code=503, detail="Feature flag manager not ready")
    try:
        new_state = await mgr.toggle(key)
        from core.feature_catalog import invalidate_platform_disabled_cache
        from core.business_profiles import invalidate_features_cache
        await invalidate_platform_disabled_cache()
        await invalidate_features_cache(None)
        return {"key": key, "enabled": new_state}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))

@app.post("/api/platform/features/{key}/set")
async def set_platform_feature(key: str, enabled: bool, admin: dict = Depends(get_super_admin)) -> dict:
    mgr = get_feature_flag_manager()
    if mgr is None:
        raise HTTPException(status_code=503, detail="Feature flag manager not ready")
    try:
        await mgr.set_flag(key, enabled)
        from core.feature_catalog import invalidate_platform_disabled_cache
        from core.business_profiles import invalidate_features_cache
        await invalidate_platform_disabled_cache()
        await invalidate_features_cache(None)
        return {"key": key, "enabled": enabled}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))

@app.get("/api/platform/features/public")
async def get_public_features() -> dict:
    mgr = get_feature_flag_manager()
    if mgr is None:
        return {"enabled": [f["key"] for f in PLATFORM_FEATURES if f["default"]]}
    enabled_keys = await mgr.get_enabled_keys()
    return {"enabled": enabled_keys}

# ============ LEGACY ROUTES — round 2 (dashboard & wallet & POS settings) ============
try:
    from routes.pos_settings_routes import create_pos_settings_routes
    pos_settings_router = create_pos_settings_routes(db, main_db, get_current_user, get_super_admin, get_tenant_admin=get_tenant_admin)
    app.include_router(pos_settings_router, prefix="/api", tags=["POS Settings"])
    print("[INIT] POS settings routes registered")
except Exception as _e:
    print(f"[INIT] POS settings routes: {_e}")

try:
    from routes.stats_routes import create_stats_routes
    stats_router = create_stats_routes(db, get_current_user, get_tenant_admin, require_tenant, init_cash_boxes, main_db=main_db)
    app.include_router(stats_router, prefix="/api", tags=["Stats"])
    print("[INIT] Stats routes registered")
except Exception as _e:
    print(f"[INIT] Stats routes: {_e}")

try:
    from utils.permissions import create_cashier_block
    from routes.wallet import (
        create_wallet_core_routes, create_wallet_transactions_routes,
        create_wallet_requests_routes, create_wallet_services_routes,
    )
    block_cashier = create_cashier_block(get_current_user)
    app.include_router(create_wallet_core_routes(main_db, get_current_user, get_super_admin, block_cashier), prefix="/api", tags=["Wallet"])
    app.include_router(create_wallet_transactions_routes(main_db, get_current_user, get_super_admin, block_cashier), prefix="/api", tags=["Wallet"])
    app.include_router(create_wallet_requests_routes(main_db, get_current_user, get_super_admin, block_cashier), prefix="/api", tags=["Wallet"])
    app.include_router(create_wallet_services_routes(main_db, get_current_user, block_cashier), prefix="/api", tags=["Wallet"])
    print("[INIT] Wallet routes registered")
except Exception as _e:
    print(f"[INIT] Wallet routes: {_e}")

try:
    from routes.notifications_routes import create_notifications_routes
    notifications_router = create_notifications_routes(db, require_tenant, get_tenant_admin, get_current_user, DEFAULT_PERMISSIONS)
    app.include_router(notifications_router, prefix="/api", tags=["Notifications"])
    print("[INIT] Legacy notifications routes registered")
except Exception as _e:
    print(f"[INIT] Legacy notifications routes: {_e}")

# Database import/export routes — frontend expects them under /api/saas/database/*
try:
    from routes.database_routes import router as database_io_router
    app.include_router(database_io_router, prefix="/api/saas", tags=["Database IO"])
    print("[INIT] Database IO routes registered at /api/saas/database")
except Exception as _e:
    print(f"[INIT] Database IO routes: {_e}")

# AI routes (Gemini) — product description / translation / social posts
try:
    from routes.ai_routes import router as ai_gemini_router
    app.include_router(ai_gemini_router, prefix="/api", tags=["AI"])
    print("[INIT] AI (Gemini) routes registered at /api/ai")
except Exception as _e:
    print(f"[INIT] AI routes: {_e}")

# init_default_data restored from git history (removed in Section-11 refactor)
# Needed by routes.auth_users_routes factory.
async def init_default_data(tenant_db) -> dict:
    # p60: delegate to the shared seeder in config.database so the manual
    # endpoint and the legacy init path can never drift apart again.
    from config.database import seed_default_entities
    await seed_default_entities(tenant_db)

# ============ AUTO-REGISTER ALL REMAINING LEGACY ROUTE MODULES ============
# The Sections refactor left most legacy route modules unregistered, causing
# widespread 404s across the app. This block discovers each module's router
# (module-level `router`, `create_*_routes(...)` or `build_*_router(...)`
# factory) and registers it, matching factory parameters by name. Every
# registration is isolated in try/except so one bad module can't break startup.
import importlib as _importlib
import inspect as _inspect

try:
    from utils.permissions import create_cashier_block as _mk_cashier_block
    _auto_block_cashier = _mk_cashier_block(get_current_user)
except Exception:
    _auto_block_cashier = None

_AUTO_REG_CTX = {
    'app': app, 'db': db, 'main_db': main_db, 'client': client,
    'get_current_user': get_current_user, 'get_admin_user': get_admin_user,
    'get_tenant_admin': get_tenant_admin, 'require_tenant': require_tenant,
    'get_super_admin': get_super_admin, 'require_permission': require_permission,
    'init_cash_boxes': init_cash_boxes, 'DEFAULT_PERMISSIONS': DEFAULT_PERMISSIONS,
    'block_cashier': _auto_block_cashier, 'CURRENCY': CURRENCY,
    'RECHARGE_CONFIG': RECHARGE_CONFIG, 'RechargeCreate': RechargeCreate,
    'RechargeResponse': RechargeResponse, 'get_tenant_db': get_tenant_db,
    'robot_manager': robot_manager,
    # extra deps for auth_users / ocr_invoice / utility factories
    'hash_password': hash_password, 'verify_password': verify_password,
    'create_access_token': create_access_token,
    'init_tenant_database': init_tenant_database,
    'init_default_data': init_default_data,
    'SECRET_KEY': SECRET_KEY, 'ALGORITHM': ALGORITHM,
    'ACCESS_TOKEN_EXPIRE_HOURS': ACCESS_TOKEN_EXPIRE_HOURS, 'security': security,
    'UserCreate': UserCreate, 'UserLogin': UserLogin, 'UserUpdate': UserUpdate,
    'UserResponse': UserResponse, 'TokenResponse': TokenResponse,
    'PasswordUpdate': PasswordUpdate,
    'ApiKeyCreate': ApiKeyCreate, 'ApiKeyResponse': ApiKeyResponse,
    'ImageOCRRequest': ImageOCRRequest, 'OCRResponse': OCRResponse,
    'generate_invoice_number': generate_invoice_number,
    'PriceHistoryResponse': PriceHistoryResponse, 'limiter': limiter,
}

_AUTO_REG_MODULES = [
    # ── module-level routers ──
    'routes.accounting.accounting_routes',
    'routes.ai.chat_routes',
    'routes.banking_routes',
    'routes.currency_routes',
    'routes.settings_routes',
    'routes.tax_routes',
    'routes.whatsapp_routes',
    'routes.performance_routes',
    'routes.ecom.analytics_routes',
    'routes.ecom.integrations_routes',
    'routes.ecom.leads_routes',
    'routes.ecom.orders_routes',
    'routes.ecom.shipping_routes',
    'routes.ecom.webhooks_routes',
    'routes.ecom.shipping_webhook_routes',  # p284: instant courier status webhooks
    'routes.integrations_hub_routes',  # p287: unified integrations hub
    'routes.ecom.order_dispatch_routes',  # p289: order dispatch workflow
    'routes.ecom.workers_routes',  # p293: ecom workers (PIN login, order attribution, commissions)
    # ── factory modules ──
    'routes.advanced_sales_routes',
    'routes.agent_hierarchy_routes',
    'routes.ai_assistant_routes',
    'routes.auth_users_routes',
    'routes.cashbox_routes',
    'routes.customer_debts_routes',
    'routes.customers_routes',
    'routes.daily_sessions_routes',
    'routes.debts_routes',
    'routes.defective_routes',
    'routes.digital_panel_routes',
    'routes.employees_routes',
    'routes.expenses_routes',
    'routes.import_export_routes',
    'routes.installments_routes',
    'routes.ocr_invoice_routes',
    'routes.online_store_routes',
    'routes.orders_routes',
    'routes.permissions_routes',
    'routes.printing_routes',
    'routes.promotions_routes',
    'routes.purchases_routes',
    'routes.push_notification_routes',
    'routes.repair_routes',
    'routes.sales_routes',
    'routes.security_routes',
    'routes.sendgrid_email_routes',
    'routes.sendgrid_integration_routes',
    'routes.shipping_loyalty_routes',
    'routes.smart_notifications_routes',
    'routes.sms_marketing_routes',
    'routes.stripe_routes',
    'routes.supplier_tracking_routes',
    'routes.suppliers_routes',
    'routes.task_chat_routes',
    'routes.utility_routes',
    'routes.search_routes',  # p260: factory create_search_routes(db, get_current_user) — was dead code (two silent 'import router' failures)
    'routes.qr_routes',  # p261: public QR PNG for printed documents
    'routes.warehouse_core_routes',
    'routes.whatsapp_integration_routes',
    'routes.yalidine_integration_routes',
    # ── recharge package (build_*_router factories) ──
    'routes.recharge.bridge_routes',
    'routes.recharge.core_routes',
    'routes.recharge.delivery_settings_routes',
    'routes.recharge.idoom_routes',
    'routes.recharge.sim_routes',
    'routes.recharge.sim_offers_routes',
    'routes.recharge.card_stock_routes',
    # ── saas extras not covered by the aggregate router ──
    'routes.saas.event_bus_routes',
    'routes.saas.supplier_routes',
    'routes.saas.platform_finance_routes',
    # ── round 4: previously unregistered modules ──
    'routes.backup_routes',
    'routes.ad_webhooks_routes',
    'routes.digital_services_routes',
    'routes.activity_routes',
    'routes.testimonials_routes',
    'routes.twofa_routes',
    'routes.suppliers_core_routes',
    'routes.system_errors',
    'routes.saas.autoheal_routes',  # p54: AutoHeal engine API
    'routes.wallet.wallet_billing_routes',
    'routes.partners_routes',  # p182: partners & profit distribution
    'routes.saas.business_profiles_routes',  # p183: business activity profiles
    'routes.saas.pizzeria_template_routes',  # p675: curated Pizzeria template
    'routes.saas.id_audit_routes',  # p266: ID-system audit for super admin
    'routes.saas.module_registry_routes',  # p340: full module registry (gates + coverage audit)
    'routes.saas.owner_notifications_routes',  # p344: owner email/telegram alerts
    'routes.saas.org_tree_routes',  # p345: super-admin→agents→subscribers module tree
    'routes.saas.data_browser_routes',  # p268: cross-tenant data browser (read-only)
    'routes.saas.account_control_routes',  # p269: agent impersonation + password resets
    'routes.rental_routes',  # p185: rental module (cars & properties)
    'routes.restaurant_routes',  # p186: restaurant mode (tables + kitchen orders)
    'routes.display_routes',  # p322: TV display screens (pairing + central control)
    'routes.serials_routes',  # p187: IMEI/serial tracking
    'routes.production_routes',  # p188: BOM / production recipes
    'routes.cost_control_routes',  # p650: measured usage variance & actual food cost
    'routes.events_routes',  # p191: SSE realtime channel
    'routes.pin_auth_routes',  # p219: PIN quick-login
    'routes.commissions_routes',  # p221: commission engine
    'routes.margin_rules_routes',  # p223: per-subscriber price margins
    'routes.marketplace_routes',  # p227: unified marketplace catalog
    'routes.ecom.status_sms_routes',  # p241: per-status customer SMS + SMS credits
    'routes.ecom.assignment_routes',  # p242: call-center assignment
    'routes.ecom.bulk_import_routes',  # p243: Excel/CSV bulk order upload
    'routes.ecom.public_track_routes',  # p244: public global order tracking
    'routes.ecom.referral_routes',  # p245: referral program
    'routes.support_routes',  # p246: tenant support tickets
    'routes.screen_recording_routes',  # p281: Screen2ipcam DVR device registry
    'routes.ecom.driver_routes',  # p247: driver mobile web interface
    'routes.ecom.intake_routes',  # p251: YouCan/LightFunnels/Sheets order intake
    'routes.ecom.social_inbox_routes',  # p249: social inbox -> order conversion
    'routes.store_multi_routes',  # p250: multi-store per tenant
    'routes.quotations_routes',  # M1: quotations module pack
    'routes.gift_cards_routes',  # M2: gift cards module pack
    'routes.fixed_assets_routes',  # M3: fixed assets + depreciation
    'routes.cod_settlements_routes',  # M4: COD settlement batches
    'routes.auto_reorder_routes',  # M5: auto-reorder draft purchase orders
    'routes.payroll_routes',  # M6: payroll payslips (salary + commission − advances)
    'routes.bookings_routes',  # M7: generalized bookings (resources + clash detection + deposits)
    'routes.van_sales_routes',  # M9: van sales (mobile warehouse + day close reconciliation)
    'routes.kyc_routes',  # M12: tenant KYC (submission + super-admin review)
    'routes.crm_routes',  # M13a: real-estate CRM (clients, follow-ups, viewings, projects, units, matching)
    'routes.crm_growth_routes',  # M13b: campaigns, omnichannel inbox, marketer performance
    'routes.kitchen_print_routes',  # D2: kitchen thermal printing (ESC/POS over TCP)
    'routes.landed_costs_routes',  # D3: landed costs distribution on purchases
    'routes.kiosk_routes',  # K1: self-service kiosk (customer tablet requests)
    'routes.stock_movements_routes',  # p654/F1: stock ledger read API
    'routes.inventory_counts_routes',  # p655/F2: periodic inventory count
    'routes.reports_analytics_routes',  # p657/F9 + p662/F15: prime cost + month compare
]

from utils.feature_guard import make_require_feature as _make_require_feature
_require_feature = _make_require_feature(get_current_user)
# Strictly authenticated opt-in modules verified safe (0 tenants hold data without override=true).
# Note: restaurant_routes & ecommerce modules intentionally excluded here because they host
# public unauthenticated routes (QR menu, TV boards, public store) or legacy data pending review.
_AUTO_REG_FEATURE_GATES = {
    'routes.crm_routes': 'real_estate_crm',
    'routes.crm_growth_routes': 'real_estate_crm',
    'routes.rental_routes': 'rental',
    'routes.production_routes': 'production',
}

for _mod_path in _AUTO_REG_MODULES:
    try:
        # _AUTO_REG_MODULES is a static source allowlist, never request-controlled.
        # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import
        _m = _importlib.import_module(_mod_path)
        if _mod_path == 'routes.system_errors' and hasattr(_m, 'init_routes'):
            _m.init_routes(main_db)
        _router = getattr(_m, 'router', None)
        if _router is not None and len(getattr(_router, 'routes', [])) == 0:
            _router = None  # empty module-level placeholder — use the factory instead
        if _router is None:
            _factory = None
            for _n in dir(_m):
                if (_n.startswith('create_') and _n.endswith('_routes')) or (_n.startswith('build_') and _n.endswith('_router')):
                    _factory = getattr(_m, _n)
                    break
            _factories = []
            for _n in dir(_m):
                if (_n.startswith('create_') and _n.endswith('_routes')) or (_n.startswith('build_') and _n.endswith('_router')):
                    _factories.append(getattr(_m, _n))
            if not _factories:
                raise RuntimeError('no router or factory found')
            _router = []
            for _factory in _factories:
                _sig = _inspect.signature(_factory)
                _kwargs = {}
                _missing = []
                for _pn, _pp in _sig.parameters.items():
                    if _pn in _AUTO_REG_CTX and _AUTO_REG_CTX[_pn] is not None:
                        _kwargs[_pn] = _AUTO_REG_CTX[_pn]
                    elif _pp.default is _pp.empty:
                        _missing.append(_pn)
                if _missing:
                    print(f'[INIT] factory skip {_mod_path}.{_factory.__name__}: missing {_missing}')
                    continue
                _router.append(_factory(**_kwargs))
            if not _router:
                raise RuntimeError('all factories skipped')
        _gate_key = _AUTO_REG_FEATURE_GATES.get(_mod_path)
        _gate_deps = [Depends(_require_feature(_gate_key))] if _gate_key else None
        if isinstance(_router, dict):
            for _sub in _router.values():
                app.include_router(_sub, prefix='/api', dependencies=_gate_deps)
        elif isinstance(_router, list):
            for _sub in _router:
                if isinstance(_sub, dict):
                    for _sub2 in _sub.values():
                        app.include_router(_sub2, prefix='/api', dependencies=_gate_deps)
                else:
                    app.include_router(_sub, prefix='/api', dependencies=_gate_deps)
        else:
            app.include_router(_router, prefix='/api', dependencies=_gate_deps)
        print(f'[INIT] auto-registered {_mod_path}')
    except Exception as _e:
        print(f'[INIT] AUTO-SKIP {_mod_path}: {_e}')
        try:
            import logging as _lg
            _lg.getLogger('nt.core').exception(f'[INIT] AUTO-SKIP {_mod_path} failed to register: {_e}')
        except Exception:
            pass

# ============ ROUND 4: RESTORED & MISSING ENDPOINTS ============
if "block_cashier" not in globals():
    block_cashier = create_cashier_block(get_current_user)

# ── Robot API (restored from git history e825d32) ──
robot_router = APIRouter(prefix="/robots", tags=["robots"])

@robot_router.get("/status")
async def get_robot_status(user: dict = Depends(block_cashier)) -> dict:
    st = robot_manager.get_status()
    try:
        # p513: multi-worker — report the persisted interval (source of truth);
        # in-memory convergence across workers happens via robot_manager's
        # Redis pub/sub propagation (nt:robot_config channel).
        async for _cfg in main_db.robot_config.find({}, {"_id": 0, "robot": 1, "interval_seconds": 1}):
            _n = _cfg.get("robot")
            if _n in st.get("robots", {}) and isinstance(_cfg.get("interval_seconds"), (int, float)):
                st["robots"][_n]["check_interval"] = int(_cfg["interval_seconds"])
    except Exception:
        pass  # status stays memory-based if the read fails
    return st

@robot_router.post("/restart/{robot_name}")
async def restart_robot(robot_name: str, user: dict = Depends(get_tenant_admin)) -> dict:  # p523: platform infra — admin roles only
    success = await robot_manager.restart_robot(robot_name)
    if success:
        return {"message": f"تم اعادة تشغيل روبوت {robot_name}"}
    raise HTTPException(status_code=404, detail="الروبوت غير موجود")

@robot_router.post("/run/{robot_name}")
async def run_robot_once(robot_name: str, user: dict = Depends(get_tenant_admin)) -> dict:  # p523
    result = await robot_manager.run_robot_once(robot_name)
    if result is not None and result.get("busy"):
        # p562: another run (manual or scheduled, this or another worker)
        # already holds the lease — never execute twice.
        raise HTTPException(status_code=409,
                            detail="الروبوت قيد التشغيل حالياً — أعد المحاولة بعد قليل")
    if result is not None:
        return {"message": f"تم تشغيل {robot_name} بنجاح", "stats": result}
    raise HTTPException(status_code=404, detail="الروبوت غير موجود")

@robot_router.post("/stop-all")
async def stop_all_robots(user: dict = Depends(get_tenant_admin)) -> dict:  # p523
    await robot_manager.stop_all()
    return {"message": "تم ايقاف جميع الروبوتات"}

@robot_router.post("/start-all")
async def start_all_robots(user: dict = Depends(get_tenant_admin)) -> dict:  # p523
    asyncio.create_task(robot_manager.start_all())
    return {"message": "تم بدء تشغيل جميع الروبوتات"}

@robot_router.get("/history")
async def get_robot_history(robot: str = None, limit: int = Query(20, ge=1, le=100), user: dict = Depends(block_cashier)) -> dict:  # p562: 0/negative used to slip through the min() clamp
    runs = await robot_manager.get_history(robot=robot, limit=limit)
    return {"runs": runs, "total": len(runs)}

@robot_router.post("/interval/{robot_name}")
async def set_robot_interval(robot_name: str, body: dict, user: dict = Depends(get_tenant_admin)) -> dict:  # p523
    interval = body.get("interval_seconds")
    # p553: isinstance(nan/inf, float) is True and ordered comparisons pass —
    # int(nan) then raised ValueError → 500 on platform infra. Wall it off.
    if (isinstance(interval, bool) or not isinstance(interval, (int, float))
            or not math.isfinite(interval) or interval < 60 or interval > 604800):
        raise HTTPException(status_code=400, detail="interval_seconds يجب أن يكون بين 60 و 604800")
    ok = await robot_manager.set_interval(robot_name, int(interval))
    if not ok:
        raise HTTPException(status_code=404, detail="الروبوت غير موجود")
    return {"message": f"تم تحديث الفترة الزمنية لـ {robot_name} إلى {interval} ثانية"}

app.include_router(robot_router, prefix="/api")

# ── p143/p144: Smart features (AI call scripts, auto-dispatch, forecasts, etc.) ──
try:
    from routes.smart_routes import create_smart_router, create_smart_router_ext
    app.include_router(create_smart_router(db, main_db, require_tenant, get_tenant_admin), prefix="/api", tags=["Smart"])
    app.include_router(create_smart_router_ext(db, main_db, require_tenant, get_tenant_admin, get_tenant_db), prefix="/api", tags=["Smart2"])
    print("✅ Smart features router loaded")
except Exception as _smart_err:
    print(f"⚠️ smart router not loaded: {_smart_err}")

# ── Advanced Dashboard endpoints ──
# p633-005: cashier parity (p524) — the UI routes the cashier to POS and hides
# every dashboard surface; the /dashboard/sales-stats + /dashboard/profit-stats
# twins already 403 (probed: these three answered 200 to a cashier token)
_block_cashier_dash = create_cashier_block(get_current_user)


@app.get("/api/dashboard/advanced-stats")
async def dashboard_advanced_stats(user: dict = Depends(_block_cashier_dash)):
    from services.reporting import business_day_bounds, sum_sales_window  # P654
    now = datetime.now(timezone.utc)
    today_start, today_end = business_day_bounds(now=now)
    week_start = (now - timedelta(days=7)).isoformat()
    month_start = (now - timedelta(days=30)).isoformat()

    async def _sum_sales(since):
        # p633-001: FINITE_BAND before the $sum (P581-001) — one legacy
        # NaN sale total NaN'd the whole window (500), one Inf saturated it
        # (P593-005); poison is excluded, sound values flow
        agg = await db.sales.aggregate([
            {"$match": {"created_at": {"$gte": since}, "status": {"$ne": "returned"},
                        "total": dict(FINITE_BAND)}},
            {"$group": {"_id": None, "total": {"$sum": "$total"}}},
        ]).to_list(1)
        return agg[0]["total"] if agg else 0

    # p554: canonical low-stock doctrine (quantity/low_stock_threshold) —
    # the phantom stock/min_stock pair matched by BSON type order (null <
    # number), flagging every product that simply lacks the legacy fields.
    from utils.inventory_queries import low_stock_filter
    low_stock = await db.products.count_documents(low_stock_filter())
    # p633-001: same band on the debts aggregate (an Inf remaining_amount
    # passed $gt:0 and saturated the $sum)
    debts_agg = await db.debts.aggregate([
        {"$match": {"remaining_amount": {**FINITE_BAND, "$gt": 0}}},
        {"$group": {"_id": None, "total": {"$sum": "$remaining_amount"}}},
    ]).to_list(1)
    return sanitize_finite_tree({
        "todaySales": (await sum_sales_window(db, today_start, min(today_end, now)))["total"],
        "weekSales": await _sum_sales(week_start),
        "monthSales": await _sum_sales(month_start),
        "totalProducts": await db.products.count_documents({}),
        "lowStockCount": low_stock,
        "pendingDebts": debts_agg[0]["total"] if debts_agg else 0,
        "activeCustomers": await db.customers.count_documents({}),
    })  # p633-001: sanitize_finite_tree wraps the literal below

@app.get("/api/dashboard/sales-chart")
async def dashboard_sales_chart(user: dict = Depends(_block_cashier_dash)):  # p633-005
    from services.reporting import active_sales_window, business_day_bounds  # P654
    now = datetime.now(timezone.utc)
    results = []
    ar_days = ["أحد", "اثنين", "ثلا", "أرب", "خمي", "جمع", "سبت"]
    local_today = (now + timedelta(hours=1)).date()
    for i in range(6, -1, -1):
        day = local_today - timedelta(days=i)
        day_start, day_end = business_day_bounds(day)
        agg = await db.sales.aggregate([  # p633-001: banded (P581-001)
            {"$match": active_sales_window(day_start, min(day_end, now) if day == local_today else day_end, {"total": dict(FINITE_BAND)})},
            {"$group": {"_id": None, "sales": {"$sum": "$total"}, "orders": {"$sum": 1}}},
        ]).to_list(1)
        # P654: chart cells and expenses use the same Algeria calendar day.
        day_prefix = day.isoformat()
        exp_agg = await db.expenses.aggregate([  # p633-001: one NaN expense
            {"$match": {"date": {"$gte": day_prefix, "$lt": (day + timedelta(days=1)).strftime("%Y-%m-%d")},
                        "amount": dict(FINITE_BAND)}},
            {"$group": {"_id": None, "total": {"$sum": "$amount"}}},
        ]).to_list(1)
        row = agg[0] if agg else {"sales": 0, "orders": 0}
        results.append({
            "name": ar_days[(day.weekday() + 1) % 7],
            "sales": row["sales"],
            "orders": row["orders"],
            "expenses": round(exp_agg[0]["total"], 2) if exp_agg else 0,
        })
    return sanitize_finite_tree(results)  # p633-001

@app.get("/api/dashboard/alerts")
async def dashboard_alerts(user: dict = Depends(_block_cashier_dash)):  # p633-005
    alerts = []
    # p148: products store quantity/low_stock_threshold (not stock/min_stock) — old fields flagged everything with "(0)"
    low_stock = await db.products.find(
        {"$expr": {"$lte": [{"$ifNull": ["$quantity", 0]}, {"$ifNull": ["$low_stock_threshold", 5]}]}},
        {"_id": 0, "name": 1, "name_ar": 1, "quantity": 1},
    ).limit(10).to_list(10)
    for p in low_stock:
        pname = p.get("name_ar") or p.get("name", "")
        alerts.append({
            "id": f"stock-{pname}",
            "type": "low_stock",
            "message": f"المنتج {pname} منخفض المخزون ({p.get('quantity', 0)})",
            "priority": "high",
        })
    overdue = await db.debts.count_documents({"remaining_amount": {"$gt": 0}})
    if overdue:
        alerts.append({"id": "debts", "type": "debt", "message": f"{overdue} ديون غير مسددة", "priority": "medium"})
    return alerts

# ── Defective products (ProductsPage "المعطلة" tab) — p492: full lifecycle parity
# with the /api/defective router: filters, UI stats keys, stock+expense integration,
# atomic numbering, supplier-return linking, restore-on-delete, admin-only writes. ──
async def _defective_next_number(prefix: str, collection: str, session=None) -> str:
    key = f"defective_{prefix}"
    if await db.counters.find_one({"_id": key}, session=session) is None:
        legacy = await db[collection].count_documents({}, session=session)
        await db.counters.update_one({"_id": key}, {"$setOnInsert": {"seq": legacy}},
                                     upsert=True, session=session)
    doc = await db.counters.find_one_and_update(
        {"_id": key}, {"$inc": {"seq": 1}},
        upsert=True, return_document=True, session=session,
    )
    return f"{prefix}-{doc['seq']:05d}"

@app.get("/api/defective-products", deprecated=True)
async def defective_products_list(status: str = None, reason: str = None, user: dict = Depends(get_current_user)):
    query = {}
    if status:
        query["status"] = status
    if reason:
        query["reason"] = reason
    return await db.defective_goods.find(query, {"_id": 0}).sort("created_at", -1).to_list(500)

@app.get("/api/defective-products/stats", deprecated=True)
async def defective_products_stats(user: dict = Depends(get_current_user)):
    total = await db.defective_goods.count_documents({})
    pending = await db.defective_goods.count_documents({"status": {"$in": ["pending", "pending_inspection"]}})
    in_progress = await db.defective_goods.count_documents({"status": "in_progress"})
    completed = await db.defective_goods.count_documents({"status": "completed"})
    confirmed = await db.defective_goods.count_documents({"status": "confirmed_defective"})
    returned = await db.supplier_returns.count_documents({})
    disposed = await db.disposal_records.count_documents({})
    cost_agg = await db.defective_goods.aggregate([{"$group": {"_id": None, "total": {"$sum": "$total_cost"}}}]).to_list(1)
    qty_agg = await db.defective_goods.aggregate([{"$group": {"_id": None, "total": {"$sum": "$quantity"}}}]).to_list(1)
    return {
        "total": total,
        "pending": pending,
        "in_progress": in_progress,
        "completed": completed,
        "total_quantity": qty_agg[0]["total"] if qty_agg else 0,
        "total_cost": cost_agg[0]["total"] if cost_agg else 0,
        "total_defective": total,
        "pending_inspection": pending,
        "confirmed_defective": confirmed,
        "total_returns": returned,
        "total_disposals": disposed,
    }

@app.post("/api/defective-products", deprecated=True)
async def defective_products_create(data: dict, admin: dict = Depends(get_tenant_admin)):
    from pymongo.errors import PyMongoError
    product_id = (data.get("product_id") or "").strip()
    if not product_id:
        raise HTTPException(status_code=400, detail="المنتج مطلوب")
    try:
        quantity = int(data.get("quantity") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="الكمية غير صالحة")
    if quantity < 1:
        raise HTTPException(status_code=400, detail="الكمية غير صالحة")
    now = datetime.now(timezone.utc).isoformat()
    doc = None
    for attempt in range(5):
        try:
            async with await client.start_session() as tx_session:
                async with tx_session.start_transaction():
                    product = await db.products.find_one({"id": product_id}, {"_id": 0}, session=tx_session)
                    if not product:
                        raise HTTPException(status_code=404, detail="المنتج غير موجود")
                    stock_field = "quantity" if "quantity" in product else "stock"
                    available = product.get(stock_field, 0) or 0
                    if available < quantity:
                        raise HTTPException(status_code=400, detail="الكمية المتاحة غير كافية")
                    supplier_name = ""
                    supplier_id = (data.get("supplier_id") or "").strip()
                    if supplier_id:
                        supplier = await db.suppliers.find_one({"id": supplier_id}, {"_id": 0}, session=tx_session)
                        if not supplier:
                            raise HTTPException(status_code=404, detail="المورد غير موجود")
                        supplier_name = supplier.get("name", "")
                    unit_cost = product.get("purchase_price", 0) or 0
                    doc = {
                        "id": str(uuid.uuid4()),
                        "defective_number": await _defective_next_number("DEF", "defective_goods", session=tx_session),
                        "product_id": product_id,
                        "product_name": product.get("name_ar") or product.get("name_en") or product.get("name", ""),
                        "product_code": product.get("barcode") or product.get("article_code") or "",
                        "quantity": quantity,
                        "reason": data.get("reason", "manufacturing"),
                        "notes": data.get("notes", ""),
                        "supplier_id": supplier_id or None,
                        "supplier_name": supplier_name,
                        "action": data.get("action", "pending"),
                        "status": data.get("status") or "pending",
                        "unit_cost": unit_cost,
                        "total_cost": quantity * unit_cost,
                        "created_by": admin.get("name", ""),
                        "created_at": now,
                    }
                    await db.products.update_one({"id": product_id}, {"$inc": {stock_field: -quantity}},
                                                 session=tx_session)
                    await db.defective_goods.insert_one(doc, session=tx_session)
                    if doc["total_cost"] > 0:
                        await db.expenses.insert_one({
                            "id": str(uuid.uuid4()),
                            "type": "defective_goods",
                            "category": "منتجات معيبة",
                            "amount": doc["total_cost"],
                            "description": f"خسارة منتج معيب: {doc['product_name']} × {quantity}",
                            "reference_type": "defective_goods",
                            "reference_id": doc["id"],
                            "created_by": admin.get("name", ""),
                            "created_at": now,
                        }, session=tx_session)
                    if doc["action"] == "return_to_supplier" and supplier_id:
                        ret = {
                            "id": str(uuid.uuid4()),
                            "return_number": await _defective_next_number("RET", "supplier_returns", session=tx_session),
                            "supplier_id": supplier_id,
                            "supplier_name": supplier_name,
                            "items": [{"defective_goods_id": doc["id"], "product_id": product_id,
                                       "quantity": quantity, "unit_cost": unit_cost}],
                            "notes": "",
                            "total_quantity": quantity,
                            "total_value": doc["total_cost"],
                            "status": "pending",
                            "request_date": now,
                            "refund_amount": 0,
                            "created_by": admin.get("name", ""),
                            "created_at": now,
                        }
                        await db.supplier_returns.insert_one(ret, session=tx_session)
                        await db.return_tracking.insert_one({
                            "id": str(uuid.uuid4()),
                            "return_request_id": ret["id"],
                            "event_type": "created",
                            "event_description": "تم إنشاء طلب الإرجاع",
                            "event_date": now,
                        }, session=tx_session)
                        doc["return_request_id"] = ret["id"]
                        await db.defective_goods.update_one(
                            {"id": doc["id"]}, {"$set": {"return_request_id": ret["id"]}},
                            session=tx_session)
            break
        except HTTPException:
            raise
        except PyMongoError:
            if attempt == 4:
                raise
            continue
    doc.pop("_id", None)
    return doc

@app.put("/api/defective-products/{item_id}", deprecated=True)
async def defective_products_update(item_id: str, data: dict, admin: dict = Depends(get_tenant_admin)):
    allowed = {"status", "action", "notes", "reason", "supplier_id", "supplier_name"}
    updates = {k: v for k, v in data.items() if k in allowed}
    if "status" in updates and updates["status"] not in (
            "pending", "in_progress", "completed", "cancelled",
            "pending_inspection", "confirmed_defective", "not_defective"):
        raise HTTPException(status_code=400, detail="حالة غير صالحة")
    updates["updated_at"] = datetime.now(timezone.utc).isoformat()
    res = await db.defective_goods.update_one({"id": item_id}, {"$set": updates})
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="العنصر غير موجود")
    return await db.defective_goods.find_one({"id": item_id}, {"_id": 0})

@app.delete("/api/defective-products/{item_id}", deprecated=True)
async def defective_products_delete(item_id: str, restore_stock: bool = False, admin: dict = Depends(get_tenant_admin)):
    from pymongo.errors import PyMongoError
    for attempt in range(5):
        try:
            async with await client.start_session() as tx_session:
                async with tx_session.start_transaction():
                    goods = await db.defective_goods.find_one({"id": item_id}, session=tx_session)
                    if not goods:
                        raise HTTPException(status_code=404, detail="العنصر غير موجود")
                    if restore_stock and goods.get("product_id"):
                        product = await db.products.find_one({"id": goods["product_id"]}, {"_id": 0}, session=tx_session)
                        if product:
                            stock_field = "quantity" if "quantity" in product else "stock"
                            await db.products.update_one(
                                {"id": goods["product_id"]},
                                {"$inc": {stock_field: goods.get("quantity", 0)}},
                                session=tx_session)
                    await db.defective_goods.delete_one({"id": item_id}, session=tx_session)
                    await db.defective_inspections.delete_many({"defective_goods_id": item_id}, session=tx_session)
                    await db.expenses.delete_many(
                        {"reference_type": "defective_goods", "reference_id": item_id},
                        session=tx_session)
            break
        except HTTPException:
            raise
        except PyMongoError:
            if attempt == 4:
                raise
            continue
    return {"message": "تم الحذف"}

# ── Misc aliases ──
@app.get("/api/cash/accounts")
async def cash_accounts_alias(user: dict = Depends(get_current_user)):
    return await db.cash_boxes.find({}, {"_id": 0}).to_list(100)

@app.get("/api/recharges", deprecated=True)
async def recharges_list_alias(limit: int = 100, user: dict = Depends(get_current_user)):
    return await db.recharges.find({}, {"_id": 0}).sort("created_at", -1).limit(min(limit, 1000)).to_list(min(limit, 1000))

@app.put("/api/repairs/{repair_id}")
async def repair_update_alias(repair_id: str, data: dict, user: dict = Depends(get_current_user)):
    # p492: the tracking page uses this alias — enforce the same RBAC and
    # validation as PUT /repairs/tickets/{id} (previously any authenticated
    # user could rewrite any ticket field, including invoice links)
    from utils.permissions import create_permission_checker
    from routes.repair_routes import apply_ticket_update
    await create_permission_checker(db, get_current_user)("repairs.edit")(user)
    ticket = await db.repair_tickets.find_one({"id": repair_id}, {"_id": 0})
    if not ticket:
        raise HTTPException(status_code=404, detail="التذكرة غير موجودة")
    return await apply_ticket_update(db, ticket, data, user.get("name", ""))

# ============ END ROUND 4 ============

# Serve uploaded files (product/purchase images) — StaticFiles was imported but never
# mounted, so every /api/static/uploads/* URL returned 404 (audit P1 fix)
app.mount("/api/static", StaticFiles(directory=ROOT_DIR / "static"), name="static")


# P677 Wave 5: auto-apply pending tenant/template migrations once per migration set.
# Non-blocking background task guarded by a cross-process lease; failures never break boot.
@app.on_event("startup")
async def _p677_auto_migrations_startup():
    try:
        import asyncio as _aio
        import logging as _lg

        async def _run_startup_migrations():
            try:
                from services.migrations_runner import auto_startup_migrations
                r = await auto_startup_migrations()
                _lg.getLogger(__name__).info("P677 auto migrations result: skipped=%s dbs=%s",
                                             r.get("skipped"), len(r.get("databases", {})))
            except Exception as _me:
                _lg.getLogger(__name__).warning("P677 auto migrations skipped on error: %s", _me)

        _aio.create_task(_run_startup_migrations())
    except Exception:
        pass


# P678: aggregated lightweight onboarding status for the E-Commerce Hub quick-start card.
@app.get("/api/ecom/onboarding-status")
async def get_ecom_onboarding_status(current_user: dict = Depends(get_current_user)):
    tid = current_user.get("tenant_id")
    if not tid:
        raise HTTPException(status_code=400, detail="Tenant context required")
    from config.database import get_tenant_db as _get_tdb_ecom, main_db as _mdb_ecom
    tdb = _get_tdb_ecom(tid)
    tdoc = await _mdb_ecom.saas_tenants.find_one({"id": tid}, {"_id": 0, "plan_id": 1, "business_type": 1}) or {}
    plan = await _mdb_ecom.saas_plans.find_one({"id": tdoc.get("plan_id")}, {"_id": 0, "name": 1, "name_ar": 1, "features.has_ecommerce": 1}) or {}
    st = await tdb.store_settings.find_one({}, {"_id": 0, "enabled": 1, "store_slug": 1, "store_name": 1, "delivery_rates": 1, "delivery_fee": 1}) or {}
    integrations_count = await tdb.ecom_integrations.count_documents({})
    orders_count = await tdb.ecom_orders.count_documents({})
    products_count = await tdb.products.count_documents({})
    delivery_rates = st.get("delivery_rates")
    delivery_configured = bool(
        (isinstance(delivery_rates, dict) and len(delivery_rates) > 0)
        or (isinstance(delivery_rates, list) and len(delivery_rates) > 0)
        or st.get("delivery_fee") is not None
    )
    return {
        "plan_name": plan.get("name") or "",
        "plan_name_ar": plan.get("name_ar") or "",
        "plan_has_ecommerce": bool(((plan.get("features") or {}).get("has_ecommerce"))),
        "integrations_count": integrations_count,
        "store_has_settings": bool(st),
        "store_enabled": bool(st.get("enabled")),
        "store_slug": st.get("store_slug") or "",
        "store_name": st.get("store_name") or "",
        "delivery_configured": delivery_configured,
        "orders_count": orders_count,
        "products_count": products_count,
    }
