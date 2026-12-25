# -*- coding: utf-8 -*-
"""p654/F1: دفتر حركات المخزون المركزي (stock_movements).

كل تغيير كمية (بيع/استهلاك وصفة، شراء وارد، هالك، وجبة موظف، إرجاع، تسوية)
يُسجَّل هنا كوثيقة append-only: من، ماذا، كم، قبل/بعد، وبتكلفة كم.

مبادئ:
- إضافي بحت: لا يغيّر أي منطق قائم — الرصيد الفعلي يبقى products.quantity.
- يُستدعى داخل نفس معاملة العملية الأصلية عند توفرها (ذرّية معها).
- القيم المسمومة (غير المنتهية) تُرفض قبل الكتابة (fail closed).
"""
import math
import uuid
from datetime import datetime, timezone

SOURCES = ("sale", "purchase", "waste", "staff_meal", "return", "adjust")


def _movement_doc(*, product_id, change, qty_after, source,
                  reference_id=None, unit_cost=None, created_by=None,
                  note=None, now=None):
    """باني نقي لوثيقة الحركة — قابل للاختبار. change موجب=دخول/سالب=خروج."""
    if not product_id or not isinstance(product_id, str):
        raise ValueError("product_id مطلوب")
    ch = float(change)
    if not math.isfinite(ch) or ch == 0:
        raise ValueError("تغيير الكمية يجب أن يكون رقمًا منتهيًا غير صفري")
    qa = float(qty_after)
    if not math.isfinite(qa):
        raise ValueError("الرصيد بعد الحركة غير منتهٍ")
    uc = None
    if unit_cost is not None:
        uc = float(unit_cost)
        if not math.isfinite(uc):
            raise ValueError("تكلفة الوحدة غير منتهية")
    return {
        "id": "smv_" + uuid.uuid4().hex[:12],
        "product_id": product_id,
        "change": ch,
        "qty_before": round(qa - ch, 4),
        "qty_after": qa,
        "source": source if source in SOURCES else "adjust",
        "reference_id": reference_id or None,
        "unit_cost": uc,
        "total_cost": (round(abs(ch) * uc, 2) if uc is not None else None),
        "note": (note or "").strip() or None,
        "created_by": created_by or None,
        "created_at": now or datetime.now(timezone.utc).isoformat(),
    }


async def record_movement(db, *, product_id, change, source,
                          reference_id=None, unit_cost=None,
                          created_by=None, note=None, session=None):
    """يسجّل حركة مخزون بعد خصم/إضافة ناجحة.

    يُستدعى بعد تحديث الرصيد (فالرصيد الحالي = qty_after).
    يرجع وثيقة الحركة المكتوبة؛ يرمي ValueError على قيمة فاسدة."""
    prod = await db.products.find_one(
        {"id": product_id}, {"_id": 0, "quantity": 1}, session=session)
    qty_after = float((prod or {}).get("quantity") or 0)
    doc = _movement_doc(
        product_id=product_id, change=change, qty_after=qty_after,
        source=source, reference_id=reference_id, unit_cost=unit_cost,
        created_by=created_by, note=note)
    await db.stock_movements.insert_one(dict(doc), session=session)
    return doc
