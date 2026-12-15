"""
Digital Services Panel routes — IPTV subscriptions, services catalog, resellers.

Part of the "services" idea (mobile recharge + IPTV + other digital services).
Tenant-scoped collections (via the `db` proxy):
  - digital_services        : sellable services / IPTV packages catalog
  - digital_subscriptions   : sold IPTV (and other) subscriptions
  - resellers               : sub-resellers (موزّعين) each with a balance
  - reseller_transactions   : reseller balance credit/debit ledger

Wallet (choice 1-أ — unified tenant wallet): a digital subscription sale debits the
tenant's OWN single platform wallet (main_db.wallets) by COST, exactly like the
mobile-recharge flow. That balance is funded down the chain from صاحب النظام
(owner → distributor → tenant). Reseller-attributed sales ALSO debit the reseller's
own balance (a tenant-local ledger) by the sale PRICE.
"""
from fastapi import APIRouter, HTTPException, Depends, Query
from typing import Optional
from datetime import datetime, timezone, timedelta
import asyncio
import calendar
import math
import uuid
import logging

from pymongo import ReturnDocument
from pymongo.errors import PyMongoError

from utils.permissions import create_cashier_block

logger = logging.getLogger(__name__)


def _add_months(dt: datetime, months: int) -> datetime:
    m = dt.month - 1 + int(months or 0)
    y = dt.year + m // 12
    m = m % 12 + 1
    d = min(dt.day, calendar.monthrange(y, m)[1])
    return dt.replace(year=y, month=m, day=d)


def _parse_dt(value) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return datetime.now(timezone.utc)


def _parse_dt_strict(value, label="التاريخ") -> datetime:
    """p596-003: WRITE-path parsing — a non-empty unparseable date is a 400,
    never a silent 'now' (a garbage end_date used to expire the subscription
    at birth, silently). Reads keep the lenient _parse_dt."""
    if not value:
        return datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception:
        raise HTTPException(status_code=400, detail=label + " غير صالح")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _sub_status(end_date_iso: str, alert_days: int = 7) -> str:
    """Compute live status from the end date."""
    if not end_date_iso:
        return "active"
    end = _parse_dt(end_date_iso)
    now = datetime.now(timezone.utc)
    if end < now:
        return "expired"
    if end <= now + timedelta(days=max(0, alert_days)):
        return "expiring"
    return "active"


def _to_float(v, default=0.0) -> float:
    try:
        value = float(v)
    except (TypeError, ValueError):
        return default
    # p506-005: NaN/Inf are not ordinary parse failures — they used to sail
    # through `value <= 0` and poison panel/cash balances with BSON NaN.
    if not math.isfinite(value):
        return default
    return value


def create_digital_panel_routes(db, main_db, require_tenant, get_tenant_admin) -> APIRouter:
    router = APIRouter(prefix="/digital-panel", tags=["digital-panel"])

    # p529: UI hides every /digital-panel page from the cashier — the
    # backing tenant APIs enforce the same boundary (defense in depth).
    block_cashier = create_cashier_block(require_tenant)

    # ============================================================
    # Services catalog
    # ============================================================
    @router.get("/services")
    async def list_services(category: Optional[str] = None, user: dict = Depends(block_cashier)):
        query = {}
        if category:
            query["category"] = category
        rows = await db.digital_services.find(query, {"_id": 0}).sort("created_at", -1).to_list(1000)
        # p605-002: sanitize on read (P604-003 doctrine) — one legacy NaN
        # duration_months blinded this list with a strict-JSON 500 (measured).
        from utils.money import sanitize_finite_tree as _sft
        return _sft(rows)

    @router.post("/services", status_code=201)
    async def create_service(payload: dict, user: dict = Depends(block_cashier)):
        name = (payload.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="اسم الخدمة مطلوب")
        # p605-002: duration_months write wall (P596-003 parity) — it was
        # stored RAW: NaN committed with a write-then-500 on create, 700
        # accepted, "abc" accepted; and one NaN doc blinds GET /services
        # forever (strict-JSON 500, measured).
        duration = payload.get("duration_months")
        if duration is not None:
            try:
                duration = int(float(duration))
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="مدة الخدمة غير صالحة")
            if duration < 1 or duration > 600:
                raise HTTPException(status_code=400,
                                    detail="مدة الخدمة يجب أن تكون بين 1 و 600 شهر")
        default_cost = _to_float(payload.get("default_cost"))
        default_price = _to_float(payload.get("default_price"))
        # p605-002: sign wall (P563-004 parity) — negative default economics
        # stored freely (measured: default_cost=-100, default_price=-50 → 201).
        if default_cost < 0 or default_price < 0:
            raise HTTPException(status_code=400, detail="القيم السالبة غير مقبولة")
        now = datetime.now(timezone.utc).isoformat()
        doc = {
            "id": str(uuid.uuid4()),
            "name": name,
            "category": payload.get("category") or "iptv",  # iptv | recharge | other
            "supplier_name": payload.get("supplier_name") or "",
            "server_name": payload.get("server_name") or "",
            "duration_months": duration,
            "default_cost": default_cost,
            "default_price": default_price,
            "notes": payload.get("notes") or "",
            "active": payload.get("active", True),
            "created_at": now,
            "created_by": user.get("name", ""),
        }
        await db.digital_services.insert_one(dict(doc))
        doc.pop("_id", None)
        return doc

    @router.put("/services/{service_id}")
    async def update_service(service_id: str, payload: dict, user: dict = Depends(block_cashier)):
        update = {k: v for k, v in payload.items() if k not in ("id", "_id", "created_at", "created_by")}
        for fld in ("default_cost", "default_price"):
            if fld in update:
                update[fld] = _to_float(update[fld])
        update["updated_at"] = datetime.now(timezone.utc).isoformat()
        res = await db.digital_services.update_one({"id": service_id}, {"$set": update})
        if res.matched_count == 0:
            raise HTTPException(status_code=404, detail="الخدمة غير موجودة")
        return await db.digital_services.find_one({"id": service_id}, {"_id": 0})

    @router.delete("/services/{service_id}")
    async def delete_service(service_id: str, admin: dict = Depends(get_tenant_admin)):
        res = await db.digital_services.delete_one({"id": service_id})
        if res.deleted_count == 0:
            raise HTTPException(status_code=404, detail="الخدمة غير موجودة")
        return {"success": True}

    # ============================================================
    # Resellers (موزّعين) + balance ledger
    # ============================================================
    @router.get("/resellers")
    async def list_resellers(user: dict = Depends(block_cashier)):
        rows = await db.resellers.find({}, {"_id": 0}).sort("created_at", -1).to_list(1000)
        from utils.money import sanitize_finite_tree as _sft  # p589-004
        return _sft(rows)

    @router.post("/resellers", status_code=201)
    async def create_reseller(payload: dict, user: dict = Depends(block_cashier)):
        name = (payload.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="اسم الموزّع مطلوب")
        now = datetime.now(timezone.utc).isoformat()
        doc = {
            "id": str(uuid.uuid4()),
            "name": name,
            "phone": payload.get("phone") or "",
            "email": payload.get("email") or "",
            "balance": _to_float(payload.get("balance")),
            "active": payload.get("active", True),
            "notes": payload.get("notes") or "",
            "created_at": now,
            "created_by": user.get("name", ""),
        }
        await db.resellers.insert_one(dict(doc))
        doc.pop("_id", None)
        return doc

    @router.put("/resellers/{reseller_id}")
    async def update_reseller(reseller_id: str, payload: dict, user: dict = Depends(block_cashier)):
        # balance is only mutated via the dedicated balance endpoint
        update = {k: v for k, v in payload.items()
                  if k not in ("id", "_id", "balance", "created_at", "created_by")}
        update["updated_at"] = datetime.now(timezone.utc).isoformat()
        res = await db.resellers.update_one({"id": reseller_id}, {"$set": update})
        if res.matched_count == 0:
            raise HTTPException(status_code=404, detail="الموزّع غير موجود")
        return await db.resellers.find_one({"id": reseller_id}, {"_id": 0})

    @router.delete("/resellers/{reseller_id}")
    async def delete_reseller(reseller_id: str, admin: dict = Depends(get_tenant_admin)):
        # p563-005: a reseller with a non-zero balance is a live liability —
        # deleting them orphaned the prepaid balance and its ledger
        # (P555-003 delete doctrine). Settle the balance first.
        reseller = await db.resellers.find_one({"id": reseller_id}, {"_id": 0, "balance": 1})
        if not reseller:
            raise HTTPException(status_code=404, detail="الموزّع غير موجود")
        if abs(_to_float(reseller.get("balance"))) > 0.005:
            raise HTTPException(status_code=400, detail="لا يمكن حذف موزّع له رصيد قائم — سوِّ الرصيد أولاً")
        res = await db.resellers.delete_one({"id": reseller_id})
        if res.deleted_count == 0:
            raise HTTPException(status_code=404, detail="الموزّع غير موجود")
        return {"success": True}

    @router.get("/resellers/{reseller_id}/transactions")
    async def reseller_transactions(reseller_id: str, user: dict = Depends(block_cashier)):
        rows = await db.reseller_transactions.find(
            {"reseller_id": reseller_id}, {"_id": 0}
        ).sort("created_at", -1).to_list(1000)
        # p605-008: sanitize on read — one legacy NaN amount blinded the
        # ledger with a strict-JSON 500 (measured).
        from utils.money import sanitize_finite_tree as _sft
        return _sft(rows)

    @router.post("/resellers/{reseller_id}/balance")
    async def adjust_reseller_balance(reseller_id: str, payload: dict, user: dict = Depends(block_cashier)):
        """Credit (شحن) or debit (سحب) a reseller balance. type: credit | debit."""
        txn_type = payload.get("type")
        amount = _to_float(payload.get("amount"))
        if txn_type not in ("credit", "debit") or amount <= 0:
            raise HTTPException(status_code=400, detail="نوع أو مبلغ غير صالح")
        if amount > 1e8:
            # p589-005: ceiling — two max-float credits overflowed the reseller
            # balance to +Inf (unlimited purchase power) and blinded the list
            raise HTTPException(status_code=400, detail="المبلغ يتجاوز الحد المسموح")
        new_balance, txn = await _move_reseller_balance(
            reseller_id, txn_type, amount,
            payload.get("reason") or ("شحن رصيد" if txn_type == "credit" else "سحب رصيد"),
            "manual", "", user.get("name", ""),
        )
        return {"balance": new_balance, "transaction": txn}

    async def _move_reseller_balance(reseller_id, txn_type, amount, reason, ref_type, ref_id, created_by):
        reseller = await db.resellers.find_one({"id": reseller_id}, {"_id": 0})
        if not reseller:
            raise HTTPException(status_code=404, detail="الموزّع غير موجود")
        _bal = reseller.get("balance", 0)
        if isinstance(_bal, float) and not math.isfinite(_bal):
            # p589-005: never move money against a poisoned ledger (P587-002)
            raise HTTPException(status_code=409, detail="رصيد الموزّع تالف — راجع الدعم")
        if txn_type == "debit":
            updated = await db.resellers.find_one_and_update(
                {"id": reseller_id, "balance": {"$gte": amount}},
                {"$inc": {"balance": -amount}},
                return_document=ReturnDocument.AFTER, projection={"_id": 0},
            )
            if not updated:
                raise HTTPException(status_code=400, detail="رصيد الموزّع غير كافي")
            delta = -amount
        else:
            updated = await db.resellers.find_one_and_update(
                {"id": reseller_id},
                {"$inc": {"balance": amount}},
                return_document=ReturnDocument.AFTER, projection={"_id": 0},
            )
            delta = amount
        new_balance = updated["balance"]
        txn = {
            "id": str(uuid.uuid4()),
            "reseller_id": reseller_id,
            "reseller_name": reseller.get("name", ""),
            "type": txn_type,
            "amount": amount,
            "balance_before": new_balance - delta,
            "balance_after": new_balance,
            "reason": reason,
            "reference_type": ref_type,
            "reference_id": ref_id,
            "created_by": created_by,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        # Keep balance and ledger consistent: if the audit write fails, revert the
        # balance mutation so we never change a balance without a recorded transaction.
        try:
            await db.reseller_transactions.insert_one(dict(txn))
        except Exception:
            try:
                await db.resellers.update_one({"id": reseller_id}, {"$inc": {"balance": -delta}})
            except Exception:
                logger.exception("reseller balance revert failed for %s", reseller_id)
            logger.exception("reseller ledger write failed; reverted balance for %s", reseller_id)
            raise HTTPException(status_code=500, detail="فشل تسجيل حركة الموزّع")
        txn.pop("_id", None)
        return new_balance, txn

    # ============================================================
    # Subscriptions
    # ============================================================
    def _build_sub_doc(payload, user):
        # p596-003: write-side duration/date walls — a huge duration
        # overflowed the calendar math (ValueError -> 500, measured on create
        # AND on update); a negative one wrote an already-expired subscription
        # (measured 201 with duration_months=-5).
        start_dt = _parse_dt_strict(payload.get("start_date"), "تاريخ البداية")
        duration = int(_to_float(payload.get("duration_months"), 1)) or 1
        if duration < 1 or duration > 600:
            raise HTTPException(status_code=400,
                                detail="مدة الاشتراك يجب أن تكون بين 1 و 600 شهر")
        end_iso = payload.get("end_date")
        if end_iso:
            end_dt = _parse_dt_strict(end_iso, "تاريخ النهاية")
        else:
            end_dt = _add_months(start_dt, duration)
        cost = _to_float(payload.get("cost"))
        price = _to_float(payload.get("price"))
        # Coerce any unknown / legacy ("wallet") payment method to "cash" so stale
        # clients can never re-introduce the SaaS-wallet flow.
        pm = (payload.get("payment_method") or "cash").lower()
        if pm not in ("cash", "reseller", "debt"):
            pm = "cash"
        return {
            "category": payload.get("category") or "iptv",
            "service_id": payload.get("service_id") or "",
            "service_name": payload.get("service_name") or "",
            "customer_id": payload.get("customer_id") or "",
            "customer_name": payload.get("customer_name") or "",
            "duration_months": duration,
            "line_type": payload.get("line_type") or "m3u",  # m3u | userpass | code
            "m3u_url": payload.get("m3u_url") or "",
            "username": payload.get("username") or "",
            "password": payload.get("password") or "",
            "activation_code": payload.get("activation_code") or "",
            "server_name": payload.get("server_name") or "",
            "supplier_name": payload.get("supplier_name") or "",
            "cost": cost,
            "price": price,
            "profit": round(price - cost, 2),
            "start_date": start_dt.isoformat(),
            "end_date": end_dt.isoformat(),
            "reseller_id": payload.get("reseller_id") or "",
            "reseller_name": payload.get("reseller_name") or "",
            "payment_method": pm,  # cash|reseller|debt
            "notes": payload.get("notes") or "",
        }

    @router.get("/subscriptions")
    async def list_subscriptions(
        status: Optional[str] = None,
        category: Optional[str] = None,
        reseller_id: Optional[str] = None,
        customer_id: Optional[str] = None,
        user: dict = Depends(block_cashier),
    ):
        query = {}
        if category:
            query["category"] = category
        if reseller_id:
            query["reseller_id"] = reseller_id
        if customer_id:
            query["customer_id"] = customer_id
        subs = await db.digital_subscriptions.find(query, {"_id": 0}).sort("created_at", -1).to_list(2000)
        from utils.money import sanitize_finite_tree as _sft  # p589-004
        subs = [_sft(s) for s in subs]
        for s in subs:
            s["status"] = _sub_status(s.get("end_date"))
        if status:
            subs = [s for s in subs if s["status"] == status]
        return subs

    @router.get("/subscriptions/expiring")
    async def expiring_subscriptions(days: int = Query(7, ge=0, le=3660), user: dict = Depends(block_cashier)):  # p596-004: uncapped days overflowed timedelta -> 500
        now = datetime.now(timezone.utc)
        horizon = now + timedelta(days=max(0, days))
        subs = await db.digital_subscriptions.find({}, {"_id": 0}).to_list(2000)
        out = []
        from utils.money import sanitize_finite_tree as _sft  # p589-004
        for s in subs:
            end = _parse_dt(s.get("end_date"))
            if now <= end <= horizon:
                s["status"] = _sub_status(s.get("end_date"))
                out.append(_sft(s))
        out.sort(key=lambda x: x.get("end_date") or "")
        return out

    @router.get("/subscriptions/{sub_id}")
    async def get_subscription(sub_id: str, user: dict = Depends(block_cashier)):
        sub = await db.digital_subscriptions.find_one({"id": sub_id}, {"_id": 0})
        if not sub:
            raise HTTPException(status_code=404, detail="الاشتراك غير موجود")
        from utils.money import sanitize_finite_tree as _sft  # p589-004
        sub = _sft(sub)
        sub["status"] = _sub_status(sub.get("end_date"))
        return sub

    @router.post("/subscriptions", status_code=201)
    async def create_subscription(payload: dict, user: dict = Depends(block_cashier)):
        sub_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        doc = _build_sub_doc(payload, user)
        doc.update({"id": sub_id, "created_at": now, "created_by": user.get("name", "")})
        # p563-004: sign wall — _to_float only walls NaN/Inf. A negative price
        # CREDITED the reseller (debit of −x), WIPED the customer debt mirror
        # or DRAINED the cash box; a negative cost skipped the platform-wallet
        # debit (cost>0 guard) and booked phantom profit (price − (−x)).
        if doc["price"] < 0 or doc["cost"] < 0:
            raise HTTPException(status_code=400, detail="القيم السالبة غير مقبولة")

        # Unified tenant wallet (choice 1-أ): a digital/IPTV/system-subscription sale
        # draws from the tenant's OWN single platform wallet (main_db.wallets), funded
        # down the chain from صاحب النظام. We debit it by the COST exactly like the
        # mobile-recharge flow — blocks (HTTP 400) when the balance is insufficient.
        # p166: cost_source="panel" draws the cost from the PREPAID panel balance instead.
        from services.wallet_service import debit_wallet, credit_wallet
        entity_id = user.get("tenant_id") or user.get("id", "")
        cost = _to_float(doc.get("cost"))
        cost_source = (payload.get("cost_source") or "wallet").lower()
        if cost_source not in ("wallet", "panel"):
            cost_source = "wallet"
        doc["cost_source"] = cost_source
        # p549-008: a debt sale needs a REAL customer (the mirror $inc matches
        # nothing for a ghost — the debt vanishes), and a reseller sale needs a
        # REAL reseller (otherwise the wallet pays the cost and nobody is
        # charged the price). Validate before any money moves (p506 doctrine).
        if doc["payment_method"] == "debt":
            if not doc.get("customer_id"):
                raise HTTPException(status_code=400, detail="البيع بالدين يتطلب اختيار زبون")
            if not await db.customers.find_one({"id": doc["customer_id"]}, {"_id": 1}):
                raise HTTPException(status_code=404, detail="الزبون غير موجود")
        if doc["payment_method"] == "reseller":
            if not doc.get("reseller_id"):
                raise HTTPException(status_code=400, detail="بيع الموزّع يتطلب اختيار موزّع")
            if not await db.resellers.find_one({"id": doc["reseller_id"]}, {"_id": 1}):
                raise HTTPException(status_code=404, detail="الموزّع غير موجود")
        wallet_debited = False
        panel_debited = False
        if cost > 0:
            if cost_source == "panel":
                panel_doc = await db.digital_panel_balance.find_one_and_update(
                    {"id": "default", "balance": {"$gte": cost}},
                    {"$inc": {"balance": -cost},
                     "$set": {"updated_at": now}},
                    return_document=ReturnDocument.BEFORE,
                )
                if not panel_doc:
                    raise HTTPException(status_code=400, detail="رصيد البانل المدفوع مسبقاً غير كافٍ — اشحنه أولاً")
                panel_debited = True
                try:
                    await db.digital_panel_transactions.insert_one({
                        "id": str(uuid.uuid4()), "type": "subscription_cost",
                        "amount": -cost,
                        "balance_after": round(_to_float(panel_doc.get("balance")) - cost, 2),
                        "reference_type": "digital_subscription", "reference_id": sub_id,
                        "notes": f"تكلفة اشتراك {doc['service_name'] or doc['category']}",
                        "created_at": now, "created_by": user.get("name", ""),
                    })
                except Exception:
                    logger.exception("panel cost ledger write failed for %s", sub_id)
            else:
                await debit_wallet(
                    main_db, entity_id, cost, "digital_subscription", sub_id,
                    f"بيع اشتراك {doc['service_name'] or doc['category']}",
                    user.get("name", ""),
                )
                wallet_debited = True

        reseller_debited = False

        # Charge the reseller's OWN balance (a tenant-local ledger) by the sale
        # PRICE — only when the reseller is the payer (pm="reseller").
        # p555-002: the old condition fired whenever reseller_id was set — with
        # pm="cash" the cash box was ALSO credited (paid twice, baseline D1:
        # reseller −1200 AND cash +1200) and with pm="debt" the customer mirror
        # AND the reseller were both charged. reseller_id with cash/debt is
        # attribution only.
        if doc["payment_method"] == "reseller" and doc["reseller_id"]:
            try:
                _, _ = await _move_reseller_balance(
                    doc["reseller_id"], "debit", doc["price"],
                    f"بيع اشتراك {doc['service_name'] or doc['category']}",
                    "digital_subscription", sub_id, user.get("name", ""),
                )
                reseller_debited = True
            except Exception:
                if wallet_debited:
                    try:
                        await credit_wallet(main_db, entity_id, cost, "digital_subscription_refund",
                                            sub_id, "استرجاع اشتراك فاشل", user.get("name", ""))
                    except Exception:
                        logger.exception("wallet compensation failed for %s", sub_id)
                if panel_debited:
                    try:
                        await db.digital_panel_balance.update_one({"id": "default"}, {"$inc": {"balance": cost}})
                    except Exception:
                        logger.exception("panel compensation failed for %s", sub_id)
                raise

        # Persist the subscription; refund every debit on failure.
        try:
            await db.digital_subscriptions.insert_one(dict(doc))
        except Exception as e:
            if reseller_debited:
                try:
                    await _move_reseller_balance(doc["reseller_id"], "credit", doc["price"],
                                                 "استرجاع اشتراك فاشل", "digital_subscription_refund",
                                                 sub_id, user.get("name", ""))
                except Exception:
                    logger.exception("reseller compensation failed for %s", sub_id)
            if wallet_debited:
                try:
                    await credit_wallet(main_db, entity_id, cost, "digital_subscription_refund",
                                        sub_id, "استرجاع اشتراك فاشل", user.get("name", ""))
                except Exception:
                    logger.exception("wallet compensation failed for %s", sub_id)
            if panel_debited:
                try:
                    await db.digital_panel_balance.update_one({"id": "default"}, {"$inc": {"balance": cost}})
                except Exception:
                    logger.exception("panel compensation failed for %s", sub_id)
            logger.exception("subscription creation failed after debits: %s", sub_id)
            raise HTTPException(status_code=500, detail="فشل تسجيل الاشتراك") from e

        # p165: record the subscription sale in the sales journal + cashbox + daily session
        # purchase_price = cost → profit reports compute price − cost automatically
        try:
            pm = doc.get("payment_method") or "cash"
            is_debt = pm in ("debt", "reseller")
            sale_id = str(uuid.uuid4())
            await db.sales.insert_one({
                "id": sale_id,
                "invoice_number": f"IPTV-{sub_id[:6].upper()}",
                "items": [{
                    "product_id": None,
                    "product_name": f"اشتراك {doc.get('service_name') or doc.get('category')} ({doc.get('duration_months')} شهر)",
                    "quantity": 1, "unit_price": doc["price"], "price": doc["price"],
                    "purchase_price": doc["cost"], "discount": 0, "total": doc["price"],
                    "is_subscription": True, "subscription_id": sub_id,
                }],
                "subtotal": doc["price"], "discount": 0, "discount_total": 0, "tax_total": 0,
                "total": doc["price"],
                "paid_amount": 0 if is_debt else doc["price"],
                "debt_amount": doc["price"] if is_debt else 0,
                "remaining": doc["price"] if is_debt else 0,
                "payment_method": "cash" if pm == "cash" else pm,
                "payment_type": "credit" if is_debt else "cash",
                "payments": [] if is_debt else [{"amount": doc["price"], "method": "cash", "at": now}],
                "customer_id": doc.get("customer_id") or None,
                "customer_name": doc.get("customer_name") or ("موزع: " + doc.get("reseller_name", "") if pm == "reseller" else "عميل نقدي"),
                "type": "digital_subscription", "source": "digital_panel",
                "status": "unpaid" if is_debt else "paid",
                "user_id": user.get("id"), "user_name": user.get("name", ""),
                "created_at": now, "created_by": user.get("name", ""),
            })
            # p170: tag customer category (زبون الخدمات الرقمية)
            if doc.get("customer_id"):
                from services.customer_sources import tag_customer_source, SOURCE_DIGITAL
                await tag_customer_source(db, SOURCE_DIGITAL, customer_id=doc["customer_id"])
            if is_debt and doc.get("customer_id"):
                # mirror debt on the customer record (reseller debt lives in the reseller ledger)
                # P632-002: through the guarded chokepoint — the p165 handler
                # used to SWALLOW the bare $inc failure (201 + sale committed
                # + mirror silently stale — probe-measured divergence).
                from services.balances import adjust_customer_mirror
                await adjust_customer_mirror(
                    db, doc["customer_id"],
                    total_purchases=doc["price"], balance=doc["price"],
                    total_debt=doc["price"])
            if not is_debt:
                # cash sale → money enters the main cash box
                await db.cash_boxes.update_one(
                    {"id": "cash"},
                    {"$inc": {"balance": doc["price"]}, "$set": {"updated_at": now}},
                )
                await db.transactions.insert_one({
                    "id": str(uuid.uuid4()), "cash_box_id": "cash",
                    "type": "income", "amount": doc["price"],
                    "description": f"اشتراك {doc.get('service_name') or doc.get('category')} - {doc.get('customer_name') or 'عميل نقدي'}",
                    "reference_type": "digital_subscription", "reference_id": sub_id,
                    "created_at": now, "created_by": user.get("name", ""),
                })
            try:
                await db.daily_sessions.update_one(
                    {"user_id": user.get("id"), "status": "open"},
                    {"$inc": {"total_sales": doc["price"],
                              ("credit_sales" if is_debt else "cash_sales"): doc["price"],
                              "sales_count": 1}},
                )
            except Exception:
                pass
        except HTTPException:
            # P632-002: the fail-closed mirror guard (409) must SURFACE, not
            # be swallowed into a silent divergence. Residual (pre-existing):
            # this route runs without a transaction, so the sale row stays
            # committed — but the error is now LOUD and the mirror was never
            # half-moved.
            raise
        except Exception:
            logger.exception("p165: failed to journal subscription sale %s (subscription itself is saved)", sub_id)

                # p295: platform commission on wallet-sourced digital sales (IPTV & co.).
        # The tenant drew the wholesale cost from the platform wallet → the
        # platform earns its configured margin on that wholesale price.
        if wallet_debited and cost > 0:
            try:
                svc_key = (doc.get("category") or "iptv")
                cfg = await main_db.platform_service_config.find_one({"id": svc_key}, {"_id": 0})
                margin_pct = float((cfg or {}).get("platform_margin_pct") or 0)
                if margin_pct > 0:
                    from services.commission_engine import record_platform_commission
                    await record_platform_commission(
                        main_db,
                        service_type=svc_key, tenant_id=entity_id,
                        reference_type="digital_subscription", reference_id=sub_id,
                        gross_amount=cost,
                        tenant_commission_pct=0.0,
                        platform_commission_pct=margin_pct,
                        operator=svc_key,
                        meta={"service_name": doc.get("service_name") or "", "code": doc.get("code") or ""},
                    )
            except Exception:
                logger.exception("p295: platform commission record failed for subscription %s", sub_id)

        # p549-011: the subscription sale moved money — bust the cached reports
        try:
            from services.cache_service import bust_stats_caches
            bust_stats_caches(user.get("tenant_id"))
        except Exception:
            pass

        doc.pop("_id", None)
        doc["status"] = _sub_status(doc.get("end_date"))
        return doc

    @router.put("/subscriptions/{sub_id}")
    async def update_subscription(sub_id: str, payload: dict, user: dict = Depends(block_cashier)):
        existing = await db.digital_subscriptions.find_one({"id": sub_id}, {"_id": 0})
        if not existing:
            raise HTTPException(status_code=404, detail="الاشتراك غير موجود")
        merged = {**existing, **payload}
        doc = _build_sub_doc(merged, user)
        if doc["price"] < 0 or doc["cost"] < 0:  # p563-004: sign wall
            raise HTTPException(status_code=400, detail="القيم السالبة غير مقبولة")
        # p549-009: once the sale is journaled, financial fields are frozen —
        # editing price/cost/payment/reseller used to rewrite the panel stats
        # with no matching money movement, diverging from the sales journal
        # (daily-full subs_* lines vs /reports/profit). Non-financial edits
        # (dates, credentials, notes...) stay free.
        journaled = await db.sales.find_one({"items.subscription_id": sub_id}, {"_id": 1})
        if journaled:
            def _num_changed(a, b):
                try:
                    return abs(float(a or 0) - float(b or 0)) > 0.005
                except (TypeError, ValueError):
                    return True
            # p563-006: customer_id is financial attribution on a journaled
            # debt sale — re-pointing it stranded the debt mirror + sale row
            # on the old customer while the sub displayed the new one.
            if (_num_changed(doc.get("price"), existing.get("price"))
                    or _num_changed(doc.get("cost"), existing.get("cost"))
                    or doc.get("payment_method") != (existing.get("payment_method") or "cash")
                    or (doc.get("reseller_id") or "") != (existing.get("reseller_id") or "")
                    or (doc.get("customer_id") or "") != (existing.get("customer_id") or "")):
                raise HTTPException(
                    status_code=400,
                    detail="الحقول المالية غير قابلة للتعديل بعد ترحيل قيد البيع")
        doc["updated_at"] = datetime.now(timezone.utc).isoformat()
        await db.digital_subscriptions.update_one({"id": sub_id}, {"$set": doc})
        result = await db.digital_subscriptions.find_one({"id": sub_id}, {"_id": 0})
        result["status"] = _sub_status(result.get("end_date"))
        return result

    @router.delete("/subscriptions/{sub_id}")
    async def delete_subscription(sub_id: str, admin: dict = Depends(get_tenant_admin)):
        """Delete a subscription. p555-003: a JOURNALED subscription (sale row
        exists) is immutable financial history — p549-009 froze its edits, this
        forbids its deletion (400). Legacy un-journaled rows are deleted WITH
        full reversal of every money effect (wallet/panel cost refund, reseller
        credit, customer debt-mirror reversal); any compensation failure keeps
        the row and returns 500."""
        sub = await db.digital_subscriptions.find_one({"id": sub_id}, {"_id": 0})
        if not sub:
            raise HTTPException(status_code=404, detail="الاشتراك غير موجود")
        journaled = await db.sales.find_one({"items.subscription_id": sub_id}, {"_id": 1})
        if journaled:
            raise HTTPException(
                status_code=400,
                detail="لا يمكن حذف اشتراك مرحَّل في سجل المبيعات — التاريخ المالي غير قابل لإعادة الكتابة")
        pm = (sub.get("payment_method") or "cash")
        cost = _to_float(sub.get("cost"))
        price = _to_float(sub.get("price"))
        entity_id = admin.get("tenant_id") or admin.get("id", "")
        now = datetime.now(timezone.utc).isoformat()
        try:
            if cost > 0:
                if (sub.get("cost_source") or "wallet") == "panel":
                    await db.digital_panel_balance.update_one(
                        {"id": "default"},
                        {"$inc": {"balance": cost}, "$set": {"updated_at": now}})
                else:
                    from services.wallet_service import credit_wallet
                    await credit_wallet(
                        main_db, entity_id, cost, "digital_subscription_delete_refund",
                        sub_id, "استرجاع تكلفة اشتراك محذوف", admin.get("name", ""))
            if pm == "reseller" and sub.get("reseller_id"):
                await _move_reseller_balance(
                    sub["reseller_id"], "credit", price,
                    "استرجاع اشتراك محذوف", "digital_subscription_delete",
                    sub_id, admin.get("name", ""))
            if pm == "debt" and sub.get("customer_id"):
                await db.customers.update_one(
                    {"id": sub["customer_id"]},
                    {"$inc": {"total_purchases": -price, "balance": -price,
                              "total_debt": -price}})
        except HTTPException:
            raise
        except Exception:
            logger.exception("p555: delete compensation failed for %s — row kept", sub_id)
            raise HTTPException(status_code=500, detail="فشل عكس آثار الاشتراك — لم يُحذف")
        await db.digital_subscriptions.delete_one({"id": sub_id})
        return {"success": True}

    # ============================================================
    # p166: Prepaid IPTV panel balance (رصيد البانل المدفوع مسبقاً)
    # The owner can fund his supplier panel in advance from a cash box;
    # that prepaid balance is an ASSET counted in total capital.
    # A subscription sale may then draw its COST from this balance
    # (cost_source="panel") instead of the platform wallet.
    # ============================================================
    @router.get("/panel-balance")
    async def get_panel_balance(user: dict = Depends(block_cashier)):
        doc = await db.digital_panel_balance.find_one({"id": "default"}, {"_id": 0})
        return {"balance": round(_to_float((doc or {}).get("balance")), 2),
                "updated_at": (doc or {}).get("updated_at", "")}

    @router.post("/panel-balance/topup")
    async def topup_panel_balance(payload: dict, admin: dict = Depends(get_tenant_admin)):
        """Fund the prepaid panel balance from a cash box (cash → asset)."""
        amount = _to_float(payload.get("amount"))
        if amount <= 0:
            raise HTTPException(status_code=400, detail="المبلغ يجب أن يكون أكبر من صفر")
        if amount > 1e8:
            # p589-005: ceiling — two max-float topups overflowed the prepaid
            # asset to +Inf and drove the funding cash box to -Inf (measured)
            raise HTTPException(status_code=400, detail="المبلغ يتجاوز الحد المسموح")
        pm = payload.get("payment_method") or "cash"
        now = datetime.now(timezone.utc).isoformat()
        topup_id = str(uuid.uuid4())

        # p506-004: validate and move BOTH sides atomically. The old sequence
        # credited the panel first, then blindly updated a possibly-nonexistent
        # cash box — a ghost payment method created a prepaid asset from nothing.
        from config.database import client as _client
        result = None
        for _attempt in range(12):
            try:
                async with await _client.start_session() as _tx:
                    async with _tx.start_transaction():
                        box = await db.cash_boxes.find_one({"id": pm}, {"_id": 0, "id": 1}, session=_tx)
                        if not box:
                            raise HTTPException(status_code=404, detail="الصندوق غير موجود")
                        panel = await db.digital_panel_balance.find_one_and_update(
                            {"id": "default"},
                            {"$inc": {"balance": amount}, "$set": {"updated_at": now},
                             "$setOnInsert": {"id": "default", "created_at": now}},
                            upsert=True, return_document=ReturnDocument.AFTER,
                            projection={"_id": 0}, session=_tx,
                        )
                        await db.cash_boxes.update_one(
                            {"id": pm},
                            {"$inc": {"balance": -amount}, "$set": {"updated_at": now}},
                            session=_tx,
                        )
                        await db.transactions.insert_one({
                            "id": str(uuid.uuid4()), "cash_box_id": pm,
                            "type": "expense", "amount": amount,
                            "description": "شحن رصيد بانل IPTV المدفوع مسبقاً",
                            "reference_type": "panel_topup", "reference_id": topup_id,
                            "created_at": now, "created_by": admin.get("name", ""),
                        }, session=_tx)
                        await db.digital_panel_transactions.insert_one({
                            "id": str(uuid.uuid4()), "type": "topup", "amount": amount,
                            "balance_after": panel["balance"], "payment_method": pm,
                            "notes": payload.get("notes") or "",
                            "created_at": now, "created_by": admin.get("name", ""),
                        }, session=_tx)
                        result = {"balance": round(_to_float(panel.get("balance")), 2)}
                break
            except HTTPException:
                raise
            except PyMongoError:
                if _attempt == 11:
                    logger.exception("panel topup failed after retries")
                    raise HTTPException(status_code=500, detail="فشل شحن رصيد البانل")
                await asyncio.sleep(0.05 * (_attempt + 1))
        # p549-011: cash → prepaid panel asset — bust the cached reports
        try:
            from services.cache_service import bust_stats_caches
            bust_stats_caches(admin.get("tenant_id"))
        except Exception:
            pass
        return result

    @router.get("/panel-balance/transactions")
    async def panel_balance_transactions(admin: dict = Depends(get_tenant_admin)):
        rows = await db.digital_panel_transactions.find({}, {"_id": 0}).sort("created_at", -1).to_list(200)
        # p605-008: sanitize on read — one legacy NaN amount blinded the
        # ledger with a strict-JSON 500 (measured).
        from utils.money import sanitize_finite_tree as _sft
        return _sft(rows)

    # ============================================================
    # Platform catalog (read-only for tenants + purchase)
    # ============================================================
    @router.get("/platform-catalog")
    async def list_platform_catalog_for_tenant(user: dict = Depends(block_cashier)):
        """Tenant: browse active platform-level packages available for purchase."""
        items = await main_db.platform_digital_catalog.find(
            {"active": True}, {"_id": 0}
        ).sort("created_at", -1).to_list(500)
        # P591-003: same legacy-poison read defense on the tenant side.
        from utils.money import sanitize_finite_tree
        return sanitize_finite_tree(items)

    @router.post("/platform-catalog/{item_id}/purchase", status_code=201)
    async def purchase_platform_item(item_id: str, user: dict = Depends(block_cashier)):
        """Tenant: buy a platform catalog item — debit wallet by cost_price, add to tenant's digital_services."""
        from services.wallet_service import debit_wallet

        item = await main_db.platform_digital_catalog.find_one({"id": item_id, "active": True}, {"_id": 0})
        if not item:
            raise HTTPException(status_code=404, detail="الباقة غير موجودة أو غير متاحة")

        cost = item.get("cost_price", 0.0)
        sell = item.get("sell_price", 0.0)
        tenant_id = user.get("tenant_id") or user.get("id", "")
        ref_id = str(uuid.uuid4())

        # P591-002: fail CLOSED on poisoned catalog data. The old
        # `if cost > 0` was False for NaN, so a poisoned item was FREE (no
        # debit) and wrote default_cost=NaN/default_price=NaN into the
        # tenant's own database — permanent poison manufactured by purchase.
        def _bad(v):
            return isinstance(v, bool) or not isinstance(v, (int, float))                 or not math.isfinite(v)
        if _bad(cost) or _bad(sell):
            raise HTTPException(status_code=409,
                                detail="بيانات الباقة تالفة — راجع الدعم")

        if cost > 0:
            await debit_wallet(
                main_db=main_db,
                entity_id=tenant_id,
                amount=cost,
                ref_type="platform_catalog_purchase",
                ref_id=ref_id,
                description=f"شراء باقة: {item.get('name', '')}",
                created_by=user.get("name", ""),
                entity_type="tenant",
            )

        now = datetime.now(timezone.utc).isoformat()
        service_doc = {
            "id": str(uuid.uuid4()),
            "name": item.get("name", ""),
            "category": item.get("category", "iptv"),
            "supplier_name": item.get("supplier_name", ""),
            "server_name": item.get("server_name", ""),
            "duration_months": item.get("duration_months"),
            "default_cost": cost,
            "default_price": sell,
            "notes": item.get("description", ""),
            "active": True,
            "platform_catalog_id": item_id,
            "created_at": now,
            "created_by": user.get("name", ""),
        }
        try:
            await db.digital_services.insert_one(dict(service_doc))
        except Exception:
            # p549-010: the wallet was already debited — refund it, never leave
            # money taken for a service that was never delivered
            if cost > 0:
                try:
                    from services.wallet_service import credit_wallet
                    await credit_wallet(main_db, tenant_id, cost,
                                        "platform_catalog_refund", ref_id,
                                        "استرجاع شراء باقة فاشل", user.get("name", ""),
                                        entity_type="tenant")
                except Exception:
                    logger.exception("catalog purchase compensation failed for %s", ref_id)
            raise HTTPException(status_code=500, detail="فشل تسجيل شراء الباقة")
        service_doc.pop("_id", None)
        return service_doc

    # ============================================================
    # Dashboard stats
    # ============================================================
    @router.get("/stats")
    async def stats(user: dict = Depends(block_cashier)):
        subs = await db.digital_subscriptions.find({}, {"_id": 0}).to_list(5000)
        total = len(subs)
        active = expiring = expired = 0
        total_profit = 0.0
        total_sales = 0.0
        for s in subs:
            st = _sub_status(s.get("end_date"))
            if st == "active":
                active += 1
            elif st == "expiring":
                expiring += 1
            else:
                expired += 1
            total_profit += _to_float(s.get("profit"))
            total_sales += _to_float(s.get("price"))
        resellers = await db.resellers.find({}, {"_id": 0}).to_list(1000)
        return {
            "total_subscriptions": total,
            "active": active,
            "expiring": expiring,
            "expired": expired,
            "total_profit": round(total_profit, 2),
            "total_sales": round(total_sales, 2),
            "resellers_count": len(resellers),
            "resellers_balance": round(sum(_to_float(r.get("balance")) for r in resellers), 2),
            "services_count": await db.digital_services.count_documents({}),
        }

    return router
