"""SaaS Schemas - Pydantic models for SaaS routes"""
import re
from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator


# RFC-pragmatic regex: requires `local@domain.tld` with a 2+ char TLD.
# Rejects single-token addresses like `FOAD@FOAD` that the stdlib `email`
# spec technically allows but no public mail provider accepts.
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


def _validate_email(value: Optional[str]) -> Optional[str]:
    """Reusable email validator — None passes through (for partial updates)."""
    if value is None or value == "":
        return value
    cleaned = value.strip().lower()
    if not _EMAIL_RE.match(cleaned):
        raise ValueError("صيغة البريد الإلكتروني غير صحيحة — يجب أن يحتوي على نطاق صالح (مثل user@example.com)")
    return cleaned


def _finite_money(value, label="المبلغ", maximum=None):
    """p574: money fields must be finite and non-negative — NaN/Inf prices
    were stored (200) and later poisoned agent commissions with NaN; negative
    prices inverted the commission math. None passes through (updates)."""
    import math
    if value is None:
        return value
    try:
        f = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} غير صالح")
    if not math.isfinite(f):
        raise ValueError(f"{label} غير صالح")
    if f < 0:
        raise ValueError(f"{label} يجب ألا يكون سالباً")
    if maximum is not None and f > maximum:
        raise ValueError(f"{label} يتجاوز الحد الأقصى ({maximum})")
    return f


class PlanFeatures(BaseModel):
    max_products: int = 100
    max_users: int = 3
    max_warehouses: int = 1
    has_pos: bool = True
    has_inventory: bool = True
    has_reports: bool = True
    has_multi_warehouse: bool = False
    has_api_access: bool = False
    has_ecommerce: bool = False
    has_woocommerce: bool = False
    has_advanced_reports: bool = False
    has_employee_management: bool = False
    has_debt_management: bool = True
    has_customer_loyalty: bool = False
    has_supplier_management: bool = True
    has_email_notifications: bool = False
    has_sms_notifications: bool = False


class PlanCreate(BaseModel):
    name: str
    name_ar: str = ""
    description: str = ""
    description_ar: str = ""
    monthly_price: float = 0
    yearly_price: float = 0
    six_month_price: float = 0
    features: PlanFeatures = Field(default_factory=PlanFeatures)
    business_type: str = ""  # p264: suggested business profile for tenants on this plan
    is_active: bool = True
    sort_order: int = 0
    is_popular: bool = False
    badge: str = ""
    badge_ar: str = ""
    commission_rate: float = 10.0

    @field_validator("monthly_price", "yearly_price", "six_month_price")
    @classmethod
    def _validate_plan_prices(cls, v: float) -> float:
        return _finite_money(v, "سعر الخطة")

    @field_validator("commission_rate")
    @classmethod
    def _validate_plan_commission_rate(cls, v: float) -> float:
        return _finite_money(v, "نسبة العمولة", maximum=100.0)


class PlanUpdate(BaseModel):
    name: Optional[str] = None
    name_ar: Optional[str] = None
    description: Optional[str] = None
    description_ar: Optional[str] = None
    monthly_price: Optional[float] = None
    yearly_price: Optional[float] = None
    six_month_price: Optional[float] = None
    features: Optional[PlanFeatures] = None
    business_type: Optional[str] = None
    is_active: Optional[bool] = None
    sort_order: Optional[int] = None
    is_popular: Optional[bool] = None
    badge: Optional[str] = None
    badge_ar: Optional[str] = None
    commission_rate: Optional[float] = None

    @field_validator("monthly_price", "yearly_price", "six_month_price")
    @classmethod
    def _validate_plan_update_prices(cls, v):
        return _finite_money(v, "سعر الخطة")

    @field_validator("commission_rate")
    @classmethod
    def _validate_plan_update_commission_rate(cls, v):
        return _finite_money(v, "نسبة العمولة", maximum=100.0)


class PlanResponse(BaseModel):
    id: str
    name: str
    name_ar: str = ""
    description: str = ""
    description_ar: str = ""
    monthly_price: float = 0
    yearly_price: float = 0
    six_month_price: float = 0
    features: dict = {}
    business_type: str = ""
    is_active: bool = True
    sort_order: int = 0
    is_popular: bool = False
    badge: str = ""
    badge_ar: str = ""
    commission_rate: float = 10.0
    created_at: Optional[str] = None


class TenantStats(BaseModel):
    products: int = 0
    users: int = 0
    sales: int = 0


class TenantCreate(BaseModel):
    name: str
    email: str
    password: str
    phone: str = ""
    company_name: str = ""
    plan_id: str
    subscription_type: str = "monthly"
    agent_id: Optional[str] = None
    business_type: str = "retail"
    role: str = "admin"
    with_pizzeria_template: bool = False

    @field_validator("name")
    @classmethod
    def _validate_create_name(cls, v: str) -> str:
        # p622-001: normalize whitespace on every API creation path —
        # a space-padded name ("  test-x") dodges the ^TEST- counter doctrine
        # and pollutes receipts/headers. The reserved-prefix REJECTION lives
        # on the public register path only (admin fixtures legitimately use
        # TEST-* names — core-suite conftest creates them via the admin API).
        v = (v or "").strip()
        if not v:
            raise ValueError("اسم النشاط مطلوب")
        return v

    @field_validator("email")
    @classmethod
    def _validate_create_email(cls, v: str) -> str:
        return _validate_email(v)

    @field_validator("subscription_type")
    @classmethod
    def _validate_create_subscription_type(cls, value: str) -> str:
        # p570: TenantCreate fed three creators (super-admin, public register,
        # agent self-service); only SubscriptionPayment had the whitelist, so
        # an unsupported cycle stored "weekly" and silently mapped to a yearly
        # expiry with a zero commission price.
        if value not in {"monthly", "6months", "yearly"}:
            raise ValueError("Unsupported subscription type")
        return value


class TenantUpdate(BaseModel):
    business_type: Optional[str] = None
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    company_name: Optional[str] = None
    plan_id: Optional[str] = None
    is_active: Optional[bool] = None
    notes: Optional[str] = None
    features_override: Optional[dict] = None
    limits_override: Optional[dict] = None
    recharge_mode: Optional[str] = None
    self_bridge_url: Optional[str] = None
    self_bridge_api_key: Optional[str] = None

    @field_validator("email")
    @classmethod
    def _validate_update_email(cls, v: Optional[str]) -> Optional[str]:
        return _validate_email(v)


class TenantResponse(BaseModel):
    id: str
    short_id: Optional[str] = None
    name: str
    email: str
    phone: str = ""
    company_name: str = ""
    plan_id: Optional[str] = None
    plan_name: str = ""
    agent_id: Optional[str] = None
    agent_name: str = ""
    is_active: bool = True
    is_trial: bool = False
    trial_ends_at: Optional[str] = None
    subscription_type: str = "monthly"
    subscription_starts_at: Optional[str] = None
    subscription_ends_at: Optional[str] = None
    features_override: dict = {}
    limits_override: dict = {}
    notes: str = ""
    stats: TenantStats = Field(default_factory=TenantStats)
    business_type: str = "retail"
    is_permanent_test: bool = False  # p265: badge permanent demo accounts
    is_test: bool = False  # p621: مستأجر وهمي للتطوير — خارج عدّادات المشتركين الحقيقيين
    database_initialized: bool = False
    created_at: Optional[str] = None
    recharge_mode: str = "owner_bridge"
    self_bridge_url: str = ""
    self_bridge_api_key: str = ""

    @field_validator("self_bridge_api_key", mode="before")
    @classmethod
    def _decrypt_bridge_key(cls, v):
        # p226: stored value may be AES-GCM encrypted — transparent decrypt.
        if isinstance(v, str) and v.startswith("v1."):
            try:
                from services.crypto_fields import decrypt_field
                return decrypt_field(v)
            except Exception:  # noqa: BLE001
                return ""
        return v

    model_config = ConfigDict(from_attributes=True)


class SubscriptionPayment(BaseModel):
    amount: float = Field(gt=0, allow_inf_nan=False)
    payment_method: str = "cash"
    subscription_type: str = "monthly"
    notes: str = ""
    transaction_id: str = ""

    @field_validator("subscription_type")
    @classmethod
    def validate_subscription_type(cls, value: str) -> str:
        if value not in {"monthly", "6months", "yearly"}:
            raise ValueError("Unsupported subscription type")
        return value

    @field_validator("transaction_id")
    @classmethod
    def normalize_transaction_id(cls, value: str) -> str:
        value = (value or "").strip()
        if len(value) > 128:
            raise ValueError("Transaction ID is too long")
        return value


class SubscriptionPaymentResponse(BaseModel):
    id: str
    payment_code: str = ""  # p266
    tenant_id: str
    tenant_name: str = ""
    amount: float
    payment_method: str = "cash"
    subscription_type: str = "monthly"
    period_start: Optional[str] = None
    period_end: Optional[str] = None
    notes: str = ""
    transaction_id: str = ""
    created_by: str = ""
    created_at: Optional[str] = None


class AgentPermissions(BaseModel):
    can_view_tenants: bool = True
    can_create_tenants: bool = False
    can_edit_tenants: bool = False
    can_delete_tenants: bool = False
    can_view_reports: bool = True
    can_export_reports: bool = False
    can_view_subscriptions: bool = True
    can_edit_subscriptions: bool = False
    can_manage_plans: bool = False
    can_view_payments: bool = True
    can_collect_payments: bool = False
    can_manage_payouts: bool = False
    can_provide_support: bool = True
    can_create_sub_agents: bool = False
    can_manage_sub_agents: bool = False
    can_view_system_stats: bool = False
    can_manage_features: bool = False


class AgentCreate(BaseModel):
    name: str
    email: str
    password: str
    phone: str = ""
    company_name: str = ""
    address: str = ""
    agent_type: str = "assistant"
    commission_rate: float = Field(default=10.0, ge=0, le=100, allow_inf_nan=False)
    commission_fixed: float = Field(default=0, ge=0, allow_inf_nan=False)
    credit_limit: float = Field(default=100000, ge=0, allow_inf_nan=False)
    region: str = ""
    permissions: Optional[dict] = None
    assigned_tenant_ids: List[str] = []
    notes: str = ""
    is_active: bool = True

    @field_validator("email")
    @classmethod
    def _validate_agent_email(cls, value: str) -> str:
        return _validate_email(value)

    @field_validator("password")
    @classmethod
    def _validate_agent_password(cls, value: str) -> str:
        if not value or len(value) < 8:
            raise ValueError("كلمة المرور يجب أن تكون 8 أحرف على الأقل")
        return value


class AgentUpdate(BaseModel):
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    company_name: Optional[str] = None
    address: Optional[str] = None
    agent_type: Optional[str] = None
    commission_rate: Optional[float] = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    commission_fixed: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    credit_limit: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    region: Optional[str] = None
    permissions: Optional[dict] = None
    assigned_tenant_ids: Optional[List[str]] = None
    notes: Optional[str] = None
    is_active: Optional[bool] = None

    @field_validator("email")
    @classmethod
    def _validate_agent_update_email(cls, value: Optional[str]) -> Optional[str]:
        return _validate_email(value)


class AgentResponse(BaseModel):
    id: str
    agent_code: str = ""  # p266/p269
    name: str
    email: str
    phone: str = ""
    company_name: str = ""
    address: str = ""
    agent_type: str = "assistant"
    commission_rate: float = 10.0
    commission_fixed: float = 0
    credit_limit: float = 100000
    region: str = ""
    permissions: dict = {}
    assigned_tenant_ids: list = []
    total_earnings: float = 0
    pending_earnings: float = 0
    paid_earnings: float = 0
    tenants_count: int = 0
    notes: str = ""
    is_active: bool = True
    level_id: Optional[str] = None
    parent_agent_id: Optional[str] = None
    created_at: Optional[str] = None


class AgentTransactionCreate(BaseModel):
    type: str
    amount: float = Field(gt=0, allow_inf_nan=False)
    tenant_id: Optional[str] = None
    notes: str = Field(default="", max_length=1000)  # p579-005

    @field_validator("type")
    @classmethod
    def _validate_transaction_type(cls, value: str) -> str:
        if value not in {"commission", "payout"}:
            raise ValueError("نوع الحركة غير مدعوم")
        return value


class AgentTransactionResponse(BaseModel):
    id: str
    agent_id: str
    type: str
    amount: float
    tenant_id: Optional[str] = None
    tenant_name: str = ""
    notes: str = ""
    created_at: Optional[str] = None


class AgentLoginRequest(BaseModel):
    email: str
    password: str
