"""
WhatsApp Notification Service
إشعارات تلقائية عبر WhatsApp للطلبات

p629 (wave 10 — employees & communications, channel-services layer):
  • D2 — product lines were joined with a literal "\\n" so every live
    order confirmation displayed backslash-n (measured).
  • D3 — products_text built price*qty with no guard: a legacy STRING
    quantity raised TypeError and the confirmation was silently lost
    (measured). All numbers now pass through _safe_num (finite clamp).
  • D4a/D4b — NaN totals rendered "nan دج" in live messages (measured).
    Totals are finite-clamped before formatting.
  • D4c — caps: customer/product names truncated to 100 chars and the
    outgoing message to MAX_MSG_LEN (a 200KB name reached the gateway
    payload intact, measured).
"""
import math
import os
import logging
from typing import Optional, Dict, Any

import requests
import asyncio

logger = logging.getLogger(__name__)

MAX_NAME_LEN = 100
MAX_MSG_LEN = 2000
MAX_TRACKING_LEN = 500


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


class WhatsAppService:
    """WhatsApp Business API / Local Gateway"""

    def __init__(self):
        # يمكن استخدام WhatsApp Business API أو بوابة محلية
        self.api_url = os.environ.get("WHATSAPP_API_URL", "")
        self.api_key = os.environ.get("WHATSAPP_API_KEY", "")
        self.enabled = bool(self.api_url and self.api_key)

    async def send_message(self, phone: str, message: str) -> Dict[str, Any]:
        """إرسال رسالة WhatsApp"""
        if not self.enabled:
            logger.warning("WhatsApp not configured")
            return {"sent": False, "error": "Not configured"}

        # p629 caps: a phone must be a non-empty string; message truncated.
        if not isinstance(phone, str) or not phone.strip():
            logger.warning("WhatsApp rejected: invalid phone (%r)", str(phone)[:40])
            return {"sent": False, "error": "invalid phone"}
        if not isinstance(message, str):
            message = str(message)
        if len(message) > MAX_MSG_LEN:
            message = message[:MAX_MSG_LEN]

        try:
            # تنظيف رقم الهاتف (إضافة 213 إذا لم يكن موجوداً)
            clean_phone = phone.replace(" ", "").replace("-", "")
            if not clean_phone.startswith("+") and not clean_phone.startswith("213"):
                clean_phone = "213" + clean_phone.lstrip("0")

            payload = {
                "phone": clean_phone,
                "message": message,
                "api_key": self.api_key
            }

            response = await asyncio.to_thread(
                requests.post,
                self.api_url,
                json=payload,
                timeout=15,
            )

            result = {
                "sent": response.status_code == 200,
                "status": response.status_code,
                "response": response.json() if response.status_code == 200 else response.text
            }

            logger.info(f"WhatsApp to {phone}: {result['sent']}")
            return result

        except Exception as e:
            logger.error(f"WhatsApp error: {e}")
            return {"sent": False, "error": str(e)}

    async def send_order_confirmation(self, phone: str, order_number: str,
                                       customer_name: str, total: float,
                                       products: list) -> Dict[str, Any]:
        """رسالة تأكيد الطلب"""
        # p629: every number through _safe_num — a legacy STRING qty/price or
        # NaN total can no longer crash the builder or leak "nan دج" (D3/D4).
        lines = []
        for p in products[:5]:
            pd = p if isinstance(p, dict) else {}
            qty = _safe_num(pd.get("quantity"), default=0.0)
            price = _safe_num(pd.get("price"), default=0.0)
            line = max(min(qty * price, 1e12), -1e12)
            lines.append(
                f"• {_cap(pd.get('name'), MAX_NAME_LEN) or 'منتج'} × {qty:,.0f} = {line:,.0f} دج"
            )
        products_text = "\n".join(lines)  # p629: real newline, not literal "\\n" (D2)

        message = f"""🎉 تم استلام طلبك بنجاح!

مرحباً {_cap(customer_name, MAX_NAME_LEN)}،

رقم طلبك: #{_cap(order_number, 50)}

الإجمالي: {_safe_num(total):,.0f} دج

📦 المنتجات:
{products_text}

سنتواصل معك قريباً لتأكيد الطلب.

شكراً لثقتك! 🙏"""

        return await self.send_message(phone, message)

    async def send_shipping_update(self, phone: str, order_number: str,
                                    status: str, tracking_url: Optional[str] = None) -> Dict[str, Any]:
        """تحديث حالة الشحن"""
        status_messages = {
            "pending": "⏳ طلبك قيد المراجعة",
            "processing": "📦 جاري تجهيز طلبك",
            "shipped": "🚚 طلبك خرج للتوصيل!",
            "delivered": "✅ تم توصيل طلبك بنجاح",
            "cancelled": "❌ تم إلغاء طلبك"
        }

        msg = status_messages.get(status, f"📦 حالة طلبك: {_cap(status, 50)}")

        message = f"""{msg}

رقم الطلب: #{_cap(order_number, 50)}

{_cap(tracking_url, MAX_TRACKING_LEN) if tracking_url else ""}

شكراً لثقتك! 🙏"""

        return await self.send_message(phone, message)

    async def send_delivery_reminder(self, phone: str, order_number: str,
                                     delivery_date: str) -> Dict[str, Any]:
        """تذكير قبل التوصيل بـ 24 ساعة"""
        message = f"""📦 تذكير بالتوصيل

رقم طلبك: #{_cap(order_number, 50)}

سيتم توصيل طلبك غداً إن شاء الله ({_cap(delivery_date, 100)}).

يرجى التأكد من تواجدك في العنوان المسجل.

شكراً! 🙏"""

        return await self.send_message(phone, message)

    async def send_cod_confirmation(self, phone: str, order_number: str,
                                   total: float) -> Dict[str, Any]:
        """طلب تأكيد الدفع عند الاستلام"""
        message = f"""💰 تأكيد طلب COD

رقم طلبك: #{_cap(order_number, 50)}
المبلغ: {_safe_num(total):,.0f} دج (عند الاستلام)

هل تؤكد استلام الطلب؟

رد بـ "نعم" للتأكيد."""

        return await self.send_message(phone, message)

# Singleton
whatsapp_service = WhatsAppService()
