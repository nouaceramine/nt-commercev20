"""
Coupon/Discount Service
نظام الكوبونات والخصومات لكل متجر
"""
import math
import uuid
import logging
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List

logger = logging.getLogger(__name__)

# p630: عقيدة P624 — «المنتهي ليس سقفًا»: كل مبلغ له حد أعلى مركزي.
MAX_MONEY = 1e12
MAX_CODE_LEN = 64


def _safe_num(v, default=None):
    """تحويل رقمي آمن: يرفض bool والنص غير الرقمي وNaN/Inf و|v| فوق السقف.
    يقبل النص الرقمي («5000» ← 5000.0) — وثائق موروثة قد تخزن أرقامًا كنصوص."""
    if isinstance(v, bool):
        return default
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(f) or abs(f) > MAX_MONEY:
        return default
    return f


def _safe_int(v, default=None):
    f = _safe_num(v)
    if f is None or f != int(f):
        return default
    return int(f)


def _parse_dt(v):
    """تاريخ ISO متسامح: يقبل Z والصيغة الساذجة (يُلحقها بـUTC). None عند العَطَب."""
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


class CouponService:
    """إدارة الكوبونات والخصومات"""

    @staticmethod
    async def create_coupon(db, coupon_data: Dict[str, Any]) -> Dict[str, Any]:
        """إنشاء كوبون جديد (مع تحقق صارم من المدخلات)"""
        value = coupon_data.get("value", 0)
        ctype = coupon_data.get("type", "percentage")
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(float(value)):
            raise ValueError("قيمة الكوبون غير صالحة")
        if value < 0:
            raise ValueError("قيمة الكوبون لا يمكن أن تكون سالبة")
        if ctype == "percentage" and value > 100:
            raise ValueError("نسبة الخصم لا يمكن أن تتجاوز 100%")
        if ctype not in ("percentage", "fixed", "free_shipping"):
            raise ValueError("نوع الكوبون غير مدعوم")
        if value > MAX_MONEY:  # p630: finite الجامح مرفوض — السقف المركزي
            raise ValueError("قيمة الكوبون تتجاوز السقف المالي المسموح")
        min_order = coupon_data.get("min_order", 0)
        # p630: NaN كانت تمر (كل مقارنة بها False) وتُخزَّن فتُلغي جدار الحد الأدنى
        if min_order is not None:
            mo = _safe_num(min_order)
            if mo is None or mo < 0 or isinstance(min_order, bool):
                raise ValueError("الحد الأدنى للطلب غير صالح")
            min_order = mo
        max_discount = coupon_data.get("max_discount", None)
        # p630: كان يُخزَّن بلا أي فحص (NaN يعطل السقف، والنص يُسقط التحقق)
        if max_discount is not None:
            md = _safe_num(max_discount)
            if md is None or md <= 0:
                raise ValueError("سقف الخصم غير صالح")
            max_discount = md
        usage_limit = coupon_data.get("usage_limit", None)
        if usage_limit is not None and (not isinstance(usage_limit, int) or isinstance(usage_limit, bool) or usage_limit < 1):
            raise ValueError("حد الاستخدام يجب أن يكون عدداً صحيحاً >= 1")
        per_customer_limit = coupon_data.get("per_customer_limit", 1)
        # p630: كان بلا فحص — 0 يعطل جدار «مرة لكل زبون» والنص يُسقط التحقق
        if not isinstance(per_customer_limit, int) or isinstance(per_customer_limit, bool) or per_customer_limit < 1:
            raise ValueError("حد الاستخدام لكل زبون يجب أن يكون عدداً صحيحاً >= 1")
        start_date = coupon_data.get("start_date")
        end_date = coupon_data.get("end_date")
        if start_date and end_date:
            try:
                sd = datetime.fromisoformat(str(start_date).replace("Z", "+00:00"))
                ed = datetime.fromisoformat(str(end_date).replace("Z", "+00:00"))
                if ed <= sd:
                    raise ValueError("DATE_ORDER")
            except ValueError as ve:
                if "DATE_ORDER" in str(ve):
                    raise ValueError("تاريخ الانتهاء يجب أن يكون بعد تاريخ البدء")
                raise ValueError("صيغة التاريخ غير صالحة")
        code_u = str(coupon_data.get("code", "")).upper().strip()
        if not code_u:
            raise ValueError("كود الكوبون مطلوب")
        if len(code_u) > MAX_CODE_LEN:  # p630: سقف الحمولة (فئة P578-007)
            raise ValueError(f"كود الكوبون يتجاوز {MAX_CODE_LEN} حرفاً")
        dup = await db.coupons.find_one({"code": code_u, "is_active": True})
        if dup:
            raise LookupError("كود الكوبون موجود مسبقاً")
        coupon = {
            "id": str(uuid.uuid4()),
            "code": code_u,
            "type": coupon_data.get("type", "percentage"),  # percentage | fixed | free_shipping
            "value": coupon_data.get("value", 0),  # نسبة أو قيمة
            "min_order": min_order if min_order is not None else 0,
            "max_discount": max_discount,
            "usage_limit": usage_limit,  # None = unlimited
            "usage_count": 0,
            "per_customer_limit": per_customer_limit,  # مرات لكل زبون
            "start_date": coupon_data.get("start_date", datetime.now(timezone.utc).isoformat()),
            "end_date": coupon_data.get("end_date", None),
            "applies_to": coupon_data.get("applies_to", "all"),  # all | categories | products
            "applicable_ids": coupon_data.get("applicable_ids", []),  # IDs if not all
            "is_active": True,
            "created_at": datetime.now(timezone.utc).isoformat()
        }

        await db.coupons.insert_one(coupon)
        logger.info(f"Coupon created: {coupon['code']}")
        return {k: v for k, v in coupon.items() if k != "_id"}

    @staticmethod
    async def validate_coupon(db, code: str, subtotal: float,
                              customer_phone: str = "",
                              product_ids: Optional[List[str]] = None) -> Dict[str, Any]:
        """التحقق من صلاحية الكوبون — p630: لا يرفع استثناءً أبداً على قيم مسمومة؛
        الوثيقة الموروثة المريضة تُغلِق الكوبون (fail closed) ولا تُسقط الطلب."""
        if product_ids is None:
            product_ids = []
        coupon = await db.coupons.find_one({
            "code": str(code or "").upper().strip()[:MAX_CODE_LEN],
            "is_active": True
        })

        if not coupon:
            return {"valid": False, "error": "الكوبون غير موجود"}

        # p630: المجموع الفرعي مسموم (NaN/نص/سالب/جامح) => لا خصم إطلاقًا
        sub = _safe_num(subtotal)
        if sub is None or sub < 0:
            return {"valid": False, "error": "مبلغ الطلب غير صالح"}

        # p630: قيمة الكوبون الموروثة المسمومة تُغلق الكوبون بدل إسقاط الطلب
        cval = _safe_num(coupon.get("value"))
        if cval is None:
            logger.warning(f"Coupon {coupon.get('code')} has invalid value {coupon.get('value')!r} — rejected")
            return {"valid": False, "error": "بيانات الكوبون غير صالحة — راجع إعداداته"}

        # Check dates — p630: التاريخ الساذج يُلحق بـUTC، والعَطَب يُغلق الكوبون
        now = datetime.now(timezone.utc)
        raw_end = coupon.get("end_date")
        if raw_end:
            ed = _parse_dt(raw_end)
            if ed is None:
                logger.warning(f"Coupon {coupon.get('code')} has unparseable end_date {raw_end!r} — rejected")
                return {"valid": False, "error": "بيانات الكوبون غير صالحة — راجع إعداداته"}
            if ed < now:
                return {"valid": False, "error": "انتهت صلاحية الكوبون"}

        # Check min order — p630: الحد الأدنى المسموم (NaN/نص/سالب) يُغلق الكوبون
        # (None المخزَّن صراحة = بلا حد أدنى — دلالة قديمة محفوظة)
        raw_min = coupon.get("min_order", 0)
        min_order = 0.0 if raw_min is None else _safe_num(raw_min)
        if min_order is None or min_order < 0:
            logger.warning(f"Coupon {coupon.get('code')} has invalid min_order {raw_min!r} — rejected")
            return {"valid": False, "error": "بيانات الكوبون غير صالحة — راجع إعداداته"}
        if sub < min_order:
            return {"valid": False, "error": f"الحد الأدنى للطلب: {min_order:,.0f} دج"}

        # Check usage limit — p630: حد/عدّاد مسموم = تجاوز محتمل للحد => إغلاق
        usage_limit = _safe_int(coupon.get("usage_limit"))
        if coupon.get("usage_limit") is not None and usage_limit is None:
            return {"valid": False, "error": "بيانات الكوبون غير صالحة — راجع إعداداته"}
        usage_count = 0 if coupon.get("usage_count") is None else _safe_int(coupon.get("usage_count", 0))
        if usage_count is None or usage_count < 0:
            logger.warning(f"Coupon {coupon.get('code')} has invalid usage_count {coupon.get('usage_count')!r} — rejected")
            return {"valid": False, "error": "بيانات الكوبون غير صالحة — راجع إعداداته"}
        if usage_limit and usage_count >= usage_limit:
            return {"valid": False, "error": "تم استنفاد الكوبون"}

        # Check per-customer limit — نفس العقيدة؛ 0 موروثة تعني «بلا حد» (دلالات قديمة محفوظة)
        if customer_phone and coupon.get("per_customer_limit"):
            pcl = _safe_int(coupon.get("per_customer_limit"))
            if pcl is None:
                return {"valid": False, "error": "بيانات الكوبون غير صالحة — راجع إعداداته"}
            if pcl >= 1:
                customer_usage = await db.coupon_usage.count_documents({
                    "coupon_id": coupon["id"],
                    "customer_phone": customer_phone
                })
                if customer_usage >= pcl:
                    return {"valid": False, "error": "لقد استخدمت هذا الكوبون من قبل"}

        # Check applicable products
        if coupon.get("applies_to") == "products" and product_ids:
            applicable = coupon.get("applicable_ids", [])
            if not isinstance(applicable, list):
                applicable = []
            if not any(pid in applicable for pid in product_ids):
                return {"valid": False, "error": "الكوبون لا ينطبق على هذه المنتجات"}

        # Calculate discount — p630: كل المدخلات معقَّمة، والناتج مقيد بالمجموع
        ctype = coupon.get("type", "percentage")
        discount = 0
        if ctype == "percentage":
            discount = sub * min(cval, 100.0) / 100
            # p630: سقف الخصم المسموم (NaN/نص/سالب) يُغلق الكوبون — لا التفاف على السقف
            raw_md = coupon.get("max_discount")
            if raw_md is not None:
                max_disc = _safe_num(raw_md)
                if max_disc is None or max_disc <= 0:
                    logger.warning(f"Coupon {coupon.get('code')} has invalid max_discount {raw_md!r} — rejected")
                    return {"valid": False, "error": "بيانات الكوبون غير صالحة — راجع إعداداته"}
                discount = min(discount, max_disc)
            discount = min(discount, sub)
        elif ctype == "fixed":
            discount = min(cval, sub)
        elif ctype == "free_shipping":
            discount = -1  # marker for free shipping

        return {
            "valid": True,
            "coupon_id": coupon.get("id", ""),
            "code": coupon.get("code", ""),
            "type": ctype,
            "discount": round(discount, 2) if discount != -1 else 0,
            "free_shipping": discount == -1,
            "message": f"تم تطبيق خصم {discount:,.0f} دج" if discount > 0 else "شحن مجاني!"
        }

    @staticmethod
    async def apply_coupon(db, coupon_id: str, order_id: str,
                          customer_phone: str) -> bool:
        """تسجيل استخدام الكوبون بشكل ذرّي — False عند بلوغ حد الاستخدام"""
        res = await db.coupons.update_one(
            {"id": coupon_id, "is_active": True,
             "$or": [{"usage_limit": None}, {"usage_limit": {"$exists": False}},
                     {"$expr": {"$lt": ["$usage_count", "$usage_limit"]}}]},
            {"$inc": {"usage_count": 1}}
        )
        if res.modified_count == 0:
            logger.warning(f"Coupon {coupon_id} usage limit reached - claim rejected")
            return False
        await db.coupon_usage.insert_one({
            "coupon_id": coupon_id,
            "order_id": order_id,
            "customer_phone": customer_phone,
            "used_at": datetime.now(timezone.utc).isoformat()
        })
        logger.info(f"Coupon {coupon_id} applied to order {order_id}")
        return True

    @staticmethod
    async def get_coupons(db, active_only: bool = True) -> List[Dict[str, Any]]:
        """جلب كل الكوبونات"""
        query = {"is_active": True} if active_only else {}
        coupons = await db.coupons.find(query, {"_id": 0}).to_list(1000)
        return coupons

    @staticmethod
    async def delete_coupon(db, coupon_id: str) -> bool:
        """حذف/تعطيل كوبون"""
        result = await db.coupons.update_one(
            {"id": coupon_id},
            {"$set": {"is_active": False, "deleted_at": datetime.now(timezone.utc).isoformat()}}
        )
        return result.modified_count > 0

coupon_service = CouponService()
