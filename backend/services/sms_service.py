"""Tenant SMS service backed by the configured real HTTP gateway.

p629 (wave 10 — employees & communications, channel-services layer):
  • D1a/D1b — the send path resolved its DB through the GLOBAL
    _TenantDBProxy, which falls back to main_db in background/robot
    context (no tenant ContextVar). Debt/reactivation robots therefore
    read main_db's SMS settings (never configured) and wrote sms_log into
    main_db — reminders silently never sent for CONFIGURED tenants and
    their logs polluted the main database (both measured). send_sms now
    takes the tenant db explicitly; robot callers pass their tdb. Route
    callers inside a request ContextVar keep working via the proxy
    fallback.
  • D8 — caps: phone is a short string (<=32), message truncated to
    MAX_SMS_LEN before reaching the gateway or sms_log (a 100KB message
    reached the provider intact, measured).
"""
import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

MAX_PHONE_LEN = 32
MAX_SMS_LEN = 2000


class SMSService:
    def __init__(self, db=None):
        self.db = db
        self.sent_count = 0

    async def send_sms(self, phone: str, message: str, tenant_db=None) -> bool:
        from config.database import db as ctx_db
        from services.ecom.sms_gateway import get_sms_provider
        from services.ecom.status_sms_service import get_settings

        # p629: explicit tenant db wins (robots pass theirs); the proxy
        # fallback only serves route callers inside a request ContextVar.
        tdb = tenant_db if tenant_db is not None else ctx_db

        # p629 caps — fail closed on an invalid phone, truncate the message.
        if not isinstance(phone, str) or not phone.strip() or \
                len(phone.strip()) > MAX_PHONE_LEN:
            logger.warning("SMS rejected: invalid phone (%r)", str(phone)[:40])
            return False
        phone = phone.strip()
        if not isinstance(message, str):
            message = str(message)
        if len(message) > MAX_SMS_LEN:
            message = message[:MAX_SMS_LEN]

        result = {"success": False, "provider": "unconfigured", "error": "بوابة SMS غير مهيأة"}
        try:
            settings = await get_settings(tdb, for_send=True)
            if settings.get("enabled") and (settings.get("provider") or {}).get("type") == "http":
                result = await get_sms_provider(settings["provider"]).send(phone, message)
            else:
                result["error"] = "خدمة SMS غير مفعّلة أو غير مرتبطة بمزود حقيقي"
            if result.get("success"):
                self.sent_count += 1
            await tdb.sms_log.insert_one({
                "phone": phone, "message": message,
                "status": "sent" if result.get("success") else "failed",
                "provider": result.get("provider"),
                "error": result.get("error"),
                "created_at": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as exc:  # noqa: BLE001 — notification failures must not break sales/repairs
            logger.warning("SMS send failed: %s", type(exc).__name__)
            return False
        return bool(result.get("success"))
