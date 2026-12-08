"""
WhatsApp Business API Integration Routes
Handles incoming/outgoing WhatsApp messages for accounting tasks
"""
from fastapi import APIRouter, HTTPException, Depends, Request, Query
from pydantic import BaseModel, Field
from typing import Optional, List
from datetime import datetime, timezone
import uuid
import logging
import os
import time
from pymongo.errors import DuplicateKeyError, PyMongoError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/whatsapp", tags=["WhatsApp"])


class WhatsAppConfig(BaseModel):
    # p592-006: unbounded config strings — a 1MB verify_token/webhook_url and
    # a 50k-item allowed_commands list were stored verbatim (P578-007 class).
    phone_number_id: str = Field(default="", max_length=100)
    access_token: str = Field(default="", max_length=500)
    verify_token: str = Field(default="", max_length=200)
    webhook_url: str = Field(default="", max_length=500)
    is_active: bool = False
    auto_reply: bool = True
    allowed_commands: List[str] = Field(
        default=["expense", "invoice", "balance", "report"], max_length=50)


class WhatsAppMessage(BaseModel):
    to: str
    message: str
    message_type: str = "text"


class WhatsAppCommandResult(BaseModel):
    command: str
    success: bool
    message: str
    data: Optional[dict] = None


COMMAND_MAP = {
    "مصروف": "expense",
    "فاتورة": "invoice",
    "رصيد": "balance",
    "تقرير": "report",
    "مبيعات": "sales",
    "expense": "expense",
    "invoice": "invoice",
    "balance": "balance",
    "report": "report",
    "sales": "sales",
}


def parse_whatsapp_command(text) -> dict:
    """Parse incoming WhatsApp message into a command (type-safe)."""
    if not isinstance(text, str):
        return {"command": "unknown", "args": "", "raw": ""}
    text = text.strip()
    parts = text.split(maxsplit=1)
    command_word = parts[0].lower() if parts else ""
    args = parts[1] if len(parts) > 1 else ""

    command = COMMAND_MAP.get(command_word, None)
    if not command:
        return {"command": "unknown", "args": text, "raw": text}

    return {"command": command, "args": args, "raw": text}


async def find_config_by_verify_token(db, token):
    """p585-004: look up a webhook verify token. The webhook proxy falls back
    to main_db where tenant configs never live — scan per-tenant DBs too, so
    Meta verification can actually succeed for a configured tenant."""
    cfg = await db.whatsapp_config.find_one({"verify_token": token}, {"_id": 0})
    if cfg:
        return cfg
    from config.database import client, main_db
    tenants = await main_db.saas_tenants.find(
        {"is_active": {"$ne": False}}, {"_id": 0, "id": 1, "db_name": 1}).to_list(500)
    for t in tenants:
        dbn = t.get("db_name") or "tenant_" + t["id"].replace("-", "_")
        cfg = await client[dbn].whatsapp_config.find_one(
            {"verify_token": token}, {"_id": 0})
        if cfg:
            return cfg
    return None


async def resolve_tenant_by_phone_id(phone_number_id: str):
    """Map a Meta phone_number_id to its tenant (p518 webhook attribution).

    Webhook calls carry no auth, so the injected db proxy falls back to main_db;
    without resolving, incoming messages were orphaned where no tenant reader
    could ever see them. Returns (tenant_id, tenant_db) or (None, None).
    """
    from config.database import client, main_db
    if not phone_number_id:
        return None, None
    tenants = await main_db.saas_tenants.find(
        {"is_active": {"$ne": False}}, {"_id": 0, "id": 1, "db_name": 1}).to_list(500)
    for t in tenants:
        dbn = t.get("db_name") or "tenant_" + t["id"].replace("-", "_")
        tdb = client[dbn]
        for coll in ("whatsapp_config", "whatsapp_integration_settings"):
            cfg = await tdb[coll].find_one(
                {"phone_number_id": phone_number_id}, {"_id": 0, "tenant_id": 1})
            if cfg:
                return t["id"], tdb
    return None, None


def create_whatsapp_routes(db, get_current_user) -> dict:
    from utils.permissions import create_cashier_block
    block_cashier = create_cashier_block(get_current_user)  # p531: /whatsapp hidden from cashier in UI
    """Create WhatsApp routes with dependencies"""

    _wa_idx = set()

    async def _ensure_whatsapp_indexes():
        """p550: lazy per-tenant unique indexes behind the two check-then-write
        races (first config read, template name). create_index is idempotent; a
        legacy duplicate only logs and the writers still stay correct where the
        index exists."""
        name = getattr(db, "name", None)
        if not name or name in _wa_idx:
            return
        _wa_idx.add(name)
        for coll, keys, kw in (
            ("whatsapp_config", [("tenant_id", 1)],
             {"unique": True, "name": "p550_whatsapp_config_tenant"}),
            ("whatsapp_templates", [("name", 1)],
             {"unique": True, "partialFilterExpression": {"name": {"$gt": ""}},
              "name": "p550_whatsapp_template_name"}),
        ):
            try:
                await db[coll].create_index(keys, **kw)
            except PyMongoError as exc:
                logger.warning("p550 whatsapp index %s on %s: %s", coll, name, exc)

    @router.get("/config")
    async def get_whatsapp_config(current_user: dict = Depends(block_cashier)):  # p531
        tenant_id = current_user.get("tenant_id")
        if not tenant_id:
            raise HTTPException(status_code=403, detail="Tenant access required")

        await _ensure_whatsapp_indexes()
        config = await db.whatsapp_config.find_one(
            {"tenant_id": tenant_id}, {"_id": 0}
        )
        if not config:
            config = {
                "tenant_id": tenant_id,
                "phone_number_id": "",
                "access_token": "",
                "verify_token": str(uuid.uuid4())[:8],
                "is_active": False,
                "auto_reply": True,
                "allowed_commands": ["expense", "invoice", "balance", "report", "sales"],
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            try:
                await db.whatsapp_config.insert_one(config)
            except DuplicateKeyError:  # p550: concurrent first read — re-read the winner
                config = await db.whatsapp_config.find_one(
                    {"tenant_id": tenant_id}, {"_id": 0}) or config
            config.pop("_id", None)

        # Mask access token (p298: stored AES-256-GCM encrypted — decrypt to mask;
        # decrypt_field passes legacy plaintext through unchanged)
        if config.get("access_token"):
            from services.crypto_fields import decrypt_field as _df
            plain = _df(config["access_token"]) or ""
            config["access_token"] = (plain[:8] + "...") if plain else ""
        return config

    @router.put("/config")
    async def update_whatsapp_config(
        config_data: WhatsAppConfig,
        current_user: dict = Depends(block_cashier)  # p531,
    ):
        tenant_id = current_user.get("tenant_id")
        if not tenant_id:
            raise HTTPException(status_code=403, detail="Tenant access required")

        update_data = config_data.model_dump()
        # p592-006: per-command cap — the list cap alone lets one 1MB command
        # string through.
        if any(not isinstance(c, str) or len(c) > 50
               for c in update_data.get("allowed_commands", [])):
            raise HTTPException(status_code=400, detail="أمر غير صالح")
        update_data["tenant_id"] = tenant_id
        update_data["updated_at"] = datetime.now(timezone.utc).isoformat()

        # p298: encrypt access_token at rest; never persist the masked echo
        # ("EAA12345...") that GET returns — keep the stored value instead.
        tok = update_data.get("access_token") or ""
        if tok.endswith("..."):
            existing = await db.whatsapp_config.find_one(
                {"tenant_id": tenant_id}, {"_id": 0, "access_token": 1}
            )
            update_data["access_token"] = (existing or {}).get("access_token", "")
        elif tok:
            from services.crypto_fields import encrypt_field as _ef
            update_data["access_token"] = _ef(tok)

        await _ensure_whatsapp_indexes()
        try:
            await db.whatsapp_config.update_one(
                {"tenant_id": tenant_id}, {"$set": update_data}, upsert=True
            )
        except DuplicateKeyError:  # p550: concurrent upsert — settle on the winner
            await db.whatsapp_config.update_one(
                {"tenant_id": tenant_id}, {"$set": update_data})
        return {"success": True, "message": "تم تحديث إعدادات WhatsApp بنجاح"}

    @router.get("/webhook")
    async def verify_webhook(request: Request):
        """WhatsApp webhook verification endpoint"""
        params = request.query_params
        mode = params.get("hub.mode")
        token = params.get("hub.verify_token")
        challenge = params.get("hub.challenge")

        # p585-004: tenant configs live in per-tenant DBs, not the fallback
        # proxy DB — a CORRECT token used to fail verification (403), and
        # int(challenge) 500'd on a non-numeric challenge.
        config = await find_config_by_verify_token(db, token) if token else None
        if mode == "subscribe" and config:
            try:
                return int(challenge)
            except (TypeError, ValueError):
                raise HTTPException(status_code=403, detail="Invalid challenge")
        raise HTTPException(status_code=403, detail="Verification failed")

    @router.post("/webhook")
    async def receive_webhook(request: Request):
        """Process incoming WhatsApp messages"""
        from services.ecom.webhook_security import read_signed_body, decode_json_body, verify_meta_signature
        raw_body = await read_signed_body(request)
        app_secret = os.environ.get("WHATSAPP_APP_SECRET", "")
        if not app_secret:
            raise HTTPException(status_code=503, detail="WHATSAPP_APP_SECRET is not configured")
        if not verify_meta_signature(raw_body, request.headers.get("X-Hub-Signature-256", ""), app_secret):
            raise HTTPException(status_code=401, detail="Webhook signature verification failed")
        body = decode_json_body(raw_body)
        
        try:
            # p518: iterate ALL entries/changes (was [0] only), attribute the
            # message to its tenant via metadata.phone_number_id, and dedupe on
            # Meta retries via a deterministic id
            for entry in body.get("entry", []):
                for change in entry.get("changes", []):
                    value = change.get("value", {})
                    phone_id = (value.get("metadata") or {}).get("phone_number_id", "")
                    tenant_id, tdb = await resolve_tenant_by_phone_id(phone_id)
                    if tdb is None:
                        # p518: no tenant claims this phone_number_id — the message
                        # has no possible reader; log and skip instead of orphaning
                        logger.warning(f"WhatsApp webhook: unattributed phone_number_id={phone_id}")
                        continue
                    messages = value.get("messages", [])
                    if not isinstance(messages, list):
                        continue
                    for msg in messages:
                        try:
                            if not isinstance(msg, dict):
                                continue
                            sender = msg.get("from") if isinstance(msg.get("from"), str) else ""
                            text_obj = msg.get("text")
                            raw_text = text_obj.get("body") if isinstance(text_obj, dict) else ""
                            # p625-012: body={} used to raise AttributeError
                            # and skip every later valid message in the signed
                            # batch. Bound the stored text as well.
                            text = raw_text[:5000] if isinstance(raw_text, str) else ""
                            msg_type = msg.get("type") if isinstance(msg.get("type"), str) else "text"
                            msg_type = msg_type[:50]

                            # Parse command
                            parsed = parse_whatsapp_command(text)

                            # Log incoming message
                            msg_id = msg.get("id") if isinstance(msg.get("id"), str) else ""
                            dedupe_id = f"wa:{msg_id}" if msg_id else str(uuid.uuid4())
                            message_log = {
                                "_id": dedupe_id,  # deterministic _id → Meta retries dedupe
                                "id": dedupe_id,
                                "tenant_id": tenant_id,
                                "direction": "incoming",
                                "from": sender,
                                "message": text,
                                "message_type": msg_type,
                                "parsed_command": parsed,
                                "status": "received",
                                "created_at": datetime.now(timezone.utc).isoformat(),
                            }
                            try:
                                await tdb.whatsapp_messages.insert_one(message_log)
                            except DuplicateKeyError:
                                pass  # Meta retry of an already-stored message
                        except Exception as msg_exc:
                            logger.warning(f"WhatsApp webhook message skipped: {msg_exc}")
                            continue

        except Exception as e:
            logger.error(f"WhatsApp webhook error: {e}")

        return {"status": "ok"}

    @router.get("/messages")
    async def get_messages(
        limit: int = Query(50, ge=1, le=200),  # p585-003: negative limits crashed pymongo (500)
        direction: Optional[str] = None,
        current_user: dict = Depends(block_cashier)  # p531,
    ):
        tenant_id = current_user.get("tenant_id")
        if not tenant_id:
            raise HTTPException(status_code=403, detail="Tenant access required")

        query = {"tenant_id": tenant_id}
        if direction:
            query["direction"] = direction

        messages = await db.whatsapp_messages.find(
            query, {"_id": 0}
        ).sort("created_at", -1).limit(limit).to_list(limit)
        return messages

    @router.get("/stats")
    async def get_whatsapp_stats(current_user: dict = Depends(block_cashier)):  # p531
        tenant_id = current_user.get("tenant_id")
        if not tenant_id:
            raise HTTPException(status_code=403, detail="Tenant access required")

        pipeline = [
            {"$match": {"tenant_id": tenant_id}},
            {"$group": {
                "_id": "$direction",
                "count": {"$sum": 1}
            }}
        ]
        results = await db.whatsapp_messages.aggregate(pipeline).to_list(10)
        
        stats = {"incoming": 0, "outgoing": 0, "total": 0}
        for r in results:
            stats[r["_id"]] = r["count"]
            stats["total"] += r["count"]

        config = await db.whatsapp_config.find_one(
            {"tenant_id": tenant_id}, {"_id": 0, "is_active": 1}
        )
        stats["is_active"] = config.get("is_active", False) if config else False
        return stats

    # ── Message templates (قوالب الرسائل) ──
    class TemplateBody(BaseModel):
        # p585-005: unbounded name/body/variables grew documents toward the
        # 16MB BSON cap (the P578-007 / P577-009 class).
        name: str = Field(max_length=200)
        category: str = Field(default="general", max_length=50)
        body: str = Field(max_length=2000)
        variables: List[str] = Field(default=[], max_length=20)
        is_active: bool = True

    @router.get("/templates")
    async def list_templates(current_user: dict = Depends(block_cashier)):  # p531
        return await db.whatsapp_templates.find({}, {"_id": 0}).to_list(200)

    def _require_template_admin(user: dict):
        # p518: templates shape business messaging — admin/manager only
        if user.get("role") not in ("admin", "manager", "tenant_admin", "super_admin"):
            raise HTTPException(status_code=403, detail="إدارة القوالب متاحة للإدارة فقط")

    @router.post("/templates", status_code=201)
    async def create_template(tpl: TemplateBody, current_user: dict = Depends(get_current_user)):
        _require_template_admin(current_user)
        name = (tpl.name or "").strip()
        body = (tpl.body or "").strip()
        if not name or not body:
            raise HTTPException(status_code=400, detail="اسم القالب ونصه مطلوبان")
        # p550: the unique index alone cannot win the FIRST race — four uvicorn
        # workers may all insert before the lazy build lands (the build then
        # fails on those very duplicates). Serialize the name claim through the
        # always-unique _id of a tiny lock collection; the index remains the
        # steady-state guard once it exists.
        lock_id = "name:" + name
        lock = {"_id": lock_id, "expires_at": time.time() + 60}
        try:
            await db.whatsapp_template_locks.insert_one(lock)
        except DuplicateKeyError:
            await db.whatsapp_template_locks.delete_one(
                {"_id": lock_id, "expires_at": {"$lt": time.time()}})
            try:
                await db.whatsapp_template_locks.insert_one(lock)
            except DuplicateKeyError:
                raise HTTPException(status_code=400, detail="يوجد قالب بهذا الاسم")
        try:
            await _ensure_whatsapp_indexes()
            if await db.whatsapp_templates.find_one({"name": name}):
                raise HTTPException(status_code=400, detail="يوجد قالب بهذا الاسم")
            doc = {"id": str(uuid.uuid4()), **tpl.model_dump(),
                   "created_at": datetime.now(timezone.utc).isoformat()}
            doc["name"], doc["body"] = name, body
            try:
                await db.whatsapp_templates.insert_one(dict(doc))
            except DuplicateKeyError:  # p550: steady-state unique index guard
                raise HTTPException(status_code=400, detail="يوجد قالب بهذا الاسم")
            doc.pop("_id", None)
            return doc
        finally:
            await db.whatsapp_template_locks.delete_one({"_id": lock_id})

    @router.put("/templates/{template_id}")
    async def update_template(template_id: str, tpl: TemplateBody, current_user: dict = Depends(get_current_user)):
        _require_template_admin(current_user)
        if not (tpl.name or "").strip() or not (tpl.body or "").strip():
            raise HTTPException(status_code=400, detail="اسم القالب ونصه مطلوبان")
        name = tpl.name.strip()
        clash = await db.whatsapp_templates.find_one(
            {"name": name, "id": {"$ne": template_id}}, {"_id": 0, "id": 1})
        if clash:
            raise HTTPException(status_code=400, detail="يوجد قالب بهذا الاسم")
        try:
            res = await db.whatsapp_templates.update_one(
                {"id": template_id}, {"$set": {**tpl.model_dump(), "name": name}})
        except DuplicateKeyError:  # p550: concurrent rename onto the same name
            raise HTTPException(status_code=400, detail="يوجد قالب بهذا الاسم")
        if res.matched_count == 0:
            raise HTTPException(status_code=404, detail="القالب غير موجود")
        return await db.whatsapp_templates.find_one({"id": template_id}, {"_id": 0})

    @router.delete("/templates/{template_id}")
    async def delete_template(template_id: str, current_user: dict = Depends(get_current_user)):
        _require_template_admin(current_user)
        res = await db.whatsapp_templates.delete_one({"id": template_id})
        if res.deleted_count == 0:  # p550: no phantom-200
            raise HTTPException(status_code=404, detail="القالب غير موجود")
        return {"message": "تم حذف القالب"}

    return router

