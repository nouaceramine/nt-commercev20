# p186: Restaurant mode — tables + kitchen orders (POS adaptation, not a new module)
from fastapi import APIRouter, Body, Depends, HTTPException
from utils.sale_sanitize import finite_or_zero
from utils.permissions import create_permission_checker
from services.reporting import (
    active_sales_window, created_at_window, effective_payment_methods,
)  # P654
from pydantic import BaseModel, Field
from typing import Optional, List
from datetime import datetime, timezone, timedelta
import uuid
import re
import asyncio  # p494: تراجع قصير في حلقات الادعاء الذري
import secrets  # p323: rotating QR table tokens
import logging
import math

logger = logging.getLogger(__name__)


# ============ p666: برنامج العمال — أجر بفترة (يومي/أسبوعي/شهري) + دوام + بوابة رصيد QR ============

# قاسم التحويل للمعدل اليومي الفعّال: الأسبوع = 6 أيام عمل، الشهر = 30 يومًا
# (مقام ثابت متوقَّع — مثل عرف payroll_mode الشهري لكن بلا تذبذب أيام الشهر).
WAGE_PERIOD_DIVISORS = {"daily": 1, "weekly": 6, "monthly": 30}
WAGE_PERIODS = tuple(WAGE_PERIOD_DIVISORS)  # ("daily", "weekly", "monthly")


def _pos_order_remaining(o: dict) -> float:
    """p671: outstanding balance of a kitchen order from items/discount/payments."""
    items = o.get("items") if isinstance(o.get("items"), list) else []
    total = 0.0
    for i in items:
        if isinstance(i, dict):
            total += float(i.get("quantity") or 0) * float(i.get("unit_price") or 0)
    disc_obj = o.get("discount") if isinstance(o.get("discount"), dict) else {}
    try:
        disc = float(disc_obj.get("amount") or 0)
    except (TypeError, ValueError):
        disc = 0.0
    final_total = round(max(0.0, round(total, 2) - disc), 2)
    pays = o.get("payments") if isinstance(o.get("payments"), list) else []
    paid_sum = round(sum(float(p.get("amount") or 0) for p in pays if isinstance(p, dict)), 2)
    if o.get("payment_status") == "paid" and not pays:
        return 0.0
    return round(max(0.0, final_total - min(paid_sum, final_total)), 2)


def _edit_discount_amount(disc_obj, new_subtotal) -> float:
    """p671: recompute discount on edited subtotal — percent discounts stay percent."""
    if not isinstance(disc_obj, dict) or not disc_obj:
        return 0.0
    if disc_obj.get("type") == "percent":
        try:
            dv = float(disc_obj.get("value") or 0)
        except (TypeError, ValueError):
            dv = 0.0
        if not math.isfinite(dv):
            dv = 0.0
        dv = min(100.0, max(0.0, dv))
        return round(min(new_subtotal, round(new_subtotal * dv / 100.0, 2)), 2)
    try:
        da = float(disc_obj.get("amount") or 0)
    except (TypeError, ValueError):
        da = 0.0
    if not math.isfinite(da):
        da = 0.0
    return round(min(new_subtotal, max(0.0, da)), 2)


class BulkServeIn(BaseModel):
    older_than_minutes: int = 120


def effective_daily_wage(amount, period="daily"):
    """p666: المعدل اليومي الفعّال من أجر الفترة.

    amount: أجر الفترة (يوم/أسبوع/شهر) — يرجع أجر يوم الحضور الواحد.
    فترة مجهولة أو مبلغ غير موجب/فوق السقف ⇒ ValueError (المسار يحوّله 400).
    """
    if period not in WAGE_PERIOD_DIVISORS:
        raise ValueError("فترة الأجر يجب أن تكون daily أو weekly أو monthly")
    x = finite_or_zero(amount)
    if x <= 0 or x > 1e12:
        raise ValueError("الأجر يجب أن يكون أكبر من صفر وضمن الحد المسموح")
    return round(x / WAGE_PERIOD_DIVISORS[period], 2)


def _worker_eff_daily(w: dict) -> float:
    """p672: المعدل اليومي المعتمد فعليًا للاستحقاق (يحترم أجر الأسبوع/الشهر المخزن)."""
    w = w or {}
    base = w.get("wage_amount") if w.get("wage_amount") is not None else w.get("daily_wage")
    val = finite_or_zero(base)
    if val <= 0:
        return 0.0
    div = WAGE_PERIOD_DIVISORS.get(str(w.get("wage_period") or "daily"), 1)
    return round(val / div, 2)


_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def clean_hhmm(v):
    """p666: وقت الدوام «HH:MM» — الفارغ يمرّ (بلا دوام)، غير المطابق ⇒ ValueError."""
    s = (v or "").strip()
    if not s:
        return ""
    if not _HHMM_RE.match(s):
        raise ValueError("صيغة الوقت يجب أن تكون HH:MM")
    return s


def clean_work_days(days):
    """p666: أيام العمل بصيغة JS (0=الأحد … 6=السبت) — فريدة مرتبة، None ⇒ []."""
    if days is None:
        return []
    # صارم: أعداد صحيحة JSON فقط (لا نصوص "1" ولا bool) — إدخال مشوّه = رفض صريح
    try:
        vals = list(days)
    except TypeError:
        raise ValueError("أيام العمل يجب أن تكون أرقامًا من 0 إلى 6")
    if any(not isinstance(d, int) or isinstance(d, bool) or d < 0 or d > 6
           for d in vals):
        raise ValueError("أيام العمل يجب أن تكون أرقامًا من 0 إلى 6")
    return sorted(set(vals))


def _wfin_cap(v):
    """p666: تثبيت مبلغ عند السقف — نفس عقيدة _fnum (p599-001) لكن نقي للاختبار."""
    x = finite_or_zero(v)
    return max(-1e12, min(1e12, x))


def compute_worker_fin(present_dates, daily_wage, advances, payouts):
    """p666: نواة احتساب رصيد العامل — نقية قابلة للاختبار، تتقاسمها
    مسارات الإدارة وبوابة QR العامة حتى لا ينحرف رصيدان لعامل واحد.

    present_dates: تواريخ الحضور (قد تتكرر مخزنًا — تُحسب الأيام المميزة
    نصية التاريخ فقط، عقيدة p637-005). المبالغ الخام قد تكون مسمومة.
    """
    wage = _wfin_cap(daily_wage)
    days = len({d for d in (present_dates or []) if isinstance(d, str)})
    accrued = round(days * wage, 2)
    adv = round(sum(_wfin_cap(a) for a in (advances or [])), 2)
    pay = round(sum(_wfin_cap(p) for p in (payouts or [])), 2)
    return {
        "present_days": days,
        "wages_accrued": accrued,
        "advances_total": adv,
        "payouts_total": pay,
        "balance": round(accrued - adv - pay, 2),
    }


# ============ p667: صفحة التكاليف الموحدة + طلبات التوظيف العامة ============

# نفس خريطة p167 (expenses/estimated-cost) — مصدر واحد للحقيقة
_RECURRING_PER_DAYS = {"weekly": 7.0, "monthly": 30.0, "quarterly": 90.0,
                       "yearly": 365.0}


def recurring_cost_shares(amount, period):
    """p667: (الحصة اليومية، المعادل الشهري) لمصروف دوري.

    «التكلفة اليومية حسب الشهرية»: الشهري ÷ 30، الأسبوعي ÷ 7،
    الربعي ÷ 90، السنوي ÷ 365؛ فترة مجهولة تُعامل شهرية (fail-safe)."""
    x = finite_or_zero(amount)
    days = _RECURRING_PER_DAYS.get(period or "monthly", 30.0)
    return round(x / days, 2), round(x * 30.0 / days, 2)


JOB_APPLICATION_STATUSES = ("new", "contacted", "hired", "rejected")


class JobApplicationIn(BaseModel):
    """p667: طلب توظيف من الرابط العام — بلا أي مصادقة."""
    name: str = Field(max_length=200)
    phone: str = Field(max_length=50)
    position: Optional[str] = Field(default="", max_length=100)
    age: Optional[int] = Field(default=None, ge=14, le=100)
    experience: Optional[str] = Field(default="", max_length=500)
    notes: Optional[str] = Field(default="", max_length=500)
    marital_status: Optional[str] = Field(default="", max_length=20)  # p673: متزوج | أعزب
    photo: Optional[str] = Field(default="", max_length=700000)  # p673: صورة اختيارية (data URL مضغوطة)
    # مصيدة الروبوتات: حقل مخفي في النموذج — تعبئته = بوت، ننجح صمتًا بلا تخزين
    website: Optional[str] = Field(default="", max_length=200)


def clean_phone(v):
    """p667: هاتف المتقدم — 8..15 رقمًا مع + اختيارية، بلا حروف."""
    s = re.sub(r"[\s\-.()]", "", (v or "").strip())
    if not re.fullmatch(r"\+?\d{8,15}", s):
        raise ValueError("رقم هاتف غير صالح")
    return s


class TableCreate(BaseModel):
    name: str
    seats: int = 4
    zone: Optional[str] = None


class ReservationIn(BaseModel):
    # p370: حجز طاولة مسبق
    table_id: str
    customer_name: str
    customer_phone: Optional[str] = None
    reserved_for: str  # ISO — الموعد بلا منطقة يُفترض توقيت الجزائر
    party_size: int = 2
    notes: Optional[str] = None


class ReservationStatusIn(BaseModel):
    status: str  # seated | cancelled | no_show


class TableUpdate(BaseModel):
    name: Optional[str] = None
    seats: Optional[int] = None
    zone: Optional[str] = None


class KitchenItem(BaseModel):
    product_name: str
    quantity: float = 1
    note: Optional[str] = None
    variant: Optional[dict] = None  # p184
    product_id: Optional[str] = (
        None  # p311: enables loading a table order back into the POS cart
    )
    unit_price: Optional[float] = None  # p311: server-side price snapshot (QR orders)
    modifiers: Optional[List[dict]] = None  # p311: structured modifier choices
    removed_ingredients: Optional[List[dict]] = None  # p621: «بدون» — مكوّنات يحذفها الزبون
    takeaway: Optional[bool] = False  # p643: سفري — صنف يُؤخذ مع الزبون؛ يُفصل في وصل المطبخ عن أصناف الطاولة


class ExtrasManagerUpdate(BaseModel):
    # p621: تحديث إضافات/محذوفات منتج من صفحة «الإضافات والمحذوفات»
    modifier_groups: Optional[List[dict]] = None
    removable_ingredients: Optional[List[dict]] = None


class KitchenOrderCreate(BaseModel):
    table_id: Optional[str] = None
    items: List[KitchenItem]
    notes: Optional[str] = None
    customer_phone: Optional[str] = None  # p315: إشعار واتساب عند الجاهزية
    source: Optional[str] = (
        None  # p338: pos | waiter | kitchen — qr/delivery تُضبط تلقائيًا في مساريهما
    )
    scheduled_for: Optional[str] = None  # p337: طلبية مجدولة — موعد التجهيز (ISO)
    remind_days: Optional[int] = 1  # p337: تذكير قبل الموعد بيوم أو ثلاثة
    reprint: Optional[bool] = True  # p640: التعديل الصامت — الواجهة ترسل False كي لا يُعاد طبع وصل المطبخ
    print_ticket: Optional[bool] = True  # p642: تأكيد الطلب دون طبع وصل المطبخ عند False


class DiscountIn(BaseModel):
    # p337: خصم على طلب مطبخ — نسبة/مبلغ مباشر أو كوبون من وحدة promotions
    type: Optional[str] = None  # percent | amount
    value: Optional[float] = None
    code: Optional[str] = None
    reason: Optional[str] = None


def _first_present(doc: dict, fields) -> "Optional[float]":
    """First field whose value is not None (an explicit 0 is a real value)."""
    for f in fields:
        v = doc.get(f)
        if v is not None:
            return v
    return None


def _promo_out_of_window(promo: dict) -> bool:
    """p565: honor the coupon date window if the doc carries one.
    start-ish fields (start_date/valid_from) in the future or end-ish fields
    (end_date/valid_until/expiry_date/expires_at) in the past ⇒ out of window.
    Accepts ISO dates or datetimes; unparseable values are ignored (legacy
    docs keep working)."""
    from datetime import date as _date_cls

    def _as_moment(v):
        if isinstance(v, datetime):
            return v
        if isinstance(v, str) and v.strip():
            s = v.strip().replace("Z", "+00:00")
            try:
                return datetime.fromisoformat(s)
            except ValueError:
                try:
                    return datetime.combine(_date_cls.fromisoformat(s[:10]), datetime.min.time())
                except ValueError:
                    return None
        return None

    now = datetime.now(timezone.utc)
    for f in ("start_date", "valid_from"):
        m = _as_moment(promo.get(f))
        if m is not None:
            if m.tzinfo is None:
                m = m.replace(tzinfo=timezone.utc)
            if m > now:
                return True
    for f in ("end_date", "valid_until", "expiry_date", "expires_at"):
        m = _as_moment(promo.get(f))
        if m is not None:
            if m.tzinfo is None:
                m = m.replace(tzinfo=timezone.utc)
            # a bare date ends at the END of that day
            if m.hour == 0 and m.minute == 0 and m.second == 0 and m.microsecond == 0:
                m = m + timedelta(days=1)
            if m <= now:
                return True
    return False


class OrderSettingsIn(BaseModel):
    # p336: إعدادات طلبات المطعم — نمط الدفع
    payment_mode: Optional[str] = None  # prepaid | postpaid — p652: اختياري للسماح بتحديث payroll_mode وحده
    require_open_session: Optional[bool] = None  # p637: منع البيع بدون حصة عمل مفتوحة
    visible_family_ids: Optional[List[str]] = None  # p642: العائلات الظاهرة في POS المطعم (فارغة/None = الكل)
    auto_serve_minutes: Optional[int] = None  # p643: جاهزية تلقائية بعد طبع وصل المطبخ بـ N دقيقة (0/None = يدوي)
    payroll_mode: Optional[str] = None  # p652/F8: daily (افتراضي) | monthly


class PayBody(BaseModel):
    # p336: تأكيد دفع طلب مطبخ
    receipt: Optional[bool] = True  # p642: طبع وصل الكاشير عند الدفع — اختياري
    method: str = "cash"  # cash | card | debt
    customer_phone: Optional[str] = None  # p356: ولاء — هاتف الزبون عند الدفع
    received: Optional[float] = None  # p643: المبلغ المستلم من الزبون نقدًا — يُحسب منه الباقي المُرجَع
    item_indexes: Optional[List[int]] = (
        None  # p366: تقسيم الفاتورة — فهارس العناصر في هذه الدفعة (None = كل غير المدفوع)
    )


class NeighborIn(BaseModel):
    # p335: حساب جار (مؤسسة/محل مجاور) — طلبات B2B بأسعار خاصة ودين/كاش
    name: str
    manager_name: Optional[str] = None
    phone: Optional[str] = None
    payment: str = "debt"  # debt (دين شهري) | cash
    discount_pct: float = 0  # خصم عام % على كل الأسعار
    prices: Optional[dict] = None  # product_id -> سعر خاص (يتقدم على الخصم)
    notes: Optional[str] = None


class NeighborUpdate(BaseModel):
    name: Optional[str] = None
    manager_name: Optional[str] = None
    phone: Optional[str] = None
    payment: Optional[str] = None
    discount_pct: Optional[float] = None
    prices: Optional[dict] = None
    is_active: Optional[bool] = None
    notes: Optional[str] = None


class NeighborSettle(BaseModel):
    amount: float
    notes: Optional[str] = None


class NeighborOrderItem(BaseModel):
    product_id: str
    quantity: float
    note: Optional[str] = None


class NeighborOrderCreate(BaseModel):
    items: List[NeighborOrderItem]
    ordered_by: Optional[str] = None  # اسم العامل الطالب
    notes: Optional[str] = None


class DeliveryItem(BaseModel):
    # p316: عنصر طلب توصيل — الكاشير مصدر موثوق (مثل مسار طلب المطبخ)
    product_id: Optional[str] = None
    product_name: str
    quantity: float = 1
    unit_price: float = 0
    note: Optional[str] = None
    modifiers: Optional[List[dict]] = None
    removed_ingredients: Optional[List[dict]] = None  # p621: «بدون»


class DeliveryOrderCreate(BaseModel):
    # p316: طلب توصيل مطعم — يولّد طلب مطبخ مرافقًا (source=delivery)
    customer_name: str
    customer_phone: Optional[str] = None
    address: Optional[str] = None
    items: List[DeliveryItem]
    delivery_fee: float = 0
    driver_name: Optional[str] = None
    notes: Optional[str] = None
    print_ticket: Optional[bool] = True  # p642: تأكيد طلب التوصيل دون طبع وصل المطبخ عند False


class DeliveryStatusUpdate(BaseModel):
    status: str  # pending | ready | out_for_delivery | delivered | cancelled
    driver_name: Optional[str] = None
    reason: Optional[str] = None


class DeliveryCollect(BaseModel):
    sale_id: str


class StatusUpdate(BaseModel):
    status: str  # pending | preparing | served | cancelled


class CheckoutBody(BaseModel):
    sale_id: Optional[str] = None


class ModifierOption(BaseModel):
    name: str
    price_delta: float = 0
    product_id: Optional[str] = (
        None  # p308: مكوّن مخزون مرتبط يُخصم عند البيع (مثلاً جبن إضافي)
    )
    qty: float = 1  # كمية المكوّن لكل وحدة طبق


class ModifierGroup(BaseModel):
    name: str
    required: bool = False
    max_select: int = 1
    options: List[ModifierOption] = []


class ModifierGroupsBody(BaseModel):
    groups: List[ModifierGroup]


class SocialLinksIn(BaseModel):
    # p334: روابط التواصل الاجتماعي للمطعم — تُعرض للزبون في صفحة QR
    instagram: Optional[str] = None
    facebook: Optional[str] = None
    tiktok: Optional[str] = None
    google_maps: Optional[str] = None
    whatsapp: Optional[str] = None
    website: Optional[str] = None


def _now():
    return datetime.now(timezone.utc)


def _clean_phone(raw):
    # p315: تطبيع رقم جزائري — أرقام فقط بصيغة دولية، وإلا None
    if not raw:
        return None
    import re

    d = re.sub(r"\D", "", str(raw))
    if d.startswith("00213"):
        d = d[2:]
    elif d.startswith("0"):
        d = "213" + d[1:]
    return d if 8 <= len(d) <= 15 else None


def create_restaurant_routes(db, get_current_user, get_tenant_admin) -> dict:
    router = APIRouter(prefix="/restaurant", tags=["restaurant"])

    # Resolve collections per-call: _TenantDBProxy routes via ContextVar,
    # capturing collections at factory time would bind them to main_db forever.
    def _tables():
        return db.restaurant_tables

    def _orders():
        return db.kitchen_orders

    # p639: factory-scope Mongo numeric guard (hoisted from _zreport_agg's
    # p635 local) — text/NaN/±Inf stored operands read as 0, finite beyond
    # ±1e12 clamped. One poisoned stored order must never 500 nor lie on
    # any report endpoint sharing the _bill formula family.
    def _mnum(expr, cap=1e12):
        return {
            "$cond": [
                {"$and": [
                    {"$isNumber": expr},
                    {"$gte": [expr, -cap]},
                    {"$lte": [expr, cap]},
                ]},
                expr,
                {"$cond": [
                    {"$and": [
                        {"$isNumber": expr},
                        {"$gt": [expr, cap]},
                        {"$lt": [expr, 1e308]},
                    ]},
                    cap,
                    {"$cond": [
                        {"$and": [
                            {"$isNumber": expr},
                            {"$lt": [expr, -cap]},
                            {"$gt": [expr, -1e308]},
                        ]},
                        -cap,
                        0,
                    ]},
                ]},
            ]
        }

    # p639: factory-scope Mongo numeric guard (hoisted from _zreport_agg's
    # p635 local) — text/NaN/±Inf stored operands read as 0, finite beyond
    # ±1e12 clamped. One poisoned stored order must never 500 nor lie on
    # any report endpoint sharing the _bill formula family.
    def _mnum(expr, cap=1e12):
        return {
            "$cond": [
                {"$and": [
                    {"$isNumber": expr},
                    {"$gte": [expr, -cap]},
                    {"$lte": [expr, cap]},
                ]},
                expr,
                {"$cond": [
                    {"$and": [
                        {"$isNumber": expr},
                        {"$gt": [expr, cap]},
                        {"$lt": [expr, 1e308]},
                    ]},
                    cap,
                    {"$cond": [
                        {"$and": [
                            {"$isNumber": expr},
                            {"$lt": [expr, -cap]},
                            {"$gt": [expr, -1e308]},
                        ]},
                        -cap,
                        0,
                    ]},
                ]},
            ]
        }

    def _delivery():
        return db.delivery_orders

    def _delivery_out(o):
        o = dict(o)
        o.pop("_id", None)
        return o

    async def _delivery_code() -> str:
        # p494: عدّاد ذرّي — count+1 كان يسمح برمزين متماثلين في سباق الإنشاء
        from services.code_generator import next_code

        day = _now().strftime("%Y%m%d")
        return await next_code(db, "delivery_orders", f"DLV-{day}-", 4, False)

    def _table_out(t):
        t = dict(t)
        t.pop("_id", None)
        return t

    async def _send_sched_reminder(o, user):
        # p337: تذكير طلبية مجدولة — إشعار داخلي للمدراء + بريد إلكتروني إن توفر
        try:
            tenant_id = user.get("tenant_id")
            when = o.get("scheduled_for")
            when_txt = (
                when.strftime("%Y-%m-%d %H:%M")
                if hasattr(when, "strftime")
                else str(when or "")
            )
            title = "تذكير: طلبية مجدولة تقترب"
            msg = f"الطلبية {o.get('code')} مجدولة بتاريخ {when_txt} — جهّزوا المكونات والمواد."
            admins = await db.users.find(
                {"role": {"$in": ["admin", "tenant_admin"]}}, {"_id": 0, "id": 1}
            ).to_list(10)
            for a in admins:
                await db.notifications.insert_one(
                    {
                        "id": str(uuid.uuid4()),
                        "tenant_id": tenant_id,
                        "user_id": a.get("id"),
                        "type": "scheduled_order",
                        "title": title,
                        "message": msg,
                        "data": {"order_id": o.get("id"), "code": o.get("code")},
                        "link": "/tables",
                        "read": False,
                        "created_at": _now().isoformat(),
                    }
                )
            try:
                from config.database import main_db as _mdb

                t = await _mdb.tenants.find_one(
                    {"id": tenant_id}, {"_id": 0, "email": 1}
                )
                to = (t or {}).get("email")
                if to:
                    from services.email_service import send_email

                    await send_email(to, title, body=msg)
            except Exception:
                pass
            # p410: بث scheduled_order.reminder عبر SSE — تنبيه فوري في شاشة الطاولات دون انتظار الاستطلاع
            try:
                from services.outbox import outbox_write
                from config.database import main_db as _mdb2

                await outbox_write(
                    _mdb2,
                    "scheduled_order.reminder",
                    {
                        "order_id": o.get("id"),
                        "code": o.get("code"),
                        "table_name": o.get("table_name"),
                        "scheduled_for": when.isoformat()
                        if hasattr(when, "isoformat")
                        else str(when or ""),
                    },
                    tenant_id=tenant_id or "platform",
                    source="restaurant",
                )
            except Exception:
                pass
            await _orders().update_one(
                {"id": o.get("id")}, {"$set": {"reminder_sent": True}}
            )
        except Exception:
            pass

    async def _publish(event_type, o, user):
        # p306: kitchen order events feed the live KDS screen via SSE
        try:
            from services.outbox import outbox_write
            from config.database import main_db as _main_db

            await outbox_write(
                _main_db,
                event_type,
                {
                    "order_id": o.get("id"),
                    "code": o.get("code"),
                    "table_name": o.get("table_name"),
                    "status": o.get("status"),
                    "item_count": len(o.get("items") or []),
                },
                tenant_id=user.get("tenant_id") or "platform",
                source="restaurant",
            )
        except Exception:
            pass  # فشل النشر لا يمنع عملية المطبخ

    async def _publish_resv(event_type, r, user):
        # p393: أحداث الحجوزات تغذي شاشة الطاولات لحظيًا عبر SSE
        try:
            from services.outbox import outbox_write
            from config.database import main_db as _main_db

            rf = r.get("reserved_for")
            await outbox_write(
                _main_db,
                event_type,
                {
                    "resv_id": r.get("id"),
                    "customer_name": r.get("customer_name"),
                    "table_name": r.get("table_name"),
                    "party_size": r.get("party_size"),
                    "status": r.get("status"),
                    "reserved_for": rf.isoformat()
                    if hasattr(rf, "isoformat")
                    else str(rf or ""),
                },
                tenant_id=user.get("tenant_id") or "platform",
                source="restaurant",
            )
        except Exception:
            pass  # فشل النشر لا يمنع عملية الحجز

    def _order_out(o):
        o = dict(o)
        o.pop("_id", None)
        try:  # p336: إجمالي الطلب — لشارات الدفع والفاتورة الموحدة
            o["total"] = round(
                sum(
                    float(i.get("quantity") or 0) * float(i.get("unit_price") or 0)
                    for i in (o.get("items") or [])
                ),
                2,
            )
        except Exception:
            o["total"] = 0
        try:  # p337: الخصم — المبلغ المحسوب والصافي بعده
            disc = o.get("discount") or {}
            o["discount_amount"] = round(float(disc.get("amount") or 0), 2)
            o["final_total"] = round(max(0.0, o["total"] - o["discount_amount"]), 2)
        except Exception:
            o["discount_amount"] = 0
            o["final_total"] = o["total"]
        try:  # p366: تقسيم الفاتورة — المدفوع حتى الآن والمتبقي
            pays = o.get("payments") or []
            paid_sum = round(sum(float(p.get("amount") or 0) for p in pays), 2)
            # P654: stale pre-edit receipts must never display more than the
            # current net bill; the linked sale/cash/stock were already reversed.
            o["paid_amount"] = round(min(paid_sum, o["final_total"]), 2)
            if o.get("payment_status") == "paid" and not pays:
                o["paid_amount"] = o["final_total"]  # طلبات قديمة مدفوعة بلا سجل دفعات
            o["remaining_total"] = round(
                max(0.0, (o["final_total"] or 0) - o["paid_amount"]), 2
            )
            o["unpaid_count"] = (
                0
                if o.get("payment_status") == "paid"
                else sum(1 for i in (o.get("items") or []) if not i.get("paid"))
            )
        except Exception:
            o["paid_amount"] = 0
            o["remaining_total"] = o.get("final_total") or 0
        return o

    async def _payment_mode(tdb=None):
        """p336: نمط دفع المطعم — postpaid افتراضيًا (سلوك ما قبل p336 حرفيًا)"""
        coll = tdb.restaurant_settings if tdb is not None else db.restaurant_settings
        doc = (
            await coll.find_one(
                {"_id": "order_settings"}, {"_id": 0, "payment_mode": 1}
            )
            or {}
        )
        return doc.get("payment_mode") or "postpaid"

    async def _enforce_open_session(user: dict) -> None:
        # p637: منع البيع بدون حصة عمل مفتوحة — إعداد اختياري للمطعم
        # (require_open_session في order_settings — افتراضيًا معطّل)
        doc = (
            await db.restaurant_settings.find_one(
                {"_id": "order_settings"}, {"_id": 0, "require_open_session": 1}
            )
            or {}
        )
        if not doc.get("require_open_session"):
            return
        open_sess = await db.daily_sessions.find_one(
            {"user_id": user["id"], "status": "open"}, {"_id": 1}
        )
        if not open_sess:
            raise HTTPException(
                status_code=409,
                detail="لا يمكن البيع بدون حصة عمل مفتوحة — افتح الحصة أولًا",
            )

    async def _order_code() -> str:
        # p494: عدّاد ذرّي — count+1 كان يسمح برمزين متماثلين في سباق الإنشاء
        from services.code_generator import next_code

        day = _now().strftime("%Y%m%d")
        return await next_code(db, "kitchen_orders", f"KCH-{day}-", 4, False)

    # ---------- p308: Modifier groups (إضافات/بدائل الأطباق) ----------
    @router.get("/products/{product_id}/modifier-groups")
    async def get_modifier_groups(
        product_id: str, user: dict = Depends(get_current_user)
    ):
        p = await db.products.find_one(
            {"id": product_id}, {"_id": 0, "modifier_groups": 1, "name": 1}
        )
        if not p:
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        return {
            "product_id": product_id,
            "product_name": p.get("name"),
            "groups": p.get("modifier_groups") or [],
        }

    # ---------- p365: علامات الحساسية/النظام الغذائي للأطباق ----------
    DIETARY_TAGS = (
        "gluten",
        "nuts",
        "dairy",
        "egg",
        "fish",
        "sesame",
        "spicy",
        "vegan",
        "vegetarian",
    )

    class DietaryBody(BaseModel):
        tags: List[str] = []

    @router.get("/products/{product_id}/dietary")
    async def get_dietary(product_id: str, user: dict = Depends(get_current_user)):
        p = await db.products.find_one(
            {"id": product_id}, {"_id": 0, "dietary_tags": 1, "name": 1, "name_ar": 1}
        )
        if not p:
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        return {
            "product_id": product_id,
            "product_name": p.get("name_ar") or p.get("name"),
            "tags": [t for t in (p.get("dietary_tags") or []) if t in DIETARY_TAGS],
        }

    @router.put("/products/{product_id}/dietary")
    async def set_dietary(
        product_id: str, body: DietaryBody, admin: dict = Depends(get_tenant_admin)
    ):
        clean = []
        for t in body.tags:
            t = (t or "").strip()
            if t not in DIETARY_TAGS:
                raise HTTPException(status_code=400, detail=f"علامة غير معروفة: {t}")
            if t not in clean:
                clean.append(t)
        res = await db.products.update_one(
            {"id": product_id}, {"$set": {"dietary_tags": clean}}
        )
        if not res.matched_count:
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        return {"ok": True, "tags": clean}

    @router.put("/products/{product_id}/modifier-groups")
    async def set_modifier_groups(
        product_id: str,
        body: ModifierGroupsBody,
        admin: dict = Depends(get_tenant_admin),
    ):
        res = await db.products.update_one(
            {"id": product_id},
            {"$set": {"modifier_groups": [g.model_dump() for g in body.groups]}},
        )
        if not res.matched_count:
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        return {"ok": True, "groups": len(body.groups)}

    # ---------- Tables ----------
    @router.get("/tables")
    async def list_tables(user: dict = Depends(get_current_user)):
        cursor = _tables().find({}).sort("name", 1)
        out = []
        async for t in cursor:
            if not t.get("qr_token"):  # p323: backfill للطاولات القديمة
                t["qr_token"] = secrets.token_hex(5)
                await _tables().update_one(
                    {"id": t["id"]}, {"$set": {"qr_token": t["qr_token"]}}
                )
            out.append(_table_out(t))
        return out

    @router.post("/tables")
    async def create_table(data: TableCreate, admin: dict = Depends(get_tenant_admin)):
        name = data.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="اسم الطاولة مطلوب")
        doc = {
            "id": f"tbl_{uuid.uuid4().hex[:12]}",
            "name": name,
            "seats": max(1, int(data.seats or 1)),
            "zone": (data.zone or "").strip() or None,
            "status": "free",
            "active_order_id": None,
            "qr_token": secrets.token_hex(
                5
            ),  # p323: رابط QR مؤقت يدور عند تحرير الطاولة
            "created_at": _now(),
        }
        await _tables().insert_one(doc)
        return _table_out(doc)

    @router.put("/tables/{table_id}")
    async def update_table(
        table_id: str, data: TableUpdate, admin: dict = Depends(get_tenant_admin)
    ):
        t = await _tables().find_one({"id": table_id})
        if not t:
            raise HTTPException(status_code=404, detail="الطاولة غير موجودة")
        upd = {}
        if data.name is not None:
            if not data.name.strip():
                raise HTTPException(status_code=400, detail="اسم الطاولة مطلوب")
            upd["name"] = data.name.strip()
        if data.seats is not None:
            upd["seats"] = max(1, int(data.seats))
        if data.zone is not None:
            upd["zone"] = data.zone.strip() or None
        if not upd:
            return _table_out(t)
        await _tables().update_one({"id": table_id}, {"$set": upd})
        return _table_out(await _tables().find_one({"id": table_id}))

    @router.delete("/tables/{table_id}")
    async def delete_table(table_id: str, admin: dict = Depends(get_tenant_admin)):
        t = await _tables().find_one({"id": table_id})
        if not t:
            raise HTTPException(status_code=404, detail="الطاولة غير موجودة")
        if t.get("status") == "occupied":
            raise HTTPException(
                status_code=400, detail="الطاولة مشغولة — أنهِ الطلب أولاً"
            )
        await _tables().delete_one({"id": table_id})
        return {"ok": True}

    # ---------- Kitchen orders ----------
    @router.get("/kitchen-orders")
    async def list_kitchen_orders(
        status: Optional[str] = None,
        all: bool = False,
        search: Optional[str] = None,
        since: Optional[str] = None,  # p633: طلبات فترة محددة (ISO — يُطبَّع لـ UTC)
        until: Optional[str] = None,
        for_pos: bool = False,  # p671: طلبات POS الحية فقط (لا طلبات سريعة مدفوعة قديمة)
        unpaid_closed: bool = False,  # p671: طلبات served غير المحصلة للمراجعة والتحصيل اليدوي
        kds: bool = False,  # p674: وضع شاشة المطبخ — بلا ملغاة وبلا طلبات تنتظر موافقة الكاشير
        limit: int = 200,
        user: dict = Depends(get_current_user),
    ):
        # p337: الطلبيات المجدولة التي حان موعدها تدخل المطبخ تلقائيًا
        # p400: التفعيل يبث kitchen_order.created لكل طلب — KDS يُنبّه ويطبع تلقائيًا كأي طلب جديد
        due = (
            await _orders()
            .find({"status": "scheduled", "scheduled_for": {"$lte": _now()}})
            .to_list(50)
        )
        for d in due:
            # p674: حماية ذرية ضد التفعيل المزدوج عند تزامن استطلاعات GET
            _up = await _orders().update_one(
                {"id": d["id"], "status": "scheduled"}, {"$set": {"status": "pending", "updated_at": _now()}}
            )
            if _up.modified_count:
                d["status"] = "pending"
                await _publish("kitchen_order.created", d, user)
        # p643: جاهزية تلقائية بلا شاشة مطبخ — الطلب المطبوع (preparing) يُعلَّم
        # «جاهز» (served) بعد auto_serve_minutes من آخر تحديث/طبع
        _as = (
            await db.restaurant_settings.find_one(
                {"_id": "order_settings"}, {"_id": 0, "auto_serve_minutes": 1}
            )
            or {}
        )
        _asm = int(_as.get("auto_serve_minutes") or 0)
        if _asm > 0:
            from datetime import timedelta as _td

            _cut = _now() - _td(minutes=_asm)
            await _orders().update_many(
                {"status": "preparing", "updated_at": {"$lte": _cut}},
                {"$set": {"status": "served", "updated_at": _now()}},
            )
        q = {}
        if status:
            q["status"] = status
        elif not all:
            # p336: في نمط الدفع المسبق تبقى الطلبات غير المدفوعة خارج المطبخ
            # p337: والمجدولة لها لوحة «قيد التجهيز» الخاصة بها
            q["status"] = {"$nin": ["pending_payment", "scheduled"]}
        else:
            q["status"] = {"$ne": "scheduled"}
        # p473: بحث الأرشيف — بالرمز/الطاولة/الزبون/الهاتف (اختياري، لا أثر عند غيابه)
        if search and search.strip():
            import re as _re

            rx = {"$regex": _re.escape(search.strip()), "$options": "i"}
            q["$or"] = [
                {"code": rx},
                {"table_name": rx},
                {"customer_name": rx},
                {"customer_phone": rx},
            ]
        # p633: نافذة تاريخ اختيارية (طلبات اليوم في POS) — created_at مخزَّن datetime
        def _parse_when(raw, label):
            try:
                dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(timezone.utc)
            except (ValueError, AttributeError, TypeError):
                raise HTTPException(status_code=422, detail=f"تاريخ غير صالح في {label}")

        if since:
            q.setdefault("created_at", {})["$gte"] = _parse_when(since, "since")
        if until:
            q.setdefault("created_at", {})["$lte"] = _parse_when(until, "until")
        # p671: POS filters active orders in Mongo BEFORE limit — paid fast orders never crowd tables/QR
        if unpaid_closed:
            q = {"status": "served", "payment_status": {"$ne": "paid"}}
        elif kds:
            q["status"] = {"$in": ["pending", "preparing", "served"]}
            q["needs_approval"] = {"$ne": True}
            # p674: شاشة المطبخ تعرض نافذة آخر 24 ساعة فقط ما لم يُطلب بحث نصي صريح
            if not (search and search.strip()):
                q["created_at"] = {"$gte": _now() - timedelta(hours=24)}
        elif for_pos:
            q["status"] = {"$in": ["pending", "preparing", "pending_payment"]}
            pos_or = [
                {"payment_status": {"$nin": ["paid"]}},
                {"table_id": {"$nin": [None, ""]}},
                {"needs_approval": True},
            ]
            if "$or" in q:
                q = {"$and": [q, {"$or": pos_or}]}
            else:
                q["$or"] = pos_or
        default_cap = 500 if unpaid_closed else (2000 if for_pos else 200)
        limit_val = max(1, min(5000, int(limit or 200)))
        cap = 5000 if (since or until) else max(limit_val, default_cap)
        cursor = _orders().find(q).sort("created_at", -1).limit(cap)
        return [_order_out(o) async for o in cursor]

    @router.post("/kitchen-orders")
    async def create_kitchen_order(
        data: KitchenOrderCreate, user: dict = Depends(get_current_user)
    ):
        if not data.items:
            raise HTTPException(status_code=400, detail="لا توجد عناصر في الطلب")
        await _enforce_open_session(user)  # p637
        items = [it.model_dump() for it in data.items]
        if data.scheduled_for:
            # p337: طلبية مجدولة — لا تدخل المطبخ ولا تشغل طاولة حتى موعدها
            try:
                sched = datetime.fromisoformat(
                    str(data.scheduled_for).replace("Z", "+00:00")
                )
                if sched.tzinfo is None:
                    sched = sched.replace(tzinfo=timezone.utc)
            except Exception:
                raise HTTPException(status_code=400, detail="موعد الجدولة غير صالح")
            if sched <= _now():
                raise HTTPException(
                    status_code=400, detail="موعد الجدولة يجب أن يكون في المستقبل"
                )
            remind_days = int(data.remind_days or 1)
            if remind_days not in (1, 3):
                raise HTTPException(
                    status_code=400, detail="التذكير إما قبل يوم أو قبل ثلاثة أيام"
                )
            table = None
            if data.table_id:
                table = await _tables().find_one({"id": data.table_id})
                if not table:
                    raise HTTPException(status_code=404, detail="الطاولة غير موجودة")
            doc = {
                "id": f"kch_{uuid.uuid4().hex[:12]}",
                "code": await _order_code(),
                "table_id": table["id"] if table else None,
                "table_name": table.get("name") if table else None,
                "items": items,
                "notes": data.notes,
                "customer_phone": _clean_phone(data.customer_phone),
                "status": "scheduled",
                "payment_status": None,
                "sale_id": None,
                "source": data.source
                if data.source in ("pos", "waiter", "kitchen")
                else "pos",
                "scheduled_for": sched,
                "remind_days": remind_days,
                "reminder_sent": False,
                "created_by": user.get("username") or user.get("email"),
                "created_at": _now(),
                "updated_at": _now(),
            }
            await _orders().insert_one(doc)
            return _order_out(doc)
        table = None
        _claimed_order_id = None
        if data.table_id:
            # p494: ادعاء الطاولة ذرّيًا — قراءة ثم كتابة كانت تسمح لطلبين
            # متزامنين على نفس الطاولة (طلب يتيم + active_order_id مُستبدَل)
            for _claim_try in range(4):
                table = await _tables().find_one({"id": data.table_id})
                if not table:
                    raise HTTPException(status_code=404, detail="الطاولة غير موجودة")
                # If the table already has an active order, append items to it
                active_id = table.get("active_order_id")
                if active_id:
                    # p336: pending_payment أيضًا — الطلب غير المدفوع (نمط مسبق) يُلحق ولا يتضاعف
                    existing = await _orders().find_one(
                        {
                            "id": active_id,
                            "status": {"$in": ["pending", "preparing", "pending_payment"]},
                        }
                    )
                    if not existing:
                        # p494: active_order_id قد يشير لطلب يُدرَج الآن من فائز
                        # بالسباق (الادعاء يسبق الإدراج) — انتظر لحظات قبل إعلانه ميتًا
                        for _wait in range(10):
                            await asyncio.sleep(0.05)
                            existing = await _orders().find_one(
                                {
                                    "id": active_id,
                                    "status": {
                                        "$in": ["pending", "preparing", "pending_payment"]
                                    },
                                }
                            )
                            if existing:
                                break
                    if existing:
                        _set = {"updated_at": _now()}
                        if existing.get("status") != "pending_payment":
                            _set["status"] = "pending"
                        if await _payment_mode() == "prepaid":
                            _set["payment_status"] = "unpaid"  # الإضافات الجديدة غير مدفوعة
                        await _orders().update_one(
                            {"id": active_id},
                            {"$push": {"items": {"$each": items}}, "$set": _set},
                        )
                        updated = await _orders().find_one({"id": active_id})
                        await _publish("kitchen_order.updated", updated, user)
                        if data.print_ticket:  # p642: طبع اختياري عند التأكيد
                            try:  # D2: kitchen thermal ticket (opt-in via printer settings)
                                from services.escpos import maybe_auto_fire_kitchen_ticket
                                asyncio.create_task(maybe_auto_fire_kitchen_ticket(db, updated))
                            except Exception:
                                pass
                        return _order_out(updated)
                    # p494: active_order_id يشير لطلب منتهٍ/مفقود — حرّر ذرّيًا وأعد
                    freed = await _tables().update_one(
                        {"id": data.table_id, "active_order_id": active_id},
                        {"$set": {"status": "free", "active_order_id": None,
                                  "qr_token": secrets.token_hex(5)}})
                    if freed.matched_count:
                        continue
                    await asyncio.sleep(0.05)
                    continue
                # الطاولة حرة — ادعُها باسم الطلب الجديد قبل الإدراج
                _claimed_order_id = f"kch_{uuid.uuid4().hex[:12]}"
                claimed = await _tables().update_one(
                    {"id": data.table_id,
                     "$or": [{"active_order_id": None},
                             {"active_order_id": {"$exists": False}}]},
                    {"$set": {"status": "occupied",
                              "active_order_id": _claimed_order_id}})
                if claimed.matched_count:
                    break
                await asyncio.sleep(0.05)  # خسرنا السباق — أعد القراءة وألحق بالفائز
            else:
                raise HTTPException(status_code=409,
                                    detail="تعارض على الطاولة — أعد المحاولة")
        _mode = await _payment_mode()  # p336
        doc = {
            "id": _claimed_order_id or f"kch_{uuid.uuid4().hex[:12]}",
            "code": await _order_code(),
            "table_id": table["id"] if table else None,
            "table_name": table.get("name") if table else None,
            "items": items,
            "notes": data.notes,
            "customer_phone": _clean_phone(data.customer_phone),  # p315
            "status": "pending_payment" if _mode == "prepaid" else "pending",  # p336
            "payment_status": "unpaid" if _mode == "prepaid" else None,  # p336
            "sale_id": None,
            "source": data.source
            if data.source in ("pos", "waiter", "kitchen")
            else "pos",  # p338
            "created_by": user.get("username") or user.get("email"),
            "created_at": _now(),
            "updated_at": _now(),
        }
        await _orders().insert_one(doc)
        if table:
            await _tables().update_one(
                {"id": table["id"]},
                {"$set": {"status": "occupied", "active_order_id": doc["id"]}},
            )
        await _publish("kitchen_order.created", doc, user)
        if data.print_ticket:  # p642: طبع اختياري عند التأكيد
            try:  # D2: kitchen thermal ticket (opt-in via printer settings)
                from services.escpos import maybe_auto_fire_kitchen_ticket
                asyncio.create_task(maybe_auto_fire_kitchen_ticket(db, doc))
            except Exception:
                pass
        return _order_out(doc)

    @router.put("/kitchen-orders/{order_id}/status")
    async def update_order_status(
        order_id: str, data: StatusUpdate, user: dict = Depends(get_current_user)
    ):
        if data.status not in ("pending", "preparing", "served", "cancelled"):
            raise HTTPException(status_code=400, detail="حالة غير صالحة")
        o = await _orders().find_one({"id": order_id})
        if not o:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        # p494: لا إلغاء لطلب عليه دفعات — يُعالَج ماليًا بإرجاع من المبيعات
        if data.status == "cancelled" and (
            o.get("payments") or o.get("payment_status") in ("paid", "partial")
        ):
            raise HTTPException(
                status_code=400,
                detail="لا يمكن إلغاء طلب مدفوع — أنشئ إرجاعًا من المبيعات",
            )
        await _orders().update_one(
            {"id": order_id},
            {
                "$set": {
                    "status": data.status,
                    "updated_at": _now(),
                    f"timestamps.{data.status}": _now(),  # p363: ختم كل انتقال لقياس أداء المطبخ
                }
            },
        )
        if data.status in ("served", "cancelled") and o.get("table_id"):
            # p323: تحرير الطاولة يقتل رابط QR الحالي — رابط مؤقت لكل زيارة
            await _tables().update_one(
                {"id": o["table_id"]},
                {
                    "$set": {
                        "status": "free",
                        "active_order_id": None,
                        "qr_token": secrets.token_hex(5),
                    }
                },
            )
        updated = await _orders().find_one({"id": order_id})
        await _publish("kitchen_order.updated", updated, user)
        if data.status == "served" and updated.get("customer_phone"):
            # p315: إشعار واتساب عند الجاهزية — لا يفشل تحديث الحالة إن تعذر الإرسال
            try:
                from services.whatsapp_service import WhatsAppService

                res = await WhatsAppService().send_message(
                    updated["customer_phone"],
                    f"طلبك {updated.get('code')} جاهز للاستلام. شكرًا لزيارتكم!",
                )
                await _orders().update_one(
                    {"id": order_id},
                    {
                        "$set": {
                            "ready_notified": {
                                "at": _now(),
                                "sent": bool(res.get("sent")),
                            }
                        }
                    },
                )
            except Exception:
                pass
        return _order_out(updated)

    # ---------- p396: نقل طلب نشط بين الطاولات ----------
    class TableMoveIn(BaseModel):
        table_id: str

    @router.put("/kitchen-orders/{order_id}/table")
    async def move_order_table(
        order_id: str, data: TableMoveIn, user: dict = Depends(get_current_user)
    ):
        o = await _orders().find_one({"id": order_id})
        if not o:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        if o.get("status") not in ("pending", "preparing", "pending_payment"):
            raise HTTPException(status_code=400, detail="لا يمكن نقل طلب منتهٍ")
        if not o.get("table_id"):
            raise HTTPException(status_code=400, detail="الطلب غير مرتبط بطاولة")
        if data.table_id == o.get("table_id"):
            raise HTTPException(status_code=400, detail="الطلب على هذه الطاولة بالفعل")
        target = await _tables().find_one({"id": data.table_id})
        if not target:
            raise HTTPException(status_code=404, detail="الطاولة الهدف غير موجودة")
        if target.get("status") == "occupied":
            raise HTTPException(status_code=400, detail="الطاولة الهدف مشغولة")
        act = target.get("active_order_id")
        if act and await _orders().find_one(
            {"id": act, "status": {"$in": ["pending", "preparing", "pending_payment"]}}
        ):
            raise HTTPException(status_code=400, detail="الطاولة الهدف مشغولة")
        # تحرير القديمة (مع تدوير QR كما p323) وإشغال الهدف
        await _tables().update_one(
            {"id": o["table_id"]},
            {
                "$set": {
                    "status": "free",
                    "active_order_id": None,
                    "qr_token": secrets.token_hex(5),
                }
            },
        )
        await _tables().update_one(
            {"id": target["id"]},
            {"$set": {"status": "occupied", "active_order_id": order_id}},
        )
        await _orders().update_one(
            {"id": order_id},
            {
                "$set": {
                    "table_id": target["id"],
                    "table_name": target.get("name"),
                    "updated_at": _now(),
                }
            },
        )
        updated = await _orders().find_one({"id": order_id})
        await _publish("kitchen_order.updated", updated, user)
        return _order_out(updated)

    # ---------- p633: طلبات اليوم — تعديل الأصناف وتحويل النوع (طاولة/سريع/توصيل) ----------
    def _active_order(o):
        return o and o.get("status") in ("pending", "preparing", "pending_payment")

    @router.put("/kitchen-orders/{order_id}/items")
    async def replace_order_items(
        order_id: str, data: KitchenOrderCreate, user: dict = Depends(get_current_user)
    ):
        # p633: استدعاء الطلب لسلة الـ POS وتعديل أصنافه ثم إعادة إرساله لنفس الطلب
        # p634: الطلبات المدفوعة تقبل التعديل أيضًا — تُعكس فاتورتها وتُنشأ مصححة
        o = await _orders().find_one({"id": order_id})
        if not o:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        if not _active_order(o):
            raise HTTPException(status_code=400, detail="لا يمكن تعديل طلب منتهٍ")
        if not data.items:
            raise HTTPException(status_code=400, detail="لا توجد عناصر في الطلب")
        items = [it.model_dump() for it in data.items]
        new_subtotal = round(
            sum(float(i.get("quantity") or 0) * float(i.get("unit_price") or 0) for i in items),
            2,
        )
        new_discount = _edit_discount_amount(o.get("discount"), new_subtotal)
        paid_payments = [p for p in (o.get("payments") or []) if p.get("sale_id")]
        if o.get("sale_id") and len(paid_payments) != 1:
            raise HTTPException(
                status_code=400,
                detail="طلب مدفوع على دفعات متعددة — لا يمكن تعديله",
            )
        # p634: طلب مدفوع — كل الفحوص والحسابات قبل أي كتابة، حتى لا يبقى
        # الطلب بأصناف جديدة وفاتورة قديمة إن فشل أحد الحراسات
        sale_ctx = None
        if paid_payments:
            old_pay = paid_payments[0]
            old_sale_id = old_pay.get("sale_id")
            old_paid = round(float(old_pay.get("amount") or 0), 2)
            old_sale = await db.sales.find_one({"id": old_sale_id}, {"_id": 0})
            if not old_sale:
                raise HTTPException(
                    status_code=400, detail="فاتورة الدفع الأصلية غير موجودة"
                )
            # منتج محذوف من المخزون كان يمنع الدفع — نفس الحارس قبل العكس
            for i in items:
                pid = i.get("product_id")
                if pid and not await db.products.find_one({"id": pid}):
                    raise HTTPException(
                        status_code=400,
                        detail="منتج في الطلب لم يعد موجودًا في المخزون",
                    )
            new_total = round(new_subtotal - new_discount, 2)
            new_paid = round(min(old_paid, new_total), 2)
            sale_ctx = {
                "old_sale_id": old_sale_id,
                "old_sale": old_sale,
                "old_method": old_pay.get("method"),
                "old_paid": old_paid,
                "old_received": old_pay.get("received"),
                "subtotal": new_subtotal,
                "discount": new_discount,
                "total": new_total,
                "paid": new_paid,
            }
        if sale_ctx and sale_ctx["paid"] >= sale_ctx["total"] - 1e-9:
            for _it in items:
                _it["paid"] = True
        _set = {"items": items, "updated_at": _now()}
        if isinstance(o.get("discount"), dict) and o.get("discount"):
            _set["discount.amount"] = new_discount
        if o.get("status") != "pending_payment":
            _set["status"] = "pending"  # يعود للمطبخ ليرى النسخة المعدّلة
        await _orders().update_one({"id": order_id}, {"$set": _set})
        updated = await _orders().find_one({"id": order_id})
        # p634: عكس الفاتورة القديمة بالكامل (مخزون+صندوق+محاسبة) وإنشاء
        # فاتورة مصححة بالأصناف الجديدة؛ الفارق يبقى متبقيًا على الفاتورة
        if sale_ctx:
            from models.schemas import SaleCreate
            from services.application.sales_service import (
                create_sale_op,
                delete_sale_op,
            )

            sitems = [
                {
                    "product_id": i.get("product_id"),
                    "product_name": i.get("product_name") or "",  # p634: مطلوب في SaleItem
                    "quantity": i.get("quantity"),
                    "unit_price": i.get("unit_price"),
                    "price": i.get("unit_price"),
                    "total": round(
                        float(i.get("quantity") or 0)
                        * float(i.get("unit_price") or 0),
                        2,
                    ),
                    "note": i.get("note") or "",
                    "modifiers": i.get("modifiers"),
                    "removed_ingredients": i.get("removed_ingredients"),
                }
                for i in items
            ]
            await delete_sale_op(
                db,
                sale_ctx["old_sale_id"],
                f"تعديل الطلب {o.get('code')} من طلبات اليوم",
                user,
            )
            s = SaleCreate(
                customer_id=(sale_ctx["old_sale"] or {}).get("customer_id"),
                items=sitems,
                subtotal=sale_ctx["subtotal"],
                discount=sale_ctx["discount"],
                total=sale_ctx["total"],
                paid_amount=sale_ctx["paid"],
                payment_method=(
                    "cash" if sale_ctx["old_method"] == "cash" else "bank"
                ),
                payment_type="cash",
                notes=f"طلب مطعم {o.get('code', '')} ({o.get('table_name') or 'سفري'}) — معدّل",
            )
            sale = await create_sale_op(db, s, user)
            await _orders().update_one(
                {"id": order_id},
                {
                    "$set": {
                        "sale_id": sale["id"],
                        "sale_ids": [sale["id"]],
                        "payments.0.sale_id": sale["id"],
                        "payments.0.invoice_number": sale.get("invoice_number"),
                        # P654: keep the order receipt equal to the corrected
                        # sale. received stays as originally collected; change
                        # grows by the edit refund instead of hiding it.
                        "payments.0.amount": sale_ctx["paid"],
                        "payments.0.edit_refund_amount": round(
                            max(0.0, sale_ctx["old_paid"] - sale_ctx["paid"]), 2
                        ),
                        **({
                            "payments.0.change_returned": round(
                                max(0.0, float(sale_ctx["old_received"]) - sale_ctx["paid"]), 2
                            )
                        } if sale_ctx["old_received"] is not None else {}),
                        "payment_status": (
                            "paid"
                            if sale_ctx["paid"] >= sale_ctx["total"] - 1e-9
                            else "partial"
                        ),
                    }
                },
            )
        # مزامنة طلب التوصيل المرافق إن وُجد (الأصناف والمجموع)
        if o.get("source") == "delivery":
            dlv = await _delivery().find_one({"kitchen_order_id": order_id})
            if dlv:
                subtotal = round(
                    sum(
                        float(i.get("quantity") or 0) * float(i.get("unit_price") or 0)
                        for i in items
                    ),
                    2,
                )
                fee = float(dlv.get("delivery_fee") or 0)
                await _delivery().update_one(
                    {"id": dlv["id"]},
                    {
                        "$set": {
                            "items": items,
                            "subtotal": subtotal,
                            "total": round(subtotal + fee, 2),
                            "updated_at": _now(),
                        }
                    },
                )
        updated = await _orders().find_one({"id": order_id})  # P654: return the corrected receipt
        await _publish("kitchen_order.updated", updated, user)
        if data.reprint and not updated.get("needs_approval"):  # p673: طلب بانتظار موافقة الكاشير لا يُطبع عند تعديله
            try:  # إعادة طباعة التذكرة المعدّلة على طابعة المطبخ
                from services.escpos import maybe_auto_fire_kitchen_ticket

                asyncio.create_task(maybe_auto_fire_kitchen_ticket(db, updated))
            except Exception:
                pass
        return _order_out(updated)

    @router.post("/kitchen-orders/{order_id}/approve")
    async def approve_kitchen_order(
        order_id: str, user: dict = Depends(get_current_user)
    ):
        """p644: موافقة الكاشير على طلب QR — الطلب لا يدخل المطبخ (شاشة + طبع)
        إلا بعد هذه الموافقة. في نمط الدفع المسبق لا يُطبع حتى يُدفع."""
        o = await _orders().find_one({"id": order_id})
        if not o:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        if o.get("status") == "cancelled":
            raise HTTPException(status_code=400, detail="الطلب ملغى")
        if not o.get("needs_approval"):
            return {"ok": True, "already_approved": True}
        await _orders().update_one(
            {"id": order_id},
            {"$set": {"needs_approval": False, "updated_at": _now(),
                      "approved_by": user.get("email") or user.get("id"),
                      "approved_at": _now()}},
        )
        updated = await _orders().find_one({"id": order_id})
        await _publish("kitchen_order.updated", updated, user)
        fired = False
        _mode = await _payment_mode(db)
        if not (_mode == "prepaid" and o.get("payment_status") == "unpaid"):
            try:  # طبع وصل المطبخ عند الموافقة (إجراء صريح — يتجاوز auto_print)
                from services.escpos import fire_kitchen_ticket

                res = await fire_kitchen_ticket(db, updated, trigger="manual")
                fired = bool((res or {}).get("sent") or (res or {}).get("queued"))
            except Exception:
                pass
        return {"ok": True, "fired": fired}

    @router.post("/kitchen-orders/mark-served-bulk")
    async def mark_old_paid_orders_served(data: BulkServeIn, user: dict = Depends(get_current_user)):
        """p671: manual cleanup by staff click — marks old PAID kitchen tickets `served`
        (status field ONLY — never touches sales, cash, journal, items or payments).
        Orders still referenced as active_order_id on a table are skipped."""
        mins = int(data.older_than_minutes)
        if mins < 10 or mins > 10080:
            raise HTTPException(status_code=400, detail="المدة بالدقائق بين 10 و 10080")
        cutoff = _now() - timedelta(minutes=mins)
        q = {
            "status": {"$in": ["pending", "preparing"]},
            "payment_status": "paid",
            "$or": [
                {"created_at": {"$lte": cutoff}},
                {"created_at": {"$lte": cutoff.isoformat()}},
            ],
        }
        rows = await _orders().find(q, {"_id": 0, "id": 1, "table_id": 1}).to_list(5000)
        occ_map = {}
        t_ids = list({r["table_id"] for r in rows if r.get("table_id")})
        if t_ids:
            async for t in _tables().find({"id": {"$in": t_ids}}, {"_id": 0, "id": 1, "active_order_id": 1}):
                if t.get("active_order_id"):
                    occ_map[t["active_order_id"]] = True
        ids = [r["id"] for r in rows if r.get("id") and r["id"] not in occ_map]
        if not ids:
            return {"matched": 0, "modified": 0}
        res = await _orders().update_many(
            {"id": {"$in": ids}, "payment_status": "paid", "status": {"$in": ["pending", "preparing"]}},
            {"$set": {"status": "served", "updated_at": _now(), "bulk_served_by": user.get("username") or user.get("email"), "timestamps.served": _now()}},
        )
        await _publish("kitchen_orders.bulk_served", {"modified": res.modified_count}, user)
        return {"matched": len(ids), "modified": res.modified_count}

    @router.post("/kitchen-orders/{order_id}/cancel")
    async def cancel_kitchen_order(
        order_id: str, user: dict = Depends(get_current_user)
    ):
        # p640: إلغاء الطلب بطلب من الزبون — المدفوع تُعكس فاتورته بالكامل عبر
        # delete_sale_op (مخزون + صندوق + محاسبة في معاملة واحدة) فتنقص مبيعات
        # الحصة المفتوحة تلقائيًا لأن إحصائياتها تُحسب حيًّا من المبيعات
        o = await _orders().find_one({"id": order_id})
        if not o:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        if o.get("status") == "cancelled":
            raise HTTPException(status_code=400, detail="الطلب ملغى مسبقًا")
        paid_payments = [p for p in (o.get("payments") or []) if p.get("sale_id")]
        if len(paid_payments) > 1:
            raise HTTPException(
                status_code=400,
                detail="طلب مدفوع على دفعات متعددة — أنشئ إرجاعًا من شاشة المبيعات",
            )
        reversed_sale = None
        if paid_payments:
            sale_id = paid_payments[0]["sale_id"]
            if await db.sales.find_one({"id": sale_id}, {"_id": 0, "id": 1}):
                from services.application.sales_service import delete_sale_op

                await delete_sale_op(
                    db,
                    sale_id,
                    f"إلغاء الطلب {o.get('code')} بناءً على طلب الزبون",
                    user,
                )
                reversed_sale = sale_id
            # الفاتورة غير موجودة = عُكست سابقًا — الإلغاء يكمل بأمان (إعادة محاولة)
        _set = {
            "status": "cancelled",
            "updated_at": _now(),
            "timestamps.cancelled": _now(),
            "cancelled_by": user.get("username") or user.get("email"),
            "cancel_reason": "بناءً على طلب الزبون",
        }
        if reversed_sale:
            _set["reversed_sale_id"] = reversed_sale
        await _orders().update_one({"id": order_id}, {"$set": _set})
        # تحرير الطاولة إن كان الطلب لا يزال يشغلها (مع تدوير QR كما p323)
        if o.get("table_id"):
            await _tables().update_one(
                {"id": o["table_id"], "active_order_id": order_id},
                {
                    "$set": {
                        "status": "free",
                        "active_order_id": None,
                        "qr_token": secrets.token_hex(5),
                    }
                },
            )
        # مزامنة طلب التوصيل المرافق إن وُجد
        if o.get("source") == "delivery":
            dlv = await _delivery().find_one({"kitchen_order_id": order_id})
            if dlv and dlv.get("status") not in ("delivered", "cancelled"):
                await _delivery().update_one(
                    {"id": dlv["id"]},
                    {"$set": {"status": "cancelled", "updated_at": _now()}},
                )
        updated = await _orders().find_one({"id": order_id})
        await _publish("kitchen_order.updated", updated, user)
        out = _order_out(updated)
        if reversed_sale:
            out["reversed_sale_id"] = reversed_sale
        return out

    class OrderTypeChange(BaseModel):
        type: str  # tables | fast | delivery
        table_id: Optional[str] = None
        customer_name: Optional[str] = None
        customer_phone: Optional[str] = None
        address: Optional[str] = None
        delivery_fee: Optional[float] = 0

    @router.put("/kitchen-orders/{order_id}/type")
    async def change_order_type(
        order_id: str, data: OrderTypeChange, user: dict = Depends(get_current_user)
    ):
        # p633: تحويل طلب نشط بين طاولة / سريع / توصيل — p634: المدفوع يقبل التحويل أيضًا
        o = await _orders().find_one({"id": order_id})
        if not o:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        if not _active_order(o):
            raise HTTPException(status_code=400, detail="لا يمكن تحويل طلب منتهٍ")
        if data.type not in ("tables", "fast", "delivery"):
            raise HTTPException(status_code=422, detail="نوع غير معروف")

        async def _free_own_table():
            tid = o.get("table_id")
            if not tid:
                return
            await _tables().update_one(
                {"id": tid, "active_order_id": order_id},
                {
                    "$set": {
                        "status": "free",
                        "active_order_id": None,
                        "qr_token": secrets.token_hex(5),
                    }
                },
            )

        async def _cancel_linked_delivery(note):
            dlv = await _delivery().find_one({"kitchen_order_id": order_id})
            if dlv and dlv.get("status") not in ("delivered", "cancelled"):
                prev = (dlv.get("notes") or "").strip()
                await _delivery().update_one(
                    {"id": dlv["id"]},
                    {
                        "$set": {
                            "status": "cancelled",
                            "notes": (prev + " — " + note) if prev else note,
                            "updated_at": _now(),
                        }
                    },
                )
                await _publish(
                    "delivery_order.updated",
                    await _delivery().find_one({"id": dlv["id"]}),
                    user,
                )

        _set = {"updated_at": _now()}
        if data.type == "fast":
            if not o.get("table_id") and o.get("source") != "delivery":
                raise HTTPException(status_code=400, detail="الطلب سريع بالفعل")
            await _free_own_table()
            if o.get("source") == "delivery":
                await _cancel_linked_delivery("حُوِّل إلى طلب سريع")
            _set.update({"table_id": None, "table_name": None, "source": "pos"})

        elif data.type == "tables":
            if not data.table_id:
                raise HTTPException(status_code=400, detail="اختر الطاولة")
            if data.table_id == o.get("table_id"):
                raise HTTPException(status_code=400, detail="الطلب على هذه الطاولة بالفعل")
            target = await _tables().find_one({"id": data.table_id})
            if not target:
                raise HTTPException(status_code=404, detail="الطاولة غير موجودة")
            if target.get("status") == "occupied":
                raise HTTPException(status_code=400, detail="الطاولة مشغولة")
            act = target.get("active_order_id")
            if act and await _orders().find_one(
                {"id": act, "status": {"$in": ["pending", "preparing", "pending_payment"]}}
            ):
                raise HTTPException(status_code=400, detail="الطاولة مشغولة")
            await _free_own_table()
            if o.get("source") == "delivery":
                await _cancel_linked_delivery("حُوِّل إلى طلب طاولة")
            await _tables().update_one(
                {"id": target["id"]},
                {"$set": {"status": "occupied", "active_order_id": order_id}},
            )
            _set.update(
                {
                    "table_id": target["id"],
                    "table_name": target.get("name"),
                    "source": "pos",
                }
            )

        else:  # delivery
            name = (data.customer_name or "").strip()
            if not name:
                raise HTTPException(status_code=400, detail="اسم الزبون مطلوب للتوصيل")
            if o.get("source") == "delivery":
                raise HTTPException(status_code=400, detail="الطلب توصيل بالفعل")
            await _free_own_table()
            items = o.get("items") or []
            subtotal = round(
                sum(
                    float(i.get("quantity") or 0) * float(i.get("unit_price") or 0)
                    for i in items
                ),
                2,
            )
            fee = max(0.0, float(data.delivery_fee or 0))
            phone = _clean_phone(data.customer_phone)
            doc = {
                "id": f"dlv_{uuid.uuid4().hex[:12]}",
                "code": await _delivery_code(),
                "customer_name": name[:60],
                "customer_phone": phone,
                "address": (data.address or "").strip() or None,
                "items": items,
                "subtotal": subtotal,
                "delivery_fee": round(fee, 2),
                "total": round(subtotal + fee, 2),
                "driver_name": None,
                "notes": None,
                "status": "pending",
                "kitchen_order_id": order_id,
                "kitchen_code": o.get("code"),
                "sale_id": None,
                "payment_collected": o.get("payment_status") == "paid",  # p634
                "created_by": user.get("username") or user.get("email"),
                "created_at": _now(),
                "updated_at": _now(),
                "delivered_at": None,
            }
            await _delivery().insert_one(doc)
            await _publish("delivery_order.created", doc, user)
            _set.update(
                {
                    "table_id": None,
                    "table_name": f"توصيل — {name[:40]}",
                    "customer_phone": phone,
                    "source": "delivery",
                }
            )

        await _orders().update_one({"id": order_id}, {"$set": _set})
        updated = await _orders().find_one({"id": order_id})
        await _publish("kitchen_order.updated", updated, user)
        return _order_out(updated)

    # ---------- p363: أداء المطبخ — زمن الانتظار/التحضير وأبطأ الأطباق ----------
    @router.get("/kitchen-stats")
    async def kitchen_stats(days: int = 7, user: dict = Depends(get_current_user)):
        days = max(1, min(int(days or 7), 90))
        since = _now() - timedelta(days=days)
        pipeline = [
            {
                "$match": {
                    "created_at": {"$gte": since},
                    "status": "served",
                    "timestamps.preparing": {"$exists": True},
                    "timestamps.served": {"$exists": True},
                }
            },
            {
                "$addFields": {
                    "wait_ms": {"$subtract": ["$timestamps.preparing", "$created_at"]},
                    "prep_ms": {
                        "$subtract": ["$timestamps.served", "$timestamps.preparing"]
                    },
                    "total_ms": {"$subtract": ["$timestamps.served", "$created_at"]},
                }
            },
            {
                "$facet": {
                    "overall": [
                        {
                            "$group": {
                                "_id": None,
                                "n": {"$sum": 1},
                                "avg_wait": {"$avg": "$wait_ms"},
                                "avg_prep": {"$avg": "$prep_ms"},
                                "avg_total": {"$avg": "$total_ms"},
                                "late": {
                                    "$sum": {
                                        "$cond": [{"$gte": ["$total_ms", 900000]}, 1, 0]
                                    }
                                },
                            }
                        }
                    ],
                    "dishes": [
                        {"$unwind": "$items"},
                        {
                            "$group": {
                                "_id": "$items.product_name",
                                "n": {"$sum": 1},
                                "avg_total": {"$avg": "$total_ms"},
                            }
                        },
                        {"$sort": {"avg_total": -1}},
                        {"$limit": 8},
                    ],
                    "hours": [
                        {
                            "$group": {
                                "_id": {
                                    "$hour": {
                                        "date": "$created_at",
                                        "timezone": "Africa/Algiers",
                                    }
                                },
                                "n": {"$sum": 1},
                                "avg_total": {"$avg": "$total_ms"},
                            }
                        },
                        {"$sort": {"_id": 1}},
                    ],
                }
            },
        ]
        rows = await _orders().aggregate(pipeline).to_list(1)
        fac = rows[0] if rows else {}

        def _mins(ms):
            return round(float(ms or 0) / 60000, 1)

        ov = (fac.get("overall") or [{}])[0]
        return {
            "days": days,
            "count": ov.get("n", 0),
            "avg_wait_min": _mins(ov.get("avg_wait")),
            "avg_prep_min": _mins(ov.get("avg_prep")),
            "avg_total_min": _mins(ov.get("avg_total")),
            "late_count": ov.get("late", 0),
            "slowest_dishes": [
                {
                    "name": d["_id"],
                    "count": d["n"],
                    "avg_total_min": _mins(d["avg_total"]),
                }
                for d in (fac.get("dishes") or [])
            ],
            "by_hour": [
                {
                    "hour": h["_id"],
                    "count": h["n"],
                    "avg_total_min": _mins(h["avg_total"]),
                }
                for h in (fac.get("hours") or [])
            ],
        }

    # ---------- p390: تقرير أداء المطبخ PDF ----------
    @router.get("/kitchen-stats.pdf")
    async def kitchen_stats_pdf(days: int = 7, user: dict = Depends(get_current_user)):
        d = await kitchen_stats(
            days, user
        )  # نفس تجميعة JSON تمامًا — لا تغيير على المنطق
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": user.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 24:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _row(label, val, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(label))
            c.drawString(MARGIN, y[0], _ar(val))
            y[0] -= size + 5

        def _dash():
            _need()
            c.setDash(1, 2)
            c.line(MARGIN, y[0] + 4, W - MARGIN, y[0] + 4)
            c.setDash(1, 0)
            y[0] -= 10

        _center(store, 16)
        _center("تقرير أداء المطبخ", 13)
        _center("آخر {} يومًا".format(d.get("days") or 0), 11)
        _dash()
        _row("الطلبات المُقدَّمة", str(d.get("count") or 0))
        _row("متوسط الانتظار (د)", str(d.get("avg_wait_min") or 0))
        _row("متوسط التحضير (د)", str(d.get("avg_prep_min") or 0))
        _row("متوسط الإجمالي (د)", str(d.get("avg_total_min") or 0), 12)
        _row("متأخرة (≥15د)", str(d.get("late_count") or 0))
        dishes = d.get("slowest_dishes") or []
        if dishes:
            _dash()
            _center("أبطأ الأطباق", 11)
            for x in dishes:
                _row(
                    "{} (×{})".format(x.get("name") or "", x.get("count") or 0),
                    str(x.get("avg_total_min")) + " د",
                    9,
                )
        hours = d.get("by_hour") or []
        if hours:
            _dash()
            _center("التوزيع الساعي (توقيت الجزائر)", 11)
            cells = [
                "{}:00 ×{} ({} د)".format(
                    h.get("hour"), h.get("count"), h.get("avg_total_min")
                )
                for h in hours
            ]
            for i in range(0, len(cells), 4):
                _need()
                c.setFont("Arabic", 9)
                c.drawCentredString(W / 2, y[0], _ar("  ·  ".join(cells[i : i + 4])))
                y[0] -= 13
        c.showPage()
        c.save()
        buf.seek(0)
        fname = "kitchen-stats-" + str(d.get("days") or 0) + "d.pdf"
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p405: تصدير أداء المطبخ CSV (BOM لـ Excel) ----------
    @router.get("/kitchen-stats.csv")
    async def kitchen_stats_csv(days: int = 7, user: dict = Depends(get_current_user)):
        d = await kitchen_stats(days, user)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = []
        lines.append("البند,القيمة")
        lines.append("أيام الفترة," + _cell(d.get("days")))
        lines.append("الطلبات المقدَّمة," + _cell(d.get("count")))
        lines.append("متوسط الانتظار (د)," + _cell(d.get("avg_wait_min")))
        lines.append("متوسط التحضير (د)," + _cell(d.get("avg_prep_min")))
        lines.append("متوسط الإجمالي (د)," + _cell(d.get("avg_total_min")))
        lines.append("المتأخرة (≥15د)," + _cell(d.get("late_count")))
        dishes = d.get("slowest_dishes") or []
        if dishes:
            lines.append("")
            lines.append("الطبق,المرات,متوسط الزمن (د)")
            for x in dishes:
                lines.append(
                    ",".join(
                        [
                            _cell(x.get("name")),
                            _cell(x.get("count")),
                            _cell(x.get("avg_total_min")),
                        ]
                    )
                )
        hours = d.get("by_hour") or []
        if hours:
            lines.append("")
            lines.append("الساعة,عدد الطلبات,متوسط الزمن (د)")
            for h in hours:
                lines.append(
                    ",".join(
                        [
                            _cell(h.get("hour")),
                            _cell(h.get("count")),
                            _cell(h.get("avg_total_min")),
                        ]
                    )
                )
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "kitchen-stats-" + str(d.get("days") or 0) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p367: دوران الطاولات — طلبات وإيراد ومدة الجلسة لكل طاولة ----------
    @router.get("/table-stats")
    async def table_stats(days: int = 7, user: dict = Depends(get_current_user)):
        days = max(1, min(int(days or 7), 90))
        since = _now() - timedelta(days=days)
        pipeline = [
            {
                "$match": {
                    "created_at": {"$gte": since},
                    "table_id": {"$ne": None},
                    "status": {"$nin": ["cancelled", "scheduled"]},
                }
            },
            {
                "$addFields": {
                    "bill": {
                        "$max": [
                            {
                                "$subtract": [
                                    {
                                        "$reduce": {
                                            "input": {"$cond": [{"$isArray": "$items"}, "$items", []]},  # p639
                                            "initialValue": 0,
                                            "in": {
                                                "$add": [
                                                    "$$value",
                                                    {
                                                        "$multiply": [
                                                            _mnum({"$ifNull": ["$$this.quantity", 0]}),
                                                            _mnum({"$ifNull": ["$$this.unit_price", 0]}),
                                                        ]
                                                    },
                                                ]
                                            },
                                        }
                                    },
                                    _mnum({"$ifNull": ["$discount.amount", 0]}),
                                ]
                            },
                            0,
                        ]
                    },
                    "dur_ms": {
                        "$cond": [
                            {"$and": ["$timestamps.served", "$created_at"]},
                            {"$subtract": ["$timestamps.served", "$created_at"]},
                            None,
                        ]
                    },
                    # p367/p366: الإيراد = المدفوع فعلاً — كامل الفاتورة إن paid، وإلا مجموع دفعات payments
                    "rev": {
                        "$cond": [
                            {"$eq": ["$payment_status", "paid"]},
                            {
                                "$max": [
                                    {
                                        "$subtract": [
                                            {
                                                "$reduce": {
                                                    "input": {
                                                        "$cond": [
                                                            {"$isArray": "$items"},
                                                            "$items",
                                                            [],
                                                        ]
                                                    },
                                                    "initialValue": 0,
                                                    "in": {
                                                        "$add": [
                                                            "$$value",
                                                            {
                                                                "$multiply": [
                                                                    _mnum({"$ifNull": ["$$this.quantity", 0]}),
                                                                    _mnum({"$ifNull": ["$$this.unit_price", 0]}),
                                                                ]
                                                            },
                                                        ]
                                                    },
                                                }
                                            },
                                            _mnum({"$ifNull": ["$discount.amount", 0]}),
                                        ]
                                    },
                                    0,
                                ]
                            },
                            {
                                "$reduce": {
                                    "input": {"$cond": [{"$isArray": "$payments"}, "$payments", []]},  # p639
                                    "initialValue": 0,
                                    "in": {
                                        "$add": [
                                            "$$value",
                                            _mnum({"$ifNull": ["$$this.amount", 0]}),
                                        ]
                                    },
                                }
                            },
                        ]
                    },
                }
            },
            {
                "$group": {
                    "_id": "$table_id",
                    "orders": {"$sum": 1},
                    "revenue": {"$sum": "$rev"},
                    "avg_bill": {"$avg": "$bill"},
                    "avg_dur_ms": {"$avg": "$dur_ms"},
                }
            },
        ]
        rows = await _orders().aggregate(pipeline).to_list(100)
        tables = {t["id"]: t async for t in _tables().find({}, {"_id": 0})}
        out = []
        for r in rows:
            t = tables.get(r["_id"]) or {}
            out.append(
                {
                    "table_id": r["_id"],
                    "table_name": t.get("name") or r["_id"],
                    "seats": t.get("seats") or 0,
                    "orders": r["orders"],
                    "revenue": round(float(r.get("revenue") or 0), 2),
                    "avg_bill": round(float(r.get("avg_bill") or 0), 2),
                    "avg_duration_min": round(
                        float(r.get("avg_dur_ms") or 0) / 60000, 1
                    ),
                    "orders_per_day": round(r["orders"] / days, 2),
                }
            )
        # الطاولات بلا طلبات في الفترة تظهر بأصفار — لكشف الطاولات الميتة
        seen = {r["table_id"] for r in out}
        for tid, t in tables.items():
            if tid not in seen:
                out.append(
                    {
                        "table_id": tid,
                        "table_name": t.get("name") or tid,
                        "seats": t.get("seats") or 0,
                        "orders": 0,
                        "revenue": 0,
                        "avg_bill": 0,
                        "avg_duration_min": 0,
                        "orders_per_day": 0,
                    }
                )
        out.sort(key=lambda x: -x["revenue"])
        return {
            "days": days,
            "tables": out,
            "total_orders": sum(r["orders"] for r in out),
            "total_revenue": round(sum(r["revenue"] for r in out), 2),
        }

    # ---------- p392: تقرير دوران الطاولات PDF ----------
    @router.get("/table-stats.pdf")
    async def table_stats_pdf(days: int = 7, user: dict = Depends(get_current_user)):
        d = await table_stats(days, user)  # نفس تجميعة JSON تمامًا — لا تغيير على المنطق
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": user.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 30:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _row(label, val, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(label))
            c.drawString(MARGIN, y[0], _ar(val))
            y[0] -= size + 5

        def _dash():
            _need()
            c.setDash(1, 2)
            c.line(MARGIN, y[0] + 4, W - MARGIN, y[0] + 4)
            c.setDash(1, 0)
            y[0] -= 10

        _center(store, 16)
        _center("تقرير دوران الطاولات", 13)
        _center("آخر {} يومًا".format(d.get("days") or 0), 11)
        _dash()
        _row("إجمالي الطلبات", str(d.get("total_orders") or 0))
        _row("إجمالي الإيراد المحصَّل", str(d.get("total_revenue") or 0), 12)
        tables = d.get("tables") or []
        if tables:
            _dash()
            _center("الترتيب حسب الإيراد", 11)
            for i, t in enumerate(tables, 1):
                _need()
                c.setFont("Arabic", 11)
                c.drawRightString(
                    W - MARGIN,
                    y[0],
                    _ar(
                        "{}. {} ({} مقعد)".format(
                            i, t.get("table_name") or "—", t.get("seats") or 0
                        )
                    ),
                )
                c.drawString(MARGIN, y[0], _ar(str(t.get("revenue") or 0)))
                y[0] -= 15
                _need()
                c.setFont("Arabic", 9)
                sub = "طلبات: {} · متوسط الفاتورة: {} · متوسط الجلسة: {} د · طلب/يوم: {}".format(
                    t.get("orders") or 0,
                    t.get("avg_bill") or 0,
                    t.get("avg_duration_min") or 0,
                    t.get("orders_per_day") or 0,
                )
                c.drawRightString(W - MARGIN - 14, y[0], _ar(sub))
                y[0] -= 14
        c.showPage()
        c.save()
        buf.seek(0)
        fname = "table-stats-" + str(d.get("days") or 0) + "d.pdf"
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p404: تصدير إحصاءات الطاولات CSV (BOM لـ Excel) ----------
    @router.get("/table-stats.csv")
    async def table_stats_csv(days: int = 7, user: dict = Depends(get_current_user)):
        d = await table_stats(days, user)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = []
        lines.append(
            "الطاولة,المقاعد,الطلبات,طلبات/يوم,متوسط الفاتورة,متوسط المدة (د),الإيراد المحصَّل"
        )
        for t in d.get("tables") or []:
            lines.append(
                ",".join(
                    [
                        _cell(t.get("table_name")),
                        _cell(t.get("seats")),
                        _cell(t.get("orders")),
                        _cell(t.get("orders_per_day")),
                        _cell(t.get("avg_bill")),
                        _cell(t.get("avg_duration_min")),
                        _cell(t.get("revenue")),
                    ]
                )
            )
        lines.append(
            ",".join(
                [
                    _cell("الإجمالي"),
                    "",
                    _cell(d.get("total_orders")),
                    "",
                    "",
                    "",
                    _cell(d.get("total_revenue")),
                ]
            )
        )
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "table-stats-" + str(d.get("days") or 0) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p369: أداء النوادل — طلبات وإيراد وزمن لكل موظف ----------
    @router.get("/waiter-stats")
    async def waiter_stats(days: int = 7, user: dict = Depends(get_current_user)):
        days = max(1, min(int(days or 7), 90))
        since = _now() - timedelta(days=days)
        # p639: operand-level guards — poisoned stored qty/price/discount
        # (text/NaN/±Inf) reads as 0, non-array items as empty; sound
        # values keep flowing (the P635 D6e doctrine)
        _bill = {
            "$max": [
                {
                    "$subtract": [
                        {
                            "$reduce": {
                                "input": {"$cond": [{"$isArray": "$items"}, "$items", []]},
                                "initialValue": 0,
                                "in": {
                                    "$add": [
                                        "$$value",
                                        {
                                            "$multiply": [
                                                _mnum({"$ifNull": ["$$this.quantity", 0]}),
                                                _mnum({"$ifNull": ["$$this.unit_price", 0]}),
                                            ]
                                        },
                                    ]
                                },
                            }
                        },
                        _mnum({"$ifNull": ["$discount.amount", 0]}),
                    ]
                },
                0,
            ]
        }
        _rev = {
            "$cond": [  # الإيراد المحصَّل: كامل الفاتورة إن paid وإلا مجموع دفعات p366
                {"$eq": ["$payment_status", "paid"]},
                _bill,
                {
                    "$reduce": {
                        "input": {"$cond": [{"$isArray": "$payments"}, "$payments", []]},  # p639
                        "initialValue": 0,
                        "in": {"$add": ["$$value", _mnum({"$ifNull": ["$$this.amount", 0]})]},
                    }
                },
            ]
        }
        pipeline = [
            {
                "$match": {
                    "created_at": {"$gte": since},
                    "created_by": {
                        "$nin": [
                            None,
                            "QR",
                            "KIOSK",
                        ],  # قنوات الزبون الذاتية ليست نوادل
                        "$not": {"$regex": "^جار:"},
                    },
                }
            },
            {
                "$addFields": {
                    "bill": _bill,
                    "rev": _rev,
                    "dur_ms": {
                        "$cond": [
                            {"$and": ["$timestamps.served", "$created_at"]},
                            {"$subtract": ["$timestamps.served", "$created_at"]},
                            None,
                        ]
                    },
                    "cxl": {"$eq": ["$status", "cancelled"]},
                }
            },
            {
                "$group": {
                    "_id": "$created_by",
                    "orders": {"$sum": {"$cond": ["$cxl", 0, 1]}},
                    "cancelled": {"$sum": {"$cond": ["$cxl", 1, 0]}},
                    "revenue": {"$sum": {"$cond": ["$cxl", 0, "$rev"]}},
                    "avg_bill": {"$avg": {"$cond": ["$cxl", None, "$bill"]}},
                    "avg_dur_ms": {"$avg": "$dur_ms"},
                }
            },
            {"$sort": {"revenue": -1}},
            {"$limit": 50},
        ]
        rows = await _orders().aggregate(pipeline).to_list(50)
        return {
            "days": days,
            "waiters": [
                {
                    "name": r["_id"],
                    "orders": r["orders"],
                    "cancelled": r["cancelled"],
                    "revenue": round(float(r.get("revenue") or 0), 2),
                    "avg_bill": round(float(r.get("avg_bill") or 0), 2),
                    "avg_duration_min": round(
                        float(r.get("avg_dur_ms") or 0) / 60000, 1
                    ),
                }
                for r in rows
            ],
            "total_waiters": len(rows),
        }

    # ---------- p397: تصدير أداء الندل CSV (BOM لـ Excel) ----------
    @router.get("/waiter-stats.csv")
    async def waiter_stats_csv(days: int = 7, user: dict = Depends(get_current_user)):
        d = await waiter_stats(days, user)  # نفس تجميعة JSON تمامًا
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["النادل,الطلبات,الملغاة,متوسط الفاتورة,متوسط المدة (د),الإيراد المحصَّل"]
        for w in d.get("waiters") or []:
            lines.append(
                ",".join(
                    [
                        _cell(w.get("name")),
                        _cell(w.get("orders")),
                        _cell(w.get("cancelled")),
                        _cell(w.get("avg_bill")),
                        _cell(w.get("avg_duration_min")),
                        _cell(w.get("revenue")),
                    ]
                )
            )
        lines.append("")
        lines.append(
            ",".join(
                [
                    "الإجمالي",
                    _cell(
                        sum(int(w.get("orders") or 0) for w in (d.get("waiters") or []))
                    ),
                    _cell(
                        sum(
                            int(w.get("cancelled") or 0)
                            for w in (d.get("waiters") or [])
                        )
                    ),
                    "",
                    "",
                    _cell(
                        round(
                            sum(
                                float(w.get("revenue") or 0)
                                for w in (d.get("waiters") or [])
                            ),
                            2,
                        )
                    ),
                ]
            )
        )
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "waiter-stats-" + str(d.get("days") or 0) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p385: تقرير أداء الندل PDF ----------
    @router.get("/waiter-stats.pdf")
    async def waiter_stats_pdf(days: int = 7, user: dict = Depends(get_current_user)):
        d = await waiter_stats(
            days, user
        )  # نفس تجميعة JSON تمامًا — لا تغيير على المنطق
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": user.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 30:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _row(label, val, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(label))
            c.drawString(MARGIN, y[0], _ar(val))
            y[0] -= size + 5

        def _dash():
            _need()
            c.setDash(1, 2)
            c.line(MARGIN, y[0] + 4, W - MARGIN, y[0] + 4)
            c.setDash(1, 0)
            y[0] -= 10

        _center(store, 16)
        _center("تقرير أداء الندل", 13)
        _center("آخر {} يومًا".format(d.get("days") or 0), 11)
        _dash()
        waiters = d.get("waiters") or []
        tot_orders = sum(int(w.get("orders") or 0) for w in waiters)
        tot_rev = round(sum(float(w.get("revenue") or 0) for w in waiters), 2)
        _row("عدد الندل", str(d.get("total_waiters") or 0))
        _row("إجمالي الطلبات", str(tot_orders))
        _row("إجمالي الإيراد المحصَّل", str(tot_rev), 12)
        if waiters:
            _dash()
            _center("الترتيب حسب الإيراد", 11)
            for i, w in enumerate(waiters, 1):
                _need()
                c.setFont("Arabic", 11)
                c.drawRightString(
                    W - MARGIN, y[0], _ar("{}. {}".format(i, w.get("name") or "—"))
                )
                c.drawString(MARGIN, y[0], _ar(str(w.get("revenue") or 0)))
                y[0] -= 15
                _need()
                c.setFont("Arabic", 9)
                sub = "طلبات: {} · ملغاة: {} · متوسط الفاتورة: {} · متوسط المدة: {} د".format(
                    w.get("orders") or 0,
                    w.get("cancelled") or 0,
                    w.get("avg_bill") or 0,
                    w.get("avg_duration_min") or 0,
                )
                c.drawRightString(W - MARGIN - 14, y[0], _ar(sub))
                y[0] -= 14
        c.showPage()
        c.save()
        buf.seek(0)
        fname = "waiter-stats-" + str(d.get("days") or 0) + "d.pdf"
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p370: حجوزات الطاولات المسبقة ----------
    def _resv():
        return db.restaurant_reservations

    def _resv_out(r):
        r = dict(r)
        r.pop("_id", None)
        return r

    def _parse_when(raw):
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(
                    tzinfo=timezone(timedelta(hours=1))
                )  # الافتراضي توقيت الجزائر
            return dt.astimezone(timezone.utc)
        except Exception:
            return None

    # ---------- p478: تذكيرات الحجوزات خلال 24 ساعة — داخلي + WhatsApp اختياري ----------
    async def _send_reservation_reminder(r, user):
        tenant_id = user.get("tenant_id")
        when = r.get("reserved_for")
        try:
            if when is not None and getattr(when, "tzinfo", None) is None:
                when = when.replace(tzinfo=timezone.utc)
            when_txt = when.astimezone(timezone(timedelta(hours=1))).strftime(
                "%Y-%m-%d %H:%M"
            )
        except Exception:
            when_txt = str(when or "")
        title = "تذكير: حجز طاولة يقترب"
        msg = "حجز {} على طاولة {} لعدد {} أشخاص بتاريخ {}.".format(
            r.get("customer_name") or "زبون",
            r.get("table_name") or "—",
            r.get("party_size") or 0,
            when_txt,
        )
        admins = await db.users.find(
            {"role": {"$in": ["admin", "tenant_admin"]}}, {"_id": 0, "id": 1}
        ).to_list(20)
        for a in admins:
            await db.notifications.insert_one(
                {
                    "id": str(uuid.uuid4()),
                    "tenant_id": tenant_id,
                    "user_id": a.get("id"),
                    "type": "reservation_reminder",
                    "title": title,
                    "message": msg,
                    "data": {
                        "resv_id": r.get("id"),
                        "table_name": r.get("table_name"),
                        "reserved_for": when.isoformat()
                        if hasattr(when, "isoformat")
                        else str(when or ""),
                    },
                    "link": "/tables",
                    "read": False,
                    "created_at": _now().isoformat(),
                }
            )
        wa_sent = False
        wa_status = "no_phone"
        if r.get("customer_phone"):
            try:
                from services.whatsapp_service import WhatsAppService

                res = await WhatsAppService().send_message(r["customer_phone"], msg)
                wa_sent = bool(res.get("sent"))
                wa_status = (
                    "sent"
                    if wa_sent
                    else str(res.get("error") or res.get("status") or "failed")
                )
            except Exception as exc:
                wa_status = str(exc)[:120]
        await _resv().update_one(
            {"id": r.get("id")},
            {
                "$set": {
                    "reminder_sent": True,
                    "reminder_result": {
                        "at": _now(),
                        "admin_count": len(admins),
                        "whatsapp_sent": wa_sent,
                        "whatsapp_status": wa_status,
                    },
                }
            },
        )
        try:
            from services.outbox import outbox_write
            from config.database import main_db as _mdb

            await outbox_write(
                _mdb,
                "reservation.reminder",
                {
                    "resv_id": r.get("id"),
                    "customer_name": r.get("customer_name"),
                    "table_name": r.get("table_name"),
                    "reserved_for": when.isoformat()
                    if hasattr(when, "isoformat")
                    else str(when or ""),
                    "whatsapp_sent": wa_sent,
                },
                tenant_id=tenant_id or "platform",
                source="restaurant",
            )
        except Exception:
            pass
        return {"admins": len(admins), "whatsapp_sent": wa_sent}

    async def _run_reservation_reminders(user):
        now = _now()
        rows = (
            await _resv()
            .find(
                {
                    "status": "booked",
                    "reminder_sent": {"$ne": True},
                    "reserved_for": {"$gte": now, "$lte": now + timedelta(hours=24)},
                }
            )
            .sort("reserved_for", 1)
            .to_list(100)
        )
        sent = 0
        for r in rows:
            # المطالبة الذرية تمنع تكرار الرسائل عند تزامن طلبين أو استطلاعين.
            claimed = await _resv().find_one_and_update(
                {"id": r.get("id"), "status": "booked", "reminder_sent": {"$ne": True}},
                {"$set": {"reminder_sent": True, "reminder_claimed_at": now}},
            )
            if claimed:
                await _send_reservation_reminder(claimed, user)
                sent += 1
        return sent

    @router.get("/reservations")
    async def list_reservations(days: int = 7, user: dict = Depends(get_current_user)):
        days = max(1, min(int(days or 7), 30))
        now = _now()
        # p382: حجز مضى على موعده أكثر من ساعتين بلا حضور يُوسم no_show تلقائيًا (كسولًا عند القراءة)
        await _resv().update_many(
            {"status": "booked", "reserved_for": {"$lt": now - timedelta(hours=2)}},
            {"$set": {"status": "no_show", "auto_no_show": True, "updated_at": now}},
        )
        # p478: التذكير الكسول يعمل مع الاستطلاع الحالي لشاشة الطاولات.
        await _run_reservation_reminders(user)
        rows = (
            await _resv()
            .find(
                {
                    "reserved_for": {
                        "$gte": now - timedelta(hours=3),
                        "$lte": now + timedelta(days=days),
                    },
                }
            )
            .sort("reserved_for", 1)
            .to_list(300)
        )
        return [_resv_out(r) for r in rows]

    # ---------- p478: تشغيل تذكيرات الحجوزات المستحقة يدويًا/من مجدول خارجي ----------
    @router.post("/reservations/reminders/run")
    async def run_reservation_reminders(user: dict = Depends(get_current_user)):
        sent = await _run_reservation_reminders(user)
        return {"sent": sent, "window_hours": 24}

    @router.post("/reservations")
    async def create_reservation(
        data: ReservationIn, user: dict = Depends(get_current_user)
    ):
        name = (data.customer_name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="اسم الزبون مطلوب")
        t = await _tables().find_one({"id": data.table_id})
        if not t:
            raise HTTPException(status_code=404, detail="الطاولة غير موجودة")
        when = _parse_when(data.reserved_for)
        if not when:
            raise HTTPException(status_code=400, detail="موعد الحجز غير صالح")
        if when <= _now():
            raise HTTPException(
                status_code=400, detail="موعد الحجز يجب أن يكون في المستقبل"
            )
        # p494: party_size=0 كان يمرّ صامتًا (0 or 1 → 1) — تحقق صريح
        ps = int(data.party_size) if data.party_size is not None else 1
        if not (1 <= ps <= 50):
            raise HTTPException(status_code=400, detail="عدد الأشخاص غير صالح")
        win = timedelta(minutes=90)  # تعارض: نفس الطاولة وحجز قائم ضمن ±90 دقيقة
        # p494: قفل حجز على مستوى الطاولة — قراءة clash ثم إدراج كانت تسمح
        # بحجزين متزامنين لنفس الموعد. القفل العتيق (>30s) يُسترد تلقائيًا.
        lock = await _tables().find_one_and_update(
            {
                "id": data.table_id,
                "$or": [
                    {"_booking_lock": {"$ne": True}},
                    {"_booking_lock_at": {"$lt": _now() - timedelta(seconds=30)}},
                ],
            },
            {"$set": {"_booking_lock": True, "_booking_lock_at": _now()}},
        )
        if not lock:
            raise HTTPException(
                status_code=409,
                detail="حجز آخر قيد التنفيذ على هذه الطاولة — أعد المحاولة",
            )
        try:
            clash = await _resv().find_one(
                {
                    "table_id": data.table_id,
                    "status": "booked",
                    "reserved_for": {"$gt": when - win, "$lt": when + win},
                }
            )  # حدّان حصريان: فرق 90د بالضبط مسموح
            if clash:
                raise HTTPException(
                    status_code=409,
                    detail=f"الطاولة محجوزة في موعد قريب ({clash.get('customer_name', '')})",
                )
            doc = {
                "id": f"resv_{uuid.uuid4().hex[:12]}",
                "table_id": t["id"],
                "table_name": t.get("name"),
                "customer_name": name,
                "customer_phone": _clean_phone(data.customer_phone),
                "reserved_for": when,
                "party_size": ps,
                "notes": (data.notes or "").strip() or None,
                "status": "booked",
                "reminder_sent": False,
                "created_by": user.get("username") or user.get("email"),
                "created_at": _now(),
                "updated_at": _now(),
            }
            await _resv().insert_one(doc)
        finally:
            await _tables().update_one(
                {"id": data.table_id},
                {"$unset": {"_booking_lock": "", "_booking_lock_at": ""}},
            )
        await _publish_resv("reservation.created", doc, user)  # p393
        return _resv_out(doc)

    @router.put("/reservations/{resv_id}/status")
    async def update_reservation_status(
        resv_id: str, data: ReservationStatusIn, user: dict = Depends(get_current_user)
    ):
        if data.status not in ("seated", "cancelled", "no_show"):
            raise HTTPException(status_code=400, detail="حالة غير صالحة")
        r = await _resv().find_one({"id": resv_id})
        if not r:
            raise HTTPException(status_code=404, detail="الحجز غير موجود")
        if r.get("status") in ("cancelled", "no_show"):
            raise HTTPException(status_code=400, detail="الحجز منتهٍ — لا يمكن تعديله")
        await _resv().update_one(
            {"id": resv_id},
            {
                "$set": {
                    "status": data.status,
                    "updated_at": _now(),
                    "handled_by": user.get("username") or user.get("email"),
                }
            },
        )
        upd = await _resv().find_one({"id": resv_id})
        await _publish_resv("reservation.updated", upd, user)  # p393
        return _resv_out(upd)

    # ---------- p429: تعديل الحجز القائم (طاولة/اسم/هاتف/موعد/أشخاص/ملاحظات) ----------
    @router.put("/reservations/{resv_id}")
    async def edit_reservation(
        resv_id: str, data: dict = None, user: dict = Depends(get_current_user)
    ):
        data = data or {}
        r = await _resv().find_one({"id": resv_id})
        if not r:
            raise HTTPException(status_code=404, detail="الحجز غير موجود")
        if r.get("status") != "booked":
            raise HTTPException(status_code=400, detail="لا يُعدَّل إلا حجز قائم")
        sets = {"updated_at": _now()}
        if "table_id" in data and data.get("table_id"):
            t = await _tables().find_one({"id": data["table_id"]})
            if not t:
                raise HTTPException(status_code=404, detail="الطاولة غير موجودة")
            sets["table_id"] = t["id"]
            sets["table_name"] = t.get("name")
        if "customer_name" in data:
            nm = (data.get("customer_name") or "").strip()
            if not nm:
                raise HTTPException(status_code=400, detail="اسم الزبون مطلوب")
            sets["customer_name"] = nm
        if "customer_phone" in data:
            sets["customer_phone"] = _clean_phone(data.get("customer_phone"))
        if "reserved_for" in data and data.get("reserved_for"):
            rf = _parse_when(
                data.get("reserved_for")
            )  # نفس دلالة الإنشاء: النائي = توقيت الجزائر
            if not rf:
                raise HTTPException(status_code=400, detail="موعد غير صالح")
            sets["reserved_for"] = rf
            sets["auto_no_show"] = False  # تعديل الموعد يلغي الوسم الآلي السابق
        if "party_size" in data and data.get("party_size") is not None:
            ps = int(data.get("party_size"))
            if ps < 1 or ps > 50:
                raise HTTPException(status_code=400, detail="عدد الأشخاص 1–50")
            sets["party_size"] = ps
        if "notes" in data:
            sets["notes"] = (data.get("notes") or "").strip() or None
        if "reserved_for" in sets or "customer_phone" in sets:
            sets["reminder_sent"] = False
            sets["reminder_result"] = None
        # منع التعارض عند تغيير الطاولة/الموعد: حجز قائم آخر ضمن ±90 دقيقة
        new_table = sets.get("table_id", r.get("table_id"))
        new_when = sets.get("reserved_for", r.get("reserved_for"))
        if new_when is not None and getattr(new_when, "tzinfo", None) is None:
            new_when = new_when.replace(tzinfo=timezone.utc)
        win = timedelta(minutes=90)
        clash = await _resv().find_one(
            {
                "id": {"$ne": resv_id},
                "table_id": new_table,
                "status": "booked",
                "reserved_for": {"$gt": new_when - win, "$lt": new_when + win},
            }
        )
        if clash:
            raise HTTPException(
                status_code=409, detail="تعارض مع حجز آخر على نفس الطاولة"
            )
        await _resv().update_one({"id": resv_id}, {"$set": sets})
        upd = await _resv().find_one({"id": resv_id})
        await _publish_resv("reservation.updated", upd, user)
        return _resv_out(upd)

    # ---------- p476: إشغال مقاعد الطاولات من الحجوزات — نواة CSV/PDF ----------
    async def _reservation_table_occupancy_rows(
        days: int, date_from: Optional[str] = None, date_to: Optional[str] = None
    ):
        d1 = d2 = None
        if date_from or date_to:
            d1, d2, start, end = await _period_bounds(date_from, date_to)
            date_query = {"$gte": start, "$lt": end}
            suffix = str(d1) + "_" + str(d2)
        else:
            days = max(1, min(int(days), 365))
            date_query = {"$gte": _now() - timedelta(days=days)}
            suffix = str(days) + "d"
        tables = (
            await _tables()
            .find({}, {"_id": 0, "id": 1, "name": 1, "seats": 1})
            .to_list(1000)
        )
        stats = {}
        for t in tables:
            stats[t.get("id")] = {
                "table_id": t.get("id"),
                "table": t.get("name") or "—",
                "seats": max(0, int(t.get("seats") or 0)),
                "total": 0,
                "seated": 0,
                "no_show": 0,
                "cancelled": 0,
                "guests": 0,
            }
        async for r in _resv().find(
            {"reserved_for": date_query},
            {"_id": 0, "table_id": 1, "table_name": 1, "party_size": 1, "status": 1},
        ):
            tid = r.get("table_id")
            if tid not in stats:
                stats[tid] = {
                    "table_id": tid,
                    "table": r.get("table_name") or "طاولة محذوفة",
                    "seats": 0,
                    "total": 0,
                    "seated": 0,
                    "no_show": 0,
                    "cancelled": 0,
                    "guests": 0,
                }
            a = stats[tid]
            a["total"] += 1
            status = r.get("status") or "booked"
            if status == "seated":
                a["seated"] += 1
                a["guests"] += max(0, int(r.get("party_size") or 0))
            elif status == "no_show":
                a["no_show"] += 1
            elif status == "cancelled":
                a["cancelled"] += 1
        rows = []
        for a in stats.values():
            capacity = a["seated"] * a["seats"]
            a["occupancy"] = (
                round(100.0 * a["guests"] / capacity, 1) if capacity else 0.0
            )
            rows.append(a)
        rows.sort(key=lambda a: (-a["seated"], -a["total"], str(a["table"])))
        return days, rows, suffix, d1, d2

    @router.get("/reservation-table-occupancy.csv")
    async def reservation_table_occupancy_csv(
        days: int = 30,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        user: dict = Depends(get_current_user),
    ):
        days, rows, suffix, d1, d2 = await _reservation_table_occupancy_rows(
            days, date_from, date_to
        )
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = [
            "الطاولة,المقاعد,الحجوزات,حضروا,لم يحضروا,أُلغيت,الضيوف الحاضرون,إشغال المقاعد %"
        ]
        for a in rows:
            lines.append(
                ",".join(
                    [
                        _cell(a["table"]),
                        _cell(a["seats"]),
                        _cell(a["total"]),
                        _cell(a["seated"]),
                        _cell(a["no_show"]),
                        _cell(a["cancelled"]),
                        _cell(a["guests"]),
                        _cell(a["occupancy"]),
                    ]
                )
            )
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "reservation-table-occupancy-" + suffix + ".csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p476: إشغال مقاعد الطاولات من الحجوزات PDF ----------
    @router.get("/reservation-table-occupancy.pdf")
    async def reservation_table_occupancy_pdf(
        days: int = 30,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        user: dict = Depends(get_current_user),
    ):
        days, rows, suffix, d1, d2 = await _reservation_table_occupancy_rows(
            days, date_from, date_to
        )
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": user.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 24:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _row(label, value, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(label))
            c.drawString(MARGIN, y[0], str(value))
            y[0] -= size + 5

        if store:
            _center(store, 13)
        _center("إشغال مقاعد الطاولات من الحجوزات", 12)
        _center(
            ((str(d1) + " → " + str(d2)) if d1 else ("آخر " + str(days) + " يومًا"))
            + " — الحضور الفعلي فقط",
            9,
        )
        y[0] -= 4
        _row("عدد الطاولات", len(rows))
        _row("الحجوزات", sum(a["total"] for a in rows))
        _row("الضيوف الحاضرون", sum(a["guests"] for a in rows))
        y[0] -= 6
        if rows:
            _center("الطاولة | الحجوزات | حضروا | الضيوف | إشغال المقاعد", 10)
            for a in rows:
                value = "{} | {} | {} | {}%".format(
                    a["total"], a["seated"], a["guests"], a["occupancy"]
                )
                _row(a["table"], value)
        else:
            _center("لا طاولات في الفترة", 10)
        c.showPage()
        c.save()
        buf.seek(0)
        fname = "reservation-table-occupancy-" + suffix + ".pdf"
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p465: اتجاه التغيّب عن الحجوزات اليومي CSV (توقيت الجزائر — BOM لـ Excel) ----------
    @router.get("/no-show-rate.csv")
    async def no_show_rate_csv(days: int = 30, user: dict = Depends(get_current_user)):
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        pipeline = [
            {"$match": {"created_at": {"$gte": since}}},
            {
                "$group": {
                    "_id": {
                        "$dateToString": {
                            "date": "$created_at",
                            "format": "%Y-%m-%d",
                            "timezone": "Africa/Algiers",
                        }
                    },
                    "total": {"$sum": 1},
                    "seated": {
                        "$sum": {"$cond": [{"$eq": ["$status", "seated"]}, 1, 0]}
                    },
                    "cancelled": {
                        "$sum": {"$cond": [{"$eq": ["$status", "cancelled"]}, 1, 0]}
                    },
                    "no_show": {
                        "$sum": {"$cond": [{"$eq": ["$status", "no_show"]}, 1, 0]}
                    },
                }
            },
            {"$sort": {"_id": 1}},
        ]
        rows = await _resv().aggregate(pipeline).to_list(400)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["اليوم,الحجوزات,حضروا,أُلغيت,لم يحضروا,نسبة التغيّب %"]
        tn = ts = tc = tx = 0
        for r in rows:
            t = int(r.get("total") or 0)
            s = int(r.get("seated") or 0)
            cx = int(r.get("cancelled") or 0)
            ns = int(r.get("no_show") or 0)
            done = s + ns
            rate = round(ns / done * 100, 1) if done else 0
            tn += t
            ts += s
            tc += cx
            tx += ns
            lines.append(
                ",".join(
                    [
                        _cell(r.get("_id")),
                        _cell(t),
                        _cell(s),
                        _cell(cx),
                        _cell(ns),
                        _cell(rate),
                    ]
                )
            )
        done_t = ts + tx
        rate_t = round(tx / done_t * 100, 1) if done_t else 0
        lines.append(
            ",".join(
                [
                    _cell("المجموع ←"),
                    _cell(tn),
                    _cell(ts),
                    _cell(tc),
                    _cell(tx),
                    _cell(rate_t),
                ]
            )
        )
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "no-show-rate-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p433: حذف الحجز نهائيًا (الملغى / لم يحضر فقط) ----------
    @router.delete("/reservations/{resv_id}")
    async def delete_reservation(resv_id: str, user: dict = Depends(get_current_user)):
        r = await _resv().find_one({"id": resv_id})
        if not r:
            raise HTTPException(status_code=404, detail="الحجز غير موجود")
        if r.get("status") not in ("cancelled", "no_show"):
            raise HTTPException(status_code=400, detail="ألغِ الحجز أو أنهِه قبل حذفه")
        await _resv().delete_one({"id": resv_id})
        await _publish_resv("reservation.deleted", r, user)
        return {"deleted": True, "id": resv_id}

    # ---------- p388: تقرير الحجوزات PDF لفترة ----------
    @router.get("/reservations/report.pdf")
    async def reservations_report_pdf(
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        user: dict = Depends(get_current_user),
    ):
        d1, d2, start, end = await _period_bounds(date_from, date_to)
        rows = (
            await _resv()
            .find({"reserved_for": {"$gte": start, "$lt": end}})
            .sort("reserved_for", 1)
            .to_list(500)
        )
        dz = timezone(timedelta(hours=1))
        counts = {}
        guests = 0
        for r in rows:
            st = r.get("status") or "booked"
            counts[st] = counts.get(st, 0) + 1
            guests += int(r.get("party_size") or 0)
        done = counts.get("seated", 0) + counts.get("no_show", 0)
        noshow_pct = round(100.0 * counts.get("no_show", 0) / done, 1) if done else 0.0

        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": user.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 24:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _row(label, val, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(label))
            c.drawString(MARGIN, y[0], _ar(val))
            y[0] -= size + 5

        def _dash():
            _need()
            c.setDash(1, 2)
            c.line(MARGIN, y[0] + 4, W - MARGIN, y[0] + 4)
            c.setDash(1, 0)
            y[0] -= 10

        _center(store, 16)
        _center("تقرير الحجوزات", 13)
        _center(str(d1) + " → " + str(d2), 11)
        _dash()
        _row("إجمالي الحجوزات", str(len(rows)))
        _row("مؤكدة (قائمة)", str(counts.get("booked", 0)))
        _row("حضروا", str(counts.get("seated", 0)))
        _row("ملغاة", str(counts.get("cancelled", 0)))
        _row("لم يحضروا", str(counts.get("no_show", 0)))
        _row("نسبة عدم الحضور", str(noshow_pct) + "%")
        _row("إجمالي الضيوف", str(guests))
        if rows:
            _dash()
            _center("القائمة التفصيلية", 11)
            lbl = {
                "booked": "مؤكد",
                "seated": "حضر",
                "cancelled": "ملغى",
                "no_show": "لم يحضر",
            }
            for r in rows:
                _need()
                when = r.get("reserved_for")
                try:
                    when_s = (
                        when.astimezone(dz).strftime("%d/%m %H:%M")
                        if hasattr(when, "astimezone")
                        else str(when)
                    )
                except Exception:
                    when_s = str(when or "")
                line = "{} — {} — {} — {} ض — {}".format(
                    when_s,
                    r.get("customer_name") or "",
                    r.get("table_name") or "—",
                    r.get("party_size") or 0,
                    lbl.get(r.get("status"), r.get("status") or ""),
                )
                c.setFont("Arabic", 9)
                c.drawRightString(W - MARGIN, y[0], _ar(line))
                y[0] -= 13
        c.showPage()
        c.save()
        buf.seek(0)
        fname = "reservations-report-" + str(d1) + "_" + str(d2) + ".pdf"
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p406: تصدير تقرير الحجوزات CSV (BOM لـ Excel) — نفس بيانات p388 ----------
    @router.get("/reservations/report.csv")
    async def reservations_report_csv(
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        user: dict = Depends(get_current_user),
    ):
        d1, d2, start, end = await _period_bounds(date_from, date_to)
        rows = (
            await _resv()
            .find({"reserved_for": {"$gte": start, "$lt": end}})
            .sort("reserved_for", 1)
            .to_list(500)
        )
        dz = timezone(timedelta(hours=1))
        counts = {}
        guests = 0
        for r in rows:
            st = r.get("status") or "booked"
            counts[st] = counts.get(st, 0) + 1
            guests += int(r.get("party_size") or 0)
        done = counts.get("seated", 0) + counts.get("no_show", 0)
        noshow_pct = round(100.0 * counts.get("no_show", 0) / done, 1) if done else 0.0
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = []
        lines.append("البند,القيمة")
        lines.append("من," + _cell(d1))
        lines.append("إلى," + _cell(d2))
        lines.append("إجمالي الحجوزات," + _cell(len(rows)))
        lines.append("مؤكد," + _cell(counts.get("booked", 0)))
        lines.append("حضر," + _cell(counts.get("seated", 0)))
        lines.append("ملغى," + _cell(counts.get("cancelled", 0)))
        lines.append("لم يحضر," + _cell(counts.get("no_show", 0)))
        lines.append("نسبة عدم الحضور %," + _cell(noshow_pct))
        lines.append("إجمالي الضيوف," + _cell(guests))
        if rows:
            lines.append("")
            lines.append("التاريخ,الوقت,الزبون,الطاولة,الأشخاص,الحالة")
            lbl = {
                "booked": "مؤكد",
                "seated": "حضر",
                "cancelled": "ملغى",
                "no_show": "لم يحضر",
            }
            for r in rows:
                when = r.get("reserved_for")
                try:
                    local = when.astimezone(dz) if hasattr(when, "astimezone") else None
                    d_s = local.strftime("%Y-%m-%d") if local else str(when or "")
                    t_s = local.strftime("%H:%M") if local else ""
                except Exception:
                    d_s, t_s = str(when or ""), ""
                lines.append(
                    ",".join(
                        [
                            _cell(d_s),
                            _cell(t_s),
                            _cell(r.get("customer_name")),
                            _cell(r.get("table_name") or "—"),
                            _cell(r.get("party_size") or 0),
                            _cell(lbl.get(r.get("status"), r.get("status") or "")),
                        ]
                    )
                )
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "reservations-report-" + str(d1) + "_" + str(d2) + ".csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p371: تقرير إقفال اليوم (Z) للمطعم — بتوقيت الجزائر ----------
    async def _zreport_agg(start, end) -> dict:
        # p380: نواة تجميع z-report — مشتركة بين اليوم الواحد (p371) وتقارير الفترات (p380)
        # p635/p639: _mnum رُفع إلى نطاق المصنع — مصدر واحد للحقيقة

        _bill = {
            "$max": [
                {
                    "$subtract": [
                        {
                            "$reduce": {
                                "input": {"$cond": [{"$isArray": "$items"}, "$items", []]},  # p639
                                "initialValue": 0,
                                "in": {
                                    "$add": [
                                        "$$value",
                                        {
                                            "$multiply": [
                                                _mnum({"$ifNull": ["$$this.quantity", 0]}),
                                                _mnum({"$ifNull": ["$$this.unit_price", 0]}),
                                            ]
                                        },
                                    ]
                                },
                            }
                        },
                        _mnum({"$ifNull": ["$discount.amount", 0]}),
                    ]
                },
                0,
            ]
        }
        pipeline = [
            # p588b: created_at قد تكون مخزنة كسلسلة ISO (المستأجرون الأقدم) أو datetime
            {"$match": created_at_window(start, end)},
            {
                "$addFields": {
                    "bill": _bill,
                    "cxl": {"$eq": ["$status", "cancelled"]},
                    "disc_amt": {
                        "$cond": [
                            {"$eq": ["$status", "cancelled"]},
                            0,
                            {"$ifNull": ["$discount.amount", 0]},
                        ]
                    },
                    # توحيد الدفعات: p366+ لها payments[]؛ الطلبات الأقدم المدفوعة تُشتق من payment_method
                    "pay_list": {
                        "$cond": [
                            {"$gt": [{"$size": {"$cond": [{"$isArray": "$payments"}, "$payments", []]}}, 0]},  # p639
                            {"$cond": [{"$isArray": "$payments"}, "$payments", []]},
                            {
                                "$cond": [
                                    {"$eq": ["$payment_status", "paid"]},
                                    [
                                        {
                                            "method": {
                                                "$ifNull": ["$payment_method", "cash"]
                                            },
                                            "amount": _bill,
                                        }
                                    ],
                                    [],
                                ]
                            },
                        ]
                    },
                }
            },
            {
                "$facet": {
                    "overall": [
                        {
                            "$group": {
                                "_id": None,
                                "orders": {"$sum": {"$cond": ["$cxl", 0, 1]}},
                                "cancelled": {"$sum": {"$cond": ["$cxl", 1, 0]}},
                                "discounts": {"$sum": "$disc_amt"},
                                "avg_bill": {
                                    "$avg": {"$cond": ["$cxl", None, "$bill"]}
                                },
                            }
                        }
                    ],
                    # P654: keep each order's bill beside its payments. Grouping
                    # payments globally before applying the current-bill cap was
                    # the source of the edited-order overstatement.
                    "payment_rows": [
                        {"$match": {"cxl": False}},
                        {"$project": {"_id": 0, "bill": 1, "pay_list": 1, "status": 1}},
                    ],
                    "dishes": [
                        {"$match": {"cxl": False}},
                        {"$unwind": "$items"},
                        {
                            "$group": {
                                "_id": "$items.product_name",
                                "qty": {"$sum": _mnum("$items.quantity")},  # p635
                            }
                        },
                        {"$sort": {"qty": -1}},
                        {"$limit": 8},
                    ],
                    "hours": [
                        {"$match": {"cxl": False}},
                        {
                            "$group": {
                                "_id": {
                                    "$hour": {
                                        "date": "$created_at",
                                        "timezone": "Africa/Algiers",
                                    }
                                },
                                "n": {"$sum": 1},
                            }
                        },
                        {"$sort": {"_id": 1}},
                    ],
                }
            },
        ]
        rows = await _orders().aggregate(pipeline).to_list(1)
        fac = rows[0] if rows else {}
        ov = (fac.get("overall") or [{}])[0]
        # P654: cancelled orders were reversed financially; their historical
        # payment arrays are audit evidence, never current collected revenue.
        methods = effective_payment_methods(fac.get("payment_rows") or [])
        return {
            "orders": ov.get("orders", 0),
            "cancelled": ov.get("cancelled", 0),
            "discounts": round(_fnum(ov.get("discounts")), 2),  # p635
            "avg_order": round(_fnum(ov.get("avg_bill")), 2),  # p635
            "revenue": round(
                sum(m["amount"] for m in methods if m["method"] != "debt"), 2
            ),
            "by_method": methods,
            "top_dishes": [
                {"name": d["_id"], "qty": d["qty"]} for d in (fac.get("dishes") or [])
            ],
            "by_hour": [
                {"hour": h["_id"], "count": h["n"]} for h in (fac.get("hours") or [])
            ],
        }

    async def _zreport_payload(date: Optional[str]) -> dict:
        dz = timezone(timedelta(hours=1))
        try:
            day = (
                datetime.fromisoformat(str(date)).date()
                if date
                else _now().astimezone(dz).date()
            )
        except Exception:
            raise HTTPException(status_code=400, detail="تاريخ غير صالح")
        start = datetime(day.year, day.month, day.day, tzinfo=dz).astimezone(
            timezone.utc
        )
        end = start + timedelta(days=1)
        d = await _zreport_agg(start, end)
        d["date"] = day.isoformat()
        return d

    # ---------- p588b: مبيعات اليوم مجمعة حسب العائلة (عدد الأصناف + المبلغ) لشريط أعلى POS المطعم ----------
    @router.get("/family-sales")
    async def family_sales(
        date: Optional[str] = None, user: dict = Depends(get_current_user)
    ):
        dz = timezone(timedelta(hours=1))
        try:
            day = (
                datetime.fromisoformat(str(date)).date()
                if date
                else _now().astimezone(dz).date()
            )
        except Exception:
            raise HTTPException(status_code=400, detail="تاريخ غير صالح")
        start = datetime(day.year, day.month, day.day, tzinfo=dz).astimezone(
            timezone.utc
        )
        end = start + timedelta(days=1)
        # P654: returned sales are excluded too — cancellation alone still
        # inflated the family strip after an official sale return.
        sales = await db.sales.find(
            active_sales_window(start, end),
            {"_id": 0, "items": 1},
        ).to_list(5000)
        pids = {
            it.get("product_id")
            for s in sales
            for it in (s.get("items") or [])
            if it.get("product_id")
        }
        prods = await db.products.find(
            {"id": {"$in": list(pids)}},
            {"_id": 0, "id": 1, "family_name": 1, "name": 1},
        ).to_list(10000)
        fam_of = {p["id"]: (p.get("family_name") or "") for p in prods}
        # احتياط: عناصر قديمة بلا product_id — مطابقة بالاسم
        all_named = await db.products.find(
            {}, {"_id": 0, "name": 1, "family_name": 1}
        ).to_list(10000)
        by_name = {p.get("name"): (p.get("family_name") or "") for p in all_named if p.get("name")}
        agg = {}
        for s in sales:
            for it in (s.get("items") or []):
                fam = (
                    fam_of.get(it.get("product_id"))
                    or by_name.get(it.get("product_name"))
                    or "أخرى"
                )
                a = agg.setdefault(fam, {"family": fam, "qty": 0.0, "amount": 0.0})
                # p634-001: قراءة مُصفّرة للسم المخزن (NaN/Inf/نص يُحسب 0 — عقيدة
                # P577/P593-003) مع حفظ دلالة total الفارغ ⇒ الكمية × سعر الوحدة
                q = finite_or_zero(it.get("quantity"))
                a["qty"] += q
                a["amount"] += (
                    finite_or_zero(it.get("total"))
                    if it.get("total")
                    else q * finite_or_zero(it.get("unit_price"))
                )
        out = sorted(agg.values(), key=lambda x: -x["amount"])
        # p602: Arabic family labels keyed by the French canonical name
        _fam_ar = {}
        async for _f in db.product_families.find({}, {"_id": 0, "name": 1, "name_en": 1, "name_ar": 1}):
            _ar = _f.get("name_ar") or ""
            for _k in (_f.get("name_en"), _f.get("name")):
                if _k and _ar:
                    _fam_ar[_k] = _ar
        for a in out:
            a["qty"] = round(a["qty"], 2)
            a["amount"] = round(a["amount"], 2)
            a["family_ar"] = _fam_ar.get(a["family"], "")  # p602
        return {"date": day.isoformat(), "families": out}

    # ---------- p597: برنامج العمال — ملفات، حضور يومي، سلف، تسديدات، مستحقات ----------
    # p599-002: البرنامج يلتحق بنسيج صلاحيات الموظفين (عقيدة P531/P578) —
    # الإدمن/المدير/المالك يتجاوزون، البائع يحتفظ بالحضور فقط
    # (DEFAULT_PERMISSIONS)، والكاشير والطباخ محجوبان عن الأجور والمال.
    _perm = create_permission_checker(db, get_current_user)
    _workers_view = _perm("employees.view")
    _workers_edit = _perm("employees.edit")
    _workers_att = _perm("employees.attendance")

    # p599-001/005: جدران الأرقام والسقوف (عقيدة P521/P592) — allow_inf_nan
    # يغلق NaN/±inf عند pydantic (422)، والسقوف النصية تغلق الحمولات الجامحة.
    class WorkerCreate(BaseModel):
        name: str = Field(max_length=200)
        # p666: أصبح اختياريًا — العملاء الجدد يرسلون wage_amount + wage_period،
        # والقديمون يرسلون daily_wage مباشرة (السلوك القديم محفوظ حرفيًا).
        daily_wage: Optional[float] = Field(default=None, allow_inf_nan=False)
        role: Optional[str] = Field(default="", max_length=100)
        phone: Optional[str] = Field(default="", max_length=50)
        # p666: أجر بفترة (يومي/أسبوعي/شهري) + دوام العامل ومهمته.
        # الافتراضي None عمدًا: «أُرسلت الفترة صراحة» إشارة حساب في _resolve_wage.
        wage_period: Optional[str] = Field(default=None, max_length=10)
        wage_amount: Optional[float] = Field(default=None, allow_inf_nan=False)
        work_start: Optional[str] = Field(default="", max_length=5)
        work_end: Optional[str] = Field(default="", max_length=5)
        work_days: Optional[List[int]] = None

    class WorkerUpdate(BaseModel):
        name: Optional[str] = Field(default=None, max_length=200)
        daily_wage: Optional[float] = Field(default=None, allow_inf_nan=False)
        role: Optional[str] = Field(default=None, max_length=100)
        phone: Optional[str] = Field(default=None, max_length=50)
        active: Optional[bool] = None
        # p666
        wage_period: Optional[str] = Field(default=None, max_length=10)
        wage_amount: Optional[float] = Field(default=None, allow_inf_nan=False)
        work_start: Optional[str] = Field(default=None, max_length=5)
        work_end: Optional[str] = Field(default=None, max_length=5)
        work_days: Optional[List[int]] = None

    class AttendanceBody(BaseModel):
        date: Optional[str] = Field(default=None, max_length=40)
        present: bool = True

    class MoneyBody(BaseModel):
        amount: float = Field(allow_inf_nan=False)
        expense_id: Optional[str] = Field(default=None, max_length=100)
        notes: Optional[str] = Field(default="", max_length=500)
        date: Optional[str] = Field(default=None, max_length=40)

    def _fnum(v, cap=1e12):
        """p599-001 (عقيدة P577/P591-004): وثائق ما قبل الجدران قد تحمل
        NaN/±inf أو قيمًا فوق السقف — القراءة لا يجوز أن تعمي السطح:
        غير المنتهي يُصفَّر، والفائض عن السقف يُثبَّت عنده."""
        x = finite_or_zero(v)
        if x > cap:
            return cap
        if x < -cap:
            return -cap
        return x

    def _txt(v):
        """p635 (عقيدة P615-002): قيمة نصية آمنة للعرض — غير النص (NaN/رقم/None) فارغ."""
        return v if isinstance(v, str) else ""

    _dz = timezone(timedelta(hours=1))

    def _day_iso(d: Optional[str] = None) -> str:
        s = (str(d) if d else _now().astimezone(_dz).date().isoformat())[:10]
        if d:
            # p637-006: التاريخ لم يُتحقق منه قط — «GARBAGE!» قُبل (200) واستُحق
            # عنه أجر يوم لا وجود له (مقاس: الرصيد قفز +أجرة كاملة). السلاسل
            # الفارغة تبقى بسلوك «اليوم» القديم.
            try:
                datetime.fromisoformat(s)
            except ValueError:
                raise HTTPException(status_code=400, detail="تاريخ غير صالح")
        return s

    async def _worker_fin(wid: str) -> dict:
        w = await db.workers.find_one({"id": wid}, {"_id": 0})
        if not w:
            raise HTTPException(status_code=404, detail="العامل غير موجود")
        wage = _worker_eff_daily(w)  # p672: daily rate for monthly/weekly wage workers too
        att = await db.worker_attendance.find(
            {"worker_id": wid, "present": True}, {"_id": 0, "date": 1}
        ).to_list(5000)
        # p637-005: لا فهرس فريد على (worker_id, date) — وثيقة حضور مكررة
        # (سباق upsert أو استيراد معطوب) كانت تُحسب يومًا ثانيًا فتتضاعف
        # الأجرة (مقاس: present_days=5 وأجر 750 بدل 4/600). الاستحقاق بالأيام
        # المميزة نصية التاريخ — قراءة صادقة حتى مع تكرار مخزن. الجدار
        # البنيوي (فهرس فريد) قرار مالك بسبب مخاطر الهجرة.
        present_days = len({a.get("date") for a in att
                            if isinstance(a.get("date"), str)})
        accrued = round(present_days * wage, 2)
        adv = await db.worker_advances.find(
            {"worker_id": wid}, {"_id": 0, "amount": 1, "kind": 1}
        ).to_list(5000)
        adv_total = round(sum(_fnum(a.get("amount")) for a in adv), 2)
        staff_meals_total = round(sum(_fnum(a.get("amount")) for a in adv if a.get("kind") == "staff_meal"), 2)
        cash_advances_total = round(adv_total - staff_meals_total, 2)
        pays = await db.worker_payouts.find(
            {"worker_id": wid}, {"_id": 0, "amount": 1}
        ).to_list(5000)
        pay_total = round(sum(_fnum(x.get("amount")) for x in pays), 2)
        return {
            "present_days": present_days,
            "effective_daily_wage": wage,
            "wages_accrued": accrued,
            "advances_total": adv_total,
            "cash_advances_total": cash_advances_total,
            "staff_meals_total": staff_meals_total,
            "payouts_total": pay_total,
            "paid_to_worker_total": round(adv_total + pay_total, 2),
            "balance": round(accrued - adv_total - pay_total, 2),
        }

    def _resolve_wage(data_amount, data_period, data_daily,
                      cur_amount=None, cur_period=None, cur_daily=None):
        """p666: يحسم (wage_amount, wage_period, daily_wage) من المدخل والمخزون.

        - أُرسل wage_amount صراحة ⇒ فترة من المدخل أو المخزون (افتراضي daily).
        - أُرسلت wage_period فقط ⇒ يُعاد حساب المعدل من wage_amount المخزون
          (أو daily_wage كأجر فترة يومية للعمال القدامى).
        - أُرسل daily_wage فقط ⇒ السلوك القديم: فترة يومية والمبلغ هو المعدل.
        """
        period = (data_period or cur_period or "daily").strip() or "daily"
        if data_amount is not None:
            base = float(data_amount)
        elif data_period is not None:
            base = cur_amount if cur_amount is not None else cur_daily
            if base is None:
                raise HTTPException(
                    status_code=400,
                    detail="لا يمكن تغيير الفترة قبل تحديد مبلغ الأجر")
            base = float(base)
        else:
            period = "daily"
            base = float(data_daily)
        try:
            wage = effective_daily_wage(base, period)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return round(base, 2), period, wage

    async def _ensure_portal_token(wid: str, doc: Optional[dict] = None) -> str:
        """p666: رمز بوابة الرصيد — يُولَّد كسولًا للعمال ما قبل p666."""
        doc = doc if doc is not None else await db.workers.find_one(
            {"id": wid}, {"_id": 0, "portal_token": 1})
        tok = (doc or {}).get("portal_token")
        if isinstance(tok, str) and len(tok) >= 16:
            return tok
        tok = secrets.token_urlsafe(24)
        await db.workers.update_one({"id": wid}, {"$set": {"portal_token": tok}})
        return tok

    @router.get("/workers")
    async def list_workers(user: dict = Depends(_workers_view)):
        ws = await db.workers.find({}, {"_id": 0}).sort("created_at", 1).to_list(500)
        out = []
        skipped = 0
        for w in ws:
            # p637-004: وثيقة عامل بلا id كانت تُسقط قائمة الرواتب كلها
            # KeyError ⇒ 500 (مقاس) — تُتخطّى وتُحصى (امتداد عقد متوافق).
            if not isinstance(w.get("id"), str) or not w.get("id"):
                skipped += 1
                continue
            # p599-001: الحقل الخام نفسه قد يكون مسمومًا (موروث ما قبل الجدران)
            out.append({**{k: v for k, v in w.items() if k != "portal_token"},
                        "is_active": bool(w.get("active", True)),  # p674: توحيد active/is_active
                        "wage_period": w.get("wage_period") or "daily",
                        "daily_wage": _fnum(w.get("daily_wage")),
                        "effective_daily_wage": _worker_eff_daily(w),
                        **await _worker_fin(w["id"])})  # p666: الرمز لا يُسرَّب في القوائم — يُجلب من /qr حصرًا
        return {"workers": out, "skipped_malformed": skipped}

    @router.post("/workers")
    async def create_worker(
        data: WorkerCreate, user: dict = Depends(_workers_edit)
    ):
        name = (data.name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="اسم العامل مطلوب")
        if data.wage_amount is None and data.daily_wage is None:
            raise HTTPException(status_code=400, detail="أدخل أجر العامل")
        # p666: wage_amount بفترة (يومي/أسبوعي/شهري) أو daily_wage المباشر
        base, period, wage = _resolve_wage(
            data.wage_amount, data.wage_period, data.daily_wage)
        try:
            ws = clean_hhmm(data.work_start)
            we = clean_hhmm(data.work_end)
            wdays = clean_work_days(data.work_days)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        doc = {
            "id": str(uuid.uuid4()),
            "name": name,
            "daily_wage": wage,
            "wage_amount": base,
            "wage_period": period,
            "work_start": ws,
            "work_end": we,
            "work_days": wdays,
            "role": (data.role or "").strip(),
            "phone": (data.phone or "").strip(),
            "active": True,
            "portal_token": secrets.token_urlsafe(24),  # p666: رابط رصيد QR
            "created_at": _now().isoformat(),
            "created_by": user.get("name", ""),
        }
        await db.workers.insert_one(doc)
        doc.pop("_id", None)
        return {**doc, **await _worker_fin(doc["id"])}

    @router.put("/workers/{wid}")
    async def update_worker(
        wid: str, data: WorkerUpdate, user: dict = Depends(_workers_edit)
    ):
        upd = {}
        if data.name is not None and data.name.strip():
            upd["name"] = data.name.strip()
        # p666: أي مدخل أجر (مبلغ/فترة/معدل مباشر) يعيد حسم الثلاثية كاملة
        if (data.wage_amount is not None or data.wage_period is not None
                or data.daily_wage is not None):
            cur = await db.workers.find_one(
                {"id": wid},
                {"_id": 0, "wage_amount": 1, "wage_period": 1, "daily_wage": 1})
            if not cur:
                raise HTTPException(status_code=404, detail="العامل غير موجود")
            base, period, wage = _resolve_wage(
                data.wage_amount, data.wage_period, data.daily_wage,
                cur_amount=cur.get("wage_amount"),
                cur_period=cur.get("wage_period"),
                cur_daily=cur.get("daily_wage"))
            upd["wage_amount"] = base
            upd["wage_period"] = period
            upd["daily_wage"] = wage
        # p666: دوام العامل — None يعني «لا تغيّر»، "" يعني «امسح الدوام»
        try:
            if data.work_start is not None:
                upd["work_start"] = clean_hhmm(data.work_start)
            if data.work_end is not None:
                upd["work_end"] = clean_hhmm(data.work_end)
            if data.work_days is not None:
                upd["work_days"] = clean_work_days(data.work_days)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if data.role is not None:
            upd["role"] = data.role.strip()
        if data.phone is not None:
            upd["phone"] = data.phone.strip()
        if data.active is not None:
            upd["active"] = bool(data.active)
        if upd:
            upd["updated_at"] = _now().isoformat()  # p666: ختم كل عملية
            res = await db.workers.update_one({"id": wid}, {"$set": upd})
            if res.matched_count != 1:
                raise HTTPException(status_code=404, detail="العامل غير موجود")
        w = await db.workers.find_one({"id": wid}, {"_id": 0})
        # p637-001: جسم لا يُنتج $set ({} أو حقول فارغة) يتجاوز حارس `if upd:`
        # ثم كان `{**w}` يُفكّ None ⇒ 500 على عامل مجهول بدل 404 (مقاس).
        if not w:
            raise HTTPException(status_code=404, detail="العامل غير موجود")
        return {**w, "daily_wage": _fnum(w.get("daily_wage")),
                **await _worker_fin(wid)}

    @router.delete("/workers/{wid}")
    async def archive_worker(wid: str, user: dict = Depends(_workers_edit)):
        res = await db.workers.update_one({"id": wid}, {"$set": {"active": False}})
        if res.matched_count != 1:
            raise HTTPException(status_code=404, detail="العامل غير موجود")
        return {"ok": True}

    @router.delete("/workers/{wid}/permanent")
    async def delete_worker_permanent(wid: str, user: dict = Depends(_workers_edit)):
        """p673: حذف نهائي لسجل العامل من العمال وسجلات الحضور/السلف/التسديدات الداخلية.
        لا تُمسّ المصاريف أو حركات الصندوق أو القيود المحاسبية المسجّلة سابقًا (سلامة السجل المالي)."""
        w = await db.workers.find_one({"id": wid}, {"_id": 0, "id": 1, "name": 1})
        if not w:
            raise HTTPException(status_code=404, detail="العامل غير موجود")
        r_att = await db.worker_attendance.delete_many({"worker_id": wid})
        r_adv = await db.worker_advances.delete_many({"worker_id": wid})
        r_pay = await db.worker_payouts.delete_many({"worker_id": wid})
        await db.workers.delete_one({"id": wid})
        return {
            "ok": True, "deleted_id": wid, "deleted_name": w.get("name"),
            "removed_attendance": r_att.deleted_count,
            "removed_advances": r_adv.deleted_count,
            "removed_payouts": r_pay.deleted_count,
        }

    @router.get("/workers-attendance")
    async def workers_attendance(
        date: Optional[str] = None, user: dict = Depends(_workers_view)
    ):
        day = _day_iso(date)
        ws = await db.workers.find(
            {"active": {"$ne": False}},
            {"_id": 0, "id": 1, "name": 1, "daily_wage": 1, "role": 1},
        ).sort("created_at", 1).to_list(500)
        att = await db.worker_attendance.find(
            {"date": day}, {"_id": 0, "worker_id": 1, "present": 1}
        ).to_list(1000)
        # p637-002: وثيقة حضور بلا worker_id كانت تُسقط لوحة اليوم كلها
        # KeyError ⇒ 500 (مقاس) — تُتخطّى وتُحصى. p637-004: وثيقة عامل بلا
        # id كذلك. p637-007: الأجرة كانت تُعرض خامًا — NaN مخزنة أعمت اللوحة
        # (500 مقاس) بينما list_workers يعقمها بـ_fnum منذ p599-001.
        skipped = 0
        pmap = {}
        for a in att:
            _aw = a.get("worker_id")
            if not isinstance(_aw, str) or not _aw:
                skipped += 1
                continue
            pmap[_aw] = bool(a.get("present"))
        items = []
        for w in ws:
            if not isinstance(w.get("id"), str) or not w.get("id"):
                skipped += 1
                continue
            items.append({**w, "daily_wage": _fnum(w.get("daily_wage")),
                          "present": pmap.get(w["id"], False)})
        return {"date": day, "items": items, "skipped_malformed": skipped}

    @router.post("/workers/{wid}/attendance")
    async def set_attendance(
        wid: str, data: AttendanceBody, user: dict = Depends(_workers_att)
    ):
        # p599-003/004: لا حضور لشبح ولا لعامل مؤرشف — وإلا استمر الاستحقاق
        # في القسيمة بينما تستثنيه العمليات اليومية (سطحان متناقضان).
        _w = await db.workers.find_one({"id": wid}, {"_id": 0, "active": 1})
        if not _w:
            raise HTTPException(status_code=404, detail="العامل غير موجود")
        if _w.get("active") is False:
            raise HTTPException(
                status_code=400,
                detail="العامل مؤرشف — أعد تفعيله قبل تسجيل الحضور")
        day = _day_iso(data.date)
        await db.worker_attendance.update_one(
            {"worker_id": wid, "date": day},
            {
                "$set": {
                    "worker_id": wid,
                    "date": day,
                    "present": bool(data.present),
                    "recorded_at": _now().isoformat(),
                    "recorded_by": user.get("name", ""),
                }
            },
            upsert=True,
        )
        return {"ok": True, "date": day, "present": bool(data.present)}

    async def _add_money(
        wid: str, data: MoneyBody, user: dict, coll: str
    ) -> dict:
        await _worker_fin(wid)  # 404 إن لم يوجد العامل
        amt = float(data.amount or 0)
        if not math.isfinite(amt) or amt <= 0:
            raise HTTPException(
                status_code=400, detail="المبلغ يجب أن يكون أكبر من صفر"
            )
        if amt > 1e12:  # p599-001: عقيدة السقف (P592-007)
            raise HTTPException(
                status_code=400, detail="المبلغ يتجاوز الحد المسموح"
            )
        doc = {
            "id": str(uuid.uuid4()),
            "worker_id": wid,
            "amount": round(amt, 2),
            "expense_id": data.expense_id or None,
            "notes": (data.notes or "").strip(),
            "date": _day_iso(data.date),
            "created_at": _now().isoformat(),
            "created_by": user.get("name", ""),
        }
        await db[coll].insert_one(doc)
        doc.pop("_id", None)
        return doc

    @router.post("/workers/{wid}/advance")
    async def add_advance(
        wid: str, data: MoneyBody, user: dict = Depends(_workers_edit)
    ):
        return await _add_money(wid, data, user, "worker_advances")

    @router.post("/workers/{wid}/payout")
    async def add_payout(
        wid: str, data: MoneyBody, user: dict = Depends(_workers_edit)
    ):
        return await _add_money(wid, data, user, "worker_payouts")

    class WorkerSettleIn(BaseModel):
        kind: str = Field("payout", max_length=20)  # advance | payout
        amount: float = Field(gt=0, le=1e12, allow_inf_nan=False)
        payment_method: str = Field("cash", min_length=1, max_length=40)
        notes: Optional[str] = Field("", max_length=500)
        date: Optional[str] = Field(None, max_length=40)

    @router.post("/workers/{wid}/settle", status_code=201)
    async def settle_worker(wid: str, data: WorkerSettleIn, user: dict = Depends(_workers_edit)):
        """p672: سحب سلفة أو تسديد مستحقات بشكل ذرّي — المصروف + حركة الصندوق + حركة العامل
        + حدث القيد المحاسبي في معاملة واحدة (لا يبقى مصروف يتيم عند فشل خطوة العامل)."""
        from config.database import client as _client, main_db as _main_db
        from pymongo.errors import PyMongoError
        from services.code_generator import generate_code
        from services.outbox import outbox_write

        w = await db.workers.find_one({"id": wid}, {"_id": 0})
        if not w:
            raise HTTPException(status_code=404, detail="العامل غير موجود")
        kind = data.kind if data.kind in ("advance", "payout") else "payout"
        amt = round(float(data.amount), 2)
        if not math.isfinite(amt) or amt <= 0 or amt > 1e12:
            raise HTTPException(status_code=400, detail="المبلغ يجب أن يكون أكبر من صفر")
        method = data.payment_method or "cash"
        if not await db.cash_boxes.find_one({"id": method}, {"_id": 0, "id": 1}):
            raise HTTPException(status_code=400, detail="الصندوق المختار غير موجود")
        day = _day_iso(data.date)
        now_iso = _now().isoformat()
        code = await generate_code(db, "expenses", "CH", 5, with_year=True)
        exp_id = str(uuid.uuid4())
        title = f"{'سلفة' if kind == 'advance' else 'تسديد مستحقات'} — {w.get('name') or ''}".strip()
        cat = "سلف عمال" if kind == "advance" else "أجور عمال"
        open_sess = await db.daily_sessions.find_one(
            {"$or": [{"user_id": user.get("id")}, {"user_name": user.get("name")}], "status": "open"},
            {"_id": 0, "id": 1})
        exp_doc = {
            "id": exp_id, "title": title, "category": cat, "amount": amt,
            "currency": "DZD", "payment_method": method, "cash_box_id": method,
            "date": now_iso, "created_at": now_iso, "code": code, "expense_number": code,
            "notes": (data.notes or "").strip(), "recurring": False,
            "created_by": user.get("name", ""), "user_id": user.get("id") or "",
        }
        if open_sess and open_sess.get("id"):
            exp_doc["session_id"] = open_sess["id"]
        mv_doc = {
            "id": str(uuid.uuid4()), "worker_id": wid, "amount": amt,
            "expense_id": exp_id, "notes": (data.notes or "").strip(),
            "date": day, "created_at": now_iso, "created_by": user.get("name", ""),
        }
        coll = "worker_advances" if kind == "advance" else "worker_payouts"
        for attempt in range(5):
            try:
                async with await _client.start_session() as tx:
                    async with tx.start_transaction():
                        await db.expenses.insert_one(dict(exp_doc), session=tx)
                        moved = await db.cash_boxes.update_one(
                            {"id": method},
                            {"$inc": {"balance": -amt}, "$set": {"updated_at": now_iso}},
                            session=tx)
                        if moved.matched_count != 1:
                            raise HTTPException(status_code=400, detail="الصندوق غير موجود")
                        await db.transactions.insert_one({
                            "id": str(uuid.uuid4()), "cash_box_id": method,
                            "type": "expense", "amount": amt,
                            "description": f"مصروف - {title}",
                            "reference_type": "expense", "reference_id": exp_id,
                            "created_at": now_iso, "created_by": user.get("name", ""),
                        }, session=tx)
                        await db[coll].insert_one(dict(mv_doc), session=tx)
                        await outbox_write(
                            _main_db, "expense.created",
                            {"expense_id": exp_id, "code": code, "title": title,
                             "amount": amt, "currency": "DZD", "payment_method": method,
                             "category": cat},
                            tenant_id=user.get("tenant_id") or "platform",
                            source="restaurant_routes", session=tx)
                break
            except HTTPException:
                raise
            except PyMongoError as exc:
                if attempt == 4 or not exc.has_error_label("TransientTransactionError"):
                    raise
                await asyncio.sleep(0.05 * (2 ** attempt))
        exp_clean = dict(exp_doc)
        mv_clean = dict(mv_doc)
        return {"ok": True, "movement": mv_clean, "expense": exp_clean, "fin": await _worker_fin(wid)}

    # ---------- p666: رابط QR لرصيد العامل (بوابة عامة بلا دخول) ----------
    @router.get("/workers/{wid}/qr")
    async def worker_qr(wid: str, user: dict = Depends(_workers_view)):
        w = await db.workers.find_one({"id": wid}, {"_id": 0, "id": 1, "portal_token": 1})
        # p669 audit fix: projection of a missing portal_token returns {} (falsy), not None.
        # The old `if not w` wrongly 404'd every pre-p666 worker before lazy token creation.
        if w is None:
            raise HTTPException(status_code=404, detail="العامل غير موجود")
        tok = await _ensure_portal_token(wid, w)
        tid = str(user.get("tenant_id") or "")
        return {"token": tok, "tenant_id": tid,
                "portal_path": f"/worker-balance/{tid}/{tok}"}

    @router.post("/workers/{wid}/qr/regenerate")
    async def worker_qr_regenerate(wid: str, user: dict = Depends(_workers_edit)):
        # تدوير الرمز يُبطل كل الروابط/QR السابقة فورًا
        res = await db.workers.update_one(
            {"id": wid}, {"$set": {"portal_token": secrets.token_urlsafe(24)}})
        if res.matched_count != 1:
            raise HTTPException(status_code=404, detail="العامل غير موجود")
        return await worker_qr(wid, user)

    # ---------- p667: ملخص التكاليف الموحد (عمال + مصاريف دورية + مصاريف اليوم) ----------
    _costs_view = _perm("employees.view")
    _costs_edit = _perm("expenses.edit")

    @router.get("/costs-summary")
    async def costs_summary(
        date: Optional[str] = None, user: dict = Depends(_costs_view)
    ):
        from services.expense_accrual import (
            next_recurring_due, parse_expense_date)

        day = _day_iso(date)
        now = _now()
        # 1) أجور اليوم: حاضرو التاريخ × المعدل اليومي
        ws = await db.workers.find(
            {"active": {"$ne": False}},
            {"_id": 0, "id": 1, "name": 1, "role": 1, "daily_wage": 1},
        ).to_list(500)
        att = await db.worker_attendance.find(
            {"date": day, "present": True},
            {"_id": 0, "worker_id": 1}).to_list(1000)
        present_ids = {a.get("worker_id") for a in att}
        wages_rows, wages_today, dues_total = [], 0.0, 0.0
        for w in ws:
            wid = w.get("id")
            if not isinstance(wid, str) or not wid:
                continue
            fin = await _worker_fin(wid)
            wage = _fnum(w.get("daily_wage"))
            present = wid in present_ids
            if present:
                wages_today += wage
            if fin["balance"] > 0:
                dues_total += fin["balance"]
            wages_rows.append({
                "id": wid, "name": w.get("name") or "",
                "role": w.get("role") or "", "daily_wage": wage,
                "present": present, "balance": fin["balance"]})
        # 2) التكاليف الدورية: الحصة اليومية/الشهرية + حالة الدورة
        tpls = await db.expenses.find(
            {"recurring": True},
            {"_id": 0, "id": 1, "title": 1, "category": 1, "amount": 1,
             "recurring_period": 1, "date": 1, "payment_method": 1,
             "currency": 1}).to_list(200)
        rec_rows, rec_daily, rec_monthly = [], 0.0, 0.0
        for t in tpls:
            daily, monthly = recurring_cost_shares(
                t.get("amount"), t.get("recurring_period"))
            last = parse_expense_date(t.get("date"), fallback=now)
            due = next_recurring_due(last, t.get("recurring_period"))
            settled = due > now  # تاريخ القالب مُقدَّم = الدورة الحالية مسددة
            rec_daily += daily
            rec_monthly += monthly
            rec_rows.append({
                "id": t.get("id"), "title": t.get("title") or "",
                "category": t.get("category") or "",
                "amount": _fnum(t.get("amount")),
                "period": t.get("recurring_period") or "monthly",
                "daily_share": daily, "monthly_eq": monthly,
                "currency": t.get("currency") or "DZD",
                "settled": settled, "next_due": due.date().isoformat()})
        # 3) مصاريف اليوم الفعلية (غير القوالب)
        exps = await db.expenses.find(
            {"recurring": {"$ne": True}, "date": {"$regex": f"^{day}"}},
            {"_id": 0, "id": 1, "title": 1, "category": 1, "amount": 1,
             "created_by": 1}).to_list(500)
        exp_items = [{"id": e.get("id"), "title": e.get("title") or "",
                      "category": e.get("category") or "",
                      "amount": _fnum(e.get("amount")),
                      "by": e.get("created_by") or ""} for e in exps]
        exp_today = round(sum(e["amount"] for e in exp_items), 2)
        return {
            "date": day,
            "wages_today": round(wages_today, 2),
            "wages_workers": wages_rows,
            "workers_dues_total": round(dues_total, 2),
            "recurring": rec_rows,
            "recurring_daily": round(rec_daily, 2),
            "recurring_monthly": round(rec_monthly, 2),
            "expenses_today": exp_today,
            "expenses_today_items": exp_items,
            "daily_total": round(wages_today + rec_daily + exp_today, 2),
        }

    @router.get("/costs-unified")
    async def costs_unified(
        start_date: Optional[str] = None, end_date: Optional[str] = None,
        days: int = 1, user: dict = Depends(_costs_view),
    ):
        """تكلفة موحّدة بلا ازدواج: الأجر استحقاق، الحصة الدورية استحقاق، والسحب/التسديد حركة نقدية."""
        from routes.stats_routes import report_date_bounds, _local_day_key, _field_window
        from utils.money import sanitize_finite_tree
        from math import isfinite
        try:
            start, end, sk, ek = report_date_bounds(start_date, end_date, days)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        pstart = datetime.fromisoformat(sk).date()
        pend = datetime.fromisoformat(ek).date()
        period_days = (pend - pstart).days + 1

        def _num(v):
            try:
                x = float(v)
                return x if math.isfinite(x) else 0.0
            except (TypeError, ValueError):
                return 0.0

        # Active sales + item COGS.
        sales = await db.sales.find(
            {**_field_window("created_at", start, end), "status": {"$nin": ["returned", "cancelled"]}},
            {"_id": 0, "total": 1, "paid_amount": 1, "remaining": 1, "items": 1, "created_at": 1},
        ).to_list(10000)
        sales = [x for x in sales if _local_day_key(x.get("created_at")) == sk]
        pids = {it.get("product_id") for x in sales for it in (x.get("items") or []) if isinstance(it, dict) and it.get("product_id")}
        prods = await db.products.find({"id": {"$in": list(pids)}}, {"_id": 0, "id": 1, "purchase_price": 1}).to_list(10000) if pids else []
        pmap = {x["id"]: _num(x.get("purchase_price")) for x in prods}
        cogs = 0.0
        for sale in sales:
            for it in (sale.get("items") or []):
                if not isinstance(it, dict):
                    continue
                qty = _num(it.get("quantity"))
                pp = it.get("purchase_price")
                unit = _num(pp) if isinstance(pp, (int, float)) and not isinstance(pp, bool) and math.isfinite(float(pp)) else pmap.get(it.get("product_id"), 0.0)
                cogs += qty * unit
        revenue = round(sum(_num(x.get("total")) for x in sales), 2)
        cogs = round(cogs, 2)

        # Actual wages by attendance, using effective wage period.
        ws = await db.workers.find({"active": {"$ne": False}}, {"_id": 0, "id": 1, "name": 1, "wage_amount": 1, "wage_period": 1, "daily_wage": 1}).to_list(500)
        att = await db.worker_attendance.find(
            {"date": {"$gte": sk, "$lte": ek}, "present": True}, {"_id": 0, "worker_id": 1, "date": 1}
        ).to_list(10000)
        att_map = {}
        for a in att:
            if a.get("worker_id") and isinstance(a.get("date"), str):
                att_map.setdefault(a["worker_id"], set()).add(a["date"][:10])
        labor_rows = []
        labor_total = 0.0
        for w in ws:
            wid = w.get("id")
            if not wid:
                continue
            period = w.get("wage_period") or "daily"
            base = w.get("wage_amount") if w.get("wage_amount") is not None else w.get("daily_wage")
            try:
                rate = effective_daily_wage(base, period)
            except ValueError:
                rate = _num(w.get("daily_wage"))
            days_n = len(att_map.get(wid, set()))
            amount = round(rate * days_n, 2)
            labor_total += amount
            if days_n or rate:
                labor_rows.append({"worker_id": wid, "name": w.get("name") or "", "daily_rate": rate, "present_days": days_n, "amount": amount})

        # Expense documents: separate real operating expenses from template children and worker cash payouts.
        exp_docs = await db.expenses.find(
            _field_window("date", start, end), {"_id": 0, "id": 1, "title": 1, "category": 1, "amount": 1, "date": 1, "recurring": 1, "accrued_from": 1},
        ).to_list(10000)
        exp_docs = [e for e in exp_docs if _local_day_key(e.get("date")) == sk]
        wage_cats = {"أجور عمال", "سلف عمال", "أجور العمال", "رواتب"}
        op_by_cat, op_exp, recurring_payments, worker_payment_exp = {}, 0.0, 0.0, 0.0
        for e in exp_docs:
            amt = _num(e.get("amount"))
            cat = e.get("category") or "أخرى"
            if e.get("recurring") is True:
                continue
            if e.get("accrued_from"):
                recurring_payments += amt
            elif cat in wage_cats:
                worker_payment_exp += amt
            else:
                op_exp += amt
                op_by_cat[cat] = round(op_by_cat.get(cat, 0.0) + amt, 2)

        # Recurring accrual estimate is separate from template cash settlements.
        tpls = await db.expenses.find(
            {"recurring": True}, {"_id": 0, "amount": 1, "recurring_period": 1}
        ).to_list(200)
        recurring_daily = round(sum(recurring_cost_shares(t.get("amount"), t.get("recurring_period"))[0] for t in tpls), 2)
        recurring_accrual = round(recurring_daily * period_days, 2)

        # Advances/payouts are cash movements, never added again to wage expense.
        advs = await db.worker_advances.find(
            {"date": {"$gte": sk, "$lte": ek}}, {"_id": 0, "amount": 1, "kind": 1}
        ).to_list(10000)
        pays = await db.worker_payouts.find(
            {"date": {"$gte": sk, "$lte": ek}}, {"_id": 0, "amount": 1}
        ).to_list(10000)
        adv_cash = sum(_num(a.get("amount")) for a in advs if a.get("kind") != "staff_meal")
        meal_deductions = sum(_num(a.get("amount")) for a in advs if a.get("kind") == "staff_meal")
        payout_cash = sum(_num(x.get("amount")) for x in pays)

        # Waste and staff-meal cost, plus inventory purchases/value (informational purchases, not double COGS).
        waste_docs = await db.waste_log.find(
            _field_window("created_at", start, end), {"_id": 0, "reason": 1, "total_cost": 1, "created_at": 1}
        ).to_list(10000)
        waste_cost, meal_cost = 0.0, 0.0
        for w in waste_docs:
            if _local_day_key(w.get("created_at")) != sk:
                continue
            if w.get("reason") == "staff_meal":
                meal_cost += _num(w.get("total_cost"))
            else:
                waste_cost += _num(w.get("total_cost"))
        pur_docs = await db.purchases.find(
            _field_window("created_at", start, end), {"_id": 0, "total": 1, "paid_amount": 1}
        ).to_list(10000)
        pur_total = sum(_num(x.get("total")) for x in pur_docs)
        pur_paid = sum(_num(x.get("paid_amount")) for x in pur_docs)
        stock_rows = await db.products.find({}, {"_id": 0, "quantity": 1, "purchase_price": 1}).to_list(10000)
        stock_value = round(sum(max(0.0, _num(x.get("quantity"))) * _num(x.get("purchase_price")) for x in stock_rows), 2)

        total_cost = round(cogs + labor_total + recurring_accrual + op_exp + waste_cost + meal_cost, 2)
        return sanitize_finite_tree({
            "start_date": sk, "end_date": ek, "period_days": period_days,
            "revenue": revenue,
            "totals": {
                "labor_wages": round(labor_total, 2), "recurring_accrual": recurring_accrual,
                "operating_expenses": round(op_exp, 2), "cogs": cogs,
                "waste_cost": round(waste_cost, 2), "staff_meal_cost": round(meal_cost, 2),
                "total_cost": total_cost, "net_result": round(revenue - total_cost, 2),
                "recurring_daily_reference": recurring_daily,
            },
            "labor_workers": labor_rows,
            "operating_expenses_by_category": [{"category": k, "amount": v} for k, v in sorted(op_by_cat.items(), key=lambda kv: -kv[1])],
            "cash_movements_not_added_again": {
                "worker_payouts": round(payout_cash, 2), "worker_advances": round(adv_cash, 2),
                "worker_payment_expense_docs": round(worker_payment_exp, 2),
                "recurring_payments": round(recurring_payments, 2), "purchases_paid": round(pur_paid, 2),
            },
            "inventory": {
                "purchases_total": round(pur_total, 2), "purchases_paid": round(pur_paid, 2), "stock_value": stock_value,
                "note": "المشتريات تدخل المخزون ولا تُضاف إلى التكلفة فوق COGS؛ الدفعات النقدية والسلف ليست تكلفة إضافية.",
            },
            "staff_meal_deductions_info": round(meal_deductions, 2),
        })

    @router.post("/costs-summary/settle-recurring/{expense_id}", status_code=201)
    async def settle_recurring(expense_id: str, user: dict = Depends(_costs_edit)):
        """تسديد دورة واحدة لقالب دوري — يدويًا وقبل أوانها إن رغب.

        نفس ذرية expense_accrual.accrue_due (مصروف ابن + حركة صندوق + outbox
        + تقديم القالب) ونفس منع الازدواج (accrued_from + accrue_period) —
        التسديد اليدوي يمنع الاستحقاق التلقائي لنفس الدورة."""
        from services.expense_accrual import (
            build_accrued_doc, next_recurring_due, parse_expense_date)
        from services.code_generator import generate_code
        from services.outbox import outbox_write
        from config.database import client as _client, main_db as _main_db

        tpl = await db.expenses.find_one(
            {"id": expense_id, "recurring": True}, {"_id": 0})
        if not tpl:
            raise HTTPException(status_code=404, detail="التكلفة الدورية غير موجودة")
        now = _now()
        last = parse_expense_date(tpl.get("date"), fallback=now)
        due = next_recurring_due(last, tpl.get("recurring_period"))
        due_iso = due.isoformat()
        exists = await db.expenses.find_one(
            {"accrued_from": tpl["id"], "accrue_period": due_iso},
            {"_id": 0, "id": 1})
        if exists:
            raise HTTPException(status_code=409, detail="مسدّدة لهذه الدورة")
        code = await generate_code(db, "expenses", "CH", 5, with_year=True)
        doc = build_accrued_doc(tpl, due, str(uuid.uuid4()), code, now)
        if doc is None:
            raise HTTPException(
                status_code=400,
                detail="لا يمكن تسديدها تلقائيًا (مبلغ فاسد أو عملة أجنبية)")
        doc["created_by"] = user.get("name", "")
        doc["auto_accrued"] = False
        doc["manual_settled"] = True
        tid = str(user.get("tenant_id") or "platform")
        async with await _client.start_session() as _tx:
            async with _tx.start_transaction():
                await db.expenses.insert_one(dict(doc), session=_tx)
                pm = doc["payment_method"]
                moved = await db.cash_boxes.update_one(
                    {"id": pm},
                    {"$inc": {"balance": -doc["amount"]},
                     "$set": {"updated_at": now.isoformat()}},
                    session=_tx)
                if moved.matched_count == 1:
                    await db.transactions.insert_one(
                        {"id": str(uuid.uuid4()), "cash_box_id": pm,
                         "type": "expense", "amount": doc["amount"],
                         "description": "تسديد تكلفة دورية - " + doc["title"],
                         "reference_type": "expense",
                         "reference_id": doc["id"],
                         "created_at": now.isoformat(),
                         "created_by": user.get("name", "")},
                        session=_tx)
                await outbox_write(
                    _main_db, "expense.created",
                    {"expense_id": doc["id"], "code": doc["code"],
                     "title": doc["title"], "amount": doc["amount"],
                     "currency": "DZD", "category": doc["category"],
                     "payment_method": pm, "auto_accrued": False,
                     "manual_settled": True},
                    tenant_id=tid, source="costs_settle", session=_tx)
                await db.expenses.update_one(
                    {"id": tpl["id"]}, {"$set": {"date": due_iso}},
                    session=_tx)
        doc.pop("_id", None)
        return doc

    # ---------- p667: طلبات التوظيف (إدارة) ----------
    @router.get("/job-applications")
    async def list_job_applications(
        status: Optional[str] = None, position: Optional[str] = None,
        user: dict = Depends(_workers_view)
    ):
        q = {}
        if status in JOB_APPLICATION_STATUSES:
            q["status"] = status
        if position and position != "all":
            q["position"] = position
        items = await db.job_applications.find(q, {"_id": 0}).sort(
            "created_at", -1).to_list(500)
        counts = {s: 0 for s in JOB_APPLICATION_STATUSES}
        all_positions = set()
        for it in await db.job_applications.find(
                {}, {"_id": 0, "status": 1, "position": 1}).to_list(2000):
            s = it.get("status")
            if s in counts:
                counts[s] += 1
            p = (it.get("position") or "").strip()
            if p:
                all_positions.add(p)
        # p673: «الأعمال المتوفرة لدينا سابقًا» = مهام العمال المسجّلين + المهن الواردة سابقًا
        for r in await db.workers.distinct("role", {"active": {"$ne": False}}):
            r2 = (r or "").strip()
            if r2:
                all_positions.add(r2)
        return {"items": items, "counts": counts, "positions": sorted(all_positions),
                "tenant_id": user.get("tenant_id") or "", "jobs_path": ("/jobs/" + str(user.get("tenant_id"))) if user.get("tenant_id") else ""}

    @router.put("/job-applications/{aid}")
    async def update_job_application(
        aid: str, data: dict = Body(default={}),
        user: dict = Depends(_workers_edit)
    ):
        st = (data or {}).get("status")
        if st not in JOB_APPLICATION_STATUSES:
            raise HTTPException(status_code=400, detail="حالة غير صالحة")
        res = await db.job_applications.update_one(
            {"id": aid},
            {"$set": {"status": st, "status_at": _now().isoformat(),
                      "status_by": user.get("name", "")}})
        if res.matched_count != 1:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        return {"ok": True, "status": st}

    @router.delete("/job-applications/{aid}")
    async def delete_job_application(aid: str, user: dict = Depends(_workers_edit)):
        res = await db.job_applications.delete_one({"id": aid})
        if res.deleted_count != 1:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        return {"ok": True}

    @router.get("/workers/{wid}/ledger")
    async def worker_ledger(wid: str, user: dict = Depends(_workers_view)):
        w = await db.workers.find_one({"id": wid}, {"_id": 0})
        if not w:
            raise HTTPException(status_code=404, detail="العامل غير موجود")
        wage = _worker_eff_daily(w)
        att = await db.worker_attendance.find(
            {"worker_id": wid},
            {"_id": 0, "date": 1, "present": 1, "recorded_at": 1, "recorded_by": 1}
        ).to_list(5000)
        adv = await db.worker_advances.find(
            {"worker_id": wid},
            {"_id": 0, "date": 1, "amount": 1, "notes": 1, "kind": 1,
             "created_at": 1, "created_by": 1}
        ).to_list(5000)
        pays = await db.worker_payouts.find(
            {"worker_id": wid},
            {"_id": 0, "date": 1, "amount": 1, "notes": 1,
             "created_at": 1, "created_by": 1}
        ).to_list(5000)
        rows = []
        # p637-005: صفوف الحضور تُدمج باليوم (الحاضر يُفضَّل) — التكرار
        # المخزن كان يُظهر اليوم صفين ويضاعف الاستحقاق.
        seen_att = {}
        for a in att:
            _ad = a.get("date") if isinstance(a.get("date"), str) else ""
            _pr = bool(a.get("present"))
            _prev = seen_att.get(_ad)
            if _prev is None or (_pr and not _prev[1]):
                seen_att[_ad] = (a, _pr)
        for _ad, (a, _pr) in seen_att.items():
            rows.append({
                "kind": "attendance",
                "date": _ad,
                "present": _pr,
                "amount": wage if _pr else 0,
                "notes": "",
                # p666: وقت العملية ومسجّلها — تاريخ اليوم وحده لا يكفي للمراجعة
                "time": _txt(a.get("recorded_at")),
                "by": _txt(a.get("recorded_by")),
            })
        # p637-003: تاريخ مالي مخزن غير نصي (رقم 5 مثلًا) كان يكسر فرز الدفتر
        # TypeError ⇒ 500 (مقاس) — التاريخ والملاحظات يُعقمان نصيًا (_txt).
        for x in adv:
            rows.append({
                "kind": "advance",
                "sub_kind": "staff_meal" if x.get("kind") == "staff_meal" else "advance",
                "date": _txt(x.get("date")),
                "present": None,
                "amount": _fnum(x.get("amount")),
                "notes": _txt(x.get("notes")),
                "time": _txt(x.get("created_at")),   # p666
                "by": _txt(x.get("created_by")),     # p666
            })
        for x in pays:
            rows.append({
                "kind": "payout",
                "date": _txt(x.get("date")),
                "present": None,
                "amount": _fnum(x.get("amount")),
                "notes": _txt(x.get("notes")),
                "time": _txt(x.get("created_at")),   # p666
                "by": _txt(x.get("created_by")),     # p666
            })
        # p672: الرصيد الجاري بعد كل عملية محسوب زمنيًا من الأقدم للأحدث ثم تُعرض الأحدث أولًا
        chrono = sorted(rows, key=lambda r: (r["date"][:10], r.get("time") or r["date"]))
        _bal = 0.0
        for r in chrono:
            if r["kind"] == "attendance":
                _d = r["amount"] if r.get("present") else 0.0
            else:
                _d = -abs(r["amount"])
            r["delta"] = round(_d, 2)
            _bal = round(_bal + _d, 2)
            r["balance_after"] = _bal
        rows.sort(key=lambda r: (r["date"], r.get("time") or ""), reverse=True)
        return {"worker": {**w, "daily_wage": wage, "effective_daily_wage": wage},
                "rows": rows, **await _worker_fin(wid)}

    # ---------- p558: لوحة العمليات اليومية — مدخول/مخروج/صافي اليوم داخل POS المطعم ----------
    @router.get("/daily-ops")
    async def daily_ops(
        date: Optional[str] = None, user: dict = Depends(get_current_user)
    ):
        dz = timezone(timedelta(hours=1))
        try:
            day = (
                datetime.fromisoformat(str(date)).date()
                if date
                else _now().astimezone(dz).date()
            )
        except Exception:
            raise HTTPException(status_code=400, detail="تاريخ غير صالح")
        start = datetime(day.year, day.month, day.day, tzinfo=dz).astimezone(
            timezone.utc
        )
        end = start + timedelta(days=1)
        s_iso, e_iso = start.isoformat(), end.isoformat()
        zr = await _zreport_agg(start, end)
        income = round(_fnum(zr.get("revenue")), 2)  # p635

        exp_docs = await db.expenses.find(
            {"date": {"$gte": s_iso, "$lt": e_iso}}, {"_id": 0}
        ).to_list(2000)
        by_cat = {}
        exp_total = 0.0
        for e in exp_docs:
            if (e.get("currency") or "DZD") != "DZD":
                continue
            amt = _fnum(e.get("amount"))  # p635
            exp_total += amt
            c = (_txt(e.get("category")) or "أخرى").strip() or "أخرى"  # p635
            by_cat[c] = round(by_cat.get(c, 0.0) + amt, 2)
        exp_total = round(exp_total, 2)

        pur_docs = await db.purchases.find(
            {"created_at": {"$gte": s_iso, "$lt": e_iso}},
            {"_id": 0, "id": 1, "code": 1, "supplier_name": 1, "total": 1, "paid_amount": 1},
        ).to_list(1000)
        pur_paid = round(sum(_fnum(p.get("paid_amount")) for p in pur_docs), 2)  # p635
        pur_total = round(sum(_fnum(p.get("total")) for p in pur_docs), 2)  # p635

        # p652/F8: وضع الرواتب — daily (افتراضي): عمال/حضور؛ monthly: موظفون/رواتب
        from utils.payroll_mode import payroll_mode as _payroll_mode, monthly_daily_wages as _mdw
        _pm_doc = await db.restaurant_settings.find_one(
            {"_id": "order_settings"}, {"_id": 0, "payroll_mode": 1}) or {}
        if _payroll_mode(_pm_doc) == "monthly":
            # المسار الشهري — غير مفعّل لهذا المستأجر حاليًا (payroll_mode=daily)
            import calendar as _cal
            _emps = await db.employees.find(
                {"active": {"$ne": False}},
                {"_id": 0, "id": 1, "name": 1, "salary": 1}).to_list(500)
            wages_workers, wages_today = _mdw(
                _emps, _cal.monthrange(day.year, day.month)[1], 1)
        else:
            # p597: أجور عمال الحاضرين اليوم — تُخصم تلقائيًا من صافي اليوم وتظهر في العمليات اليومية
            att_today = await db.worker_attendance.find(
                {"date": day.isoformat(), "present": True}, {"_id": 0, "worker_id": 1}
            ).to_list(1000)
            wids = [a.get("worker_id") for a in att_today if a.get("worker_id")]
            w_docs = (
                await db.workers.find(
                    {"id": {"$in": wids}, "active": {"$ne": False}},
                    {"_id": 0, "id": 1, "name": 1, "daily_wage": 1},
                ).to_list(1000)
                if wids else []
            )
            wages_workers = [
                {
                    "worker_id": w["id"],
                    "name": w.get("name") or "",
                    "daily_wage": _fnum(w.get("daily_wage")),
                }
                for w in w_docs
            ]
            wages_today = round(sum(w["daily_wage"] for w in wages_workers), 2)

        out_total = round(exp_total + pur_paid + wages_today, 2)
        return {
            "date": day.isoformat(),
            "income": income,
            "orders": zr.get("orders", 0),
            "expenses_total": exp_total,
            "expenses_by_category": [
                {"category": k, "amount": v}
                for k, v in sorted(by_cat.items(), key=lambda kv: -kv[1])
            ],
            "purchases_total": pur_total,
            "purchases_paid": pur_paid,
            "out_total": out_total,
            "net": round(income - out_total, 2),
            "wages_today": wages_today,
            "wages_workers": wages_workers,
            "expenses": [
                {  # p635: تعقيم العرض — السم المخزن لا يكسر اللوحة
                    "id": _txt(e.get("id")),
                    "title": _txt(e.get("title")),
                    "category": _txt(e.get("category")),
                    "amount": _fnum(e.get("amount")),
                    "notes": _txt(e.get("notes")),
                    "date": _txt(e.get("date")),
                }
                for e in sorted(exp_docs, key=lambda e: _txt(e.get("date")), reverse=True)[:50]
                if (e.get("currency") or "DZD") == "DZD"
            ],
        }

    @router.get("/z-report")
    async def z_report(
        date: Optional[str] = None, user: dict = Depends(get_current_user)
    ):
        return await _zreport_payload(date)

    # ---------- p379: تقرير الإقفال Z كملف PDF — نفس بيانات p371 قابلة للتنزيل والأرشفة ----------
    @router.get("/z-report.pdf")
    async def z_report_pdf(
        date: Optional[str] = None, user: dict = Depends(get_current_user)
    ):
        d = await _zreport_payload(date)
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": user.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 20:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _row(label, val, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(label))
            c.drawString(MARGIN, y[0], _ar(val))
            y[0] -= size + 5

        def _dash():
            _need()
            c.setDash(1, 2)
            c.line(MARGIN, y[0] + 4, W - MARGIN, y[0] + 4)
            c.setDash(1, 0)
            y[0] -= 10

        _center(store, 16)
        _center("تقرير إقفال اليوم (Z)", 13)
        _center(d.get("date") or "", 11)
        _dash()
        _row("الطلبات (بلا الملغاة)", str(d.get("orders") or 0))
        _row("الملغاة", str(d.get("cancelled") or 0))
        _row("الخصومات", str(d.get("discounts") or 0))
        _row("متوسط الطلب", str(d.get("avg_order") or 0))
        _dash()
        mlabel = {"cash": "كاش", "card": "بطاقة", "debt": "آجل"}
        for m in d.get("by_method") or []:
            _row(
                "{} ({})".format(
                    mlabel.get(m.get("method"), m.get("method") or ""), m.get("count")
                ),
                str(m.get("amount")),
                10,
            )
        _row("الإيراد المحصَّل (بلا الآجل)", str(d.get("revenue") or 0), 13)
        dishes = d.get("top_dishes") or []
        if dishes:
            _dash()
            _center("الأكثر طلبًا", 11)
            for x in dishes:
                _row(str(x.get("name") or ""), "×" + str(x.get("qty")), 9)
        hours = d.get("by_hour") or []
        if hours:
            _dash()
            _center("التوزيع الساعي (توقيت الجزائر)", 11)
            cells = ["{}:00 ({})".format(h.get("hour"), h.get("count")) for h in hours]
            for i in range(0, len(cells), 4):
                _need()
                c.setFont("Arabic", 9)
                c.drawCentredString(W / 2, y[0], _ar(" · ".join(cells[i : i + 4])))
                y[0] -= 15
        c.showPage()
        c.save()
        buf.seek(0)
        fname = "z-report-" + (d.get("date") or "today") + ".pdf"
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p401: تصدير الإقفال اليومي Z كملف CSV (BOM لـ Excel) ----------
    @router.get("/z-report.csv")
    async def z_report_csv(
        date: Optional[str] = None, user: dict = Depends(get_current_user)
    ):
        d = await _zreport_payload(date)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = []
        lines.append("البند,القيمة")
        lines.append("التاريخ," + _cell(d.get("date")))
        lines.append("الطلبات (بلا الملغاة)," + _cell(d.get("orders")))
        lines.append("الملغاة," + _cell(d.get("cancelled")))
        lines.append("الخصومات," + _cell(d.get("discounts")))
        lines.append("متوسط الطلب," + _cell(d.get("avg_order")))
        lines.append("الإيراد المحصَّل (بلا الآجل)," + _cell(d.get("revenue")))
        methods = d.get("by_method") or []
        if methods:
            lines.append("")
            lines.append("طريقة الدفع,العدد,المبلغ")
            mlabel = {"cash": "كاش", "card": "بطاقة", "debt": "آجل"}
            for m in methods:
                lines.append(
                    ",".join(
                        [
                            _cell(mlabel.get(m.get("method"), m.get("method") or "")),
                            _cell(m.get("count")),
                            _cell(m.get("amount")),
                        ]
                    )
                )
        dishes = d.get("top_dishes") or []
        if dishes:
            lines.append("")
            lines.append("الطبق,الكمية")
            for x in dishes:
                lines.append(",".join([_cell(x.get("name")), _cell(x.get("qty"))]))
        hours = d.get("by_hour") or []
        if hours:
            lines.append("")
            lines.append("الساعة,عدد الطلبات")
            for h in hours:
                lines.append(",".join([_cell(h.get("hour")), _cell(h.get("count"))]))
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "z-report-" + (d.get("date") or "today") + ".csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p380: تقرير فترة مخصصة (من/إلى) — JSON وPDF ----------
    async def _period_bounds(date_from, date_to):
        dz = timezone(timedelta(hours=1))
        today = _now().astimezone(dz).date()
        try:
            d1 = (
                datetime.fromisoformat(str(date_from)).date()
                if date_from
                else today - timedelta(days=6)
            )
            d2 = datetime.fromisoformat(str(date_to)).date() if date_to else today
        except Exception:
            raise HTTPException(status_code=400, detail="تاريخ غير صالح")
        if d1 > d2:
            raise HTTPException(status_code=400, detail="تاريخ البداية بعد النهاية")
        if (d2 - d1).days > 92:
            raise HTTPException(status_code=400, detail="الفترة أطول من 92 يومًا")
        start = datetime(d1.year, d1.month, d1.day, tzinfo=dz).astimezone(timezone.utc)
        end = datetime(d2.year, d2.month, d2.day, tzinfo=dz).astimezone(
            timezone.utc
        ) + timedelta(days=1)
        return d1, d2, start, end

    async def _period_payload(date_from, date_to, compare: bool = False) -> dict:
        d1, d2, start, end = await _period_bounds(date_from, date_to)
        d = await _zreport_agg(start, end)
        d["from"] = d1.isoformat()
        d["to"] = d2.isoformat()
        d["days"] = (d2 - d1).days + 1
        if compare:  # p389: مقارنة بالفترة السابقة المساوية في الطول مباشرة
            span = end - start
            prev = await _zreport_agg(start - span, start)
            pd2 = d1 - timedelta(days=1)
            pd1 = pd2 - timedelta(days=d["days"] - 1)

            def _pct(cur, old):
                try:
                    cur = float(cur or 0)
                    old = float(old or 0)
                except Exception:
                    return None
                if old == 0:
                    return None if cur == 0 else 100.0
                return round(100.0 * (cur - old) / old, 1)

            d["prev"] = {
                "from": pd1.isoformat(),
                "to": pd2.isoformat(),
                "days": d["days"],
                "orders": prev.get("orders"),
                "cancelled": prev.get("cancelled"),
                "revenue": prev.get("revenue"),
                "discounts": prev.get("discounts"),
            }
            d["delta"] = {
                "orders_pct": _pct(d.get("orders"), prev.get("orders")),
                "revenue_pct": _pct(d.get("revenue"), prev.get("revenue")),
            }
        return d

    @router.get("/period-report")
    async def period_report(
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        compare: int = 0,
        user: dict = Depends(get_current_user),
    ):
        return await _period_payload(date_from, date_to, compare=bool(compare))

    # ---------- p394: تصدير التقرير المخصص CSV (BOM لـ Excel) ----------
    @router.get("/period-report.csv")
    async def period_report_csv(
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        compare: int = 0,
        user: dict = Depends(get_current_user),
    ):
        d = await _period_payload(date_from, date_to, compare=bool(compare))
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = []
        lines.append("البند,القيمة")
        lines.append("من," + _cell(d.get("from")))
        lines.append("إلى," + _cell(d.get("to")))
        lines.append("أيام الفترة," + _cell(d.get("days")))
        lines.append("الطلبات (بلا الملغاة)," + _cell(d.get("orders")))
        lines.append("الملغاة," + _cell(d.get("cancelled")))
        lines.append("الخصومات," + _cell(d.get("discounts")))
        lines.append("متوسط الطلب," + _cell(d.get("avg_order")))
        lines.append("الإيراد المحصَّل (بلا الآجل)," + _cell(d.get("revenue")))
        methods = d.get("by_method") or []
        if methods:
            lines.append("")
            lines.append("طريقة الدفع,العدد,المبلغ")
            mlabel = {"cash": "كاش", "card": "بطاقة", "debt": "آجل"}
            for m in methods:
                lines.append(
                    ",".join(
                        [
                            _cell(mlabel.get(m.get("method"), m.get("method") or "")),
                            _cell(m.get("count")),
                            _cell(m.get("amount")),
                        ]
                    )
                )
        dishes = d.get("top_dishes") or []
        if dishes:
            lines.append("")
            lines.append("الطبق,الكمية")
            for x in dishes:
                lines.append(",".join([_cell(x.get("name")), _cell(x.get("qty"))]))
        prev = d.get("prev")  # p414: قسم المقارنة بالفترة السابقة عند compare=1
        if prev:
            lines.append("")
            lines.append("الفترة السابقة,القيمة")
            lines.append("من," + _cell(prev.get("from")))
            lines.append("إلى," + _cell(prev.get("to")))
            lines.append("الطلبات (بلا الملغاة)," + _cell(prev.get("orders")))
            lines.append("الملغاة," + _cell(prev.get("cancelled")))
            lines.append("الخصومات," + _cell(prev.get("discounts")))
            lines.append("الإيراد المحصَّل," + _cell(prev.get("revenue")))
            delta = d.get("delta") or {}

            def _pct_lbl(v):
                return "—" if v is None else (str(v) + "%")

            lines.append("")
            lines.append("نسب التغير,القيمة")
            lines.append("الطلبات," + _cell(_pct_lbl(delta.get("orders_pct"))))
            lines.append("الإيراد المحصَّل," + _cell(_pct_lbl(delta.get("revenue_pct"))))
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = (
            "period-report-"
            + (d.get("from") or "")
            + "_"
            + (d.get("to") or "")
            + ("-compare" if prev else "")
            + ".csv"
        )
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    @router.get("/period-report.pdf")
    async def period_report_pdf(
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        user: dict = Depends(get_current_user),
    ):
        d = await _period_payload(date_from, date_to)
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": user.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 20:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _row(label, val, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(label))
            c.drawString(MARGIN, y[0], _ar(val))
            y[0] -= size + 5

        def _dash():
            _need()
            c.setDash(1, 2)
            c.line(MARGIN, y[0] + 4, W - MARGIN, y[0] + 4)
            c.setDash(1, 0)
            y[0] -= 10

        _center(store, 16)
        _center("تقرير الفترة", 13)
        _center((d.get("from") or "") + " → " + (d.get("to") or ""), 11)
        _dash()
        _row("أيام الفترة", str(d.get("days") or 0))
        _row("الطلبات (بلا الملغاة)", str(d.get("orders") or 0))
        _row("الملغاة", str(d.get("cancelled") or 0))
        _row("الخصومات", str(d.get("discounts") or 0))
        _row("متوسط الطلب", str(d.get("avg_order") or 0))
        _dash()
        mlabel = {"cash": "كاش", "card": "بطاقة", "debt": "آجل"}
        for m in d.get("by_method") or []:
            _row(
                "{} ({})".format(
                    mlabel.get(m.get("method"), m.get("method") or ""), m.get("count")
                ),
                str(m.get("amount")),
                10,
            )
        _row("الإيراد المحصَّل (بلا الآجل)", str(d.get("revenue") or 0), 13)
        dishes = d.get("top_dishes") or []
        if dishes:
            _dash()
            _center("الأكثر طلبًا", 11)
            for x in dishes:
                _row(str(x.get("name") or ""), "×" + str(x.get("qty")), 9)
        c.showPage()
        c.save()
        buf.seek(0)
        fname = (
            "period-report-"
            + (d.get("from") or "")
            + "_"
            + (d.get("to") or "")
            + ".pdf"
        )
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p372: فاتورة/إيصال الزبون — بيانات جاهزة للطباعة ----------
    async def _receipt_payload(order_id: str, user: dict) -> dict:
        o = await _orders().find_one({"id": order_id})
        if not o:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        data = _order_out(
            o
        )  # total / discount_amount / final_total / paid_amount / remaining_total

        def _iso(v):
            return v.isoformat() if hasattr(v, "isoformat") else (str(v) if v else "")

        table_name = ""
        if o.get("table_id"):
            t = await _tables().find_one({"id": o["table_id"]}, {"_id": 0, "name": 1})
            table_name = (t or {}).get("name") or ""
        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": user.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass
        items = [
            {
                "name": i.get("product_name") or "",
                "quantity": i.get("quantity") or 0,
                "unit_price": round(float(i.get("unit_price") or 0), 2),
                "total": round(
                    float(i.get("quantity") or 0) * float(i.get("unit_price") or 0), 2
                ),
                "paid": bool(i.get("paid")),
            }
            for i in (o.get("items") or [])
        ]
        pays = [
            {
                "method": p.get("method") or "cash",
                "amount": round(float(p.get("amount") or 0), 2),
                "paid_by": p.get("paid_by") or "",
                "paid_at": _iso(p.get("paid_at")),
                "invoice_number": p.get("invoice_number") or "",
            }
            for p in (o.get("payments") or [])
        ]
        ts = o.get("timestamps") or {}
        return {
            "store_name": store,
            "code": o.get("code") or "",
            "order_id": o.get("id"),
            "table_name": table_name,
            "status": o.get("status") or "",
            "payment_status": o.get("payment_status") or "unpaid",
            "payment_method": o.get("payment_method") or "",
            "created_by": o.get("created_by") or "",
            "created_at": _iso(o.get("created_at")),
            "served_at": _iso(ts.get("served")),
            "items": items,
            "total": data.get("total") or 0,
            "discount_amount": data.get("discount_amount") or 0,
            "final_total": data.get("final_total") or 0,
            "paid_amount": data.get("paid_amount") or 0,
            "remaining_total": data.get("remaining_total") or 0,
            "payments": pays,
        }

    # ---------- p426: أرشيف طلبات المطبخ CSV (BOM لـ Excel — فترة + حالة اختيارية) ----------
    @router.get("/kitchen-orders.csv")
    async def kitchen_orders_csv(
        status: Optional[str] = None,
        days: int = 7,
        user: dict = Depends(get_current_user),
    ):
        days = max(1, min(int(days), 90))
        since = _now() - timedelta(days=days)
        q = {"created_at": {"$gte": since}}
        if status:
            q["status"] = status
        rows = await _orders().find(q).sort("created_at", -1).to_list(500)
        tnames = {}
        async for t in _tables().find({}, {"_id": 0, "id": 1, "name": 1}):
            tnames[t.get("id")] = t.get("name")
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        def _dt(v):
            return (
                v.strftime("%Y-%m-%d %H:%M") if hasattr(v, "strftime") else str(v or "")
            )

        slbl = {
            "pending": "قيد الانتظار",
            "preparing": "قيد التحضير",
            "ready": "جاهز",
            "served": "قُدّم",
            "cancelled": "ملغى",
            "scheduled": "مجدول",
        }
        lines = ["الرمز,الطاولة,الحالة,الأصناف,الإجمالي,الخصم,الصافي,المدفوع,التاريخ"]
        for o in rows:
            oo = _order_out(o)
            lines.append(
                ",".join(
                    [
                        _cell(oo.get("code")),
                        _cell(
                            tnames.get(oo.get("table_id")) or oo.get("table_name") or ""
                        ),
                        _cell(slbl.get(oo.get("status"), oo.get("status") or "")),
                        _cell(len(oo.get("items") or [])),
                        _cell(oo.get("total")),
                        _cell(oo.get("discount_amount")),
                        _cell(oo.get("final_total")),
                        _cell(oo.get("paid_amount")),
                        _cell(_dt(o.get("created_at"))),
                    ]
                )
            )
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "kitchen-orders-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    @router.get("/kitchen-orders/{order_id}/receipt")
    async def kitchen_order_receipt(
        order_id: str, user: dict = Depends(get_current_user)
    ):
        return await _receipt_payload(order_id, user)

    # ---------- p377: إيصال الزبون PDF — نفس بيانات p372 بتنسيق قابل للتنزيل والمشاركة ----------
    @router.get("/kitchen-orders/{order_id}/receipt.pdf")
    async def kitchen_order_receipt_pdf(
        order_id: str, user: dict = Depends(get_current_user)
    ):
        d = await _receipt_payload(order_id, user)
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.units import mm
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        # نمط import_export المجرب: Noto Naskh Arabic + تشكيل + bidi
        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        items = d.get("items") or []
        pays = d.get("payments") or []
        W = 80 * mm  # عرض طابعة الإيصالات القياسي
        rows = (
            16
            + len(items)
            + (len(pays) + 3 if pays else 0)
            + (1 if d.get("discount_amount") else 0)
            + (1 if d.get("remaining_total") else 0)
        )
        H = 20 * mm + rows * 5.2 * mm
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=(W, H))
        y = [H - 9 * mm]

        def _center(txt, size=9):
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= 5.0 * mm

        def _row(label, val, size=9):
            c.setFont("Arabic", size)
            c.drawRightString(W - 6 * mm, y[0], _ar(label))
            c.drawString(6 * mm, y[0], _ar(val))
            y[0] -= 5.0 * mm

        def _dash():
            c.setDash(1, 2)
            c.line(5 * mm, y[0] + 1.5 * mm, W - 5 * mm, y[0] + 1.5 * mm)
            c.setDash(1, 0)
            y[0] -= 3.5 * mm

        _center(d.get("store_name") or "", 13)
        _center("فاتورة زبون", 10)
        _center(
            (d.get("code") or "")
            + (" · " + d["table_name"] if d.get("table_name") else ""),
            9,
        )
        if d.get("created_at"):
            _center(str(d["created_at"]).replace("T", " ")[:16], 8)
        _dash()
        for it in items:
            _row(
                "{} ×{}".format(it.get("name"), it.get("quantity")),
                str(it.get("total")),
                9,
            )
        _dash()
        _row("المجموع", str(d.get("total")), 9)
        if d.get("discount_amount"):
            _row("الخصم", "-" + str(d.get("discount_amount")), 9)
        _row("الصافي", str(d.get("final_total")), 12)
        if pays:
            _dash()
            mlabel = {"cash": "كاش", "card": "بطاقة", "debt": "آجل"}
            for p in pays:
                lab = mlabel.get(p.get("method"), p.get("method") or "")
                if p.get("invoice_number"):
                    lab += " " + str(p["invoice_number"])
                _row(lab, str(p.get("amount")), 8)
            _row("المدفوع", str(d.get("paid_amount")), 10)
            if d.get("remaining_total"):
                _row("المتبقي", str(d.get("remaining_total")), 10)
        _dash()
        _center("شكرًا لزيارتكم", 9)
        c.showPage()
        c.save()
        buf.seek(0)
        fname = "receipt-" + (d.get("code") or order_id) + ".pdf"
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p374: منحنى إيرادات المطعم متعدد الأيام ----------
    @router.get("/revenue-trend")
    async def revenue_trend(
        days: int = 7,
        user: dict = Depends(get_current_user),
        date_from: str = None,
        date_to: str = None,
    ):
        days = max(1, min(int(days or 7), 90))  # days=0 → 7 (اتفاق p363)، سقف 90
        dz = timezone(timedelta(hours=1))
        today = _now().astimezone(dz).date()
        start_d = today - timedelta(days=days - 1)
        start = datetime(
            start_d.year, start_d.month, start_d.day, tzinfo=dz
        ).astimezone(timezone.utc)
        until = None
        end_d = today
        # p472: مرشّحات من/إلى اختيارية (YYYY-MM-DD) — عند غيابها يُعتمد days كما كان تمامًا
        try:
            if date_from:
                _df = datetime.strptime(date_from, "%Y-%m-%d").date()
                start_d = _df
                start = datetime(_df.year, _df.month, _df.day, tzinfo=dz).astimezone(
                    timezone.utc
                )
            if date_to:
                end_d = datetime.strptime(date_to, "%Y-%m-%d").date()
                _dt = end_d + timedelta(days=1)
                until = datetime(_dt.year, _dt.month, _dt.day, tzinfo=dz).astimezone(
                    timezone.utc
                )
        except ValueError:
            raise HTTPException(
                status_code=400, detail="صيغة التاريخ غير صالحة (YYYY-MM-DD)"
            )
        # p639: operand-level guards — poisoned stored qty/price/discount
        # (text/NaN/±Inf) reads as 0, non-array items as empty; sound
        # values keep flowing (the P635 D6e doctrine)
        _bill = {
            "$max": [
                {
                    "$subtract": [
                        {
                            "$reduce": {
                                "input": {"$cond": [{"$isArray": "$items"}, "$items", []]},
                                "initialValue": 0,
                                "in": {
                                    "$add": [
                                        "$$value",
                                        {
                                            "$multiply": [
                                                _mnum({"$ifNull": ["$$this.quantity", 0]}),
                                                _mnum({"$ifNull": ["$$this.unit_price", 0]}),
                                            ]
                                        },
                                    ]
                                },
                            }
                        },
                        _mnum({"$ifNull": ["$discount.amount", 0]}),
                    ]
                },
                0,
            ]
        }
        pipeline = [
            {
                "$match": {
                    "created_at": (
                        {"$gte": start, "$lt": until} if until else {"$gte": start}
                    )
                }
            },
            {
                "$addFields": {
                    "bill": _bill,
                    "cxl": {"$eq": ["$status", "cancelled"]},
                    "disc_amt": {
                        "$cond": [
                            {"$eq": ["$status", "cancelled"]},
                            0,
                            _mnum({"$ifNull": ["$discount.amount", 0]}),  # p639
                        ]
                    },
                    # توحيد الدفعات كما في z-report: p366+ لها payments[] والأقدم يُشتق من payment_method
                    "pay_list": {
                        "$cond": [
                            {"$gt": [{"$size": {"$cond": [{"$isArray": "$payments"}, "$payments", []]}}, 0]},  # p639
                            {"$cond": [{"$isArray": "$payments"}, "$payments", []]},
                            {
                                "$cond": [
                                    {"$eq": ["$payment_status", "paid"]},
                                    [
                                        {
                                            "method": {
                                                "$ifNull": ["$payment_method", "cash"]
                                            },
                                            "amount": _bill,
                                        }
                                    ],
                                    [],
                                ]
                            },
                        ]
                    },
                }
            },
            {
                "$addFields": {
                    "day": {
                        "$dateToString": {
                            "date": "$created_at",
                            "format": "%Y-%m-%d",
                            "timezone": "Africa/Algiers",
                        }
                    },
                    # المحصَّل النقدي الفعلي يستثني الآجل — نفس دلالة revenue في z-report
                    "paid_nd": {
                        "$reduce": {
                            "input": {
                                "$filter": {
                                    "input": "$pay_list",
                                    "as": "p",
                                    "cond": {"$ne": ["$$p.method", "debt"]},
                                }
                            },
                            "initialValue": 0,
                            "in": {
                                "$add": ["$$value", _mnum({"$ifNull": ["$$this.amount", 0]})]  # p639
                            },
                        }
                    },
                }
            },
            {
                "$group": {
                    "_id": "$day",
                    "orders": {"$sum": {"$cond": ["$cxl", 0, 1]}},
                    "revenue": {"$sum": {"$cond": ["$cxl", 0, "$paid_nd"]}},
                    "discounts": {"$sum": "$disc_amt"},
                }
            },
            {"$sort": {"_id": 1}},
        ]
        rows = await _orders().aggregate(pipeline).to_list(100)
        by_day = {r["_id"]: r for r in rows}
        series = []
        d = start_d
        while d <= end_d:  # ملء الأيام الفارغة بأصفار — المنحنى متصل زمنيًا
            k = d.isoformat()
            r = by_day.get(k) or {}
            series.append(
                {
                    "date": k,
                    "orders": int(r.get("orders") or 0),
                    "revenue": round(float(r.get("revenue") or 0), 2),
                    "discounts": round(float(r.get("discounts") or 0), 2),
                }
            )
            d += timedelta(days=1)
        return {
            "days": days,
            "series": series,
            "total_orders": sum(s["orders"] for s in series),
            "total_revenue": round(sum(s["revenue"] for s in series), 2),
        }

    # ---------- p408: تصدير منحنى الإيرادات CSV (BOM لـ Excel) ----------
    # ---------- p458: تقرير الإضافات (modifiers) CSV (عدد/إجمالي الزيادة — BOM لـ Excel) ----------
    @router.get("/modifiers.csv")
    async def modifiers_csv(days: int = 30, user: dict = Depends(get_current_user)):
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        pipeline = [
            {
                "$match": {
                    "created_at": {"$gte": since},
                    "status": {"$nin": ["cancelled", "scheduled"]},
                }
            },
            {"$unwind": "$items"},
            {"$addFields": {"_mods": {"$ifNull": ["$items.modifiers", []]}}},
            {"$unwind": "$_mods"},
            {
                "$group": {
                    "_id": {
                        "$ifNull": [{"$ifNull": ["$_mods.name", "$_mods.option"]}, "—"]
                    },
                    "count": {"$sum": 1},
                    "extra": {"$sum": {"$ifNull": ["$_mods.price_delta", 0]}},
                    "products": {"$addToSet": "$items.product_name"},
                }
            },
            {"$sort": {"count": -1}},
            {"$limit": 200},
        ]
        rows = await _orders().aggregate(pipeline).to_list(200)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["الإضافة,مرات الطلب,إجمالي الزيادة,أصناف مرتبطة"]
        tot = 0.0
        for r in rows:
            ex = round(float(r.get("extra") or 0), 2)
            tot += ex
            prods = r.get("products") or []
            lines.append(
                ",".join(
                    [
                        _cell(r.get("_id")),
                        _cell(int(r.get("count") or 0)),
                        _cell(ex),
                        _cell(" | ".join(str(p) for p in prods[:3])),
                    ]
                )
            )
        lines.append(",".join([_cell("المجموع ←"), "", _cell(round(tot, 2)), ""]))
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "modifiers-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p621: إدارة الإضافات والمحذوفات — صفحة تحدد لكل منتج ما يمكن ----------
    # ---------- إضافته (إكسترا) وما يمكن حذفه بطلب الزبون («بدون جبن») ----------
    @router.get("/extras-manager")
    async def extras_manager_list(user: dict = Depends(get_tenant_admin)):  # p634-005: مواءمة التوائم (dietary/tables) — الصفحة مخفية عن الكاشير
        """المنتجات القابلة للبيع مع إضافاتها ومكوّناتها القابلة للحذف ومكوّنات وصفتها."""
        prods = await db.products.find(
            {"retail_price": {"$gt": 0}},
            {"_id": 0, "id": 1, "name": 1, "name_ar": 1, "name_en": 1, "image_url": 1,
             "retail_price": 1, "family_name": 1, "family_name_ar": 1,
             "modifier_groups": 1, "removable_ingredients": 1},
        ).sort("name", 1).limit(600).to_list(600)
        rmap = {}
        async for r in db.recipes.find(
            {"product_id": {"$in": [p["id"] for p in prods]}},
            {"_id": 0, "product_id": 1, "components": 1},
        ):
            rmap[r["product_id"]] = r.get("components") or []
        for p in prods:
            p["recipe_components"] = [
                {"product_id": c.get("product_id"),
                 "product_name": c.get("product_name"),
                 "quantity": c.get("quantity")}
                for c in rmap.get(p["id"], [])
            ]
        # p634-002: تعقيم قراءة — سم واحد مخزن (retail_price=Inf يجتاز $gt:0،
        # price_delta=NaN، كمية وصفة NaN) كان يُسقط القائمة كلها بـstrict-JSON 500؛
        # غير المنتهي يُعرض 0.0 (عقيدة P615-002) بلا تغيير للقيم السليمة
        for p in prods:
            p["retail_price"] = finite_or_zero(p.get("retail_price"))
            for g in (p.get("modifier_groups") or []):
                if not isinstance(g, dict):
                    continue
                g["max_select"] = int(finite_or_zero(g.get("max_select")))
                for o in (g.get("options") or []):
                    if not isinstance(o, dict):
                        continue
                    o["price_delta"] = finite_or_zero(o.get("price_delta"))
                    if "qty" in o:
                        o["qty"] = finite_or_zero(o.get("qty"))
            for c in p["recipe_components"]:
                c["quantity"] = finite_or_zero(c.get("quantity"))
        return {"items": prods}

    @router.put("/extras-manager/{product_id}")
    async def extras_manager_update(
        product_id: str, data: ExtrasManagerUpdate,
        user: dict = Depends(get_tenant_admin),  # p634-004: كتابة modifier_groups — التوأم القديم يشترط get_tenant_admin
    ):
        prod = await db.products.find_one({"id": product_id}, {"_id": 0, "id": 1})
        if not prod:
            raise HTTPException(status_code=404, detail="المنتج غير موجود")
        update = {}
        if data.modifier_groups is not None:
            groups = []
            for g in data.modifier_groups[:20]:
                gname = str(g.get("name") or "").strip()[:60]
                if not gname:
                    continue
                # p634-003: جدار نوع — options نص/رقم/قاموس ⇒ 400 مغلق بدل 500 عارية
                _raw_opts = g.get("options") or []
                if not isinstance(_raw_opts, list):
                    raise HTTPException(status_code=400, detail="صيغة خيارات الإضافة غير صالحة")
                opts = []
                for o in _raw_opts[:30]:
                    if not isinstance(o, dict):
                        raise HTTPException(status_code=400, detail="صيغة خيار الإضافة غير صالحة")
                    oname = str(o.get("name") or "").strip()[:80]
                    if not oname:
                        continue
                    try:
                        _delta = float(o.get("price_delta") or 0)
                    except (TypeError, ValueError):
                        _delta = 0.0
                    if not math.isfinite(_delta) or abs(_delta) > 1e9:
                        raise HTTPException(status_code=400, detail="قيمة إضافة غير صالحة")
                    opt = {"name": oname, "price_delta": _delta}
                    _oid = o.get("product_id")
                    if _oid:
                        _ip = await db.products.find_one({"id": _oid}, {"_id": 0, "id": 1})
                        if not _ip:
                            raise HTTPException(status_code=400, detail=f"منتج الإضافة غير موجود: {oname}")
                        opt["product_id"] = _oid
                        try:
                            _q = float(o.get("qty") or 0)
                        except (TypeError, ValueError):
                            _q = 0.0
                        if _q > 0 and math.isfinite(_q):
                            opt["qty"] = _q
                    opts.append(opt)
                # p634-003: جدار max_select — نص/NaN كان يرمي int() عارية 500 ⇒ 400 مغلق
                try:
                    _msf = float(g.get("max_select") or 0)
                except (TypeError, ValueError):
                    raise HTTPException(status_code=400, detail="قيمة حد الاختيار غير صالحة")
                if not math.isfinite(_msf):
                    raise HTTPException(status_code=400, detail="قيمة حد الاختيار غير صالحة")
                groups.append({
                    "name": gname,
                    "required": bool(g.get("required")),
                    "max_select": max(0, min(int(_msf), 30)),
                    "options": opts,
                })
            update["modifier_groups"] = groups
        if data.removable_ingredients is not None:
            rem = []
            for r in data.removable_ingredients[:30]:
                rid = r.get("product_id") if isinstance(r, dict) else None
                if not rid:
                    continue
                ip = await db.products.find_one(
                    {"id": rid}, {"_id": 0, "name": 1, "name_ar": 1, "name_en": 1})
                if not ip:
                    raise HTTPException(status_code=400, detail="أحد المكوّنات غير موجود")
                rem.append({
                    "product_id": rid,
                    "name": ip.get("name_ar") or ip.get("name") or ip.get("name_en") or "",
                    "name_ar": ip.get("name_ar") or "",
                    "name_en": ip.get("name_en") or ip.get("name") or "",
                })
            update["removable_ingredients"] = rem
        if not update:
            raise HTTPException(status_code=400, detail="لا شيء للتحديث")
        update["updated_at"] = _now().isoformat()
        await db.products.update_one({"id": product_id}, {"$set": update})
        return {"ok": True, "product_id": product_id, **update}

    # ---------- p464: الزبائن الخامدون CSV (لم يطلبوا منذ N يومًا — BOM لـ Excel) ----------
    @router.get("/dormant-customers.csv")
    async def dormant_customers_csv(
        min_idle: int = 14, user: dict = Depends(get_current_user)
    ):
        min_idle = max(1, min(int(min_idle), 180))
        since = _now() - timedelta(days=365)
        cutoff = _now() - timedelta(days=min_idle)
        # p639: operand-level guards — poisoned stored qty/price/discount
        # (text/NaN/±Inf) reads as 0, non-array items as empty; sound
        # values keep flowing (the P635 D6e doctrine)
        _bill = {
            "$max": [
                {
                    "$subtract": [
                        {
                            "$reduce": {
                                "input": {"$cond": [{"$isArray": "$items"}, "$items", []]},
                                "initialValue": 0,
                                "in": {
                                    "$add": [
                                        "$$value",
                                        {
                                            "$multiply": [
                                                _mnum({"$ifNull": ["$$this.quantity", 0]}),
                                                _mnum({"$ifNull": ["$$this.unit_price", 0]}),
                                            ]
                                        },
                                    ]
                                },
                            }
                        },
                        _mnum({"$ifNull": ["$discount.amount", 0]}),
                    ]
                },
                0,
            ]
        }
        pipeline = [
            {
                "$match": {
                    "created_at": {"$gte": since},
                    "customer_phone": {"$nin": [None, ""]},
                    "status": {"$nin": ["cancelled", "scheduled"]},
                }
            },
            {
                "$addFields": {
                    "pay_list": {
                        "$cond": [
                            {"$gt": [{"$size": {"$cond": [{"$isArray": "$payments"}, "$payments", []]}}, 0]},  # p639
                            {"$cond": [{"$isArray": "$payments"}, "$payments", []]},
                            {
                                "$cond": [
                                    {"$eq": ["$payment_status", "paid"]},
                                    [
                                        {
                                            "method": {
                                                "$ifNull": ["$payment_method", "cash"]
                                            },
                                            "amount": _bill,
                                        }
                                    ],
                                    [],
                                ]
                            },
                        ]
                    }
                }
            },
            {
                "$addFields": {
                    "paid_amt": {
                        "$reduce": {
                            "input": {
                                "$filter": {
                                    "input": "$pay_list",
                                    "as": "p",
                                    "cond": {"$ne": ["$$p.method", "debt"]},
                                }
                            },
                            "initialValue": 0,
                            "in": {
                                "$add": ["$$value", _mnum({"$ifNull": ["$$this.amount", 0]})]  # p639
                            },
                        }
                    }
                }
            },
            {
                "$group": {
                    "_id": "$customer_phone",
                    "orders": {"$sum": 1},
                    "spent": {"$sum": "$paid_amt"},
                    "last": {"$max": "$created_at"},
                }
            },
            {"$match": {"last": {"$lt": cutoff}}},
            {"$sort": {"last": 1}},
            {"$limit": 200},
        ]
        rows = await _orders().aggregate(pipeline).to_list(200)
        dz = timezone(timedelta(hours=1))
        now = _now()
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["الهاتف,الطلبات,إجمالي المنفق,آخر زيارة,أيام الخمول"]
        for r in rows:
            ca = r.get("last")
            if ca and ca.tzinfo is None:
                ca = ca.replace(tzinfo=timezone.utc)
            idle = (now - ca).days if ca else ""
            dstr = ca.astimezone(dz).strftime("%Y-%m-%d") if ca else ""
            lines.append(
                ",".join(
                    [
                        _cell(r.get("_id")),
                        _cell(int(r.get("orders") or 0)),
                        _cell(round(float(r.get("spent") or 0), 2)),
                        _cell(dstr),
                        _cell(idle),
                    ]
                )
            )
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "dormant-customers-" + str(min_idle) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p466: توزيع الزبائن حسب تكرار الطلب CSV (فئات ولاء — BOM لـ Excel) ----------
    @router.get("/customer-frequency.csv")
    async def customer_frequency_csv(
        days: int = 90, user: dict = Depends(get_current_user)
    ):
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        # p639: operand-level guards — poisoned stored qty/price/discount
        # (text/NaN/±Inf) reads as 0, non-array items as empty; sound
        # values keep flowing (the P635 D6e doctrine)
        _bill = {
            "$max": [
                {
                    "$subtract": [
                        {
                            "$reduce": {
                                "input": {"$cond": [{"$isArray": "$items"}, "$items", []]},
                                "initialValue": 0,
                                "in": {
                                    "$add": [
                                        "$$value",
                                        {
                                            "$multiply": [
                                                _mnum({"$ifNull": ["$$this.quantity", 0]}),
                                                _mnum({"$ifNull": ["$$this.unit_price", 0]}),
                                            ]
                                        },
                                    ]
                                },
                            }
                        },
                        _mnum({"$ifNull": ["$discount.amount", 0]}),
                    ]
                },
                0,
            ]
        }
        pipeline = [
            {
                "$match": {
                    "created_at": {"$gte": since},
                    "customer_phone": {"$nin": [None, ""]},
                    "status": {"$nin": ["cancelled", "scheduled"]},
                }
            },
            {
                "$addFields": {
                    "pay_list": {
                        "$cond": [
                            {"$gt": [{"$size": {"$cond": [{"$isArray": "$payments"}, "$payments", []]}}, 0]},  # p639
                            {"$cond": [{"$isArray": "$payments"}, "$payments", []]},
                            {
                                "$cond": [
                                    {"$eq": ["$payment_status", "paid"]},
                                    [
                                        {
                                            "method": {
                                                "$ifNull": ["$payment_method", "cash"]
                                            },
                                            "amount": _bill,
                                        }
                                    ],
                                    [],
                                ]
                            },
                        ]
                    }
                }
            },
            {
                "$addFields": {
                    "paid_amt": {
                        "$reduce": {
                            "input": {
                                "$filter": {
                                    "input": "$pay_list",
                                    "as": "p",
                                    "cond": {"$ne": ["$$p.method", "debt"]},
                                }
                            },
                            "initialValue": 0,
                            "in": {
                                "$add": ["$$value", _mnum({"$ifNull": ["$$this.amount", 0]})]  # p639
                            },
                        }
                    }
                }
            },
            {
                "$group": {
                    "_id": "$customer_phone",
                    "orders": {"$sum": 1},
                    "spent": {"$sum": "$paid_amt"},
                }
            },
        ]
        rows = await _orders().aggregate(pipeline).to_list(5000)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        def _bucket(n):
            if n <= 1:
                return "طلب واحد"
            if n <= 3:
                return "2-3 طلبات"
            if n <= 7:
                return "4-7 طلبات"
            return "8+ طلبات"

        order_lbl = ["طلب واحد", "2-3 طلبات", "4-7 طلبات", "8+ طلبات"]
        agg = {b: {"cust": 0, "spent": 0.0, "orders": 0} for b in order_lbl}
        for r in rows:
            b = _bucket(int(r.get("orders") or 0))
            agg[b]["cust"] += 1
            agg[b]["orders"] += int(r.get("orders") or 0)
            agg[b]["spent"] += float(r.get("spent") or 0)
        lines = [
            "فئة التكرار,عدد الزبائن,إجمالي الطلبات,إجمالي المنفق,متوسط المنفق للزبون"
        ]
        for b in order_lbl:
            a = agg[b]
            sp = round(a["spent"], 2)
            avg = round(sp / a["cust"], 2) if a["cust"] else 0
            lines.append(
                ",".join(
                    [
                        _cell(b),
                        _cell(a["cust"]),
                        _cell(a["orders"]),
                        _cell(sp),
                        _cell(avg),
                    ]
                )
            )
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "customer-frequency-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p457: مساعد جلب أفضل زبائن الصالة (مشترك بين CSV وPDF — صفر ازدواجية) ----------
    async def _top_customer_rows(days):
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        # p639: operand-level guards — poisoned stored qty/price/discount
        # (text/NaN/±Inf) reads as 0, non-array items as empty; sound
        # values keep flowing (the P635 D6e doctrine)
        _bill = {
            "$max": [
                {
                    "$subtract": [
                        {
                            "$reduce": {
                                "input": {"$cond": [{"$isArray": "$items"}, "$items", []]},
                                "initialValue": 0,
                                "in": {
                                    "$add": [
                                        "$$value",
                                        {
                                            "$multiply": [
                                                _mnum({"$ifNull": ["$$this.quantity", 0]}),
                                                _mnum({"$ifNull": ["$$this.unit_price", 0]}),
                                            ]
                                        },
                                    ]
                                },
                            }
                        },
                        _mnum({"$ifNull": ["$discount.amount", 0]}),
                    ]
                },
                0,
            ]
        }
        pipeline = [
            {
                "$match": {
                    "created_at": {"$gte": since},
                    "customer_phone": {"$nin": [None, ""]},
                    "status": {"$nin": ["cancelled", "scheduled"]},
                }
            },
            {
                "$addFields": {
                    "pay_list": {
                        "$cond": [
                            {"$gt": [{"$size": {"$cond": [{"$isArray": "$payments"}, "$payments", []]}}, 0]},  # p639
                            {"$cond": [{"$isArray": "$payments"}, "$payments", []]},
                            {
                                "$cond": [
                                    {"$eq": ["$payment_status", "paid"]},
                                    [
                                        {
                                            "method": {
                                                "$ifNull": ["$payment_method", "cash"]
                                            },
                                            "amount": _bill,
                                        }
                                    ],
                                    [],
                                ]
                            },
                        ]
                    }
                }
            },
            {
                "$addFields": {
                    "paid_amt": {
                        "$reduce": {
                            "input": {
                                "$filter": {
                                    "input": "$pay_list",
                                    "as": "p",
                                    "cond": {"$ne": ["$$p.method", "debt"]},
                                }
                            },
                            "initialValue": 0,
                            "in": {
                                "$add": ["$$value", _mnum({"$ifNull": ["$$this.amount", 0]})]  # p639
                            },
                        }
                    }
                }
            },
            {
                "$group": {
                    "_id": "$customer_phone",
                    "orders": {"$sum": 1},
                    "spent": {"$sum": "$paid_amt"},
                    "last": {"$max": "$created_at"},
                }
            },
            {"$sort": {"orders": -1}},
            {"$limit": 100},
        ]
        rows = await _orders().aggregate(pipeline).to_list(100)
        dz = timezone(timedelta(hours=1))
        out = []
        for r in rows:
            ca = r.get("last")
            if ca and ca.tzinfo is None:
                ca = ca.replace(tzinfo=timezone.utc)
            out.append(
                {
                    "phone": r.get("_id") or "",
                    "orders": int(r.get("orders") or 0),
                    "spent": round(float(r.get("spent") or 0), 2),
                    "last": ca.astimezone(dz).strftime("%Y-%m-%d %H:%M") if ca else "",
                }
            )
        return days, out

    # ---------- p454: أفضل زبائن الصالة CSV (حسب هاتف p356 — BOM لـ Excel) ----------
    @router.get("/top-customers.csv")
    async def top_customers_csv(days: int = 90, user: dict = Depends(get_current_user)):
        days, rows = await _top_customer_rows(days)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["الهاتف,الطلبات,إجمالي المنفق,آخر زيارة"]
        for r in rows:
            lines.append(
                ",".join(
                    [
                        _cell(r["phone"]),
                        _cell(r["orders"]),
                        _cell(r["spent"]),
                        _cell(r["last"]),
                    ]
                )
            )
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "top-customers-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p457: أفضل زبائن الصالة PDF (نفس بيانات CSV عبر _top_customer_rows) ----------
    @router.get("/top-customers.pdf")
    async def top_customers_pdf(days: int = 90, user: dict = Depends(get_current_user)):
        days, rows = await _top_customer_rows(days)
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": user.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 24:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _row(label, value, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(label))
            c.drawString(MARGIN, y[0], str(value))
            y[0] -= size + 5

        def _dash():
            _need()
            c.setDash(1, 2)
            c.line(MARGIN, y[0], W - MARGIN, y[0])
            c.setDash()
            y[0] -= 10

        if store:
            _center(store, 13)
        _center("أفضل زبائن الصالة", 12)
        _center("آخر " + str(days) + " يومًا", 9)
        y[0] -= 4
        _row("عدد الزبائن", len(rows))
        _row("إجمالي المنفق", str(round(sum(r["spent"] for r in rows), 2)) + " دج")
        _dash()
        if rows:
            _center("الهاتف — آخر زيارة | الطلبات — المنفق", 10)
            for r in rows:
                _row(
                    r["phone"] + " — " + r["last"],
                    str(r["orders"]) + " — " + str(r["spent"]) + " دج",
                )
        else:
            _center("لا بيانات في الفترة", 10)
        c.showPage()
        c.save()
        buf.seek(0)
        fname = "top-customers-" + str(days) + "d.pdf"
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p452: ربحية الأصناف CSV (إيراد/تكلفة/ربح/هامش — BOM لـ Excel) ----------
    @router.get("/items-profit.csv")
    async def items_profit_csv(days: int = 30, user: dict = Depends(get_current_user)):
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        cost = {}
        async for pr in db.products.find(
            {},
            {"_id": 0, "id": 1, "purchase_price": 1, "retail_price": 1,
             "estimated_margin_pct": 1},
        ):
            pp = float(pr.get("purchase_price") or 0)
            if pp <= 0:  # p642: لا بيانات تكلفة كافية (وصفة ناقصة) — هامش تقديري
                m = float(pr.get("estimated_margin_pct") or 25)
                m = max(0.0, min(m, 95.0))
                pp = round(float(pr.get("retail_price") or 0) * (1 - m / 100), 2)
            cost[pr.get("id")] = pp
        rows = (
            await _orders()
            .find(
                {
                    "created_at": {"$gte": since},
                    "status": {"$nin": ["cancelled", "scheduled"]},
                },
                {"_id": 0, "items": 1},
            )
            .to_list(5000)
        )
        agg = {}
        for o in rows:
            for it in o.get("items") or []:
                name = it.get("product_name") or "—"
                q = float(it.get("quantity") or 0)
                up = float(it.get("unit_price") or 0)
                c = cost.get(it.get("product_id"), 0.0)
                a = agg.setdefault(name, {"qty": 0.0, "rev": 0.0, "cost": 0.0})
                a["qty"] += q
                a["rev"] += q * up
                a["cost"] += q * c
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["الصنف,الكمية,الإيراد,التكلفة,الربح,الهامش %"]
        tot_r = tot_c = 0.0
        for name, a in sorted(
            agg.items(), key=lambda kv: kv[1]["rev"] - kv[1]["cost"], reverse=True
        ):
            rev = round(a["rev"], 2)
            cst = round(a["cost"], 2)
            prof = round(rev - cst, 2)
            margin = round(prof / rev * 100, 1) if rev else 0
            tot_r += rev
            tot_c += cst
            lines.append(
                ",".join(
                    [
                        _cell(name),
                        _cell(round(a["qty"], 2)),
                        _cell(rev),
                        _cell(cst),
                        _cell(prof),
                        _cell(margin),
                    ]
                )
            )
        lines.append(
            ",".join(
                [
                    _cell("المجموع ←"),
                    "",
                    _cell(round(tot_r, 2)),
                    _cell(round(tot_c, 2)),
                    _cell(round(tot_r - tot_c, 2)),
                    "",
                ]
            )
        )
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "items-profit-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p461: الطاولات الخاملة CSV (كل الطاولات مرتبة بالأقل استخدامًا — BOM لـ Excel) ----------
    @router.get("/idle-tables.csv")
    async def idle_tables_csv(days: int = 30, user: dict = Depends(get_current_user)):
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        usage = (
            await _orders()
            .aggregate(
                [
                    {
                        "$match": {
                            "created_at": {"$gte": since},
                            "status": {"$nin": ["cancelled", "scheduled"]},
                            "source": {"$ne": "delivery"},
                            "table_id": {"$nin": [None, ""]},
                        }
                    },
                    {
                        "$group": {
                            "_id": "$table_id",
                            "orders": {"$sum": 1},
                            "last": {"$max": "$created_at"},
                        }
                    },
                ]
            )
            .to_list(500)
        )
        umap = {u["_id"]: u for u in usage}
        tables = await _tables().find({}, {"_id": 0}).to_list(500)
        dz = timezone(timedelta(hours=1))
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        rows = []
        for t in tables:
            u = umap.get(t.get("id")) or {}
            ca = u.get("last")
            if ca and ca.tzinfo is None:
                ca = ca.replace(tzinfo=timezone.utc)
            rows.append(
                (
                    int(u.get("orders") or 0),
                    t.get("name") or "",
                    t.get("zone") or "",
                    t.get("seats") or "",
                    ca.astimezone(dz).strftime("%Y-%m-%d %H:%M") if ca else "—",
                )
            )
        rows.sort(key=lambda r: (r[0], r[1]))
        lines = ["الطاولة,المنطقة,المقاعد,الطلبات في الفترة,آخر طلب"]
        idle_n = 0
        for n, name, zone, seats, last in rows:
            if n == 0:
                idle_n += 1
            lines.append(
                ",".join(
                    [_cell(name), _cell(zone), _cell(seats), _cell(n), _cell(last)]
                )
            )
        lines.append(",".join([_cell("خاملة تمامًا ←"), "", "", _cell(idle_n), ""]))
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "idle-tables-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p448: أداء الطاولات CSV (طلبات/إيراد/متوسط/ملغاة — BOM لـ Excel) ----------
    @router.get("/tables-performance.csv")
    async def tables_performance_csv(
        days: int = 30, user: dict = Depends(get_current_user)
    ):
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        # p639: operand-level guards — poisoned stored qty/price/discount
        # (text/NaN/±Inf) reads as 0, non-array items as empty; sound
        # values keep flowing (the P635 D6e doctrine)
        _bill = {
            "$max": [
                {
                    "$subtract": [
                        {
                            "$reduce": {
                                "input": {"$cond": [{"$isArray": "$items"}, "$items", []]},
                                "initialValue": 0,
                                "in": {
                                    "$add": [
                                        "$$value",
                                        {
                                            "$multiply": [
                                                _mnum({"$ifNull": ["$$this.quantity", 0]}),
                                                _mnum({"$ifNull": ["$$this.unit_price", 0]}),
                                            ]
                                        },
                                    ]
                                },
                            }
                        },
                        _mnum({"$ifNull": ["$discount.amount", 0]}),
                    ]
                },
                0,
            ]
        }
        pipeline = [
            {
                "$match": {
                    "created_at": {"$gte": since},
                    "source": {"$ne": "delivery"},
                    "status": {"$ne": "scheduled"},
                }
            },
            {
                "$addFields": {
                    "cxl": {"$eq": ["$status", "cancelled"]},
                    "pay_list": {
                        "$cond": [
                            {"$gt": [{"$size": {"$cond": [{"$isArray": "$payments"}, "$payments", []]}}, 0]},  # p639
                            {"$cond": [{"$isArray": "$payments"}, "$payments", []]},
                            {
                                "$cond": [
                                    {"$eq": ["$payment_status", "paid"]},
                                    [
                                        {
                                            "method": {
                                                "$ifNull": ["$payment_method", "cash"]
                                            },
                                            "amount": _bill,
                                        }
                                    ],
                                    [],
                                ]
                            },
                        ]
                    },
                }
            },
            {
                "$addFields": {
                    "paid_amt": {
                        "$reduce": {
                            "input": {
                                "$filter": {
                                    "input": "$pay_list",
                                    "as": "p",
                                    "cond": {"$ne": ["$$p.method", "debt"]},
                                }
                            },
                            "initialValue": 0,
                            "in": {
                                "$add": ["$$value", _mnum({"$ifNull": ["$$this.amount", 0]})]  # p639
                            },
                        }
                    }
                }
            },
            {
                "$group": {
                    "_id": {"$ifNull": ["$table_name", "—"]},
                    "orders": {"$sum": {"$cond": ["$cxl", 0, 1]}},
                    "cancelled": {"$sum": {"$cond": ["$cxl", 1, 0]}},
                    "revenue": {"$sum": {"$cond": ["$cxl", 0, "$paid_amt"]}},
                }
            },
            {"$sort": {"revenue": -1}},
        ]
        rows = await _orders().aggregate(pipeline).to_list(500)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["الطاولة,الطلبات,الإيراد المحصَّل,متوسط الطلب,الملغاة"]
        for r in rows:
            rev = round(float(r.get("revenue") or 0), 2)
            n = int(r.get("orders") or 0)
            avg = round(rev / n, 2) if n else 0
            lines.append(
                ",".join(
                    [
                        _cell(r.get("_id")),
                        _cell(n),
                        _cell(rev),
                        _cell(avg),
                        _cell(int(r.get("cancelled") or 0)),
                    ]
                )
            )
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "tables-performance-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p444: المبيعات حسب يوم الأسبوع CSV (توقيت الجزائر — BOM لـ Excel) ----------
    @router.get("/sales-by-weekday.csv")
    async def sales_by_weekday_csv(
        days: int = 30, user: dict = Depends(get_current_user)
    ):
        days = max(1, min(int(days), 90))
        since = _now() - timedelta(days=days)
        # p639: operand-level guards — poisoned stored qty/price/discount
        # (text/NaN/±Inf) reads as 0, non-array items as empty; sound
        # values keep flowing (the P635 D6e doctrine)
        _bill = {
            "$max": [
                {
                    "$subtract": [
                        {
                            "$reduce": {
                                "input": {"$cond": [{"$isArray": "$items"}, "$items", []]},
                                "initialValue": 0,
                                "in": {
                                    "$add": [
                                        "$$value",
                                        {
                                            "$multiply": [
                                                _mnum({"$ifNull": ["$$this.quantity", 0]}),
                                                _mnum({"$ifNull": ["$$this.unit_price", 0]}),
                                            ]
                                        },
                                    ]
                                },
                            }
                        },
                        _mnum({"$ifNull": ["$discount.amount", 0]}),
                    ]
                },
                0,
            ]
        }
        pipeline = [
            {
                "$match": {
                    "created_at": {"$gte": since},
                    "status": {"$nin": ["cancelled", "scheduled"]},
                }
            },
            {
                "$addFields": {
                    "wd": {
                        "$dayOfWeek": {
                            "date": "$created_at",
                            "timezone": "Africa/Algiers",
                        }
                    },
                    "bill": _bill,
                    "pay_list": {
                        "$cond": [
                            {"$gt": [{"$size": {"$cond": [{"$isArray": "$payments"}, "$payments", []]}}, 0]},  # p639
                            {"$cond": [{"$isArray": "$payments"}, "$payments", []]},
                            {
                                "$cond": [
                                    {"$eq": ["$payment_status", "paid"]},
                                    [
                                        {
                                            "method": {
                                                "$ifNull": ["$payment_method", "cash"]
                                            },
                                            "amount": _bill,
                                        }
                                    ],
                                    [],
                                ]
                            },
                        ]
                    },
                }
            },
            {
                "$addFields": {
                    "paid_nd": {
                        "$reduce": {
                            "input": {
                                "$filter": {
                                    "input": "$pay_list",
                                    "as": "p",
                                    "cond": {"$ne": ["$$p.method", "debt"]},
                                }
                            },
                            "initialValue": 0,
                            "in": {
                                "$add": ["$$value", _mnum({"$ifNull": ["$$this.amount", 0]})]  # p639
                            },
                        }
                    }
                }
            },
            {
                "$group": {
                    "_id": "$wd",
                    "orders": {"$sum": 1},
                    "revenue": {"$sum": "$paid_nd"},
                }
            },
            {"$sort": {"_id": 1}},
        ]
        rows = await _orders().aggregate(pipeline).to_list(7)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        wdnames = {
            1: "الأحد",
            2: "الاثنين",
            3: "الثلاثاء",
            4: "الأربعاء",
            5: "الخميس",
            6: "الجمعة",
            7: "السبت",
        }
        lines = ["اليوم,الطلبات,الإيراد المحصَّل,متوسط الطلب"]
        for r in rows:
            n = int(r["orders"])
            rev = round(float(r["revenue"]), 2)
            avg = round(rev / n, 2) if n else 0.0
            lines.append(
                ",".join(
                    [
                        _cell(wdnames.get(r["_id"], r["_id"])),
                        _cell(n),
                        _cell(rev),
                        _cell(avg),
                    ]
                )
            )
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "sales-by-weekday-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p462: متوسط قيمة الطلب اليومي CSV (اتجاه AOV — توقيت الجزائر — BOM لـ Excel) ----------
    @router.get("/aov-trend.csv")
    async def aov_trend_csv(
        days: int = 30,
        date_from: str = None,
        date_to: str = None,
        user: dict = Depends(get_current_user),
    ):
        # p472: مرشّحات من/إلى اختيارية (YYYY-MM-DD) — عند غيابها يُعتمد days كما كان تمامًا
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        until = None
        try:
            if date_from:
                since = datetime.strptime(date_from, "%Y-%m-%d").replace(
                    tzinfo=timezone.utc
                )
            if date_to:
                until = datetime.strptime(date_to, "%Y-%m-%d").replace(
                    tzinfo=timezone.utc
                ) + timedelta(days=1)
        except ValueError:
            raise HTTPException(
                status_code=400, detail="صيغة التاريخ غير صالحة (YYYY-MM-DD)"
            )
        # p639: operand-level guards — poisoned stored qty/price/discount
        # (text/NaN/±Inf) reads as 0, non-array items as empty; sound
        # values keep flowing (the P635 D6e doctrine)
        _bill = {
            "$max": [
                {
                    "$subtract": [
                        {
                            "$reduce": {
                                "input": {"$cond": [{"$isArray": "$items"}, "$items", []]},
                                "initialValue": 0,
                                "in": {
                                    "$add": [
                                        "$$value",
                                        {
                                            "$multiply": [
                                                _mnum({"$ifNull": ["$$this.quantity", 0]}),
                                                _mnum({"$ifNull": ["$$this.unit_price", 0]}),
                                            ]
                                        },
                                    ]
                                },
                            }
                        },
                        _mnum({"$ifNull": ["$discount.amount", 0]}),
                    ]
                },
                0,
            ]
        }
        pipeline = [
            {
                "$match": {
                    "created_at": (
                        {"$gte": since, "$lt": until} if until else {"$gte": since}
                    ),
                    "status": {"$nin": ["cancelled", "scheduled"]},
                }
            },
            {
                "$addFields": {
                    "pay_list": {
                        "$cond": [
                            {"$gt": [{"$size": {"$cond": [{"$isArray": "$payments"}, "$payments", []]}}, 0]},  # p639
                            {"$cond": [{"$isArray": "$payments"}, "$payments", []]},
                            {
                                "$cond": [
                                    {"$eq": ["$payment_status", "paid"]},
                                    [
                                        {
                                            "method": {
                                                "$ifNull": ["$payment_method", "cash"]
                                            },
                                            "amount": _bill,
                                        }
                                    ],
                                    [],
                                ]
                            },
                        ]
                    }
                }
            },
            {
                "$addFields": {
                    "paid_amt": {
                        "$reduce": {
                            "input": {
                                "$filter": {
                                    "input": "$pay_list",
                                    "as": "p",
                                    "cond": {"$ne": ["$$p.method", "debt"]},
                                }
                            },
                            "initialValue": 0,
                            "in": {
                                "$add": ["$$value", _mnum({"$ifNull": ["$$this.amount", 0]})]  # p639
                            },
                        }
                    }
                }
            },
            {
                "$group": {
                    "_id": {
                        "$dateToString": {
                            "date": "$created_at",
                            "format": "%Y-%m-%d",
                            "timezone": "Africa/Algiers",
                        }
                    },
                    "orders": {"$sum": 1},
                    "revenue": {"$sum": "$paid_amt"},
                }
            },
            {"$sort": {"_id": 1}},
        ]
        rows = await _orders().aggregate(pipeline).to_list(400)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["اليوم,الطلبات,الإيراد المحصَّل,متوسط الطلب"]
        for r in rows:
            n = int(r.get("orders") or 0)
            rev = round(float(r.get("revenue") or 0), 2)
            avg = round(rev / n, 2) if n else 0
            lines.append(
                ",".join([_cell(r.get("_id")), _cell(n), _cell(rev), _cell(avg)])
            )
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = (
            ("aov-trend-" + str(date_from or "") + "_" + str(date_to or "") + ".csv")
            if (date_from or date_to)
            else ("aov-trend-" + str(days) + "d.csv")
        )
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p456: حمل المطبخ حسب الساعة CSV (طلبات/أصناف/زمن تحضير — BOM لـ Excel) ----------
    @router.get("/kitchen-load.csv")
    async def kitchen_load_csv(days: int = 30, user: dict = Depends(get_current_user)):
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        pipeline = [
            {
                "$match": {
                    "created_at": {"$gte": since},
                    "status": {"$nin": ["cancelled", "scheduled"]},
                }
            },
            {
                "$addFields": {
                    "qty": {
                        "$reduce": {
                            "input": {"$cond": [{"$isArray": "$items"}, "$items", []]},  # p639
                            "initialValue": 0,
                            "in": {
                                "$add": ["$$value", _mnum({"$ifNull": ["$$this.quantity", 0]})]  # p639
                            },
                        }
                    },
                    "prep_ms": {
                        "$cond": [
                            {"$and": ["$timestamps.preparing", "$timestamps.served"]},
                            {
                                "$subtract": [
                                    "$timestamps.served",
                                    "$timestamps.preparing",
                                ]
                            },
                            None,
                        ]
                    },
                }
            },
            {
                "$group": {
                    "_id": {
                        "$hour": {"date": "$created_at", "timezone": "Africa/Algiers"}
                    },
                    "orders": {"$sum": 1},
                    "items": {"$sum": "$qty"},
                    "avg_prep_ms": {"$avg": "$prep_ms"},
                }
            },
            {"$sort": {"_id": 1}},
        ]
        rows = await _orders().aggregate(pipeline).to_list(24)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["الساعة,الطلبات,الأصناف,متوسط التحضير (د)"]
        for r in rows:
            pm = r.get("avg_prep_ms")
            prep = round(float(pm) / 60000, 1) if pm is not None else ""
            lines.append(
                ",".join(
                    [
                        _cell(str(r["_id"]).zfill(2) + ":00"),
                        _cell(int(r.get("orders") or 0)),
                        _cell(round(float(r.get("items") or 0), 2)),
                        _cell(prep),
                    ]
                )
            )
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "kitchen-load-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p437: المبيعات حسب الساعة CSV (توقيت الجزائر — BOM لـ Excel) ----------
    @router.get("/sales-by-hour.csv")
    async def sales_by_hour_csv(days: int = 30, user: dict = Depends(get_current_user)):
        days = max(1, min(int(days), 90))
        since = _now() - timedelta(days=days)
        # p639: operand-level guards — poisoned stored qty/price/discount
        # (text/NaN/±Inf) reads as 0, non-array items as empty; sound
        # values keep flowing (the P635 D6e doctrine)
        _bill = {
            "$max": [
                {
                    "$subtract": [
                        {
                            "$reduce": {
                                "input": {"$cond": [{"$isArray": "$items"}, "$items", []]},
                                "initialValue": 0,
                                "in": {
                                    "$add": [
                                        "$$value",
                                        {
                                            "$multiply": [
                                                _mnum({"$ifNull": ["$$this.quantity", 0]}),
                                                _mnum({"$ifNull": ["$$this.unit_price", 0]}),
                                            ]
                                        },
                                    ]
                                },
                            }
                        },
                        _mnum({"$ifNull": ["$discount.amount", 0]}),
                    ]
                },
                0,
            ]
        }
        pipeline = [
            {"$match": {"created_at": {"$gte": since}, "status": {"$ne": "scheduled"}}},
            {
                "$addFields": {
                    "bill": _bill,
                    "cxl": {"$eq": ["$status", "cancelled"]},
                    "pay_list": {
                        "$cond": [
                            {"$gt": [{"$size": {"$cond": [{"$isArray": "$payments"}, "$payments", []]}}, 0]},  # p639
                            {"$cond": [{"$isArray": "$payments"}, "$payments", []]},
                            {
                                "$cond": [
                                    {"$eq": ["$payment_status", "paid"]},
                                    [
                                        {
                                            "method": {
                                                "$ifNull": ["$payment_method", "cash"]
                                            },
                                            "amount": _bill,
                                        }
                                    ],
                                    [],
                                ]
                            },
                        ]
                    },
                }
            },
            {
                "$addFields": {
                    "hr": {
                        "$hour": {"date": "$created_at", "timezone": "Africa/Algiers"}
                    },
                    "paid_nd": {
                        "$reduce": {
                            "input": {
                                "$filter": {
                                    "input": "$pay_list",
                                    "as": "p",
                                    "cond": {"$ne": ["$$p.method", "debt"]},
                                }
                            },
                            "initialValue": 0,
                            "in": {
                                "$add": ["$$value", _mnum({"$ifNull": ["$$this.amount", 0]})]  # p639
                            },
                        }
                    },
                }
            },
            {
                "$group": {
                    "_id": "$hr",
                    "orders": {"$sum": {"$cond": ["$cxl", 0, 1]}},
                    "revenue": {"$sum": {"$cond": ["$cxl", 0, "$paid_nd"]}},
                    "cancelled": {"$sum": {"$cond": ["$cxl", 1, 0]}},
                }
            },
            {"$sort": {"_id": 1}},
        ]
        rows = await _orders().aggregate(pipeline).to_list(24)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["الساعة,الطلبات,الإيراد المحصَّل,الملغاة"]
        for r in rows:
            lines.append(
                ",".join(
                    [
                        _cell(str(r["_id"]).zfill(2) + ":00"),
                        _cell(r["orders"]),
                        _cell(round(float(r["revenue"]), 2)),
                        _cell(r["cancelled"]),
                    ]
                )
            )
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "sales-by-hour-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    @router.get("/revenue-trend.csv")
    async def revenue_trend_csv(
        days: int = 7,
        date_from: str = None,
        date_to: str = None,
        user: dict = Depends(get_current_user),
    ):
        d = await revenue_trend(days, user, date_from, date_to)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = []
        lines.append("التاريخ,الطلبات (بلا الملغاة),الإيراد المحصَّل,الخصومات")
        for s in d.get("series") or []:
            lines.append(
                ",".join(
                    [
                        _cell(s.get("date")),
                        _cell(s.get("orders")),
                        _cell(s.get("revenue")),
                        _cell(s.get("discounts")),
                    ]
                )
            )
        lines.append(
            ",".join(
                [
                    _cell("الإجمالي"),
                    _cell(d.get("total_orders")),
                    _cell(d.get("total_revenue")),
                    "",
                ]
            )
        )
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = (
            (
                "revenue-trend-"
                + str(date_from or "")
                + "_"
                + str(date_to or "")
                + ".csv"
            )
            if (date_from or date_to)
            else ("revenue-trend-" + str(d.get("days") or 0) + "d.csv")
        )
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p418: منحنى الإيرادات PDF (نفس بيانات JSON — صفر ازدواجية) ----------
    @router.get("/revenue-trend.pdf")
    async def revenue_trend_pdf(days: int = 30, user: dict = Depends(get_current_user)):
        d = await revenue_trend(days, user)
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": user.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 24:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _row(label, value, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(label))
            c.drawString(MARGIN, y[0], str(value))
            y[0] -= size + 5

        def _dash():
            _need()
            c.setDash(1, 2)
            c.line(MARGIN, y[0], W - MARGIN, y[0])
            c.setDash()
            y[0] -= 10

        if store:
            _center(store, 13)
        _center("منحنى الإيرادات المحصَّلة", 12)
        _center("آخر " + str(d.get("days") or 0) + " يومًا", 9)
        y[0] -= 4
        _row("إجمالي الطلبات (بلا الملغاة)", d.get("total_orders"))
        _row("الإيراد المحصَّل", d.get("total_revenue"))
        _dash()
        series = d.get("series") or []
        if series:
            _center("التفصيل اليومي", 11)
            for s in series:
                _row(
                    str(s.get("date") or ""),
                    str(s.get("orders") or 0)
                    + " طلب — "
                    + str(s.get("revenue") or 0)
                    + " دج — خصم "
                    + str(s.get("discounts") or 0),
                )
        else:
            _center("لا بيانات في الفترة", 10)
        c.showPage()
        c.save()
        buf.seek(0)
        fname = "revenue-trend-" + str(d.get("days") or 0) + "d.pdf"
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p460: الإلغاءات حسب السبب CSV (توصيل بأسبابه + صالة بلا سبب — BOM لـ Excel) ----------
    @router.get("/cancel-reasons.csv")
    async def cancel_reasons_csv(
        days: int = 30, user: dict = Depends(get_current_user)
    ):
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        dlv = (
            await _delivery()
            .aggregate(
                [
                    {"$match": {"created_at": {"$gte": since}, "status": "cancelled"}},
                    {
                        "$group": {
                            "_id": {"$ifNull": ["$cancel_reason", ""]},
                            "count": {"$sum": 1},
                            "value": {"$sum": _mnum({"$ifNull": ["$total", 0]})}  # p639,
                        }
                    },
                    {"$sort": {"count": -1}},
                ]
            )
            .to_list(100)
        )
        # p639: operand-level guards — poisoned stored qty/price/discount
        # (text/NaN/±Inf) reads as 0, non-array items as empty; sound
        # values keep flowing (the P635 D6e doctrine)
        _bill = {
            "$max": [
                {
                    "$subtract": [
                        {
                            "$reduce": {
                                "input": {"$cond": [{"$isArray": "$items"}, "$items", []]},
                                "initialValue": 0,
                                "in": {
                                    "$add": [
                                        "$$value",
                                        {
                                            "$multiply": [
                                                _mnum({"$ifNull": ["$$this.quantity", 0]}),
                                                _mnum({"$ifNull": ["$$this.unit_price", 0]}),
                                            ]
                                        },
                                    ]
                                },
                            }
                        },
                        _mnum({"$ifNull": ["$discount.amount", 0]}),
                    ]
                },
                0,
            ]
        }
        k = (
            await _orders()
            .aggregate(
                [
                    {
                        "$match": {
                            "created_at": {"$gte": since},
                            "status": "cancelled",
                            "source": {"$ne": "delivery"},
                        }
                    },
                    {
                        "$group": {
                            "_id": None,
                            "count": {"$sum": 1},
                            "value": {"$sum": _bill},
                        }
                    },
                ]
            )
            .to_list(1)
        )
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["السبب,القناة,العدد,القيمة"]
        tot_n = 0
        tot_v = 0.0
        for r in dlv:
            n = int(r.get("count") or 0)
            v = round(float(r.get("value") or 0), 2)
            tot_n += n
            tot_v += v
            lines.append(
                ",".join(
                    [
                        _cell((r.get("_id") or "").strip() or "بدون سبب"),
                        _cell("توصيل"),
                        _cell(n),
                        _cell(v),
                    ]
                )
            )
        if k:
            n = int(k[0].get("count") or 0)
            v = round(float(k[0].get("value") or 0), 2)
            if n:
                tot_n += n
                tot_v += v
                lines.append(
                    ",".join(
                        [_cell("بدون تسجيل سبب"), _cell("صالة"), _cell(n), _cell(v)]
                    )
                )
        lines.append(
            ",".join([_cell("المجموع ←"), "", _cell(tot_n), _cell(round(tot_v, 2))])
        )
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "cancel-reasons-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p438: تقرير الإلغاءات اليومي CSV (عدد وقيمة ونسبة — BOM لـ Excel) ----------
    @router.get("/cancellations.csv")
    async def cancellations_csv(days: int = 30, user: dict = Depends(get_current_user)):
        days = max(1, min(int(days), 90))
        since = _now() - timedelta(days=days)
        pipeline = [
            {"$match": {"created_at": {"$gte": since}, "status": {"$ne": "scheduled"}}},
            {
                "$addFields": {
                    "day": {
                        "$dateToString": {
                            "date": "$created_at",
                            "format": "%Y-%m-%d",
                            "timezone": "Africa/Algiers",
                        }
                    },
                    "cxl": {"$eq": ["$status", "cancelled"]},
                    "bill": {
                        "$reduce": {
                            "input": {"$cond": [{"$isArray": "$items"}, "$items", []]},  # p639
                            "initialValue": 0,
                            "in": {
                                "$add": [
                                    "$$value",
                                    {
                                        "$multiply": [
                                            _mnum({"$ifNull": ["$$this.quantity", 0]}),
                                            _mnum({"$ifNull": ["$$this.unit_price", 0]}),
                                        ]
                                    },
                                ]
                            },
                        }
                    },
                }
            },
            {
                "$group": {
                    "_id": "$day",
                    "total": {"$sum": 1},
                    "cancelled": {"$sum": {"$cond": ["$cxl", 1, 0]}},
                    "cxl_value": {"$sum": {"$cond": ["$cxl", "$bill", 0]}},
                }
            },
            {"$sort": {"_id": -1}},
        ]
        rows = await _orders().aggregate(pipeline).to_list(90)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["اليوم,إجمالي الطلبات,الملغاة,قيمة الملغاة,نسبة الإلغاء %"]
        for r in rows:
            tot = int(r["total"])
            cx = int(r["cancelled"])
            pct = round(100.0 * cx / tot, 1) if tot else 0.0
            lines.append(
                ",".join(
                    [
                        _cell(r["_id"]),
                        _cell(tot),
                        _cell(cx),
                        _cell(round(float(r["cxl_value"]), 2)),
                        _cell(pct),
                    ]
                )
            )
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "cancellations-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p339: الأكثر مبيعًا — ترتيب شبكة POS المطاعم ----------
    @router.get("/top-sellers")
    async def top_sellers(days: int = 30, since: Optional[str] = None, user: dict = Depends(get_current_user)):
        # p636: since = بداية الحصة المفتوحة — عدّادات الأصناف السريعة تبدأ من صفر مع كل حصة جديدة
        if since:
            try:
                since_dt = datetime.fromisoformat(str(since).replace("Z", "+00:00"))
                if since_dt.tzinfo is None:
                    since_dt = since_dt.replace(tzinfo=timezone.utc)
                since_dt = since_dt.astimezone(timezone.utc)
            except (ValueError, AttributeError, TypeError):
                raise HTTPException(status_code=422, detail="تاريخ غير صالح في since")
        else:
            since_dt = _now() - timedelta(days=max(1, min(int(days), 365)))
        s_iso = since_dt.isoformat()  # p591: created_at مخزّن نص ISO في كثير من السجلات — التطابق بكائن datetime وحده كان يرجع صفرًا
        pipeline = [
            {
                "$match": {
                    "$or": [
                        {"created_at": {"$gte": since_dt}},
                        {"created_at": {"$gte": s_iso}},
                    ],
                    "status": {"$nin": ["cancelled", "scheduled"]},
                }
            },
            {"$unwind": "$items"},
            {"$match": {"items.product_id": {"$ne": None}}},
            {
                "$group": {
                    "_id": "$items.product_id",
                    "qty": {"$sum": "$items.quantity"},
                }
            },
            {"$sort": {"qty": -1}},
            {"$limit": 50},
        ]
        rows = await _orders().aggregate(pipeline).to_list(50)
        if not rows:
            # p591: لا طلبات مطبخ بعد (محل جديد) — نعتمد على سجل المبيعات المباشر
            rows = await db.sales.aggregate(pipeline).to_list(50)
        return {"top": [{"product_id": r["_id"], "qty": r["qty"]} for r in rows]}

    # ---------- p436/p476: مبيعات الفئات — نواة مشتركة لـ CSV وPDF ----------
    async def _category_sales_rows(
        days: int, date_from: Optional[str] = None, date_to: Optional[str] = None
    ):
        d1 = d2 = None
        if date_from or date_to:
            d1, d2, start, end = await _period_bounds(date_from, date_to)
            date_query = {"$gte": start, "$lt": end}
            suffix = str(d1) + "_" + str(d2)
        else:
            days = max(1, min(int(days), 365))
            date_query = {"$gte": _now() - timedelta(days=days)}
            suffix = str(days) + "d"
        fams = {}
        async for p in db.products.find({}, {"_id": 0, "id": 1, "family_name": 1}):
            fams[p.get("id")] = (p.get("family_name") or "").strip() or "بدون فئة"
        agg = {}
        async for o in _orders().find(
            {"created_at": date_query, "status": {"$nin": ["cancelled", "scheduled"]}},
            {"_id": 0, "items": 1},
        ):
            for i in o.get("items") or []:
                fam = fams.get(i.get("product_id"), "بدون فئة")
                a = agg.setdefault(fam, [0.0, 0.0])
                a[0] += float(i.get("quantity") or 0)
                a[1] += float(i.get("quantity") or 0) * float(i.get("unit_price") or 0)
        rows = [(fam, a[0], round(a[1], 2)) for fam, a in agg.items()]
        rows.sort(key=lambda r: -r[2])
        return days, rows, suffix, d1, d2

    @router.get("/category-sales.csv")
    async def category_sales_csv(
        days: int = 30,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        user: dict = Depends(get_current_user),
    ):
        days, rows, suffix, d1, d2 = await _category_sales_rows(
            days, date_from, date_to
        )
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["الفئة,الكمية,الإيراد"]
        for fam, qty, revenue in rows:
            lines.append(",".join([_cell(fam), _cell(qty), _cell(revenue)]))
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "category-sales-" + suffix + ".csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p476: مبيعات الفئات PDF (نفس بيانات CSV عبر _category_sales_rows) ----------
    @router.get("/category-sales.pdf")
    async def category_sales_pdf(
        days: int = 30,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        user: dict = Depends(get_current_user),
    ):
        days, rows, suffix, d1, d2 = await _category_sales_rows(
            days, date_from, date_to
        )
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": user.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 24:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _row(label, value, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(label))
            c.drawString(MARGIN, y[0], str(value))
            y[0] -= size + 5

        if store:
            _center(store, 13)
        _center("تقرير مبيعات الفئات", 12)
        _center(
            (str(d1) + " → " + str(d2)) if d1 else ("آخر " + str(days) + " يومًا"), 9
        )
        y[0] -= 4
        _row("عدد الفئات", len(rows))
        _row("إجمالي الكمية", round(sum(r[1] for r in rows), 2))
        _row("إجمالي الإيراد", str(round(sum(r[2] for r in rows), 2)) + " دج")
        y[0] -= 6
        if rows:
            _center("الفئة | الكمية | الإيراد", 10)
            for fam, qty, revenue in rows:
                _row(fam, str(qty) + " | " + str(revenue) + " دج")
        else:
            _center("لا مبيعات في الفترة", 10)
        c.showPage()
        c.save()
        buf.seek(0)
        fname = "category-sales-" + suffix + ".pdf"
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p422: تصدير الأكثر مبيعًا CSV مع أسماء الأصناف (BOM لـ Excel) ----------
    @router.get("/top-sellers.csv")
    async def top_sellers_csv(days: int = 30, user: dict = Depends(get_current_user)):
        days = max(1, min(int(days), 365))
        d = await top_sellers(days, user)
        top = d.get("top") or []
        ids = [t.get("product_id") for t in top if t.get("product_id")]
        names = {}
        if ids:
            async for p in db.products.find(
                {"id": {"$in": ids}}, {"_id": 0, "id": 1, "name": 1}
            ):
                names[p.get("id")] = p.get("name")
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["الترتيب,الصنف,الكمية"]
        for i, t in enumerate(top, 1):
            pid = t.get("product_id")
            lines.append(
                ",".join([_cell(i), _cell(names.get(pid) or pid), _cell(t.get("qty"))])
            )
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "top-sellers-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p434: الأقل مبيعًا CSV (يشمل الأصناف صفرية المبيعات — BOM لـ Excel) ----------
    @router.get("/bottom-sellers.csv")
    async def bottom_sellers_csv(
        days: int = 30, user: dict = Depends(get_current_user)
    ):
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        pipeline = [
            {
                "$match": {
                    "created_at": {"$gte": since},
                    "status": {"$nin": ["cancelled", "scheduled"]},
                }
            },
            {"$unwind": "$items"},
            {"$match": {"items.product_id": {"$ne": None}}},
            {
                "$group": {
                    "_id": "$items.product_id",
                    "qty": {"$sum": "$items.quantity"},
                    "revenue": {
                        "$sum": {
                            "$multiply": [
                                {"$ifNull": ["$items.quantity", 0]},
                                {"$ifNull": ["$items.unit_price", 0]},
                            ]
                        }
                    },
                }
            },
        ]
        sales = {}
        async for r in _orders().aggregate(pipeline):
            sales[r["_id"]] = (
                float(r.get("qty") or 0),
                round(float(r.get("revenue") or 0), 2),
            )
        products = await db.products.find(
            {"is_blocked": {"$ne": True}}, {"_id": 0, "id": 1, "name": 1}
        ).to_list(1000)
        rows = []
        for p in products:
            qty, rev = sales.get(p.get("id"), (0.0, 0.0))
            rows.append((qty, str(p.get("name") or ""), rev))
        rows.sort(key=lambda r: (r[0], r[1]))
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["الترتيب,الصنف,الكمية,الإيراد"]
        for i, (qty, name, rev) in enumerate(rows, 1):
            lines.append(",".join([_cell(i), _cell(name), _cell(qty), _cell(rev)]))
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "bottom-sellers-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p477: المبيعات مقابل المخزون — نواة مشتركة للتقارير ----------
    async def _stock_sales_rows(
        days: int, date_from: Optional[str] = None, date_to: Optional[str] = None
    ):
        d1 = d2 = None
        if date_from or date_to:
            d1, d2, start, end = await _period_bounds(date_from, date_to)
            date_query = {"$gte": start, "$lt": end}
            suffix = str(d1) + "_" + str(d2)
        else:
            days = max(1, min(int(days), 365))
            date_query = {"$gte": _now() - timedelta(days=days)}
            suffix = str(days) + "d"
        pipeline = [
            {
                "$match": {
                    "created_at": date_query,
                    "status": {"$nin": ["cancelled", "scheduled"]},
                }
            },
            {"$unwind": "$items"},
            {"$match": {"items.product_id": {"$ne": None}}},
            {
                "$group": {
                    "_id": "$items.product_id",
                    "sold": {"$sum": {"$ifNull": ["$items.quantity", 0]}},
                    "revenue": {
                        "$sum": {
                            "$multiply": [
                                {"$ifNull": ["$items.quantity", 0]},
                                {"$ifNull": ["$items.unit_price", 0]},
                            ]
                        }
                    },
                }
            },
        ]
        sales = {}
        async for r in _orders().aggregate(pipeline):
            sales[r["_id"]] = (float(r.get("sold") or 0), float(r.get("revenue") or 0))
        rows = []
        async for p in db.products.find(
            {"is_non_stockable": {"$ne": True}, "is_blocked": {"$ne": True}},
            {
                "_id": 0,
                "id": 1,
                "name": 1,
                "name_ar": 1,
                "name_en": 1,
                "family_name": 1,
                "quantity": 1,
                "min_quantity": 1,
                "low_stock_threshold": 1,
                "purchase_price": 1,
            },
        ):
            pid = p.get("id")
            stock = float(p.get("quantity") or 0)
            # p494f: الحقل الحالي هو low_stock_threshold؛ min_quantity قديم —
            # التقرير كان أعمى عن كل منتج يُنشأ عبر API (حدّه يُقرأ 0)
            minimum = float(p.get("min_quantity") or p.get("low_stock_threshold") or 0)
            sold, revenue = sales.get(pid, (0.0, 0.0))
            rows.append(
                {
                    "product_id": pid,
                    "name": p.get("name")
                    or p.get("name_ar")
                    or p.get("name_en")
                    or "—",
                    "family": (p.get("family_name") or "").strip() or "بدون فئة",
                    "stock": stock,
                    "minimum": minimum,
                    "sold": sold,
                    "revenue": round(revenue, 2),
                    "stock_value": round(
                        stock * float(p.get("purchase_price") or 0), 2
                    ),
                    "sell_stock": round(sold / stock, 2) if stock > 0 else None,
                }
            )
        rows.sort(key=lambda a: (-a["revenue"], -a["sold"], str(a["name"])))
        return days, rows, suffix, d1, d2

    @router.get("/stock-sales.csv")
    async def stock_sales_csv(
        days: int = 30,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        user: dict = Depends(get_current_user),
    ):
        days, rows, suffix, d1, d2 = await _stock_sales_rows(days, date_from, date_to)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = [
            "الصنف,الفئة,المخزون الحالي,حد المخزون,المبيعات (كمية),الإيراد,قيمة المخزون,بيع/مخزون"
        ]
        for a in rows:
            lines.append(
                ",".join(
                    [
                        _cell(a["name"]),
                        _cell(a["family"]),
                        _cell(a["stock"]),
                        _cell(a["minimum"]),
                        _cell(a["sold"]),
                        _cell(a["revenue"]),
                        _cell(a["stock_value"]),
                        _cell(a["sell_stock"]),
                    ]
                )
            )
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "stock-sales-" + suffix + ".csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p477: الأصناف منخفضة المخزون ذات المبيعات CSV ----------
    @router.get("/low-stock-sales.csv")
    async def low_stock_sales_csv(
        days: int = 30,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        user: dict = Depends(get_current_user),
    ):
        days, rows, suffix, d1, d2 = await _stock_sales_rows(days, date_from, date_to)
        rows = [a for a in rows if a["stock"] <= a["minimum"] and a["sold"] > 0]
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["الصنف,الفئة,المخزون الحالي,حد المخزون,المبيعات (كمية),الإيراد"]
        for a in rows:
            lines.append(
                ",".join(
                    [
                        _cell(a["name"]),
                        _cell(a["family"]),
                        _cell(a["stock"]),
                        _cell(a["minimum"]),
                        _cell(a["sold"]),
                        _cell(a["revenue"]),
                    ]
                )
            )
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "low-stock-sales-" + suffix + ".csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p477: المبيعات مقابل المخزون PDF ----------
    @router.get("/stock-sales.pdf")
    async def stock_sales_pdf(
        days: int = 30,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        user: dict = Depends(get_current_user),
    ):
        days, rows, suffix, d1, d2 = await _stock_sales_rows(days, date_from, date_to)
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": user.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 24:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _row(label, value, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(label))
            c.drawString(MARGIN, y[0], str(value))
            y[0] -= size + 5

        if store:
            _center(store, 13)
        _center("تقرير المبيعات مقابل المخزون", 12)
        _center(
            (str(d1) + " → " + str(d2)) if d1 else ("آخر " + str(days) + " يومًا"), 9
        )
        y[0] -= 4
        _row("عدد الأصناف", len(rows))
        _row("إجمالي الكمية المباعة", round(sum(a["sold"] for a in rows), 2))
        _row("إجمالي الإيراد", str(round(sum(a["revenue"] for a in rows), 2)) + " دج")
        _row(
            "قيمة المخزون الحالي",
            str(round(sum(a["stock_value"] for a in rows), 2)) + " دج",
        )
        y[0] -= 6
        if rows:
            _center("الصنف | المخزون | المبيعات | الإيراد", 10)
            for a in rows:
                value = "{} | {} | {} دج".format(a["stock"], a["sold"], a["revenue"])
                _row(a["name"], value)
        else:
            _center("لا أصناف مخزون", 10)
        c.showPage()
        c.save()
        buf.seek(0)
        fname = "stock-sales-" + suffix + ".pdf"
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p450: توزيع طرق الدفع CSV (دفعات/مبالغ + صف الآجل — BOM لـ Excel) ----------
    @router.get("/payment-methods.csv")
    async def payment_methods_csv(
        days: int = 30, user: dict = Depends(get_current_user)
    ):
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        # p639: operand-level guards — poisoned stored qty/price/discount
        # (text/NaN/±Inf) reads as 0, non-array items as empty; sound
        # values keep flowing (the P635 D6e doctrine)
        _bill = {
            "$max": [
                {
                    "$subtract": [
                        {
                            "$reduce": {
                                "input": {"$cond": [{"$isArray": "$items"}, "$items", []]},
                                "initialValue": 0,
                                "in": {
                                    "$add": [
                                        "$$value",
                                        {
                                            "$multiply": [
                                                _mnum({"$ifNull": ["$$this.quantity", 0]}),
                                                _mnum({"$ifNull": ["$$this.unit_price", 0]}),
                                            ]
                                        },
                                    ]
                                },
                            }
                        },
                        _mnum({"$ifNull": ["$discount.amount", 0]}),
                    ]
                },
                0,
            ]
        }
        pipeline = [
            {
                "$match": {
                    "created_at": {"$gte": since},
                    "status": {"$nin": ["cancelled", "scheduled"]},
                }
            },
            {
                "$addFields": {
                    "bill": _bill,
                    "pay_list": {
                        "$cond": [
                            {"$gt": [{"$size": {"$cond": [{"$isArray": "$payments"}, "$payments", []]}}, 0]},  # p639
                            {"$cond": [{"$isArray": "$payments"}, "$payments", []]},
                            {
                                "$cond": [
                                    {"$eq": ["$payment_status", "paid"]},
                                    [
                                        {
                                            "method": {
                                                "$ifNull": ["$payment_method", "cash"]
                                            },
                                            "amount": _bill,
                                        }
                                    ],
                                    [],
                                ]
                            },
                        ]
                    },
                }
            },
            {
                "$facet": {
                    "methods": [
                        {"$unwind": "$pay_list"},
                        {
                            "$group": {
                                "_id": "$pay_list.method",
                                "payments": {"$sum": 1},
                                "amount": {
                                    "$sum": _mnum({"$ifNull": ["$pay_list.amount", 0]})  # p639
                                },
                            }
                        },
                        {"$sort": {"amount": -1}},
                    ],
                    "debt": [
                        {"$match": {"payment_status": "debt"}},
                        {
                            "$group": {
                                "_id": None,
                                "orders": {"$sum": 1},
                                "amount": {"$sum": "$bill"},
                            }
                        },
                    ],
                }
            },
        ]
        rows = await _orders().aggregate(pipeline).to_list(1)
        fac = rows[0] if rows else {}
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        mlbl = {
            "cash": "نقدًا",
            "card": "بطاقة",
            "transfer": "تحويل",
            "debt": "آجل (دين)",
            "check": "شيك",
            "other": "أخرى",
        }
        lines = ["طريقة الدفع,عدد الدفعات,المبلغ"]
        for m in fac.get("methods") or []:
            lines.append(
                ",".join(
                    [
                        _cell(mlbl.get(m.get("_id"), m.get("_id") or "أخرى")),
                        _cell(int(m.get("payments") or 0)),
                        _cell(round(float(m.get("amount") or 0), 2)),
                    ]
                )
            )
        d = ((fac.get("debt") or [{}])[0]) or {}
        if d.get("orders"):
            lines.append(
                ",".join(
                    [
                        _cell("آجل (دين)"),
                        _cell(int(d.get("orders") or 0)),
                        _cell(round(float(d.get("amount") or 0), 2)),
                    ]
                )
            )
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "payment-methods-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p453: مساعد جلب سطور الخصومات (مشترك بين CSV وPDF — صفر ازدواجية) ----------
    async def _discount_rows(days):
        days = max(1, min(int(days), 90))
        since = _now() - timedelta(days=days)
        rows = (
            await _orders()
            .find(
                {"created_at": {"$gte": since}, "discount.amount": {"$gt": 0}},
                {
                    "_id": 0,
                    "code": 1,
                    "table_name": 1,
                    "status": 1,
                    "created_at": 1,
                    "discount": 1,
                },
            )
            .sort("created_at", -1)
            .to_list(500)
        )
        slbl = {
            "pending": "قيد الانتظار",
            "preparing": "قيد التحضير",
            "served": "قُدّم",
            "cancelled": "ملغى",
            "scheduled": "مجدولة",
        }
        tlbl = {"percent": "نسبة %", "amount": "مبلغ"}
        out = []
        tot = 0.0
        for o in rows:
            d = o.get("discount") or {}
            amt = round(float(d.get("amount") or 0), 2)
            tot += amt
            ca = o.get("created_at")
            out.append(
                {
                    "date": ca.strftime("%Y-%m-%d %H:%M")
                    if hasattr(ca, "strftime")
                    else str(ca or ""),
                    "code": o.get("code") or "",
                    "table": o.get("table_name") or "",
                    "status": slbl.get(o.get("status"), o.get("status") or ""),
                    "type": tlbl.get(d.get("type"), d.get("type") or ""),
                    "value": d.get("value"),
                    "amount": amt,
                    "coupon": d.get("code") or "",
                    "reason": d.get("reason") or "",
                    "by": d.get("by") or "",
                }
            )
        return days, out, round(tot, 2)

    # ---------- p441: تقرير الخصومات CSV (رقابة على منح الخصم — BOM لـ Excel) ----------
    @router.get("/discounts.csv")
    async def discounts_csv(days: int = 30, user: dict = Depends(get_current_user)):
        days, rows, tot_amt = await _discount_rows(days)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = [
            "التاريخ,رمز الطلب,الطاولة,الحالة,نوع الخصم,القيمة,المبلغ,كود الكوبون,السبب,المطبِّق"
        ]
        for r in rows:
            lines.append(
                ",".join(
                    [
                        _cell(r["date"]),
                        _cell(r["code"]),
                        _cell(r["table"]),
                        _cell(r["status"]),
                        _cell(r["type"]),
                        _cell(r["value"]),
                        _cell(r["amount"]),
                        _cell(r["coupon"]),
                        _cell(r["reason"]),
                        _cell(r["by"]),
                    ]
                )
            )
        lines.append(",,,,,," + _cell(tot_amt) + ",,,المجموع ←")
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "discounts-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p453: تقرير الخصومات PDF (نفس بيانات CSV عبر _discount_rows) ----------
    @router.get("/discounts.pdf")
    async def discounts_pdf(days: int = 30, user: dict = Depends(get_current_user)):
        days, rows, tot_amt = await _discount_rows(days)
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": user.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 24:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _row(label, value, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(label))
            c.drawString(MARGIN, y[0], str(value))
            y[0] -= size + 5

        def _dash():
            _need()
            c.setDash(1, 2)
            c.line(MARGIN, y[0], W - MARGIN, y[0])
            c.setDash()
            y[0] -= 10

        if store:
            _center(store, 13)
        _center("تقرير الخصومات", 12)
        _center("آخر " + str(days) + " يومًا", 9)
        y[0] -= 4
        _row("عدد الخصومات", len(rows))
        _row("إجمالي مبالغ الخصم", str(tot_amt) + " دج")
        _dash()
        if rows:
            _center("التاريخ — الطاولة — الحالة | المبلغ — النوع (القيمة)", 10)
            for r in rows:
                _row(
                    r["date"] + " — " + (r["table"] or r["code"]) + " — " + r["status"],
                    str(r["amount"])
                    + " دج — "
                    + r["type"]
                    + " ("
                    + str(r["value"] or "")
                    + ")",
                )
        else:
            _center("لا خصومات في الفترة", 10)
        c.showPage()
        c.save()
        buf.seek(0)
        fname = "discounts-" + str(days) + "d.pdf"
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p337: خصومات طلبات المطعم ----------
    @router.post("/kitchen-orders/{order_id}/discount")
    async def apply_discount(
        order_id: str, data: DiscountIn, user: dict = Depends(get_current_user)
    ):
        o = await _orders().find_one({"id": order_id})
        if not o:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        if o.get("status") in ("served", "cancelled"):
            raise HTTPException(status_code=400, detail="لا يمكن الخصم على طلب منتهٍ")
        # p671: discount after payment never mutated the sale/cash box — block it explicitly
        if (o.get("payments") or []) or o.get("payment_status") in ("paid", "partial"):
            raise HTTPException(
                status_code=400,
                detail="لا يمكن تطبيق خصم مباشر بعد الدفع — استدعِ الطلب لتعديل أصنافه",
            )
        total = round(
            sum(
                float(i.get("quantity") or 0) * float(i.get("unit_price") or 0)
                for i in (o.get("items") or [])
            ),
            2,
        )
        dtype, dval, code = None, None, None
        if data.code:
            code_clean = data.code.strip()
            # p565: the lookup is case-insensitive (the promotions module
            # enforces case-insensitive uniqueness) and honors the coupon's
            # date window — an expired / not-yet-started promo is "منتهٍ".
            promo = await db.promotions.find_one(
                {"code": {"$regex": f"^{re.escape(code_clean)}$", "$options": "i"},
                 "is_active": {"$ne": False}},
                {"_id": 0},
            )
            if not promo or _promo_out_of_window(promo):
                raise HTTPException(status_code=404, detail="كوبون غير صالح أو منتهٍ")
            ptype = str(promo.get("discount_type") or promo.get("type") or "percent")
            if ptype in ("amount", "fixed"):
                dtype = "amount"
                raw = _first_present(promo, ("discount_value", "value", "discount_percent"))
            else:
                dtype = "percent"
                raw = _first_present(promo, ("discount_percent", "discount_value", "value"))
            # p565: `is not None` — an explicit 0 no longer falls through to
            # another field (the P564 falsy-swallow lesson); the walls below
            # reject it with 400.
            # p615-003: a poisoned stored coupon value (legacy text/NaN) must
            # fail closed with 400 — never a bare 500 on a real kitchen order.
            try:
                dval = float(raw) if raw is not None else 0.0
            except (TypeError, ValueError):
                raise HTTPException(
                    status_code=400,
                    detail="قيمة خصم الكوبون تالفة — راجع إعدادات العرض")
            if not math.isfinite(dval):
                raise HTTPException(
                    status_code=400,
                    detail="قيمة خصم الكوبون تالفة — راجع إعدادات العرض")
            code = code_clean
        else:
            if data.type not in ("percent", "amount") or data.value is None:
                raise HTTPException(status_code=400, detail="حدد نوع الخصم وقيمته")
            dtype, dval = data.type, float(data.value)
        if dtype == "percent":
            if not (0 < dval <= 100):
                raise HTTPException(status_code=400, detail="النسبة بين 0 و 100")
            amount = round(total * dval / 100, 2)
        else:
            if total <= 0:
                raise HTTPException(
                    status_code=400, detail="لا يمكن الخصم على طلب بلا إجمالي"
                )
            if not (0 < dval <= total):
                raise HTTPException(
                    status_code=400, detail="مبلغ الخصم أكبر من إجمالي الطلب"
                )
            amount = round(dval, 2)
        disc = {
            "type": dtype,
            "value": dval,
            "amount": amount,
            "code": code,
            "reason": data.reason,
            "by": user.get("username") or user.get("email"),
            "at": _now(),
        }
        await _orders().update_one(
            {"id": order_id}, {"$set": {"discount": disc, "updated_at": _now()}}
        )
        updated = await _orders().find_one({"id": order_id})
        await _publish("kitchen_order.updated", updated, user)
        return _order_out(updated)

    @router.delete("/kitchen-orders/{order_id}/discount")
    async def remove_discount(order_id: str, user: dict = Depends(get_current_user)):
        _od = await _orders().find_one({"id": order_id})
        if not _od:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        if (_od.get("payments") or []) or _od.get("payment_status") in ("paid", "partial"):
            raise HTTPException(status_code=400, detail="لا يمكن إزالة خصم طلب مدفوع — استدعِ الطلب للتعديل")
        res = await _orders().update_one(
            {"id": order_id},
            {"$unset": {"discount": ""}, "$set": {"updated_at": _now()}},
        )
        if not res.matched_count:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        updated = await _orders().find_one({"id": order_id})
        await _publish("kitchen_order.updated", updated, user)
        return _order_out(updated)

    # ---------- p337: الطلبيات المجدولة (لوحة قيد التجهيز) ----------
    @router.get("/scheduled-orders")
    async def list_scheduled_orders(user: dict = Depends(get_current_user)):
        # p409: نفس إصلاح p400 هنا — التفعيل الكسول يبث kitchen_order.created لكل طلب
        # وإلا فتح لوحة «قيد التجهيز» يُدخل الطلبات المستحقة للمطبخ بصمت (بلا تنبيه KDS ولا طباعة)
        due = (
            await _orders()
            .find({"status": "scheduled", "scheduled_for": {"$lte": _now()}})
            .to_list(50)
        )
        for d in due:
            # p674: حماية ذرية ضد التفعيل المزدوج عند تزامن استطلاعات GET
            _up = await _orders().update_one(
                {"id": d["id"], "status": "scheduled"}, {"$set": {"status": "pending", "updated_at": _now()}}
            )
            if _up.modified_count:
                d["status"] = "pending"
                await _publish("kitchen_order.created", d, user)
        rows = (
            await _orders()
            .find({"status": "scheduled"})
            .sort("scheduled_for", 1)
            .to_list(200)
        )
        out = []
        now = _now()
        for o in rows:
            oo = _order_out(o)
            sched = o.get("scheduled_for")
            remind_days = int(o.get("remind_days") or 1)
            due_soon = False
            try:
                # p410: Mongo تُعيد datetime غير واعٍ (UTC) — تطبيعه قبل المقارنة مع now الواعي
                # وإلا TypeError صامت يجعل due_soon=False دائمًا والتذكير لا يُرسل أبدًا
                if sched is not None and getattr(sched, "tzinfo", None) is None:
                    sched = sched.replace(tzinfo=timezone.utc)
                due_soon = bool(sched) and (sched - timedelta(days=remind_days)) <= now
            except Exception:
                pass
            oo["due_soon"] = due_soon
            out.append(oo)
            if due_soon and not o.get("reminder_sent"):
                await _send_sched_reminder(o, user)
        return out

    # ---------- p417: تصدير الطلبيات المجدولة CSV (BOM لـ Excel) ----------
    @router.get("/scheduled-orders.csv")
    async def scheduled_orders_csv(user: dict = Depends(get_current_user)):
        rows = await list_scheduled_orders(user)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        def _yn(v):
            return "نعم" if v else "لا"

        lines = [
            "الرمز,الطاولة,هاتف الزبون,الأصناف,الإجمالي,الموعد,تذكير قبل (يوم),قريب الاستحقاق,أُرسل التذكير"
        ]
        for o in rows:
            when = o.get("scheduled_for")
            when_s = (
                when.strftime("%Y-%m-%d %H:%M")
                if hasattr(when, "strftime")
                else str(when or "")
            )
            lines.append(
                ",".join(
                    [
                        _cell(o.get("code")),
                        _cell(o.get("table_name")),
                        _cell(o.get("customer_phone")),
                        _cell(len(o.get("items") or [])),
                        _cell(o.get("total")),
                        _cell(when_s),
                        _cell(int(o.get("remind_days") or 1)),
                        _cell(_yn(o.get("due_soon"))),
                        _cell(_yn(o.get("reminder_sent"))),
                    ]
                )
            )
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="scheduled-orders.csv"'
            },
        )

    @router.post("/scheduled-orders/{order_id}/activate")
    async def activate_scheduled_order(
        order_id: str, user: dict = Depends(get_current_user)
    ):
        res = await _orders().find_one_and_update(
            {"id": order_id, "status": "scheduled"},
            {"$set": {"status": "pending", "updated_at": _now()}},
        )
        if not res:
            raise HTTPException(status_code=404, detail="الطلبية المجدولة غير موجودة")
        updated = await _orders().find_one({"id": order_id})
        await _publish(
            "kitchen_order.created", updated, user
        )  # تدخل المطبخ فورًا (والطبع التلقائي p338)
        return _order_out(updated)

    # ---------- p428: تعديل الطلبية المجدولة قبل التفعيل (أصناف/موعد/تذكير/هاتف/ملاحظات) ----------
    @router.put("/scheduled-orders/{order_id}")
    async def edit_scheduled_order(
        order_id: str, data: dict = None, user: dict = Depends(get_current_user)
    ):
        data = data or {}
        o = await _orders().find_one({"id": order_id, "status": "scheduled"})
        if not o:
            raise HTTPException(status_code=404, detail="الطلبية المجدولة غير موجودة")
        sets = {"updated_at": _now()}
        if "items" in data:
            items = data.get("items") or []
            if not items:
                raise HTTPException(status_code=400, detail="أضف صنفًا واحدًا على الأقل")
            clean = []
            for it in items:
                if (
                    not isinstance(it, dict)
                    or not (it.get("product_name") or "").strip()
                ):
                    raise HTTPException(status_code=400, detail="صنف غير صالح")
                clean.append(
                    {
                        "product_id": it.get("product_id"),
                        "product_name": str(it.get("product_name")).strip(),
                        "quantity": max(1, int(it.get("quantity") or 1)),
                        "unit_price": float(it.get("unit_price") or 0),
                        "note": it.get("note") or None,
                    }
                )
            sets["items"] = clean
        if "scheduled_for" in data and data.get("scheduled_for"):
            try:
                raw = str(data["scheduled_for"]).replace("Z", "+00:00")
                sched = datetime.fromisoformat(raw)
                if sched.tzinfo is None:
                    sched = sched.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="موعد غير صالح")
            if sched <= _now():
                raise HTTPException(
                    status_code=400, detail="الموعد يجب أن يكون في المستقبل"
                )
            sets["scheduled_for"] = sched
            sets["reminder_sent"] = False
        if "remind_days" in data and data.get("remind_days") is not None:
            rd_ = int(data.get("remind_days"))
            if rd_ not in (1, 3):
                raise HTTPException(
                    status_code=400, detail="التذكير قبل يوم أو ثلاثة فقط"
                )
            sets["remind_days"] = rd_
            sets["reminder_sent"] = False
        if "customer_phone" in data:
            sets["customer_phone"] = _clean_phone(data.get("customer_phone"))
        if "notes" in data:
            sets["notes"] = (data.get("notes") or "").strip() or None
        await _orders().update_one({"id": order_id}, {"$set": sets})
        updated = await _orders().find_one({"id": order_id})
        await _publish("kitchen_order.updated", updated, user)
        return _order_out(updated)

    # ---------- p425: تأجيل الطلبية المجدولة (+1/+3 أيام — يصفّر التذكير ليُعاد حسابه على الموعد الجديد) ----------
    @router.post("/scheduled-orders/{order_id}/postpone")
    async def postpone_scheduled_order(
        order_id: str, data: dict = None, user: dict = Depends(get_current_user)
    ):
        try:
            days = int((data or {}).get("days", 1))
        except (TypeError, ValueError):
            days = 1
        if days not in (1, 3):
            raise HTTPException(status_code=400, detail="التأجيل يومًا أو ثلاثة فقط")
        o = await _orders().find_one({"id": order_id, "status": "scheduled"})
        if not o:
            raise HTTPException(status_code=404, detail="الطلبية المجدولة غير موجودة")
        sched = o.get("scheduled_for") or _now()
        if getattr(sched, "tzinfo", None) is None:
            sched = sched.replace(tzinfo=timezone.utc)
        await _orders().update_one(
            {"id": order_id},
            {
                "$set": {
                    "scheduled_for": sched + timedelta(days=days),
                    "reminder_sent": False,
                    "updated_at": _now(),
                }
            },
        )
        updated = await _orders().find_one({"id": order_id})
        await _publish("kitchen_order.updated", updated, user)
        return _order_out(updated)

    # ---------- p424: إلغاء الطلبية المجدولة — نقطة مخصصة (العامة تحرر الطاولة وتدوّر QR خطأً لأن المجدولة لم تشغلها بعد) ----------
    @router.delete("/scheduled-orders/{order_id}")
    async def cancel_scheduled_order(
        order_id: str, user: dict = Depends(get_current_user)
    ):
        o = await _orders().find_one({"id": order_id, "status": "scheduled"})
        if not o:
            raise HTTPException(status_code=404, detail="الطلبية المجدولة غير موجودة")
        await _orders().update_one(
            {"id": order_id},
            {
                "$set": {
                    "status": "cancelled",
                    "updated_at": _now(),
                    "timestamps.cancelled": _now(),
                }
            },
        )
        updated = await _orders().find_one({"id": order_id})
        await _publish("kitchen_order.updated", updated, user)
        return _order_out(updated)

    @router.post("/kitchen-orders/{order_id}/pay")
    async def pay_kitchen_order(
        order_id: str, data: PayBody, user: dict = Depends(get_current_user)
    ):
        """p336: تأكيد دفع الطلب — p366: item_indexes لدفع جزء من العناصر (تقسيم الفاتورة)"""
        if data.method not in ("cash", "card", "debt"):
            raise HTTPException(status_code=400, detail="طريقة دفع غير صالحة")
        o = await _orders().find_one({"id": order_id})
        if not o:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        items_doc = o.get("items") or []
        legacy_paid = o.get("payment_status") == "paid" and not o.get(
            "payments"
        )  # طلبات ما قبل p366
        unpaid_idx = [
            i
            for i, it in enumerate(items_doc)
            if not it.get("paid") and not legacy_paid
        ]
        if data.item_indexes is not None:
            if not data.item_indexes:
                raise HTTPException(status_code=400, detail="لم تُحدَّد عناصر للدفع")
            bad = [
                i
                for i in data.item_indexes
                if not isinstance(i, int) or i < 0 or i >= len(items_doc)
            ]
            if bad:
                raise HTTPException(status_code=400, detail="فهرس عنصر غير صالح")
            sel = sorted(set(data.item_indexes))
            if any(i not in unpaid_idx for i in sel):
                raise HTTPException(status_code=400, detail="بعض العناصر مدفوعة مسبقاً")
        else:
            sel = unpaid_idx
        if not sel:
            return _order_out(o)  # الفاتورة مسددة بالكامل — إعادة الدفع لا تغيّر شيئاً
        if o.get("status") == "pending_payment" and len(sel) < len(unpaid_idx):
            raise HTTPException(
                status_code=400, detail="الدفع المسبق يتطلب دفع كامل الفاتورة"
            )
        # p494: الدفع النقدي/بالبطاقة يُنشئ فاتورة بيع — تحقق أولاً من وجود المنتجات
        # حتى لا يُعلَّم الطلب مدفوعًا بلا بيع حقيقي (منتج محذوف = ثقب مالي صامت)
        if data.method != "debt":
            for i in sel:
                pid = items_doc[i].get("product_id")
                if pid and not await db.products.find_one({"id": pid}):
                    raise HTTPException(
                        status_code=400,
                        detail="منتج غير موجود في المخزون — راجع الطلب قبل الدفع",
                    )
        # p494: ادعاء الدفع ذرّيًا — دفع واحد فقط يمر حتى تحت التزامن
        _claimed = await _orders().find_one_and_update(
            {"id": order_id, "_paying": {"$ne": True}},
            {"$set": {"_paying": True}},
        )
        if not _claimed:
            raise HTTPException(
                status_code=409, detail="دفع آخر قيد التنفيذ — أعد المحاولة"
            )
        try:
            # p366: الخصم يُوزَّع تناسبياً على الدفعات، والدفعة الأخيرة تسدد الباقي بالضبط ليطابق final_total
            total_all = round(
                sum(
                    float(i.get("quantity") or 0) * float(i.get("unit_price") or 0)
                    for i in items_doc
                ),
                2,
            )
            disc = float((o.get("discount") or {}).get("amount") or 0)
            final_total = round(max(0.0, total_all - disc), 2)
            payments = list(o.get("payments") or [])
            paid_so_far = round(sum(float(p.get("amount") or 0) for p in payments), 2)
            sub = round(
                sum(
                    float(items_doc[i].get("quantity") or 0)
                    * float(items_doc[i].get("unit_price") or 0)
                    for i in sel
                ),
                2,
            )
            last_part = len(sel) == len(unpaid_idx)
            ratio = (final_total / total_all) if total_all > 0 else 1.0
            part = max(
                0.0,
                round(final_total - paid_so_far, 2) if last_part else round(sub * ratio, 2),
            )
            part_disc = round(max(0.0, sub - part), 2)
            # p643: حساب الباقي المُرجَع للزبون — المستلم نقدًا يجب أن يغطي الدفعة
            received = None
            change = None
            if data.received is not None:
                if data.method != "cash":
                    raise HTTPException(
                        status_code=400,
                        detail="المبلغ المستلم يُقبل مع الدفع النقدي فقط",
                    )
                received = round(float(data.received), 2)
                if received < 0 or received > 1e9 or received != received:  # noqa: PLR0124 — NaN wall
                    raise HTTPException(status_code=400, detail="مبلغ مستلم غير صالح")
                if received + 1e-9 < part:
                    raise HTTPException(
                        status_code=400,
                        detail=f"المبلغ المستلم أقل من المطلوب — الناقص {round(part - received, 2)} دج",
                    )
                change = round(received - part, 2)
            who = user.get("username") or user.get("email")
            set_fields = {"updated_at": _now(), "paid_at": _now(), "paid_by": who}
            for i in sel:
                set_fields[f"items.{i}.paid"] = True
            if last_part:
                set_fields["payment_status"] = "paid"
                set_fields["payment_method"] = data.method
            else:
                set_fields["payment_status"] = "partial"  # p366
            if o.get("status") == "pending_payment":
                set_fields["status"] = (
                    "pending"  # p336: المسبق يدخل المطبخ بعد اكتمال الدفع
                )
            payment_rec = {
                "method": data.method,
                "amount": part,
                "item_indexes": sel,
                "paid_by": who,
                "paid_at": _now(),
            }
            if received is not None:  # p643: يُسجَّل في السجلات والمبيعات
                payment_rec["received"] = received
                payment_rec["change_returned"] = change
            sale_id = None
            # p362: الدفع النقدي/بالبطاقة يُنشئ فاتورة بيع حقيقية لكل دفعة (مخزون + صندوق + محاسبة)
            # — الآجل debt يبقى بلا قيد (يحتاج حساب زبون)
            if data.method != "debt" and part > 0:
                try:
                    from models.schemas import SaleCreate
                    from services.application.sales_service import create_sale_op
                    from services import pos_loyalty as _pl

                    phone = _clean_phone(
                        data.customer_phone or o.get("customer_phone") or ""
                    )
                    cust = await _pl._resolve_customer(db, phone=phone) if phone else None
                    sitems = [
                        {
                            "product_id": items_doc[i].get("product_id"),
                            "product_name": items_doc[i].get("product_name") or "",
                            "quantity": float(items_doc[i].get("quantity") or 0),
                            "unit_price": float(items_doc[i].get("unit_price") or 0),
                            "total": round(
                                float(items_doc[i].get("quantity") or 0)
                                * float(items_doc[i].get("unit_price") or 0),
                                2,
                            ),
                            "note": items_doc[i].get("note") or "",
                            "modifiers": items_doc[i].get("modifiers"),
                            # p621: «بدون» تنتقل للبيع كي لا يُخصم المكوّن المحذوف من المخزون
                            "removed_ingredients": items_doc[i].get("removed_ingredients"),
                        }
                        for i in sel
                    ]
                    if sitems:
                        s = SaleCreate(
                            customer_id=(cust or {}).get("id"),
                            items=sitems,
                            subtotal=sub,
                            discount=part_disc,
                            total=part,
                            paid_amount=part,
                            payment_method="cash" if data.method == "cash" else "bank",
                            payment_type="cash",
                            notes=f"طلب مطعم {o.get('code', '')} ({o.get('table_name') or 'سفري'}) — دفعة {len(payments) + 1}",
                        )
                        sale = await create_sale_op(db, s, user)
                        sale_id = sale["id"]
                        payment_rec["sale_id"] = sale_id
                        payment_rec["invoice_number"] = sale.get("invoice_number")
                        if received is not None:  # p643: توثيق المستلم/الباقي على الفاتورة نفسها
                            await db.sales.update_one(
                                {"id": sale_id},
                                {"$set": {"cash_received": received,
                                          "change_returned": change}},
                            )
                        if sale.get("loyalty_earned"):
                            payment_rec["loyalty_earned"] = sale["loyalty_earned"]
                except HTTPException:
                    raise
                except Exception as e:
                    # p494: فشل إنشاء البيع يُفشِل الدفع — لا «مدفوع» بلا قيد مالي
                    logger.error(f"Restaurant pay: sale creation failed: {e}")
                    raise HTTPException(
                        status_code=500,
                        detail="فشل إنشاء فاتورة البيع للدفعة — لم يُسجَّل الدفع",
                    )
            if sale_id and not o.get("sale_id"):
                set_fields["sale_id"] = (
                    sale_id  # توافق p362: أول فاتورة تبقى في الحقل المفرد
                )
            upd = {"$set": set_fields, "$push": {"payments": payment_rec}}
            if sale_id:
                upd["$push"]["sale_ids"] = sale_id
            await _orders().update_one({"id": order_id}, upd)
            updated = await _orders().find_one({"id": order_id})
            await _publish("kitchen_order.updated", updated, user)
            # p640: وصل الزبون على طابعة الكاشير (role=receipt) — fire-and-forget
            # p642: يُتخطى إن أُرسل receipt=False (دفع دون طباعة)
            if sale_id and data.receipt:
                try:
                    from services.escpos import enqueue_receipt_tickets

                    asyncio.create_task(
                        enqueue_receipt_tickets(db, updated, payment_rec, sale)
                    )
                except Exception:  # noqa: BLE001
                    pass
            out = _order_out(updated)
            out["payment"] = payment_rec
            if sale_id:
                out["sale_id"] = sale_id
                out["invoice_number"] = payment_rec.get("invoice_number")
                if payment_rec.get("loyalty_earned"):
                    out["loyalty_earned"] = payment_rec["loyalty_earned"]
            # p356: كسب نقاط الولاء عند الدفع الفعلي — فقط إن لم تُنشأ فاتورة (الفاتورة تكسب بنفسها)
            if data.method != "debt" and not sale_id and part > 0:
                from services import pos_loyalty

                earned = await pos_loyalty.earn_points(
                    db,
                    amount=part,
                    ref_id=f"{order_id}#{len(payments) + 1}",
                    ref_label=f"طلب مطعم {o.get('code', '')}",
                    user_name=user.get("username") or user.get("email", ""),
                    phone=data.customer_phone or o.get("customer_phone") or "",
                )
                if earned:
                    out["loyalty_earned"] = earned["points"]
            return out
        finally:
            await _orders().update_one(
                {"id": order_id}, {"$unset": {"_paying": ""}}
            )

    @router.post("/tables/{table_id}/checkout")
    async def checkout_table(
        table_id: str, data: CheckoutBody, user: dict = Depends(get_current_user)
    ):
        """Called after the POS sale completes: link the sale and free the table."""
        t = await _tables().find_one({"id": table_id})
        if not t:
            raise HTTPException(status_code=404, detail="الطاولة غير موجودة")
        # p494: إن أُرسل sale_id فيجب أن يكون فاتورة حقيقية — لا علامة مدفوع بلا بيع
        sale_ok = False
        if data.sale_id:
            sale_ok = bool(await db.sales.find_one({"id": data.sale_id}))
            if not sale_ok:
                raise HTTPException(status_code=404, detail="فاتورة البيع غير موجودة")
        active_id = t.get("active_order_id")
        if active_id:
            active_o = await _orders().find_one({"id": active_id}) or {}
            # p671: never turn an unpaid table order into an unbillable `served` ghost
            if active_o and not sale_ok and _pos_order_remaining(active_o) > 0.01:
                raise HTTPException(
                    status_code=400,
                    detail="لا يمكن تحرير الطاولة قبل تحصيل الفاتورة كاملة — ادفع أولًا أو ألغِ الطلب",
                )
            _set = {
                "status": "served",
                "updated_at": _now(),
            }
            if data.sale_id:
                _set["sale_id"] = data.sale_id
            # لا نعلّم مدفوعًا إلا بفاتورة مُتحقَّق منها أو طلب مدفوع أصلًا
            if sale_ok or active_o.get("payment_status") == "paid":
                _set["payment_status"] = "paid"
                _set["paid_at"] = _now()
            await _orders().update_one({"id": active_id}, {"$set": _set})  # p336
        await _tables().update_one(
            {"id": table_id},
            {
                "$set": {
                    "status": "free",
                    "active_order_id": None,
                    "qr_token": secrets.token_hex(5),
                }
            },
        )  # p323
        return {"ok": True}

    @router.post("/tables/{table_id}/rotate-qr")
    async def rotate_table_qr(table_id: str, admin: dict = Depends(get_tenant_admin)):
        """p323: تجديد رابط QR للطاولة يدوياً — يقتل الرابط السابق فوراً"""
        t = await _tables().find_one({"id": table_id})
        if not t:
            raise HTTPException(status_code=404, detail="الطاولة غير موجودة")
        tok = secrets.token_hex(5)
        await _tables().update_one({"id": table_id}, {"$set": {"qr_token": tok}})
        return {"ok": True, "qr_token": tok}

    # ---------- p316: Delivery orders (طلبات التوصيل) ----------
    _DLV_STATUSES = ("pending", "ready", "out_for_delivery", "delivered", "cancelled")

    @router.get("/delivery-orders")
    async def list_delivery_orders(
        status: Optional[str] = None,
        days: int = 30,
        user: dict = Depends(get_current_user),
    ):
        q = {}
        if status:
            q["status"] = status
        if days and days > 0:
            since = _now() - timedelta(days=min(days, 365))
            q["created_at"] = {"$gte": since}
        cursor = _delivery().find(q).sort("created_at", -1).limit(300)
        return [_delivery_out(o) async for o in cursor]

    @router.get("/delivery-orders-summary")
    async def delivery_summary(days: int = 30, user: dict = Depends(get_current_user)):
        since = _now() - timedelta(days=min(max(days, 1), 365))
        by_status = {}
        revenue = 0.0
        fees = 0.0
        async for o in _delivery().find({"created_at": {"$gte": since}}):
            by_status[o.get("status")] = by_status.get(o.get("status"), 0) + 1
            if o.get("status") == "delivered":
                revenue += float(o.get("total") or 0)
                fees += float(o.get("delivery_fee") or 0)
        return {
            "days": days,
            "by_status": by_status,
            "delivered_revenue": round(revenue, 2),
            "delivered_fees": round(fees, 2),
        }

    # ---------- p470: سجل التوصيلات الفاشلة/الملغاة CSV (تفصيلي بالأسباب — BOM لـ Excel) ----------
    @router.get("/failed-deliveries.csv")
    async def failed_deliveries_csv(
        days: int = 30, user: dict = Depends(get_current_user)
    ):
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        cur = (
            _delivery()
            .find({"created_at": {"$gte": since}, "status": "cancelled"})
            .sort("created_at", -1)
            .limit(300)
        )
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        def _d(ca):
            if ca is None:
                return "—"
            if getattr(ca, "tzinfo", None) is None:
                ca = ca.replace(tzinfo=timezone.utc)
            return ca.astimezone(timezone(timedelta(hours=1))).strftime(
                "%Y-%m-%d %H:%M"
            )

        lines = ["الرمز,الزبون,الهاتف,السائق,سبب الإلغاء,القيمة,التاريخ"]
        n = 0
        tot = 0.0
        async for o in cur:
            n += 1
            tot += float(o.get("total") or 0)
            lines.append(
                ",".join(
                    [
                        _cell(o.get("code") or o.get("id")),
                        _cell(o.get("customer_name") or "—"),
                        _cell(o.get("customer_phone") or "—"),
                        _cell((o.get("driver_name") or "").strip() or "بدون سائق"),
                        _cell((o.get("cancel_reason") or "").strip() or "بدون سبب"),
                        _cell(round(float(o.get("total") or 0), 2)),
                        _cell(_d(o.get("created_at"))),
                    ]
                )
            )
        lines.append(
            ",".join(
                [_cell("المجموع ←"), _cell(n), "", "", "", _cell(round(tot, 2)), ""]
            )
        )
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "failed-deliveries-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p468: زمن التوصيل لكل سائق CSV (متوسط/أقصر/أطول بالدقائق — BOM لـ Excel) ----------
    @router.get("/delivery-time.csv")
    async def delivery_time_csv(days: int = 30, user: dict = Depends(get_current_user)):
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        pipeline = [
            {
                "$match": {
                    "created_at": {"$gte": since},
                    "status": "delivered",
                    "delivered_at": {"$ne": None},
                }
            },
            {
                "$addFields": {
                    "mins": {
                        "$divide": [
                            {"$subtract": ["$delivered_at", "$created_at"]},
                            60000,
                        ]
                    }
                }
            },
            {
                "$group": {
                    "_id": {"$ifNull": ["$driver_name", "غير مُسنَد"]},
                    "n": {"$sum": 1},
                    "avg": {"$avg": "$mins"},
                    "mn": {"$min": "$mins"},
                    "mx": {"$max": "$mins"},
                }
            },
            {"$sort": {"n": -1, "_id": 1}},
        ]
        rows = await _delivery().aggregate(pipeline).to_list(200)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["السائق,التوصيلات,متوسط الزمن (د),أقصر (د),أطول (د)"]
        tn = 0
        tot_avg_num = 0.0
        for r in rows:
            n = int(r.get("n") or 0)
            tn += n
            tot_avg_num += float(r.get("avg") or 0) * n
            lines.append(
                ",".join(
                    [
                        _cell(r.get("_id")),
                        _cell(n),
                        _cell(round(float(r.get("avg") or 0), 1)),
                        _cell(round(float(r.get("mn") or 0), 1)),
                        _cell(round(float(r.get("mx") or 0), 1)),
                    ]
                )
            )
        tot_avg = round(tot_avg_num / tn, 1) if tn else 0
        lines.append(",".join([_cell("المجموع ←"), _cell(tn), _cell(tot_avg), "", ""]))
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "delivery-time-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p446: أفضل زبائن التوصيل CSV (BOM لـ Excel) ----------
    @router.get("/delivery-customers.csv")
    async def delivery_customers_csv(
        days: int = 90, user: dict = Depends(get_current_user)
    ):
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        pipeline = [
            {"$match": {"created_at": {"$gte": since}, "status": {"$ne": "cancelled"}}},
            {
                "$group": {
                    "_id": {
                        "phone": {"$ifNull": ["$customer_phone", ""]},
                        "name": {"$ifNull": ["$customer_name", ""]},
                    },
                    "orders": {"$sum": 1},
                    "delivered": {
                        "$sum": {"$cond": [{"$eq": ["$status", "delivered"]}, 1, 0]}
                    },
                    "spent": {
                        "$sum": {
                            "$cond": [
                                {"$eq": ["$status", "delivered"]},
                                {"$ifNull": ["$total", 0]},
                                0,
                            ]
                        }
                    },
                    "fees": {
                        "$sum": {
                            "$cond": [
                                {"$eq": ["$status", "delivered"]},
                                {"$ifNull": ["$delivery_fee", 0]},
                                0,
                            ]
                        }
                    },
                }
            },
            {"$sort": {"orders": -1}},
            {"$limit": 100},
        ]
        rows = await _delivery().aggregate(pipeline).to_list(100)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["الزبون,الهاتف,الطلبات,المُسلَّمة,إجمالي المنفق,رسوم التوصيل"]
        for r in rows:
            lines.append(
                ",".join(
                    [
                        _cell((r["_id"] or {}).get("name")),
                        _cell((r["_id"] or {}).get("phone")),
                        _cell(r["orders"]),
                        _cell(r["delivered"]),
                        _cell(round(float(r["spent"]), 2)),
                        _cell(round(float(r["fees"]), 2)),
                    ]
                )
            )
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "delivery-customers-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p469: مقارنة السائقين الأسبوعية (آخر 7 أيام مقابل 7 قبلها — مساعد مشترك) ----------
    async def _drivers_weekly_rows():
        now = _now()
        cur_since = now - timedelta(days=7)
        prev_since = now - timedelta(days=14)
        agg = {}
        async for o in _delivery().find({"created_at": {"$gte": prev_since}}):
            if o.get("status") != "delivered":
                continue
            drv = (o.get("driver_name") or "").strip() or "بدون سائق"
            a = agg.setdefault(drv, {"cd": 0, "cr": 0.0, "pd": 0, "pr": 0.0})
            ca = o.get("created_at")
            if ca is not None and getattr(ca, "tzinfo", None) is None:
                ca = ca.replace(tzinfo=timezone.utc)
            amt = float(o.get("total") or 0)
            if ca is not None and ca >= cur_since:
                a["cd"] += 1
                a["cr"] += amt
            else:
                a["pd"] += 1
                a["pr"] += amt
        rows = [
            (d, a["cd"], round(a["cr"], 2), a["pd"], round(a["pr"], 2))
            for d, a in agg.items()
        ]
        rows.sort(key=lambda r: (-r[1], r[0]))
        return rows

    # ---------- p469: مقارنة السائقين الأسبوعية PDF ----------
    @router.get("/drivers-weekly.pdf")
    async def drivers_weekly_pdf(user: dict = Depends(get_current_user)):
        rows = await _drivers_weekly_rows()
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": user.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 24:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _dash():
            _need()
            c.setDash(1, 2)
            c.line(MARGIN, y[0], W - MARGIN, y[0])
            c.setDash()
            y[0] -= 8

        def _row(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(txt))
            y[0] -= size + 6

        _center(store or "—", 13)
        _center("مقارنة السائقين الأسبوعية", 15)
        _center("آخر 7 أيام مقابل 7 أيام قبلها (المُسلَّمة فقط)", 10)
        _dash()
        _row("السائق — مسلَّمة الأسبوع (إيراده) | مسلَّمة السابق (إيراده)", 10)
        _dash()
        tcd = tcr = tpd = tpr = 0
        for drv, cd, cr, pd_, pr in rows:
            tcd += cd
            tcr += cr
            tpd += pd_
            tpr += pr
            _row(
                drv
                + " — "
                + str(cd)
                + " ("
                + str(cr)
                + ") | "
                + str(pd_)
                + " ("
                + str(pr)
                + ")"
            )
        _dash()
        _row(
            "المجموع — "
            + str(tcd)
            + " ("
            + str(round(tcr, 2))
            + ") | "
            + str(tpd)
            + " ("
            + str(round(tpr, 2))
            + ")",
            11,
        )
        c.showPage()
        c.save()
        buf.seek(0)
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={
                "Content-Disposition": 'attachment; filename="drivers-weekly.pdf"'
            },
        )

    # ---------- p442: مساعد تجميع إحصائيات السائقين (مشترك بين CSV وPDF — صفر ازدواجية) ----------
    async def _driver_stats_rows(days: int):
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        agg = {}
        async for o in _delivery().find({"created_at": {"$gte": since}}):
            drv = (o.get("driver_name") or "").strip() or "بدون سائق"
            a = agg.setdefault(
                drv,
                {
                    "total": 0,
                    "delivered": 0,
                    "cancelled": 0,
                    "revenue": 0.0,
                    "fees": 0.0,
                },
            )
            a["total"] += 1
            if o.get("status") == "delivered":
                a["delivered"] += 1
                a["revenue"] += float(o.get("total") or 0)
                a["fees"] += float(o.get("delivery_fee") or 0)
            elif o.get("status") == "cancelled":
                a["cancelled"] += 1
        rows = [
            (
                drv,
                a["total"],
                a["delivered"],
                a["cancelled"],
                round(a["revenue"], 2),
                round(a["fees"], 2),
            )
            for drv, a in agg.items()
        ]
        rows.sort(key=lambda r: -r[2])
        return days, rows

    # ---------- p430: إحصائيات سائقي التوصيل CSV (BOM لـ Excel) ----------
    @router.get("/delivery-drivers.csv")
    async def delivery_drivers_csv(
        days: int = 30, user: dict = Depends(get_current_user)
    ):
        days, rows = await _driver_stats_rows(days)  # p442: التجميع مشترك مع PDF
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["السائق,الطلبات,المُسلَّمة,الملغاة,إيراد المُسلَّمة,رسوم التوصيل"]
        for drv, tot, dlv, cxl, rev, fee in rows:
            lines.append(
                ",".join(
                    [
                        _cell(drv),
                        _cell(tot),
                        _cell(dlv),
                        _cell(cxl),
                        _cell(rev),
                        _cell(fee),
                    ]
                )
            )
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "delivery-drivers-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p442: إحصائيات سائقي التوصيل PDF (نفس بيانات CSV عبر _driver_stats_rows) ----------
    @router.get("/delivery-drivers.pdf")
    async def delivery_drivers_pdf(
        days: int = 30, user: dict = Depends(get_current_user)
    ):
        days, rows = await _driver_stats_rows(days)
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": user.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 24:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _row(label, value, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(label))
            c.drawString(MARGIN, y[0], str(value))
            y[0] -= size + 5

        def _dash():
            _need()
            c.setDash(1, 2)
            c.line(MARGIN, y[0], W - MARGIN, y[0])
            c.setDash()
            y[0] -= 10

        if store:
            _center(store, 13)
        _center("إحصائيات سائقي التوصيل", 12)
        _center("آخر " + str(days) + " يومًا", 9)
        y[0] -= 4
        _row("عدد السائقين", len(rows))
        _row("إجمالي الطلبات", sum(r[1] for r in rows))
        _row("إجمالي المُسلَّمة", sum(r[2] for r in rows))
        _dash()
        if rows:
            _center("السائق — الطلبات / المُسلَّمة / الملغاة — الإيراد — الرسوم", 10)
            for drv, tot, dlv, cxl, rev, fee in rows:
                _row(
                    drv,
                    str(tot)
                    + " / "
                    + str(dlv)
                    + " / "
                    + str(cxl)
                    + " — "
                    + str(rev)
                    + " دج — "
                    + str(fee)
                    + " دج",
                )
        else:
            _center("لا بيانات في الفترة", 10)
        c.showPage()
        c.save()
        buf.seek(0)
        fname = "delivery-drivers-" + str(days) + "d.pdf"
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p421: ملخص التوصيل PDF (نفس بيانات البطاقات — صفر ازدواجية) ----------
    @router.get("/delivery-summary.pdf")
    async def delivery_summary_pdf(
        days: int = 30, user: dict = Depends(get_current_user)
    ):
        d = await delivery_summary(days, user)
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": user.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 24:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _row(label, value, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(label))
            c.drawString(MARGIN, y[0], str(value))
            y[0] -= size + 5

        def _dash():
            _need()
            c.setDash(1, 2)
            c.line(MARGIN, y[0], W - MARGIN, y[0])
            c.setDash()
            y[0] -= 10

        bs = d.get("by_status") or {}
        active = (
            int(bs.get("pending") or 0)
            + int(bs.get("ready") or 0)
            + int(bs.get("out_for_delivery") or 0)
        )
        if store:
            _center(store, 13)
        _center("ملخص طلبات التوصيل", 12)
        _center("آخر " + str(d.get("days") or 0) + " يومًا", 9)
        y[0] -= 4
        _row("نشطة الآن", active)
        _row("مُسلَّمة", bs.get("delivered") or 0)
        _row("ملغاة", bs.get("cancelled") or 0)
        _row("إيراد التوصيل (المسلَّمة)", d.get("delivered_revenue"))
        _row("رسوم التوصيل", d.get("delivered_fees"))
        _dash()
        _center("تفصيل الحالات", 11)
        slbl = {
            "pending": "قيد التحضير",
            "ready": "جاهز",
            "out_for_delivery": "في الطريق",
            "delivered": "سُلّم",
            "cancelled": "ملغى",
        }
        for k in ("pending", "ready", "out_for_delivery", "delivered", "cancelled"):
            _row(slbl[k], bs.get(k) or 0)
        c.showPage()
        c.save()
        buf.seek(0)
        fname = "delivery-summary-" + str(d.get("days") or 0) + "d.pdf"
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p413: تصدير طلبات التوصيل CSV تفصيليًا (BOM لـ Excel) ----------
    @router.get("/delivery-orders.csv")
    async def delivery_orders_csv(
        status: Optional[str] = None,
        days: int = 30,
        user: dict = Depends(get_current_user),
    ):
        rows = await list_delivery_orders(status, days, user)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        dz = timezone(timedelta(hours=1))
        lbl = {
            "pending": "قيد التحضير",
            "ready": "جاهز",
            "out_for_delivery": "في الطريق",
            "delivered": "سُلّم",
            "cancelled": "ملغى",
        }
        lines = []
        lines.append(
            "الرمز,الزبون,الهاتف,العنوان,السائق,الحالة,المجموع الفرعي,رسوم التوصيل,الإجمالي,مُحصَّل,التاريخ"
        )
        for o in rows:
            when = o.get("created_at")
            try:
                when_s = (
                    when.astimezone(dz).strftime("%Y-%m-%d %H:%M")
                    if hasattr(when, "astimezone")
                    else str(when)
                )
            except Exception:
                when_s = str(when or "")
            lines.append(
                ",".join(
                    [
                        _cell(o.get("code")),
                        _cell(o.get("customer_name")),
                        _cell(o.get("customer_phone")),
                        _cell(o.get("address")),
                        _cell(o.get("driver_name")),
                        _cell(lbl.get(o.get("status"), o.get("status") or "")),
                        _cell(o.get("subtotal")),
                        _cell(o.get("delivery_fee")),
                        _cell(o.get("total")),
                        _cell("نعم" if o.get("payment_collected") else "لا"),
                        _cell(when_s),
                    ]
                )
            )
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "delivery-orders-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    @router.post("/delivery-orders")
    async def create_delivery_order(
        data: DeliveryOrderCreate, user: dict = Depends(get_current_user)
    ):
        if not data.items:
            raise HTTPException(status_code=400, detail="لا توجد عناصر في الطلب")
        if not (data.customer_name or "").strip():
            raise HTTPException(status_code=400, detail="اسم الزبون مطلوب")
        await _enforce_open_session(user)  # p637
        items = []
        subtotal = 0.0
        for it in data.items:
            if not (0 < float(it.quantity or 0) <= 100):
                raise HTTPException(status_code=400, detail="كمية غير صالحة")
            d = it.model_dump()
            mod_extra = sum(
                float(m.get("price_delta") or 0) for m in (d.get("modifiers") or [])
            )
            d["unit_price"] = round(float(d.get("unit_price") or 0) + mod_extra, 2)
            subtotal += d["unit_price"] * float(it.quantity)
            items.append(d)
        fee = max(0.0, float(data.delivery_fee or 0))
        # طلب مطبخ مرافق حتى يظهر في شاشة KDS — بلا طاولة
        kdoc = {
            "id": f"kch_{uuid.uuid4().hex[:12]}",
            "code": await _order_code(),
            "table_id": None,
            "table_name": f"توصيل — {data.customer_name.strip()}",
            "items": items,
            "notes": data.notes,
            "customer_phone": _clean_phone(data.customer_phone),
            "status": "pending",
            "sale_id": None,
            "source": "delivery",
            "created_by": user.get("username") or user.get("email"),
            "created_at": _now(),
            "updated_at": _now(),
        }
        await _orders().insert_one(kdoc)
        await _publish("kitchen_order.created", kdoc, user)
        if data.print_ticket:  # p642: طبع اختياري عند التأكيد
            try:  # p624: طلبات التوصيل تُطبع على طابعة المطبخ مثل بقية الطلبات
                from services.escpos import maybe_auto_fire_kitchen_ticket

                asyncio.create_task(maybe_auto_fire_kitchen_ticket(db, kdoc))
            except Exception:
                pass
        doc = {
            "id": f"dlv_{uuid.uuid4().hex[:12]}",
            "code": await _delivery_code(),
            "customer_name": data.customer_name.strip(),
            "customer_phone": _clean_phone(data.customer_phone),
            "address": (data.address or "").strip() or None,
            "items": items,
            "subtotal": round(subtotal, 2),
            "delivery_fee": round(fee, 2),
            "total": round(subtotal + fee, 2),
            "driver_name": (data.driver_name or "").strip() or None,
            "notes": data.notes,
            "status": "pending",
            "kitchen_order_id": kdoc["id"],
            "kitchen_code": kdoc["code"],
            "sale_id": None,
            "payment_collected": False,
            "created_by": user.get("username") or user.get("email"),
            "created_at": _now(),
            "updated_at": _now(),
            "delivered_at": None,
        }
        await _delivery().insert_one(doc)
        await _publish("delivery_order.created", doc, user)
        return _delivery_out(doc)

    # ---------- p445: حذف طلب التوصيل الملغى نهائيًا ----------
    @router.delete("/delivery-orders/{order_id}")
    async def delete_delivery_order(
        order_id: str, user: dict = Depends(get_current_user)
    ):
        o = await _delivery().find_one({"id": order_id})
        if not o:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        if o.get("status") != "cancelled":
            raise HTTPException(status_code=400, detail="ألغِ الطلب أولًا قبل حذفه")
        if o.get("kitchen_order_id"):
            await _orders().delete_one(
                {"id": o["kitchen_order_id"], "status": "cancelled"}
            )
        await _delivery().delete_one({"id": order_id})
        await _publish("delivery_order.deleted", o, user)
        return {"deleted": True, "id": order_id}

    # ---------- p440: تعديل طلب التوصيل (قبل الانطلاق وقبل بدء المطبخ) ----------
    @router.put("/delivery-orders/{order_id}")
    async def update_delivery_order(
        order_id: str, data: DeliveryOrderCreate, user: dict = Depends(get_current_user)
    ):
        o = await _delivery().find_one({"id": order_id})
        if not o:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        if o.get("status") not in ("pending", "ready"):
            raise HTTPException(
                status_code=400, detail="لا يمكن تعديل الطلب بعد الانطلاق"
            )
        if not (data.customer_name or "").strip():
            raise HTTPException(status_code=400, detail="اسم الزبون مطلوب")
        if not data.items:
            raise HTTPException(status_code=400, detail="لا توجد عناصر في الطلب")
        kdoc = None
        if o.get("kitchen_order_id"):
            kdoc = await _orders().find_one({"id": o["kitchen_order_id"]})
            if kdoc and kdoc.get("status") != "pending":
                raise HTTPException(
                    status_code=400, detail="بدأ المطبخ التحضير — لا يمكن التعديل"
                )
        items = []
        subtotal = 0.0
        for it in data.items:
            if not (0 < float(it.quantity or 0) <= 100):
                raise HTTPException(status_code=400, detail="كمية غير صالحة")
            d = it.model_dump()
            mod_extra = sum(
                float(m.get("price_delta") or 0) for m in (d.get("modifiers") or [])
            )
            d["unit_price"] = round(float(d.get("unit_price") or 0) + mod_extra, 2)
            subtotal += d["unit_price"] * float(it.quantity)
            items.append(d)
        fee = max(0.0, float(data.delivery_fee or 0))
        upd = {
            "customer_name": data.customer_name.strip(),
            "customer_phone": _clean_phone(data.customer_phone),
            "address": (data.address or "").strip() or None,
            "items": items,
            "subtotal": round(subtotal, 2),
            "delivery_fee": round(fee, 2),
            "total": round(subtotal + fee, 2),
            "driver_name": (data.driver_name or "").strip() or None,
            "notes": data.notes,
            "updated_at": _now(),
        }
        await _delivery().update_one({"id": order_id}, {"$set": upd})
        if kdoc:
            await _orders().update_one(
                {"id": kdoc["id"]},
                {
                    "$set": {
                        "items": items,
                        "notes": data.notes,
                        "customer_phone": upd["customer_phone"],
                        "table_name": "توصيل — " + upd["customer_name"],
                        "updated_at": _now(),
                    }
                },
            )
        updated = await _delivery().find_one({"id": order_id})
        await _publish("delivery_order.updated", updated, user)
        return _delivery_out(updated)

    @router.put("/delivery-orders/{order_id}/status")
    async def update_delivery_status(
        order_id: str,
        data: DeliveryStatusUpdate,
        user: dict = Depends(get_current_user),
    ):
        if data.status not in _DLV_STATUSES:
            raise HTTPException(status_code=400, detail="حالة غير صالحة")
        o = await _delivery().find_one({"id": order_id})
        if not o:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        if o.get("status") in ("delivered", "cancelled"):
            raise HTTPException(status_code=400, detail="الطلب مُنهى")
        driver = (data.driver_name or "").strip() or o.get("driver_name")
        if data.status == "out_for_delivery" and not driver:
            raise HTTPException(status_code=400, detail="عيّن السائق قبل الانطلاق")
        upd = {"status": data.status, "updated_at": _now()}
        if driver:
            upd["driver_name"] = driver
        if data.status == "delivered":
            upd["delivered_at"] = _now()
        if data.status == "cancelled":
            upd["cancel_reason"] = (data.reason or "").strip() or None
            # ألغِ طلب المطبخ المرافق إن لم يُقدَّم بعد
            await _orders().update_one(
                {
                    "id": o.get("kitchen_order_id"),
                    "status": {"$in": ["pending", "preparing"]},
                },
                {"$set": {"status": "cancelled", "updated_at": _now()}},
            )
        await _delivery().update_one({"id": order_id}, {"$set": upd})
        updated = await _delivery().find_one({"id": order_id})
        await _publish("delivery_order.updated", updated, user)
        return _delivery_out(updated)

    @router.post("/delivery-orders/{order_id}/collect")
    async def collect_delivery_order(
        order_id: str, data: DeliveryCollect, user: dict = Depends(get_current_user)
    ):
        """بعد تسجيل البيع في POS: ربط الفاتورة وإنهاء الطلب (مثل checkout الطاولة)."""
        from pymongo import ReturnDocument

        o = await _delivery().find_one({"id": order_id})
        if not o:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        if o.get("status") in ("delivered", "cancelled"):
            # p494: منتهٍ — لا تحصيل ثانٍ ولا تحصيل لملغى
            raise HTTPException(status_code=400, detail="الطلب مُنهى — لا يمكن تحصيله")
        # p494: الفاتورة يجب أن توجد فعلاً — التحصيل بفاتورة شبح كان يعلّم الطلب مدفوعًا
        sale = await db.sales.find_one({"id": data.sale_id}, {"_id": 0, "id": 1})
        if not sale:
            raise HTTPException(status_code=404, detail="فاتورة البيع غير موجودة")
        # p494: ادعاء ذرّي — تحصيلان متزامنان يفوز بواحد منهما فقط
        claimed = await _delivery().find_one_and_update(
            {
                "id": order_id,
                "status": {"$nin": ["delivered", "cancelled"]},
                "payment_collected": {"$ne": True},
            },
            {
                "$set": {
                    "sale_id": data.sale_id,
                    "payment_collected": True,
                    "status": "delivered",
                    "delivered_at": _now(),
                    "updated_at": _now(),
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if not claimed:
            raise HTTPException(
                status_code=409, detail="تحصيل آخر قيد التنفيذ أو تم — أعد المحاولة"
            )
        if o.get("kitchen_order_id"):
            await _orders().update_one(
                {"id": o["kitchen_order_id"]},
                {
                    "$set": {
                        "status": "served",
                        "sale_id": data.sale_id,
                        "payment_status": "paid",
                        "paid_at": _now(),
                        "updated_at": _now(),
                    }
                },  # p336
            )
        await _publish("delivery_order.updated", claimed, user)
        return _delivery_out(claimed)

    # ---------- p335: حسابات الجيران (B2B) — طلبات المؤسسات المجاورة ----------
    def _neighbors():
        return db.neighbor_accounts

    def _neighbor_out(n):
        n = dict(n)
        n.pop("_id", None)
        return n

    def _nbr_price(n, pid, base):
        """السعر الخاص يتقدم، ثم نسبة الخصم العامة، ثم سعر التجزئة"""
        sp = (n.get("prices") or {}).get(pid)
        if sp is not None:
            try:
                return float(sp)
            except (TypeError, ValueError):
                pass
        disc = float(n.get("discount_pct") or 0)
        if disc > 0:
            return round(base * (1 - disc / 100), 2)
        return base

    @router.get("/neighbors")
    async def list_neighbors(admin: dict = Depends(get_tenant_admin)):
        rows = await _neighbors().find({}).sort("created_at", 1).to_list(200)
        return [_neighbor_out(n) for n in rows]

    # ---------- p416: تصدير قائمة الجيران CSV (BOM لـ Excel) ----------
    @router.get("/neighbors.csv")
    async def neighbors_csv(admin: dict = Depends(get_tenant_admin)):
        rows = await _neighbors().find({}).sort("created_at", 1).to_list(200)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        plabel = {"debt": "آجل", "cash": "كاش"}
        lines = ["الاسم,المدير,الهاتف,نمط الحساب,نسبة الخصم %,الرصيد,ملاحظات"]
        for n in rows:
            lines.append(
                ",".join(
                    [
                        _cell(n.get("name")),
                        _cell(n.get("manager_name")),
                        _cell(n.get("phone")),
                        _cell(plabel.get(n.get("payment"), n.get("payment") or "")),
                        _cell(n.get("discount_pct")),
                        _cell(n.get("balance", 0)),
                        _cell(n.get("notes")),
                    ]
                )
            )
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="neighbors.csv"'},
        )

    # ---------- p449: سجل تسديدات الجيران CSV (BOM لـ Excel) ----------
    @router.get("/neighbor-settlements.csv")
    async def neighbor_settlements_csv(
        days: int = 90, admin: dict = Depends(get_tenant_admin)
    ):
        days = max(1, min(int(days), 365))
        since = _now() - timedelta(days=days)
        dz = timezone(timedelta(hours=1))
        nmap = {}
        async for n in _neighbors().find(
            {}, {"_id": 0, "id": 1, "name": 1, "phone": 1}
        ):
            nmap[n.get("id")] = n
        rows = (
            await db.neighbor_settlements.find({"created_at": {"$gte": since}})
            .sort("created_at", -1)
            .to_list(2000)
        )
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        lines = ["التاريخ,الجار,الهاتف,المبلغ,ملاحظة,المُدخِل"]
        total = 0.0
        for s in rows:
            ca = s.get("created_at")
            if ca and ca.tzinfo is None:
                ca = ca.replace(tzinfo=timezone.utc)
            dstr = ca.astimezone(dz).strftime("%Y-%m-%d %H:%M") if ca else ""
            n = nmap.get(s.get("neighbor_id")) or {}
            amt = round(float(s.get("amount") or 0), 2)
            total += amt
            lines.append(
                ",".join(
                    [
                        _cell(dstr),
                        _cell(n.get("name") or "—"),
                        _cell(n.get("phone") or ""),
                        _cell(amt),
                        _cell(s.get("notes") or ""),
                        _cell(s.get("created_by") or ""),
                    ]
                )
            )
        lines.append(",".join(["", "المجموع ←", "", _cell(round(total, 2)), "", ""]))
        body = "\ufeff" + "\r\n".join(lines) + "\r\n"
        fname = "neighbor-settlements-" + str(days) + "d.csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p432: تقرير أعمار ديون الجيران CSV (FIFO للتسديدات — BOM لـ Excel) ----------
    @router.get("/neighbors-aging.csv")
    async def neighbors_aging_csv(admin: dict = Depends(get_tenant_admin)):
        now = _now()
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        def _bucket(age_days):
            if age_days <= 7:
                return "b7"
            if age_days <= 30:
                return "b30"
            if age_days <= 90:
                return "b90"
            return "b91"

        lines = [
            "الجار,الهاتف,0-7 أيام,8-30 يوم,31-90 يوم,+90 يوم,الإجمالي غير المسدد,الرصيد الحالي"
        ]
        neighbors = await _neighbors().find({}).sort("created_at", 1).to_list(200)
        rows = []
        for n in neighbors:
            nid = n.get("id")
            orders = (
                await _orders()
                .find(
                    {
                        "neighbor_id": nid,
                        "status": {"$ne": "cancelled"},
                        "payment_status": "debt",
                    },
                    {"_id": 0, "items": 1, "created_at": 1},
                )
                .sort("created_at", 1)
                .to_list(2000)
            )
            settled = 0.0
            async for s in db.neighbor_settlements.find(
                {"neighbor_id": nid}, {"_id": 0, "amount": 1}
            ):
                settled += float(s.get("amount") or 0)
            if not orders and not settled and not n.get("balance"):
                continue
            b = {"b7": 0.0, "b30": 0.0, "b90": 0.0, "b91": 0.0}
            credit = settled
            unpaid_total = 0.0
            for o in orders:
                tot = round(
                    sum(
                        float(i.get("quantity") or 0) * float(i.get("unit_price") or 0)
                        for i in (o.get("items") or [])
                    ),
                    2,
                )
                if tot > 0 and credit >= tot:
                    credit -= tot
                    continue
                rem = tot - credit
                credit = 0.0
                ca = o.get("created_at")
                if ca and ca.tzinfo is None:
                    ca = ca.replace(tzinfo=timezone.utc)
                age = (now - ca).days if ca else 0
                b[_bucket(age)] += rem
                unpaid_total += rem
            rows.append((unpaid_total, n, b))
        for unpaid_total, n, b in sorted(rows, key=lambda r: -r[0]):
            lines.append(
                ",".join(
                    [
                        _cell(n.get("name")),
                        _cell(n.get("phone")),
                        _cell(round(b["b7"], 2)),
                        _cell(round(b["b30"], 2)),
                        _cell(round(b["b90"], 2)),
                        _cell(round(b["b91"], 2)),
                        _cell(round(unpaid_total, 2)),
                        _cell(round(float(n.get("balance") or 0), 2)),
                    ]
                )
            )
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="neighbors-aging.csv"'
            },
        )

    @router.post("/neighbors", status_code=201)
    async def create_neighbor(
        data: NeighborIn, admin: dict = Depends(get_tenant_admin)
    ):
        if not data.name.strip():
            raise HTTPException(status_code=400, detail="اسم الجار مطلوب")
        if data.payment not in ("debt", "cash"):
            raise HTTPException(
                status_code=400, detail="نمط الحساب غير صالح — debt أو cash"
            )
        # p494f: رفض الأسعار الخاصة السالبة/غير المنتهية — كانت تمرّ وتفسد
        # رصيد الجار عند الطلب (سعر وحدة سالب ⇒ دين بالسالب)
        import math as _math

        clean_prices = {}
        for k, v in (data.prices or {}).items():
            if v is None:
                continue
            fv = float(v)
            if not _math.isfinite(fv) or fv < 0:
                raise HTTPException(
                    status_code=400, detail="السعر الخاص يجب أن يكون صفراً أو موجباً"
                )
            clean_prices[str(k)] = fv
        doc = {
            "id": f"nbr_{uuid.uuid4().hex[:12]}",
            "token": "NBR-" + secrets.token_hex(10),
            "name": data.name.strip(),
            "manager_name": (data.manager_name or "").strip(),
            "phone": (data.phone or "").strip(),
            "payment": data.payment,
            "discount_pct": max(0.0, min(90.0, float(data.discount_pct or 0))),
            "prices": clean_prices,
            "balance": 0.0,
            "is_active": True,
            "notes": (data.notes or "").strip(),
            "created_at": _now(),
        }
        await _neighbors().insert_one(doc)
        return _neighbor_out(doc)

    @router.put("/neighbors/{nid}")
    async def update_neighbor(
        nid: str, data: NeighborUpdate, admin: dict = Depends(get_tenant_admin)
    ):
        n = await _neighbors().find_one({"id": nid})
        if not n:
            raise HTTPException(status_code=404, detail="الجار غير موجود")
        upd = {}
        for k in ("name", "manager_name", "phone", "notes"):
            v = getattr(data, k)
            if v is not None:
                # p494f: الاسم الفارغ كان يُكتب ويمسح اسم الجار (نمط P494-028)
                if k == "name" and not v.strip():
                    raise HTTPException(status_code=400, detail="اسم الجار مطلوب")
                upd[k] = v.strip()
        if data.payment is not None:
            if data.payment not in ("debt", "cash"):
                raise HTTPException(status_code=400, detail="نمط حساب غير صالح")
            upd["payment"] = data.payment
        if data.discount_pct is not None:
            upd["discount_pct"] = max(0.0, min(90.0, float(data.discount_pct)))
        if data.prices is not None:
            import math as _math

            clean_prices = {}
            for k2, v2 in data.prices.items():
                if v2 is None:
                    continue
                fv2 = float(v2)
                if not _math.isfinite(fv2) or fv2 < 0:
                    raise HTTPException(
                        status_code=400,
                        detail="السعر الخاص يجب أن يكون صفراً أو موجباً",
                    )
                clean_prices[str(k2)] = fv2
            upd["prices"] = clean_prices
        if data.is_active is not None:
            upd["is_active"] = bool(data.is_active)
        if upd:
            await _neighbors().update_one({"id": nid}, {"$set": upd})
        return _neighbor_out(await _neighbors().find_one({"id": nid}))

    @router.delete("/neighbors/{nid}")
    async def delete_neighbor(nid: str, admin: dict = Depends(get_tenant_admin)):
        # p494f: لا حذف لجار عليه رصيد — كان الحذف يبخّر الدين من الدفاتر
        n = await _neighbors().find_one({"id": nid})
        if not n:
            raise HTTPException(status_code=404, detail="الجار غير موجود")
        if abs(float(n.get("balance") or 0)) > 0.005:
            raise HTTPException(
                status_code=400, detail="لا يمكن حذف جار برصيد غير مصفّر — سوِّ الحساب أولاً"
            )
        res = await _neighbors().delete_one({"id": nid})
        if not res.deleted_count:
            raise HTTPException(status_code=404, detail="الجار غير موجود")
        return {"ok": True}

    @router.post("/neighbors/{nid}/settle")
    async def settle_neighbor(
        nid: str, data: NeighborSettle, admin: dict = Depends(get_tenant_admin)
    ):
        """تسديد (جزء من) دين الجار — كاش من مدير العمال"""
        if data.amount <= 0:
            raise HTTPException(status_code=400, detail="مبلغ غير صالح")
        n = await _neighbors().find_one({"id": nid})
        if not n:
            raise HTTPException(status_code=404, detail="الجار غير موجود")
        amount = float(data.amount)
        # p494f: خصم ذرّي مشروط بالرصيد — التجاوز والسباق كانا يقودان الرصيد
        # للسالب ([200,200] على رصيد 50 ⇒ −50 ودفعتان مسجلتان)
        dec = await _neighbors().update_one(
            {"id": nid, "balance": {"$gte": amount}},
            {"$inc": {"balance": -amount}},
        )
        if not dec.matched_count:
            raise HTTPException(
                status_code=400, detail="مبلغ التسديد يتجاوز رصيد الجار"
            )
        try:
            await db.neighbor_settlements.insert_one(
                {
                    "id": f"stl_{uuid.uuid4().hex[:12]}",
                    "neighbor_id": nid,
                    "amount": amount,
                    "notes": (data.notes or "").strip(),
                    "created_by": admin.get("username") or admin.get("email"),
                    "created_at": _now(),
                }
            )
        except Exception:
            await _neighbors().update_one({"id": nid}, {"$inc": {"balance": amount}})
            raise
        return _neighbor_out(await _neighbors().find_one({"id": nid}))

    @router.get("/neighbors/{nid}/statement")
    async def neighbor_statement(
        nid: str, days: int = 30, admin: dict = Depends(get_tenant_admin)
    ):
        """الكشف الشهري: طلبات + تسديدات + الرصيد"""
        n = await _neighbors().find_one({"id": nid})
        if not n:
            raise HTTPException(status_code=404, detail="الجار غير موجود")
        since = _now() - timedelta(days=max(1, min(365, days)))
        orders = (
            await _orders()
            .find(
                {
                    "neighbor_id": nid,
                    "created_at": {"$gte": since},
                    "status": {"$ne": "cancelled"},
                },
                {
                    "_id": 0,
                    "id": 1,
                    "code": 1,
                    "items": 1,
                    "status": 1,
                    "created_at": 1,
                    "ordered_by": 1,
                },
            )
            .sort("created_at", -1)
            .to_list(500)
        )
        for o in orders:
            o["total"] = round(
                sum(
                    float(i.get("quantity") or 0) * float(i.get("unit_price") or 0)
                    for i in (o.get("items") or [])
                ),
                2,
            )
        settlements = (
            await db.neighbor_settlements.find(
                {"neighbor_id": nid, "created_at": {"$gte": since}},
                {"_id": 0},
            )
            .sort("created_at", -1)
            .to_list(500)
        )
        return {
            "neighbor": _neighbor_out(n),
            "days": days,
            "orders": orders,
            "orders_total": round(sum(o["total"] for o in orders), 2),
            "settlements": settlements,
            "settlements_total": round(
                sum(float(s.get("amount") or 0) for s in settlements), 2
            ),
            "balance": n.get("balance") or 0,
        }

    # ---------- p420: كشف حساب الجار CSV (BOM لـ Excel — نفس بيانات JSON) ----------
    @router.get("/neighbors/{nid}/statement.csv")
    async def neighbor_statement_csv(
        nid: str, days: int = 30, admin: dict = Depends(get_tenant_admin)
    ):
        d = await neighbor_statement(nid, days, admin)
        from fastapi.responses import Response

        def _cell(v):
            from utils.csv_safe import csv_cell

            return csv_cell(v)

        def _dt(v):
            return (
                v.strftime("%Y-%m-%d %H:%M") if hasattr(v, "strftime") else str(v or "")
            )

        nb = d.get("neighbor") or {}
        lines = []
        lines.append("كشف حساب جار," + _cell(nb.get("name")))
        lines.append("آخر (يوم)," + _cell(d.get("days")))
        lines.append("")
        lines.append("البند,القيمة")
        lines.append("إجمالي الطلبات," + _cell(d.get("orders_total")))
        lines.append("إجمالي التسديدات," + _cell(d.get("settlements_total")))
        lines.append("الرصيد الحالي," + _cell(d.get("balance")))
        lines.append("")
        lines.append("الطلبات")
        lines.append("التاريخ,الرمز,الحالة,الإجمالي")
        slbl = {
            "pending": "قيد التحضير",
            "preparing": "قيد التحضير",
            "ready": "جاهز",
            "served": "قُدّم",
            "paid": "مدفوع",
            "cancelled": "ملغى",
            "scheduled": "مجدول",
        }
        for o in d.get("orders") or []:
            lines.append(
                ",".join(
                    [
                        _cell(_dt(o.get("created_at"))),
                        _cell(o.get("code")),
                        _cell(slbl.get(o.get("status"), o.get("status") or "")),
                        _cell(o.get("total")),
                    ]
                )
            )
        lines.append("الإجمالي,,," + _cell(d.get("orders_total")))
        lines.append("")
        lines.append("التسديدات")
        lines.append("التاريخ,المبلغ,ملاحظة")
        for s in d.get("settlements") or []:
            lines.append(
                ",".join(
                    [
                        _cell(_dt(s.get("created_at"))),
                        _cell(s.get("amount")),
                        _cell(s.get("notes")),
                    ]
                )
            )
        lines.append("الإجمالي,," + _cell(d.get("settlements_total")))
        body = "﻿" + "\r\n".join(lines) + "\r\n"
        fname = "neighbor-statement-" + nid + ".csv"
        return Response(
            body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p412: كشف حساب الجار PDF — نفس بيانات الكشف قابلة للطباعة والأرشفة ----------
    @router.get("/neighbors/{nid}/statement.pdf")
    async def neighbor_statement_pdf(
        nid: str, days: int = 30, admin: dict = Depends(get_tenant_admin)
    ):
        d = await neighbor_statement(nid, days, admin)
        import os as _os
        import io as _io
        from reportlab.pdfgen import canvas as _canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        import arabic_reshaper
        from bidi.algorithm import get_display
        from fastapi.responses import StreamingResponse

        font_path = _os.path.join(
            _os.path.dirname(__file__), "..", "assets", "NotoNaskhArabic-Regular.ttf"
        )
        try:
            pdfmetrics.getFont("Arabic")
        except Exception:
            pdfmetrics.registerFont(TTFont("Arabic", font_path))

        def _ar(v):
            try:
                return get_display(arabic_reshaper.reshape(str(v)))
            except Exception:
                return str(v)

        store = ""
        try:
            from config.database import main_db as _mdb

            tdoc = (
                await _mdb.saas_tenants.find_one(
                    {"id": admin.get("tenant_id")},
                    {"_id": 0, "company_name": 1, "name": 1},
                )
                or {}
            )
            store = tdoc.get("company_name") or tdoc.get("name") or ""
        except Exception:
            pass

        dz = timezone(timedelta(hours=1))
        W, H = A4
        MARGIN = 40
        buf = _io.BytesIO()
        c = _canvas.Canvas(buf, pagesize=A4)
        y = [H - MARGIN]

        def _need():
            if y[0] < MARGIN + 24:
                c.showPage()
                y[0] = H - MARGIN

        def _center(txt, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawCentredString(W / 2, y[0], _ar(txt))
            y[0] -= size + 6

        def _row(label, value, size=10):
            _need()
            c.setFont("Arabic", size)
            c.drawRightString(W - MARGIN, y[0], _ar(label))
            c.drawString(MARGIN, y[0], str(value))
            y[0] -= size + 5

        def _dash():
            _need()
            c.setDash(1, 2)
            c.line(MARGIN, y[0], W - MARGIN, y[0])
            c.setDash()
            y[0] -= 10

        nb = d.get("neighbor") or {}
        if store:
            _center(store, 13)
        _center("كشف حساب جار — " + (nb.get("name") or ""), 12)
        _center("آخر " + str(d.get("days") or 0) + " يومًا", 9)
        y[0] -= 4
        _row("إجمالي الطلبات", d.get("orders_total"))
        _row("إجمالي التسديدات", d.get("settlements_total"))
        _row("الرصيد الحالي", d.get("balance"))
        orders = d.get("orders") or []
        if orders:
            _dash()
            _center("الطلبات", 11)
            for o in orders:
                when = o.get("created_at")
                try:
                    when_s = (
                        when.astimezone(dz).strftime("%d/%m %H:%M")
                        if hasattr(when, "astimezone")
                        else str(when)
                    )
                except Exception:
                    when_s = str(when or "")
                _row("{} — {}".format(when_s, o.get("code") or ""), o.get("total"), 9)
        settles = d.get("settlements") or []
        if settles:
            _dash()
            _center("التسديدات", 11)
            for s in settles:
                when = s.get("created_at")
                try:
                    when_s = (
                        when.astimezone(dz).strftime("%d/%m %H:%M")
                        if hasattr(when, "astimezone")
                        else str(when)
                    )
                except Exception:
                    when_s = str(when or "")
                _row(when_s, s.get("amount"), 9)
        c.showPage()
        c.save()
        buf.seek(0)
        fname = "neighbor-statement-" + str(nid) + ".pdf"
        return StreamingResponse(
            buf,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="' + fname + '"'},
        )

    # ---------- p311: QR table ordering (public — no auth) ----------
    # Security notes: tenant must have the restaurant feature ON; prices and
    # modifier deltas are ALWAYS taken from the DB (client sends ids/names
    # only); one order per 10s per table (in-memory throttle).
    class QrOrderItem(BaseModel):
        product_id: str
        quantity: float = 1
        note: Optional[str] = None
        modifiers: Optional[List[dict]] = None
        removed_ingredients: Optional[List[dict]] = None  # p647: «بدون» من منيو QR

    class QrOrderCreate(BaseModel):
        items: List[QrOrderItem]
        notes: Optional[str] = None
        customer_phone: Optional[str] = None  # p315
        token: Optional[str] = None  # p323: رابط الطاولة المؤقت — إلزامي فعلياً

    # ---------- p336: إعدادات الطلبات — نمط الدفع ----------
    @router.get("/settings/orders")
    async def get_order_settings(admin: dict = Depends(get_tenant_admin)):
        doc = (
            await db.restaurant_settings.find_one(
                {"_id": "order_settings"}, {"_id": 0}
            )
            or {}
        )
        return {
            "payment_mode": doc.get("payment_mode") or "postpaid",
            "require_open_session": bool(doc.get("require_open_session")),  # p637
            "visible_family_ids": doc.get("visible_family_ids") or [],  # p642
            "auto_serve_minutes": int(doc.get("auto_serve_minutes") or 0),  # p643
            "payroll_mode": doc.get("payroll_mode") or "daily",  # p652/F8
        }

    @router.put("/settings/orders")
    async def put_order_settings(
        data: OrderSettingsIn, admin: dict = Depends(get_tenant_admin)
    ):
        if data.payment_mode is not None and data.payment_mode not in ("prepaid", "postpaid"):
            raise HTTPException(
                status_code=400, detail="نمط دفع غير صالح — prepaid أو postpaid"
            )
        _set = {}
        if data.payment_mode is not None:  # p652: غيابه = إبقاء القيمة المخزنة
            _set["payment_mode"] = data.payment_mode
        if data.require_open_session is not None:  # p637
            _set["require_open_session"] = bool(data.require_open_session)
        if data.visible_family_ids is not None:  # p642: قائمة بيضاء — [] تعني إظهار الكل
            _set["visible_family_ids"] = [
                str(f) for f in data.visible_family_ids if f
            ]
        if data.auto_serve_minutes is not None:  # p643: جاهزية تلقائية — 0 يعني يدوي
            _set["auto_serve_minutes"] = max(0, min(int(data.auto_serve_minutes), 720))
        if data.payroll_mode is not None:  # p652/F8: daily | monthly
            if data.payroll_mode not in ("daily", "monthly"):
                raise HTTPException(
                    status_code=400, detail="وضع رواتب غير صالح — daily أو monthly"
                )
            _set["payroll_mode"] = data.payroll_mode
        await db.restaurant_settings.update_one(
            {"_id": "order_settings"},
            {"$set": _set},
            upsert=True,
        )
        return {"ok": True, **_set}

    # ---------- p360: إعدادات الكشك الذاتي داخل المحل ----------
    class KioskSettingsIn(BaseModel):
        enabled: bool
        counter_name: Optional[str] = "كشك"
        require_phone: Optional[bool] = False

    @router.get("/settings/kiosk")
    async def get_kiosk_settings(admin: dict = Depends(get_tenant_admin)):
        doc = (
            await db.restaurant_settings.find_one({"_id": "kiosk_settings"}, {"_id": 0})
            or {}
        )
        return {
            "enabled": bool(doc.get("enabled")),
            "counter_name": doc.get("counter_name") or "كشك",
            "require_phone": bool(doc.get("require_phone")),
        }

    @router.put("/settings/kiosk")
    async def put_kiosk_settings(
        data: KioskSettingsIn, admin: dict = Depends(get_tenant_admin)
    ):
        payload = {
            "enabled": bool(data.enabled),
            "counter_name": ((data.counter_name or "").strip()[:30] or "كشك"),
            "require_phone": bool(data.require_phone),
        }
        await db.restaurant_settings.update_one(
            {"_id": "kiosk_settings"}, {"$set": payload}, upsert=True
        )
        return {"ok": True, **payload}

    # ---------- p334: روابط التواصل الاجتماعي (إعدادات المطعم) ----------
    SOCIAL_KEYS = (
        "instagram",
        "facebook",
        "tiktok",
        "google_maps",
        "whatsapp",
        "website",
    )

    def _social_out(doc):
        doc = doc or {}
        return {k: (doc.get(k) or "") for k in SOCIAL_KEYS}

    @router.get("/settings/social")
    async def get_social_links(admin: dict = Depends(get_tenant_admin)):
        doc = await db.restaurant_settings.find_one({"_id": "social_links"}, {"_id": 0})
        return _social_out(doc)

    @router.put("/settings/social")
    async def put_social_links(
        data: SocialLinksIn, admin: dict = Depends(get_tenant_admin)
    ):
        clean = {}
        for k in SOCIAL_KEYS:
            v = (getattr(data, k) or "").strip()
            if v and not v.startswith(("http://", "https://")):
                raise HTTPException(
                    status_code=400,
                    detail=f"رابط غير صالح: {k} — يجب أن يبدأ بـ https://",
                )
            clean[k] = v
        await db.restaurant_settings.update_one(
            {"_id": "social_links"}, {"$set": clean}, upsert=True
        )
        return {"ok": True, **_social_out(clean)}

    async def _qr_tenant(tenant_id: str):
        from config.database import main_db as _mdb
        from core.business_profiles import get_effective_features

        t = await _mdb.saas_tenants.find_one(
            {"id": tenant_id},
            {
                "_id": 0,
                "id": 1,
                "name": 1,
                "company_name": 1,
                "is_active": 1,
            },
        )
        if not t or t.get("is_active") is False:
            raise HTTPException(status_code=404, detail="غير موجود")
        # P679: use canonical effective features — features_override is intentionally {} for
        # tenants following their live business profile (restaurant=True from profile).
        eff = await get_effective_features(_mdb, tenant_id)
        if not eff.get("restaurant"):
            raise HTTPException(status_code=404, detail="غير موجود")
        return t

    @router.get("/public/menu/{tenant_id}")
    async def qr_public_menu(tenant_id: str):
        from config.database import get_tenant_db

        t = await _qr_tenant(tenant_id)
        tdb = get_tenant_db(tenant_id)
        fams = {
            f["id"]: (f.get("name_ar") or f.get("name") or "")
            for f in await tdb.families.find(
                {}, {"_id": 0, "id": 1, "name": 1, "name_ar": 1}
            ).to_list(500)
        }
        prods = await tdb.products.find(
            {"retail_price": {"$gt": 0}, "is_active": {"$ne": False}},
            {
                "_id": 0,
                "id": 1,
                "name": 1,
                "name_ar": 1,
                "name_en": 1,
                "retail_price": 1,
                "family_id": 1,
                "modifier_groups": 1,
                "dietary_tags": 1,
                "image_url": 1,
                "removable_ingredients": 1,  # p647: «بدون» للزبون
            },
        ).to_list(1000)
        items = [
            {
                "id": p["id"],
                "name": p.get("name_ar") or p.get("name") or p.get("name_en"),
                "name_en": p.get("name_en")
                or "",  # p368: مفتاح اللغة الثانية في القوائم العامة
                "price": p.get("retail_price") or 0,
                "family": fams.get(p.get("family_id")) or "",
                "family_id": p.get("family_id") or "",  # p647
                "modifier_groups": p.get("modifier_groups") or [],
                "dietary_tags": p.get("dietary_tags") or [],
                "image_url": p.get("image_url"),
                "removable_ingredients": p.get("removable_ingredients") or [],  # p647
            }
            for p in prods
        ]
        return {
            "restaurant_name": t.get("company_name") or t.get("name") or "",
            "items": items,
        }

    @router.get("/public/table-session/{tenant_id}/{table_id}")
    async def qr_table_session(tenant_id: str, table_id: str):
        """p325: رمز QR المطبوع على الطاولة دائم — كل مسح يسترجع (أو ينشئ كسلًا) رابط الطلب المؤقت الحالي.
        الرابط المؤقت نفسه (qr_token) يدور عند تحرير الطاولة/الدفع كما في p323."""
        from config.database import get_tenant_db

        await _qr_tenant(tenant_id)
        tdb = get_tenant_db(tenant_id)
        table = await tdb.restaurant_tables.find_one({"id": table_id})
        if not table:
            raise HTTPException(status_code=404, detail="رمز الطاولة غير صالح")
        tok = table.get("qr_token")
        if not tok:  # طاولات قديمة بلا رمز — إنشاء كسول
            tok = secrets.token_hex(5)
            await tdb.restaurant_tables.update_one(
                {"id": table_id}, {"$set": {"qr_token": tok}}
            )
        return {"token": tok, "table_name": table.get("name") or ""}

    @router.get("/public/table-menu/{tenant_id}/{table_id}/{token}")
    async def qr_table_menu(tenant_id: str, table_id: str, token: str):
        """p323: قائمة الطاولة برابط مؤقت — 410 إن دُوّر الرابط (انتهت الزيارة) أو زُوّر"""
        from config.database import get_tenant_db

        t = await _qr_tenant(tenant_id)
        tdb = get_tenant_db(tenant_id)
        table = await tdb.restaurant_tables.find_one({"id": table_id})
        if not table:
            raise HTTPException(status_code=404, detail="الطاولة غير موجودة")
        if not table.get("qr_token") or table["qr_token"] != token:
            raise HTTPException(
                status_code=410,
                detail="انتهت صلاحية رابط هذه الطاولة — اطلب من النادل الرمز الحالي",
            )
        fams = {
            f["id"]: (f.get("name_ar") or f.get("name") or "")
            for f in await tdb.families.find(
                {}, {"_id": 0, "id": 1, "name": 1, "name_ar": 1}
            ).to_list(500)
        }
        prods = await tdb.products.find(
            {"retail_price": {"$gt": 0}, "is_active": {"$ne": False}},
            {
                "_id": 0,
                "id": 1,
                "name": 1,
                "name_ar": 1,
                "name_en": 1,
                "retail_price": 1,
                "family_id": 1,
                "modifier_groups": 1,
                "dietary_tags": 1,
                "image_url": 1,
                "removable_ingredients": 1,  # p647: «بدون» للزبون
            },
        ).to_list(1000)
        items = [
            {
                "id": p["id"],
                "name": p.get("name_ar") or p.get("name") or p.get("name_en"),
                "name_en": p.get("name_en")
                or "",  # p368: مفتاح اللغة الثانية في القوائم العامة
                "price": p.get("retail_price") or 0,
                "family": fams.get(p.get("family_id")) or "",
                "family_id": p.get("family_id") or "",  # p647
                "modifier_groups": p.get("modifier_groups") or [],
                "dietary_tags": p.get("dietary_tags") or [],
                "image_url": p.get("image_url"),
                "removable_ingredients": p.get("removable_ingredients") or [],  # p647
            }
            for p in prods
        ]
        _soc = (
            await tdb.restaurant_settings.find_one({"_id": "social_links"}, {"_id": 0})
            or {}
        )
        _soc = {k: v for k, v in _soc.items() if isinstance(v, str) and v}
        return {
            "restaurant_name": t.get("company_name") or t.get("name") or "",
            "table_name": table.get("name"),
            "items": items,
            "social": _soc,  # p334
        }

    @router.post("/public/order/{tenant_id}/{table_id}")
    async def qr_public_order(tenant_id: str, table_id: str, data: QrOrderCreate):
        import time as _time
        from config.database import get_tenant_db

        await _qr_tenant(tenant_id)
        if not data.items or len(data.items) > 20:
            raise HTTPException(status_code=400, detail="طلب غير صالح")
        now_ts = _time.time()
        tdb = get_tenant_db(tenant_id)
        table = await tdb.restaurant_tables.find_one({"id": table_id})
        if not table:
            raise HTTPException(status_code=404, detail="الطاولة غير موجودة")
        # p323: الرابط المؤقت — طلب بلا توكن أو بتوكن مُدوَّر يُرفض
        if not table.get("qr_token") or table["qr_token"] != (data.token or ""):
            raise HTTPException(
                status_code=410,
                detail="انتهت صلاحية رابط هذه الطاولة — اطلب من النادل الرمز الحالي",
            )
        # p519: الخانق بعد التحقق من الرمز (رمز خاطئ كان يحجب الطاولة عن زبائنها)
        # وذرّي عبر upsert مشروط — فحص-ثم-ضبط غير الذرّي كان يتسرب عبر عمال uvicorn
        from pymongo.errors import DuplicateKeyError as _DKE

        try:
            await tdb["_qr_throttle"].find_one_and_update(
                {"_id": table_id,
                 "$or": [{"last": {"$lt": now_ts - 10}}, {"last": {"$exists": False}}]},
                {"$set": {"last": now_ts}}, upsert=True)
        except _DKE:
            raise HTTPException(status_code=429, detail="انتظر قليلاً قبل إرسال طلب آخر")
        items = []
        for it in data.items:
            if not (0 < float(it.quantity or 0) <= 20):
                raise HTTPException(status_code=400, detail="كمية غير صالحة")
            p = await tdb.products.find_one(
                {"id": it.product_id},
                {
                    "_id": 0,
                    "id": 1,
                    "name": 1,
                    "name_ar": 1,
                    "name_en": 1,
                    "retail_price": 1,
                    "modifier_groups": 1,
                    "removable_ingredients": 1,  # p647
                },
            )
            if not p:
                raise HTTPException(status_code=400, detail="منتج غير موجود")
            mods = []
            extra = 0.0
            groups = p.get("modifier_groups") or []
            for m in it.modifiers or []:
                hit = None
                for g in groups:
                    for opt in g.get("options") or []:
                        if opt.get("name") == (m.get("option") or ""):
                            hit = (g, opt)
                            break
                    if hit:
                        break
                if not hit:
                    raise HTTPException(status_code=400, detail="خيار غير صالح")
                g, opt = hit
                delta = float(opt.get("price_delta") or 0)
                mods.append(
                    {
                        "group": g.get("name"),
                        "option": opt.get("name"),
                        "price_delta": delta,
                        "product_id": opt.get("product_id"),
                        "qty": opt.get("qty") or 1,
                    }
                )
                extra += delta
            # p647: «بدون» — تحقق من قائمة المنتج الرسمية وخذ الاسم منها
            _rem_allowed = p.get("removable_ingredients") or []
            removed = []
            for rr in (it.removed_ingredients or [])[:10]:
                hit = next(
                    (x for x in _rem_allowed
                     if (rr.get("product_id") and x.get("product_id") == rr.get("product_id"))
                     or (rr.get("name") and (x.get("name") == rr.get("name") or x.get("name_ar") == rr.get("name")))),
                    None,
                )
                if hit:
                    removed.append({"product_id": hit.get("product_id"),
                                    "name": hit.get("name_ar") or hit.get("name")})
            items.append(
                {
                    "product_id": p["id"],
                    "product_name": p.get("name_ar")
                    or p.get("name")
                    or p.get("name_en"),
                    "quantity": float(it.quantity),
                    "unit_price": (p.get("retail_price") or 0) + extra,
                    "note": it.note,
                    "modifiers": mods or None,
                    "removed_ingredients": removed or None,  # p647
                }
            )
        pseudo = {"tenant_id": tenant_id, "email": "qr@table", "username": "QR"}
        _mode = await _payment_mode(tdb)  # p336
        # p494f: ادعاء الطاولة ذرّيًا كما في المسار المصادق — القراءة ثم الكتابة
        # كانت تسمح لطلبي QR متزامنين على طاولة واحدة بإنشاء طلبين نشطين
        _claimed_order_id = None
        for _claim_try in range(4):
            table = await tdb.restaurant_tables.find_one({"id": table_id})
            if not table:
                raise HTTPException(status_code=404, detail="الطاولة غير موجودة")
            active_id = table.get("active_order_id")
            if active_id:
                existing = await tdb.kitchen_orders.find_one(
                    {
                        "id": active_id,
                        "status": {"$in": ["pending", "preparing", "pending_payment"]},
                    }
                )  # p336
                if not existing:
                    # الادعاء يسبق الإدراج عند الفائز — انتظر لحظات قبل إعلانه ميتًا
                    for _wait in range(10):
                        await asyncio.sleep(0.05)
                        existing = await tdb.kitchen_orders.find_one(
                            {
                                "id": active_id,
                                "status": {
                                    "$in": ["pending", "preparing", "pending_payment"]
                                },
                            }
                        )
                        if existing:
                            break
                if existing:
                    _set = {"updated_at": _now()}
                    if existing.get("status") != "pending_payment":
                        _set["status"] = "pending"
                    if _mode == "prepaid":
                        _set["payment_status"] = "unpaid"
                    await tdb.kitchen_orders.update_one(
                        {"id": active_id},
                        {"$push": {"items": {"$each": items}}, "$set": _set},
                    )
                    updated = await tdb.kitchen_orders.find_one({"id": active_id})
                    await _publish("kitchen_order.updated", updated, pseudo)
                    _out = _order_out(updated)
                    _out["payment_mode"] = _mode  # p336
                    return _out
                # active_order_id يشير لطلب منتهٍ/مفقود — حرّر ذرّيًا وأعد
                freed = await tdb.restaurant_tables.update_one(
                    {"id": table_id, "active_order_id": active_id},
                    {"$set": {"status": "free", "active_order_id": None,
                              "qr_token": secrets.token_hex(5)}})
                if freed.matched_count:
                    continue
                await asyncio.sleep(0.05)
                continue
            # الطاولة حرة — ادعُها باسم الطلب الجديد قبل الإدراج
            _claimed_order_id = f"kch_{uuid.uuid4().hex[:12]}"
            claimed = await tdb.restaurant_tables.update_one(
                {"id": table_id,
                 "$or": [{"active_order_id": None},
                         {"active_order_id": {"$exists": False}}]},
                {"$set": {"status": "occupied",
                          "active_order_id": _claimed_order_id}})
            if claimed.matched_count:
                break
            await asyncio.sleep(0.05)  # خسرنا السباق — أعد القراءة وألحق بالفائز
        else:
            raise HTTPException(status_code=409,
                                detail="تعارض على الطاولة — أعد المحاولة")
        day = _now().strftime("%Y%m%d")
        # p494f: عدّاد ذرّي (نمط P494-043) — count+1 كان يخاطر برموز مكررة
        from services.code_generator import next_code as _next_code

        doc = {
            "id": _claimed_order_id or f"kch_{uuid.uuid4().hex[:12]}",
            "code": await _next_code(tdb, "kitchen_orders", f"KCH-{day}-", 4, False),
            "table_id": table["id"],
            "table_name": table.get("name"),
            "items": items,
            "notes": (data.notes or "").strip()[:500] or None,  # p519: قصّ المدخلات العامة
            "customer_phone": _clean_phone(data.customer_phone),  # p315
            "status": "pending_payment" if _mode == "prepaid" else "pending",  # p336
            "payment_status": "unpaid" if _mode == "prepaid" else None,  # p336
            "needs_approval": True,  # p644: طلب QR لا يدخل المطبخ إلا بموافقة الكاشير
            "sale_id": None,
            "source": "qr",
            "created_by": "QR",
            "created_at": _now(),
            "updated_at": _now(),
        }
        await tdb.kitchen_orders.insert_one(doc)
        await _publish("kitchen_order.created", doc, pseudo)
        _out = _order_out(doc)
        _out["payment_mode"] = _mode  # p336
        return _out

    # ---------- p360: الكشك الذاتي داخل المحل (عمومي — بلا حساب، يُفعَّل من الإعدادات) ----------
    async def _kiosk_ctx(tenant_id: str):
        from config.database import get_tenant_db

        t = await _qr_tenant(tenant_id)
        tdb = get_tenant_db(tenant_id)
        ks = (
            await tdb.restaurant_settings.find_one(
                {"_id": "kiosk_settings"}, {"_id": 0}
            )
            or {}
        )
        if not ks.get("enabled"):
            raise HTTPException(status_code=404, detail="غير موجود")
        return t, tdb, ks

    class KioskOrderCreate(BaseModel):
        items: List[QrOrderItem]
        notes: Optional[str] = None
        customer_name: Optional[str] = None
        customer_phone: Optional[str] = None

    @router.get("/public/kiosk/{tenant_id}")
    async def public_kiosk_menu(tenant_id: str):
        t, tdb, ks = await _kiosk_ctx(tenant_id)
        # p672: مصدر موحّد للعائلات (Grillades/Malfouf/Bourek كانت غائبة من db.families!)
        fams = {}
        for coll_name in ("families", "product_families"):
            for f in await tdb[coll_name].find(
                {}, {"_id": 0, "id": 1, "name": 1, "name_ar": 1, "name_en": 1}
            ).to_list(1000):
                if f.get("id") and (f.get("name_ar") or f.get("name") or f.get("name_en")):
                    fams[f["id"]] = f.get("name_ar") or f.get("name") or f.get("name_en")
        _os_doc = await tdb.restaurant_settings.find_one(
            {"_id": "order_settings"}, {"_id": 0, "visible_family_ids": 1}
        ) or {}
        _vis_ids = _os_doc.get("visible_family_ids") or []
        _pq = {"retail_price": {"$gt": 0}, "is_active": {"$ne": False}, "is_blocked": {"$ne": True}}
        if _vis_ids:
            _pq["family_id"] = {"$in": _vis_ids}
        prods = await tdb.products.find(
            _pq,
            {
                "_id": 0,
                "id": 1,
                "name": 1,
                "name_ar": 1,
                "name_en": 1,
                "retail_price": 1,
                "family_id": 1,
                "family_name": 1,
                "modifier_groups": 1,
                "dietary_tags": 1,
                "image_url": 1,
                "removable_ingredients": 1,  # p647: «بدون» للزبون
            },
        ).to_list(1000)
        items = [
            {
                "id": p["id"],
                "name": p.get("name_ar") or p.get("name") or p.get("name_en"),
                "name_en": p.get("name_en")
                or "",  # p368: مفتاح اللغة الثانية في القوائم العامة
                "price": p.get("retail_price") or 0,
                "family": fams.get(p.get("family_id")) or p.get("family_name") or "",
                "family_id": p.get("family_id") or "",  # p647
                "modifier_groups": p.get("modifier_groups") or [],
                "dietary_tags": p.get("dietary_tags") or [],
                "image_url": p.get("image_url"),
                "removable_ingredients": p.get("removable_ingredients") or [],  # p647
            }
            for p in prods
        ]
        return {
            "restaurant_name": t.get("company_name") or t.get("name") or "",
            "counter_name": ks.get("counter_name") or "كشك",
            "require_phone": bool(ks.get("require_phone")),
            "payment_mode": await _payment_mode(tdb),
            "items": items,
        }

    @router.post("/public/kiosk/{tenant_id}/order")
    async def public_kiosk_order(tenant_id: str, data: KioskOrderCreate):
        import time as _time

        t, tdb, ks = await _kiosk_ctx(tenant_id)
        if not data.items or len(data.items) > 20:
            raise HTTPException(status_code=400, detail="طلب غير صالح")
        phone = _clean_phone(data.customer_phone)
        if ks.get("require_phone") and not phone:
            raise HTTPException(
                status_code=400, detail="رقم الهاتف مطلوب للطلب من الكشك"
            )
        now_ts = _time.time()
        # نفس درع QR: طلب واحد كل 10 ثوانٍ — p519: ذرّي عبر upsert مشروط
        from pymongo.errors import DuplicateKeyError as _DKE

        try:
            await tdb["_qr_throttle"].find_one_and_update(
                {"_id": "kiosk",
                 "$or": [{"last": {"$lt": now_ts - 10}}, {"last": {"$exists": False}}]},
                {"$set": {"last": now_ts}}, upsert=True)
        except _DKE:
            raise HTTPException(status_code=429, detail="انتظر قليلاً قبل إرسال طلب آخر")
        items = []
        for it in data.items:
            if not (0 < float(it.quantity or 0) <= 20):
                raise HTTPException(status_code=400, detail="كمية غير صالحة")
            p = await tdb.products.find_one(
                {"id": it.product_id},
                {
                    "_id": 0,
                    "id": 1,
                    "name": 1,
                    "name_ar": 1,
                    "name_en": 1,
                    "retail_price": 1,
                    "modifier_groups": 1,
                    "removable_ingredients": 1,  # p647
                },
            )
            if not p:
                raise HTTPException(status_code=400, detail="منتج غير موجود")
            mods = []
            extra = 0.0
            groups = p.get("modifier_groups") or []
            _cnt_by_grp = {}
            for m in it.modifiers or []:
                hit = None
                for g in groups:
                    for opt in g.get("options") or []:
                        if opt.get("name") == (m.get("option") or ""):
                            hit = (g, opt)
                            break
                    if hit:
                        break
                if not hit:
                    raise HTTPException(status_code=400, detail="خيار غير صالح")
                g, opt = hit
                _gname = g.get("name")
                _cnt_by_grp[_gname] = _cnt_by_grp.get(_gname, 0) + 1
                delta = float(opt.get("price_delta") or 0)
                mods.append(
                    {
                        "group": g.get("name"),
                        "option": opt.get("name"),
                        "price_delta": delta,
                        "product_id": opt.get("product_id"),
                        "qty": opt.get("qty") or 1,
                    }
                )
                extra += delta
            # p672: تحقق إجباري المجموعات وسقف الاختيار في الخادم (لا يُتجاوز من المتصفح)
            for _g in groups:
                _gn = _g.get("name")
                _nsel = _cnt_by_grp.get(_gn, 0)
                if _g.get("required") and _nsel == 0:
                    raise HTTPException(status_code=400, detail=f"اختر من المجموعة الإجبارية: {_gn}")
                _mx = _g.get("max_select")
                if isinstance(_mx, int) and not isinstance(_mx, bool) and _mx >= 1 and _nsel > _mx:
                    raise HTTPException(status_code=400, detail=f"الحد الأقصى للاختيار في {_gn} هو {_mx}")
            # p647: «بدون» — تحقق من قائمة المنتج الرسمية وخذ الاسم منها
            _rem_allowed = p.get("removable_ingredients") or []
            removed = []
            for rr in (it.removed_ingredients or [])[:10]:
                hit = next(
                    (x for x in _rem_allowed
                     if (rr.get("product_id") and x.get("product_id") == rr.get("product_id"))
                     or (rr.get("name") and (x.get("name") == rr.get("name") or x.get("name_ar") == rr.get("name")))),
                    None,
                )
                if hit:
                    removed.append({"product_id": hit.get("product_id"),
                                    "name": hit.get("name_ar") or hit.get("name")})
            items.append(
                {
                    "product_id": p["id"],
                    "product_name": p.get("name_ar")
                    or p.get("name")
                    or p.get("name_en"),
                    "quantity": float(it.quantity),
                    "unit_price": (p.get("retail_price") or 0) + extra,
                    "note": it.note,
                    "modifiers": mods or None,
                    "removed_ingredients": removed or None,  # p647
                }
            )
        pseudo = {"tenant_id": tenant_id, "email": "kiosk@counter", "username": "KIOSK"}
        _mode = await _payment_mode(tdb)  # p336
        day = _now().strftime("%Y%m%d")
        # p494f: عدّاد ذرّي (نمط P494-043) — count+1 كان يخاطر برموز مكررة
        from services.code_generator import next_code as _next_code

        doc = {
            "id": f"kch_{uuid.uuid4().hex[:12]}",
            "code": await _next_code(tdb, "kitchen_orders", f"KCH-{day}-", 4, False),
            "table_id": None,  # كشك — بلا طاولة
            "table_name": ks.get("counter_name") or "كشك",
            "items": items,
            "notes": (data.notes or "").strip()[:500] or None,  # p519
            "customer_name": (data.customer_name or "").strip()[:60] or None,
            "customer_phone": phone,
            "status": "pending_payment" if _mode == "prepaid" else "pending",  # p336
            "payment_status": "unpaid" if _mode == "prepaid" else None,  # p336
            "needs_approval": True,  # p673: طلب الكشك يُعرض في POS للموافقة/الإلغاء/التعديل قبل دخوله للمطبخ
            "sale_id": None,
            "source": "kiosk",
            "created_by": "KIOSK",
            "created_at": _now(),
            "updated_at": _now(),
        }
        await tdb.kitchen_orders.insert_one(doc)
        await _publish("kitchen_order.created", doc, pseudo)
        out = _order_out(doc)
        out["payment_mode"] = _mode  # p336
        out["needs_approval"] = True
        return out

    @router.get("/public/kiosk/{tenant_id}/status/{order_id}")
    async def public_kiosk_order_status(tenant_id: str, order_id: str):
        """p673: متابعة عامة لحالة طلب الكشك من شاشة الكشك (أكواد وحالة فقط، بلا بيانات شخصية)."""
        _t, tdb, _ks = await _kiosk_ctx(tenant_id)
        o = await tdb.kitchen_orders.find_one(
            {"id": order_id, "source": "kiosk"},
            {"_id": 0, "id": 1, "code": 1, "status": 1, "needs_approval": 1, "payment_status": 1})
        if not o:
            raise HTTPException(status_code=404, detail="الطلب غير موجود")
        return {
            "id": o["id"], "code": o.get("code"), "status": o.get("status"),
            "needs_approval": bool(o.get("needs_approval")), "payment_status": o.get("payment_status"),
        }

    # ---------- p335: واجهة الجار العمومية (بلا حساب — برابط/QR خاص دائم) ----------
    async def _qr_neighbor(tenant_id: str, token: str):
        from config.database import get_tenant_db

        t = await _qr_tenant(tenant_id)
        tdb = get_tenant_db(tenant_id)
        n = await tdb.neighbor_accounts.find_one({"token": token})
        if not n or n.get("is_active") is False:
            raise HTTPException(status_code=404, detail="رابط غير صالح أو موقوف")
        return t, tdb, n

    @router.get("/public/neighbor-menu/{tenant_id}/{token}")
    async def public_neighbor_menu(tenant_id: str, token: str):
        """قائمة الجار بأسعاره الخاصة"""
        t, tdb, n = await _qr_neighbor(tenant_id, token)
        fams = {
            f["id"]: (f.get("name_ar") or f.get("name") or "")
            for f in await tdb.families.find(
                {}, {"_id": 0, "id": 1, "name": 1, "name_ar": 1}
            ).to_list(500)
        }
        prods = await tdb.products.find(
            {"retail_price": {"$gt": 0}, "is_active": {"$ne": False}},
            {
                "_id": 0,
                "id": 1,
                "name": 1,
                "name_ar": 1,
                "name_en": 1,
                "retail_price": 1,
                "family_id": 1,
                "image_url": 1,
            },
        ).to_list(1000)
        items = []
        for p in prods:
            base = float(p.get("retail_price") or 0)
            price = _nbr_price(n, p["id"], base)
            items.append(
                {
                    "id": p["id"],
                    "name": p.get("name_ar") or p.get("name") or p.get("name_en"),
                    "price": price,
                    "base_price": base if price != base else None,
                    "family": fams.get(p.get("family_id")) or "",
                    "image_url": p.get("image_url"),
                }
            )
        return {
            "restaurant_name": t.get("company_name") or t.get("name") or "",
            "neighbor_name": n.get("name"),
            "payment": n.get("payment") or "debt",
            "items": items,
        }

    @router.post("/public/neighbor-order/{tenant_id}/{token}")
    async def public_neighbor_order(
        tenant_id: str, token: str, data: NeighborOrderCreate
    ):
        """طلب الجار — يدخل المطبخ مباشرة بوسم «جار»؛ الدين يتراكم في رصيده"""
        import time as _time

        t, tdb, n = await _qr_neighbor(tenant_id, token)
        if not data.items or len(data.items) > 30:
            raise HTTPException(status_code=400, detail="طلب غير صالح")
        # خانق معدل لكل جار — p519: ذرّي عبر upsert مشروط
        now_ts = _time.time()
        from pymongo.errors import DuplicateKeyError as _DKE

        try:
            await tdb["_nbr_throttle"].find_one_and_update(
                {"_id": n["id"],
                 "$or": [{"last": {"$lt": now_ts - 10}}, {"last": {"$exists": False}}]},
                {"$set": {"last": now_ts}}, upsert=True)
        except _DKE:
            raise HTTPException(status_code=429, detail="انتظر قليلاً قبل إرسال طلب آخر")
        items = []
        total = 0.0
        for it in data.items:
            if not (0 < float(it.quantity or 0) <= 50):
                raise HTTPException(status_code=400, detail="كمية غير صالحة")
            p = await tdb.products.find_one(
                {"id": it.product_id},
                {
                    "_id": 0,
                    "id": 1,
                    "name": 1,
                    "name_ar": 1,
                    "name_en": 1,
                    "retail_price": 1,
                },
            )
            if not p:
                raise HTTPException(status_code=400, detail="منتج غير موجود")
            price = _nbr_price(n, p["id"], float(p.get("retail_price") or 0))
            total += price * float(it.quantity)
            items.append(
                {
                    "product_id": p["id"],
                    "product_name": p.get("name_ar")
                    or p.get("name")
                    or p.get("name_en"),
                    "quantity": float(it.quantity),
                    "unit_price": price,
                    "note": it.note,
                }
            )
        day = _now().strftime("%Y%m%d")
        # p494f: عدّاد ذرّي (نمط P494-043) — count+1 كان يخاطر برموز مكررة
        from services.code_generator import next_code as _next_code

        doc = {
            "id": f"kch_{uuid.uuid4().hex[:12]}",
            "code": await _next_code(tdb, "kitchen_orders", f"KCH-{day}-", 4, False),
            "table_id": None,
            "table_name": n.get("name"),  # يظهر اسم الجار في شاشة المطبخ
            "items": items,
            "notes": (data.notes or "").strip()[:500] or None,  # p519
            "status": "pending",
            "payment_status": "debt" if n.get("payment") == "debt" else "unpaid",
            "sale_id": None,
            "source": "neighbor",  # p335+p338
            "neighbor_id": n["id"],
            "ordered_by": (data.ordered_by or "").strip()[:60] or None,  # p519
            "created_by": f"جار: {n.get('name')}",
            "created_at": _now(),
            "updated_at": _now(),
        }
        await tdb.kitchen_orders.insert_one(doc)
        if n.get("payment") == "debt":
            await tdb.neighbor_accounts.update_one(
                {"id": n["id"]}, {"$inc": {"balance": round(total, 2)}}
            )
        pseudo = {
            "tenant_id": tenant_id,
            "email": "neighbor@b2b",
            "username": "NEIGHBOR",
        }
        await _publish("kitchen_order.created", doc, pseudo)
        out = _order_out(doc)
        out["payment"] = n.get("payment") or "debt"
        return out

    # ---------- p666: بوابة رصيد العامل العامة — رابط QR بلا تسجيل دخول ----------
    @router.get("/public/worker-portal/{tenant_id}/{token}")
    async def public_worker_portal(tenant_id: str, token: str):
        from config.database import get_tenant_db

        t = await _qr_tenant(tenant_id)
        tdb = get_tenant_db(tenant_id)
        # الرمز 192-بت عشوائي — لا يُخمَّن، ولا فهرسة له بالاسم عمدًا
        w = await tdb.workers.find_one({"portal_token": token}, {"_id": 0})
        if not w:
            raise HTTPException(status_code=404, detail="غير موجود")
        wid = w.get("id")
        att = await tdb.worker_attendance.find(
            {"worker_id": wid},
            {"_id": 0, "date": 1, "present": 1, "recorded_at": 1}
        ).to_list(5000)
        adv = await tdb.worker_advances.find(
            {"worker_id": wid},
            {"_id": 0, "date": 1, "amount": 1, "notes": 1, "created_at": 1}
        ).to_list(5000)
        pays = await tdb.worker_payouts.find(
            {"worker_id": wid},
            {"_id": 0, "date": 1, "amount": 1, "notes": 1, "created_at": 1}
        ).to_list(5000)
        eff_w = _worker_eff_daily(w)
        fin = compute_worker_fin(
            [a.get("date") for a in att if a.get("present")],
            eff_w,
            [a.get("amount") for a in adv],
            [x.get("amount") for x in pays],
        )
        wage = eff_w
        rows = []
        seen_att = {}
        for a in att:
            _ad = a.get("date") if isinstance(a.get("date"), str) else ""
            _pr = bool(a.get("present"))
            _prev = seen_att.get(_ad)
            if _prev is None or (_pr and not _prev[1]):
                seen_att[_ad] = (a, _pr)
        for _ad, (a, _pr) in seen_att.items():
            rows.append({
                "kind": "attendance", "date": _ad, "present": _pr,
                "amount": wage if _pr else 0, "notes": "",
                "time": a.get("recorded_at")
                if isinstance(a.get("recorded_at"), str) else "",
            })
        for src, kind in ((adv, "advance"), (pays, "payout")):
            for x in src:
                rows.append({
                    "kind": kind,
                    "date": x.get("date") if isinstance(x.get("date"), str) else "",
                    "present": None,
                    "amount": _wfin_cap(x.get("amount")),
                    "notes": x.get("notes") if isinstance(x.get("notes"), str) else "",
                    "time": x.get("created_at")
                    if isinstance(x.get("created_at"), str) else "",
                })
        rows.sort(key=lambda r: r["date"], reverse=True)
        return {
            "restaurant_name": t.get("company_name") or t.get("name") or "",
            "worker": {
                "name": w.get("name") or "",
                "role": w.get("role") or "",
                "phone": "",  # لا يُكشف هاتف العامل في صفحة عامة
                "wage_period": w.get("wage_period") or "daily",
                "wage_amount": _wfin_cap(w.get("wage_amount")
                                         if w.get("wage_amount") is not None
                                         else w.get("daily_wage")),
                "daily_wage": wage,
                "work_start": w.get("work_start") or "",
                "work_end": w.get("work_end") or "",
                "work_days": w.get("work_days") or [],
                "active": w.get("active") is not False,
            },
            "rows": rows[:100],
            **fin,
        }

    # ---------- p667: التوظيف العام — رابط إعلاني بلا تسجيل دخول ----------
    @router.get("/public/jobs/{tenant_id}")
    async def public_jobs_info(tenant_id: str):
        from config.database import get_tenant_db

        t = await _qr_tenant(tenant_id)
        tdb = get_tenant_db(tenant_id)
        # المهن المعروضة = مهام عماله النشطين الفعلية («حسب قائمة العمال التي لدي»)
        roles = await tdb.workers.distinct(
            "role", {"active": {"$ne": False}})
        positions = sorted({(r or "").strip() for r in roles if (r or "").strip()})
        return {
            "restaurant_name": t.get("company_name") or t.get("name") or "",
            "positions": positions,
        }

    @router.post("/public/jobs/{tenant_id}/apply", status_code=201)
    async def public_job_apply(tenant_id: str, data: JobApplicationIn):
        from config.database import get_tenant_db

        await _qr_tenant(tenant_id)
        tdb = get_tenant_db(tenant_id)
        if (data.website or "").strip():
            return {"ok": True}  # بوت — نجاح صامت بلا تخزين
        name = (data.name or "").strip()
        if len(name) < 2:
            raise HTTPException(status_code=400, detail="الاسم مطلوب")
        try:
            phone = clean_phone(data.phone)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        position = (data.position or "").strip()[:100]
        marital = (data.marital_status or "").strip()
        if marital not in ("", "متزوج", "أعزب"):
            raise HTTPException(status_code=400, detail="الحالة العائلية يجب أن تكون متزوج أو أعزب")
        photo = (data.photo or "").strip()
        if photo:
            if not photo.startswith("data:image/") or ";base64," not in photo or len(photo) > 700000:
                raise HTTPException(status_code=400, detail="الصورة غير صالحة أو كبيرة الحجم")
        # منع الغرق: نفس الهاتف لنفس المهنة خلال 24 ساعة = طلب واحد
        day_ago = (_now() - timedelta(hours=24)).isoformat()
        dup = await tdb.job_applications.find_one(
            {"phone": phone, "position": position,
             "created_at": {"$gte": day_ago}},
            {"_id": 0, "id": 1})
        if dup:
            return {"ok": True, "duplicate": True}
        doc = {
            "id": str(uuid.uuid4()),
            "name": name,
            "phone": phone,
            "position": position,
            "age": data.age,
            "experience": (data.experience or "").strip(),
            "notes": (data.notes or "").strip(),
            "marital_status": marital,  # p673
            "photo": photo or None,  # p673: اختيارية
            "status": "new",
            "created_at": _now().isoformat(),
            "created_via": "public_link",
        }
        await tdb.job_applications.insert_one(doc)
        doc.pop("_id", None)
        # p674: إشعار فوري للمالك + بث حي عبر SSE (outbox -> Redis pub/sub) ليظهر الطلب بلا تحديث صفحة
        try:
            await tdb.notifications.insert_one({
                "id": str(uuid.uuid4()),
                "type": "job_application",
                "title": f"طلب توظيف جديد: {name}",
                "message": f"{name}" + (f" — {position}" if position else "") + f" ({phone})",
                "reference_id": doc["id"],
                "read": False,
                "created_at": _now().isoformat(),
            })
        except Exception:
            pass
        try:
            from services.outbox import outbox_write
            from config.database import main_db as _main_db
            await outbox_write(
                _main_db, "job_application.created",
                {"id": doc["id"], "name": name, "position": position},
                tenant_id=tenant_id, source="restaurant",
            )
        except Exception:
            pass
        return {"ok": True, "id": doc["id"]}

    @router.get("/public/board/{tenant_id}")
    async def public_order_board(tenant_id: str):
        """p314: لوحة أرقام الطلبات للعرض العام (تلفاز المحل) — أكواد وحالات فقط،
        بلا أسعار ولا أسماء. طلبات اليوم غير الملغاة."""
        from config.database import get_tenant_db

        await _qr_tenant(tenant_id)
        tdb = get_tenant_db(tenant_id)
        day = _now().strftime("%Y%m%d")
        orders = await tdb.kitchen_orders.find(
            {"code": {"$regex": f"^KCH-{day}-"}, "status": {"$ne": "cancelled"}},
            {"_id": 0, "code": 1, "status": 1, "updated_at": 1},
        ).to_list(300)
        board = {"pending": [], "preparing": [], "served": []}
        for o in orders:
            st = o.get("status")
            if st in board:
                board[st].append(o.get("code"))
        return {"day": day, "board": board}

    @router.get("/public/menu-board/{tenant_id}")
    async def public_menu_board(tenant_id: str):
        """p320: شاشة تلفاز المنتجات — قائمة عمومية بتوفر حي مربوط بالمخزون:
        طبق له وصفة → متاح إن كانت مكوّناته تكفي لدفعة واحدة على الأقل (والباقي = عدد الدفعات)
        منتج غير مخزوني بلا وصفة → متاح دائماً
        منتج مخزوني بلا وصفة → متاح إن كانت الكمية > 0 (والباقي = الكمية)
        أسماء/أسعار/توفر فقط — بلا تكاليف ولا بيانات حساسة."""
        from config.database import get_tenant_db

        t = await _qr_tenant(tenant_id)
        tdb = get_tenant_db(tenant_id)
        # p648: الوضع المرن (auto_consume_recipe) — البيع لا يتوقف على المخزون
        # (مخزون سالب = شراء غير مسجَّل)، فلا يصح إظهار «نفدت» في المنيو العام
        _flex_gs = await tdb.settings.find_one({"id": "general"}, {"_id": 0, "auto_consume_recipe": 1})
        _flex = bool((_flex_gs or {}).get("auto_consume_recipe"))
        # p674: اتحاد مصدري العائلات حتى لا تختفي عائلات product_families من الشاشة العامة
        _fam_docs = await tdb.families.find(
            {}, {"_id": 0, "id": 1, "name": 1, "name_ar": 1}
        ).to_list(500)
        _seen_fids = {f.get("id") for f in _fam_docs if f.get("id")}
        _pf_docs = await tdb.product_families.find(
            {}, {"_id": 0, "id": 1, "name_en": 1, "name_ar": 1}
        ).to_list(500)
        for _pf in _pf_docs:
            if _pf.get("id") and _pf["id"] not in _seen_fids:
                _fam_docs.append({"id": _pf["id"], "name": _pf.get("name_en") or _pf.get("name_ar") or "", "name_ar": _pf.get("name_ar") or ""})
                _seen_fids.add(_pf["id"])
        fams = {  # p602: French canonical key
            f["id"]: (f.get("name") or f.get("name_ar") or "")
            for f in _fam_docs
        }
        fams_ar = {  # p602: Arabic label
            f["id"]: (f.get("name_ar") or f.get("name") or "")
            for f in _fam_docs
        }
        prods = await tdb.products.find(
            {
                "retail_price": {"$gt": 0},
                "is_active": {"$ne": False},
                "is_blocked": {"$ne": True},
            },
            {
                "_id": 0,
                "id": 1,
                "name": 1,
                "name_ar": 1,
                "name_en": 1,
                "retail_price": 1,
                "family_id": 1,
                "image_url": 1,
                "images": 1,
                "is_non_stockable": 1,
                "quantity": 1,
            },
        ).to_list(1000)
        recipes = {
            r["product_id"]: r
            for r in await tdb.recipes.find(
                {}, {"_id": 0, "product_id": 1, "components": 1, "output_qty": 1}
            ).to_list(500)
        }
        comp_ids = {
            c["product_id"]
            for r in recipes.values()
            for c in (r.get("components") or [])
        }
        stock = {}
        if comp_ids:
            async for cp in tdb.products.find(
                {"id": {"$in": list(comp_ids)}}, {"_id": 0, "id": 1, "quantity": 1}
            ):
                stock[cp["id"]] = float(cp.get("quantity") or 0)
        items = []
        for p in prods:
            r = recipes.get(p["id"])
            if _flex:
                # p648: مطعم بالوضع المرن — الأطباق متاحة دائمًا (البيع لا يُحجب بالمخزون)
                available, remaining = True, None
            elif r:
                batches = None
                for c in r.get("components") or []:
                    q = float(c.get("quantity") or 0)
                    if q <= 0:
                        continue
                    b = int(stock.get(c["product_id"], 0) // q)
                    batches = b if batches is None else min(batches, b)
                if batches is None:
                    batches = 0
                per_batch = float(r.get("output_qty") or 1)
                available = batches >= 1
                remaining = int(batches * per_batch)
            elif p.get("is_non_stockable"):
                available, remaining = True, None
            else:
                qty = int(p.get("quantity") or 0)
                available, remaining = qty > 0, qty
            items.append(
                {
                    "id": p["id"],
                    "name": p.get("name_en") or p.get("name") or p.get("name_ar"),  # p602: French canonical
                    "name_ar": p.get("name_ar") or p.get("name") or "",  # p602
                    "price": p.get("retail_price") or 0,
                    "family": fams.get(p.get("family_id")) or "",
                    "family_ar": fams_ar.get(p.get("family_id")) or "",  # p602
                    "image_url": p.get("image_url") or "",
                    "images": [i for i in (p.get("images") or []) if i][
                        :5
                    ],  # p321: معرض الصور لشرائح التلفاز
                    "available": available,
                    "remaining": remaining,
                }
            )
        items.sort(key=lambda x: (x["family"], x["name"] or ""))
        return {
            "restaurant_name": t.get("company_name") or t.get("name") or "",
            "items": items,
            "generated_at": _now().isoformat(),
        }

    return {"router": router}
