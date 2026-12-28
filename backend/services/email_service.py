"""Email Service — multi-provider (Resend / SendGrid / Brevo / Mock).

Selection priority:
  1. Explicit preference saved by super-admin in DB ('provider_preference' field).
  2. Auto-fallback: first available key in this order — resend → brevo → sendgrid → mock.

Brevo (formerly Sendinblue) is the recommended provider for Algerian / MENA
tenants because Resend blocks sign-ups from many North-African countries.
Brevo's free tier offers 300 transactional emails per day.

Cached config: settings are pulled from DB once per 30s to avoid hammering
Mongo on every send. Cache is invalidated explicitly when settings change.
"""
import asyncio
import logging
import os
import time

import httpx

logger = logging.getLogger(__name__)

# ── Optional SDK imports — these only matter when their key is configured ──
try:
    import resend  # noqa: F401
    RESEND_AVAILABLE = True
except ImportError:
    RESEND_AVAILABLE = False

try:
    from sendgrid import SendGridAPIClient
    from sendgrid.helpers.mail import Mail
    SENDGRID_AVAILABLE = True
except ImportError:
    SENDGRID_AVAILABLE = False

# Brevo has no Python SDK dep — we call its REST API directly via httpx.
BREVO_AVAILABLE = True
BREVO_API_URL = "https://api.brevo.com/v3/smtp/email"

# ── p536: provider rate-limit guard ─────────────────────────────────────────
# Resend caps at 10 requests/second per API key. Bursty jobs (report_robot
# daily/weekly/monthly reports iterate every active tenant back-to-back) used
# to exceed that cap, and the rejected emails were lost permanently — the send
# returned False with no retry (13 losses observed in prod over 48h).
# A process-wide pacer keeps bursts under the cap, and rate-limit rejections
# are retried with backoff instead of being dropped.
_RATE_LOCK = asyncio.Lock()
_RATE_LAST = 0.0
_RATE_MIN_INTERVAL = 0.12          # ≈8 sends/s per worker — below Resend's 10 req/s cap
_RATE_MAX_RETRIES = 3
_RATE_BACKOFF = (0.6, 1.5, 3.0)


async def _pace_send() -> None:
    """Serialize sends through a min-interval pacer (per worker process)."""
    global _RATE_LAST
    async with _RATE_LOCK:
        wait = _RATE_MIN_INTERVAL - (time.monotonic() - _RATE_LAST)
        if wait > 0:
            await asyncio.sleep(wait)
        _RATE_LAST = time.monotonic()


def _is_rate_limited(exc_text: str) -> bool:
    t = (exc_text or "").lower()
    return "too many requests" in t or "rate limit" in t or "429" in t



# ── p538: reserved test-domain guard ─────────────────────────────────────────
# Test/live waves address RFC-2606/6761 reserved recipients (test@example.com,
# the p486 tenant factory *@example.com, ...). With a real provider key in DB
# settings those sends reached Resend/Brevo and failed there (prod 2026-11-20
# 16:47) — burning real quota on undeliverable addresses. Short-circuit them
# exactly like the mock provider: log at INFO and return True.
_TEST_DOMAINS = {"example.com", "example.org", "example.net"}
_TEST_TLDS = (".test", ".invalid", ".localhost")


def _is_test_recipient(to: str) -> bool:
    """True when the recipient domain is an RFC-reserved test domain."""
    domain = (to or "").rsplit("@", 1)[-1].strip().lower()
    if not domain:
        return False
    if domain in _TEST_DOMAINS or any(domain.endswith(t) for t in _TEST_TLDS):
        return True
    return any(domain.endswith("." + d) for d in _TEST_DOMAINS)

# ── DB settings cache (30s TTL) ─────────────────────────────────────────────
_settings_cache: dict = {"ts": 0.0, "data": None}
_CACHE_TTL = 30.0
_UNCONFIGURED_MOCK_LAST: dict = {}
_UNCONFIGURED_MOCK_LOG_TS: list = [0.0]


async def _load_db_settings() -> dict:
    now = time.time()
    if _settings_cache["data"] is not None and (now - _settings_cache["ts"]) < _CACHE_TTL:
        return _settings_cache["data"]
    try:
        from config.database import main_db
        doc = await main_db.platform_settings.find_one({"_id": "email_settings"}) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to load email settings from DB: %s", exc)
        doc = {}
    _settings_cache["data"] = doc
    _settings_cache["ts"] = now
    return doc


def invalidate_email_settings_cache() -> None:
    _settings_cache["data"] = None
    _settings_cache["ts"] = 0.0


# ── Provider implementations ────────────────────────────────────────────────
class EmailService:
    def __init__(self):
        self._env_resend_key = os.environ.get("RESEND_API_KEY", "").strip()
        self._env_sendgrid_key = os.environ.get("SENDGRID_API_KEY", "").strip()
        self._env_brevo_key = os.environ.get("BREVO_API_KEY", "").strip()
        self._env_sender = os.environ.get("SENDER_EMAIL", "").strip()

    async def _resolved_config(self) -> dict:
        """Merge env vars with optional DB overrides. DB values win."""
        db_settings = await _load_db_settings()
        from services.crypto_fields import decrypt_field as _dec  # p272
        return {
            "resend_key":   (_dec(db_settings.get("resend_api_key"))   or self._env_resend_key   or "").strip(),
            "sendgrid_key": (_dec(db_settings.get("sendgrid_api_key")) or self._env_sendgrid_key or "").strip(),
            "brevo_key":    (_dec(db_settings.get("brevo_api_key"))    or self._env_brevo_key    or "").strip(),  # p272
            "sender":       (db_settings.get("sender_email")     or self._env_sender       or "onboarding@resend.dev").strip(),
            "preference":   (db_settings.get("provider_preference") or "auto").strip().lower(),
        }

    @staticmethod
    def _pick_provider(cfg: dict) -> str:
        """Honour user preference if set & available, else auto-fallback."""
        pref = cfg["preference"]
        # Explicit choice ('resend', 'sendgrid', 'brevo', 'mock')
        if pref == "mock":
            return "mock"
        if pref == "resend" and RESEND_AVAILABLE and cfg["resend_key"]:
            return "resend"
        if pref == "sendgrid" and SENDGRID_AVAILABLE and cfg["sendgrid_key"]:
            return "sendgrid"
        if pref == "brevo" and cfg["brevo_key"]:
            return "brevo"
        # Auto-fallback chain — Brevo prioritised over Resend for MENA-region tenants.
        if cfg["brevo_key"]:
            return "brevo"
        if RESEND_AVAILABLE and cfg["resend_key"]:
            return "resend"
        if SENDGRID_AVAILABLE and cfg["sendgrid_key"]:
            return "sendgrid"
        return "mock"

    async def _provider(self) -> str:
        return self._pick_provider(await self._resolved_config())

    # ── Send paths ─────────────────────────────────────────────────────────
    async def _send_via_resend(self, to: str, subject: str, html: str, cfg: dict) -> bool:
        import resend as _r
        _r.api_key = cfg["resend_key"]
        _sender = cfg["sender"]
        _from = _sender if "<" in _sender else f"NT Commerce <{_sender}>"  # p157: display name
        params = {"from": _from, "to": [to], "subject": subject, "html": html}
        for attempt in range(_RATE_MAX_RETRIES + 1):
            try:
                await _pace_send()  # p536: stay under the 10 req/s provider cap
                res = await asyncio.to_thread(_r.Emails.send, params)
                _eid = (res or {}).get("id")
                logger.info("Resend email sent to %s (id=%s)", to, _eid)
                # p545: API-accepted != delivered — a past bounce puts the
                # recipient on Resend's suppression list and every later send
                # is silently swallowed (last_event=suppressed). Verify the
                # event shortly after; on suppression remove it once, resend
                # once, then alert instead of looping forever.
                if _eid:
                    try:
                        asyncio.get_running_loop().create_task(
                            self._verify_resend_delivery(_eid, to, subject, html, cfg)
                        )
                    except RuntimeError:
                        pass  # no running loop (sync caller) — skip the check
                return True
            except Exception as exc:
                if attempt < _RATE_MAX_RETRIES and _is_rate_limited(str(exc)):
                    backoff = _RATE_BACKOFF[min(attempt, len(_RATE_BACKOFF) - 1)]
                    logger.warning("Resend rate-limited for %s — retry %d in %.1fs",
                                   to, attempt + 1, backoff)
                    await asyncio.sleep(backoff)
                    continue
                logger.error("Resend send failed: %s", exc)
                return False


    # ── p545: post-send delivery verification (suppression auto-recovery) ──
    async def _verify_resend_delivery(self, email_id: str, to: str, subject: str,
                                      html: str, cfg: dict, retried: bool = False) -> None:
        """Check the real delivery event a few seconds after an accepted send.
        last_event=suppressed means a historical bounce blacklisted the address;
        clear the suppression entry ONCE and resend ONCE. Anything worse lands
        in main_db.email_delivery_failures for super-admin follow-up."""
        try:
            await asyncio.sleep(8)
            headers = {"Authorization": f"Bearer {cfg['resend_key']}"}
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.get(f"https://api.resend.com/emails/{email_id}", headers=headers)
                if r.status_code != 200:
                    return
                event = (r.json() or {}).get("last_event")
            if event in (None, "queued", "sent", "delivered", "opened", "clicked"):
                return
            logger.warning("Resend delivery event for %s: %s (email_id=%s)", to, event, email_id)
            if event == "suppressed" and not retried:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    d = await client.delete(f"https://api.resend.com/suppressions/{to}", headers=headers)
                if d.status_code in (200, 204, 404):
                    logger.info("Resend suppression cleared for %s — resending once", to)
                    import resend as _r
                    _r.api_key = cfg["resend_key"]
                    _sender = cfg["sender"]
                    _from = _sender if "<" in _sender else f"NT Commerce <{_sender}>"
                    await _pace_send()
                    res = await asyncio.to_thread(
                        _r.Emails.send,
                        {"from": _from, "to": [to], "subject": subject, "html": html},
                    )
                    new_id = (res or {}).get("id")
                    if new_id:
                        await self._verify_resend_delivery(new_id, to, subject, html, cfg, retried=True)
                    return
            # genuine failure (bounce of a real mailbox, repeated suppression, …)
            try:
                from config.database import main_db
                from datetime import datetime, timezone
                await main_db.email_delivery_failures.update_one(
                    {"email": to},
                    {"$set": {"email": to, "last_event": event, "subject": subject,
                              "email_id": email_id, "at": datetime.now(timezone.utc).isoformat()},
                     "$inc": {"count": 1}},
                    upsert=True,
                )
            except Exception:
                pass
            logger.error("Resend delivery FAILED for %s (event=%s) — recorded for admin follow-up", to, event)
        except Exception as exc:  # noqa: BLE001 — watchdog must never crash the sender
            logger.warning("p545 delivery check error: %s", type(exc).__name__)

    async def _send_via_sendgrid(self, to: str, subject: str, html: str, cfg: dict) -> bool:
        for attempt in range(_RATE_MAX_RETRIES + 1):
            try:
                await _pace_send()  # p536
                message = Mail(from_email=cfg["sender"], to_emails=to, subject=subject, html_content=html)
                sg = SendGridAPIClient(cfg["sendgrid_key"])
                await asyncio.to_thread(sg.send, message)
                logger.info("SendGrid email sent to %s: %s", to, subject)
                return True
            except Exception as exc:
                if attempt < _RATE_MAX_RETRIES and _is_rate_limited(str(exc)):
                    backoff = _RATE_BACKOFF[min(attempt, len(_RATE_BACKOFF) - 1)]
                    logger.warning("SendGrid rate-limited for %s — retry %d in %.1fs",
                                   to, attempt + 1, backoff)
                    await asyncio.sleep(backoff)
                    continue
                logger.error("SendGrid send failed: %s", exc)
                return False

    async def _send_via_brevo(self, to: str, subject: str, html: str, cfg: dict) -> bool:
        """Brevo (Sendinblue) — direct REST call. Works from Algeria/MENA."""
        sender_email = cfg["sender"]
        # Brevo expects {sender: {email, name?}, to: [{email, name?}], subject, htmlContent}
        payload = {
            "sender":      {"email": sender_email, "name": "NT Commerce"},
            "to":          [{"email": to}],
            "subject":     subject,
            "htmlContent": html,
        }
        headers = {
            "api-key": cfg["brevo_key"],
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        for attempt in range(_RATE_MAX_RETRIES + 1):
            try:
                await _pace_send()  # p536
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.post(BREVO_API_URL, headers=headers, json=payload)
                if resp.status_code in (200, 201, 202):
                    msg_id = (resp.json() or {}).get("messageId", "?")
                    logger.info("Brevo email sent to %s (messageId=%s)", to, msg_id)
                    return True
                if resp.status_code == 429 and attempt < _RATE_MAX_RETRIES:
                    backoff = _RATE_BACKOFF[min(attempt, len(_RATE_BACKOFF) - 1)]
                    logger.warning("Brevo rate-limited (429) for %s — retry %d in %.1fs",
                                   to, attempt + 1, backoff)
                    await asyncio.sleep(backoff)
                    continue
                logger.error("Brevo HTTP %s: %s", resp.status_code, resp.text[:300])
                return False
            except Exception as exc:
                logger.error("Brevo send crashed: %s", exc)
                return False

    async def send_email(self, to: str, subject: str, html: str) -> bool:
        if _is_test_recipient(to):  # p538: never fire a real provider at test domains
            logger.info("[EMAIL-GUARD] reserved test-domain recipient suppressed: to=%s subject=%s", to, subject)
            return True
        cfg = await self._resolved_config()
        provider = self._pick_provider(cfg)
        if provider == "resend":
            return await self._send_via_resend(to, subject, html, cfg)
        if provider == "sendgrid":
            return await self._send_via_sendgrid(to, subject, html, cfg)
        if provider == "brevo":
            return await self._send_via_brevo(to, subject, html, cfg)
        # mock — log only. P680: if mock was NOT explicitly chosen, missing provider keys
        # is an email outage — record it (throttled per recipient) for super-admin follow-up.
        if cfg.get("preference") != "mock" and not to.lower().endswith("@nt-commerce.net"):
            import time as _time
            _now = _time.time()
            if _now - _UNCONFIGURED_MOCK_LAST.get(to.lower(), 0.0) > 3600:
                _UNCONFIGURED_MOCK_LAST[to.lower()] = _now
                try:
                    from config.database import main_db as _mdb
                    from datetime import datetime as _dt, timezone as _tz
                    await _mdb.email_delivery_failures.update_one(
                        {"email": to},
                        {"$set": {"email": to, "last_event": "provider_not_configured", "subject": subject,
                                  "at": _dt.now(_tz.utc).isoformat()},
                         "$inc": {"count": 1}},
                        upsert=True,
                    )
                except Exception:
                    pass
            if _now - _UNCONFIGURED_MOCK_LOG_TS[0] > 600:
                _UNCONFIGURED_MOCK_LOG_TS[0] = _now
                logger.error("EMAIL OUTAGE: no email provider key configured (provider=mock, preference=%s) — real emails are NOT delivered (sample to=%s subject=%s)", cfg.get("preference"), to, subject)
        logger.info("[EMAIL-MOCK] provider=none to=%s subject=%s", to, subject)
        return True


def should_send_automated_tenant_email(tenant: dict, email: str) -> bool:
    """P681: policy for AUTOMATED bulk/notice emails to tenants (daily/weekly reports,
    subscription expiry notices). Never fire at platform-owned demo mailboxes
    (@nt-commerce.net) or test/TEST-* tenants — protects Resend domain reputation
    and prevents bounce loops on intentional suppression entries."""
    if not isinstance(tenant, dict):
        return False
    em = (email or "").strip().lower()
    if not em or "@" not in em:
        return False
    if em.endswith("@nt-commerce.net"):
        return False
    if tenant.get("is_test") or tenant.get("is_permanent_test"):
        return False
    if str(tenant.get("name") or "").upper().startswith("TEST-"):
        return False
    return True


# Module-level convenience wrapper used by other routers.
# Accepts either `html=` or `body=` (plain-text body is auto-wrapped in <pre>).
_default_service = EmailService()


async def send_email(to: str, subject: str, html: str = "", body: str = "") -> bool:
    if not to:
        raise ValueError("recipient email is required")
    content = html or f"<pre style='font-family: Arial, sans-serif; white-space: pre-wrap;'>{body}</pre>"
    return await _default_service.send_email(to=to, subject=subject, html=content)


async def get_active_provider() -> str:
    """DB-aware active provider name (p53) — reflects the super-admin's saved
    preference / configured keys, falling back to env-only detection."""
    try:
        cfg = await _default_service._resolved_config()
        return _default_service._pick_provider(cfg)
    except Exception:  # noqa: BLE001
        return get_email_provider()


def get_email_provider() -> str:
    """Public helper for diagnostics — env-only (no DB lookup)."""
    if os.environ.get("BREVO_API_KEY"):
        return "brevo"
    if RESEND_AVAILABLE and os.environ.get("RESEND_API_KEY"):
        return "resend"
    if SENDGRID_AVAILABLE and os.environ.get("SENDGRID_API_KEY"):
        return "sendgrid"
    return "mock"


async def get_email_provider_async() -> str:
    """DB-aware provider lookup — reflects super-admin runtime overrides."""
    return await _default_service._provider()


__all__ = [
    "EmailService",
    "send_email",
    "get_email_provider",
    "get_email_provider_async",
    "invalidate_email_settings_cache",
    "should_send_automated_tenant_email",
    "RESEND_AVAILABLE",
    "SENDGRID_AVAILABLE",
    "BREVO_AVAILABLE",
]
