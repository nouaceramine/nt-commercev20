"""Smart Notifications — central helper for auto-generated in-app notifications.

p629 (wave 10 — employees & communications, channel-services layer):
  • D6 — notify_new_order rendered a raw total: a NaN total was stored as
    "بقيمة nan دج" in a notification visible to every admin (measured).
    Amounts/quantities now pass through _safe_num (finite clamp).
  • D7 — notify() had no caps: a 200KB title was stored verbatim
    (measured). Title is truncated to 200 chars, message to 1000, and
    both are coerced to str.
"""
import logging
import math
import uuid
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

MAX_TITLE_LEN = 200
MAX_MSG_LEN = 1000


def _safe_num(v, default: float = 0.0, cap: float = 1e12) -> float:
    """finite-clamped float — poison (str/None/NaN/inf) falls back to default."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(f):
        return default
    return max(min(f, cap), -cap)


def _cap(v, n: int) -> str:
    return str(v if v is not None else "")[:n]


async def notify(db, ntype: str, title: str, message: str, user_id: str = None, link: str = None, extra: dict = None):
    """Insert a notification document. user_id=None means visible to all admins."""
    try:
        doc = {
            "id": str(uuid.uuid4()),
            "type": _cap(ntype, 30),  # info | warning | error | success
            "title": _cap(title, MAX_TITLE_LEN),
            "message": _cap(message, MAX_MSG_LEN),
            "user_id": user_id,
            "link": _cap(link, 500) if link else None,
            "read": False,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        if extra:
            doc.update(extra)
        await db.notifications.insert_one(doc)
        return doc["id"]
    except Exception as e:
        logger.warning("notify failed: %s", e)
        return None


async def notify_new_order(db, order: dict):
    total = _safe_num((order or {}).get("total"))  # p629: no "nan دج" (D6)
    await notify(
        db, "info",
        "طلب جديد",
        f"طلب جديد {_cap((order or {}).get('order_code'), 50)} بقيمة {total:,.0f} دج",
        link="/ecom/orders",
    )


async def notify_low_stock(db, product_name: str, quantity):
    qty = _safe_num(quantity)  # p629: no "nan"
    await notify(
        db, "warning",
        "مخزون منخفض",
        f"المنتج {_cap(product_name, 200)} وصل إلى {qty:,.0f}",
        link="/products",
    )


async def notify_shipment_delivered(db, order: dict):
    await notify(
        db, "success",
        "شحنة وصلت",
        f"تم توصيل الطلب {_cap((order or {}).get('order_code', (order or {}).get('id', '')), 50)}",
        link="/ecom/orders",
    )


async def notify_debt_due(db, customer_name: str, amount):
    amt = _safe_num(amount)  # p629: no "nan دج"
    await notify(
        db, "warning",
        "ديون مستحقة",
        f"تذكير: {_cap(customer_name, 200)} مدين بـ {amt:,.0f} دج",
        link="/customer-debts",
    )
