"""
Accounting Routes for NT Commerce
Handles journal entries, invoices, payments, and financial reports
"""
import asyncio
import logging
import math
from datetime import datetime, timezone
from typing import Optional
from fastapi import APIRouter, HTTPException, Depends
import uuid

from config.database import db, client as _client, main_db as _main_db
from utils.auth import get_current_user
from utils.permissions import create_permission_checker
from services.accounting_auto import (
    ensure_accounts, _insert_entry, _line, BOX_ACCOUNT, box_account_code,
)
from services.code_generator import next_code
from utils.money import FINITE_BAND as _FINITE_BAND, finite_or_zero as _fz, sanitize_finite_tree as _sft  # p582/p587
from services.outbox import outbox_write
from pymongo.errors import DuplicateKeyError, PyMongoError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/accounting", tags=["Accounting"])

# p495: accounting WRITES are finance-grade operations. Reads stay on plain
# authentication; writes require the financial-reports permission (admin
# roles bypass inside the checker, exactly like other modules).
_require_permission = create_permission_checker(db, get_current_user)
require_finance = _require_permission("reports.financial")

_ACCOUNT_TYPES = {"asset", "liability", "equity", "revenue", "expense"}


def _req_text(value, label: str) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise HTTPException(status_code=400, detail=f"{label} مطلوب")
    if len(text) > 300:
        raise HTTPException(status_code=400, detail=f"{label} طويل جداً")
    return text


# p603-005: money ceiling (P600-001/P601-006 doctrine) — a finite-but-huge
# amount (1e308) used to be stored 201 and moved cash boxes to -1e308/-inf.
_MONEY_CEILING = 1e12


def _money(value, label: str, allow_zero: bool = False) -> float:
    try:
        amount = float(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{label} غير صالح")
    if not math.isfinite(amount) or amount < 0 or (not allow_zero and amount <= 0):
        raise HTTPException(status_code=400,
                            detail=f"{label} يجب أن يكون {'لا يقل عن صفر' if allow_zero else 'أكبر من صفر'}")
    if amount > _MONEY_CEILING:
        raise HTTPException(status_code=400, detail=f"{label} يتجاوز الحد الأقصى المسموح")
    return round(amount, 2)


def _opt_text(value, label: str, max_len: int) -> str:
    """p603-010: optional bounded text (P600-004 doctrine) — 1MB payloads
    used to be stored 201 on descriptions/notes/attachments."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"{label} غير صالح")
    if len(value) > max_len:
        raise HTTPException(status_code=400, detail=f"{label} طويل جداً")
    return value


def _iso_date(value, label: str) -> str:
    if not value or not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"{label} مطلوب")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{label} غير صالح")
    return parsed.date().isoformat()


def _page_limit(page: int, limit: int, max_limit: int = 500):
    if page < 1:
        raise HTTPException(status_code=400, detail="رقم الصفحة غير صالح")
    if limit < 1 or limit > max_limit:
        raise HTTPException(status_code=400, detail="حجم الصفحة غير صالح")
    return page, limit


async def _validated_lines(lines) -> list:
    """p495: every journal line must reference a REAL account, carry finite
    non-negative amounts, never both sides at once, never an all-zero line."""
    if not isinstance(lines, list) or not lines:
        raise HTTPException(status_code=400, detail="القيد بلا أسطر — أضف سطراً واحداً على الأقل")
    cleaned = []
    for raw in lines:
        if not isinstance(raw, dict):
            raise HTTPException(status_code=400, detail="سطر قيد غير صالح")
        try:
            debit = float(raw.get("debit") or 0)
            credit = float(raw.get("credit") or 0)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="مبلغ سطر القيد غير صالح")
        if not math.isfinite(debit) or not math.isfinite(credit):
            raise HTTPException(status_code=400, detail="مبلغ سطر القيد غير صالح")
        # p603-005: line ceiling — two finite 1e308 lines saturated every
        # official report ($sum -> inf) and $inc'd the account mirror to inf
        if debit > _MONEY_CEILING or credit > _MONEY_CEILING:
            raise HTTPException(status_code=400, detail="مبلغ سطر القيد يتجاوز الحد الأقصى المسموح")
        if debit < 0 or credit < 0:
            raise HTTPException(status_code=400, detail="مبالغ القيد لا تقبل السالب")
        if debit > 0 and credit > 0:
            raise HTTPException(status_code=400, detail="السطر لا يكون مديناً ودائناً معاً")
        if debit == 0 and credit == 0:
            raise HTTPException(status_code=400, detail="سطر بمبلغ صفر")
        account_id = raw.get("account_id")
        acc = await db.accounts.find_one({"id": account_id}, {"_id": 0}) if account_id else None
        if not acc:
            raise HTTPException(status_code=400, detail="حساب غير موجود في دليل الحسابات")
        cleaned.append({
            "account_id": acc["id"],
            "account_code": acc.get("code"),
            "account_name": raw.get("account_name") or acc.get("name_ar") or acc.get("name"),
            "debit": round(debit, 2),
            "credit": round(credit, 2),
        })
    return cleaned


# p582-006: one legacy-poisoned journal LINE (NaN debit / string credit,
# pre-wall data) must not NaN every official report. After each $unwind the
# line passes only when both sides are finite numbers — or absent/null (the
# $ifNull in $sum already treats those as 0).
_FIN_LINE = {
    "$and": [
        {"$or": [{"lines.debit": _FINITE_BAND}, {"lines.debit": None}]},
        {"$or": [{"lines.credit": _FINITE_BAND}, {"lines.credit": None}]},
    ]
}


async def _tx_retry(fn, *args):
    """Run the async callable fn() inside a Mongo transaction, retrying on
    transient conflicts (4 uvicorn workers make races real)."""
    for attempt in range(5):
        try:
            async with await _client.start_session() as _tx:
                async with _tx.start_transaction():
                    return await fn(_tx)
        except PyMongoError as exc:
            if not exc.has_error_label("TransientTransactionError") or attempt == 4:
                raise
            await asyncio.sleep(0.15 * (attempt + 1))


# ============ CHART OF ACCOUNTS ============
    
@router.get("/accounts")
async def get_accounts(
    account_type: Optional[str] = None,
    is_active: bool = True,
    user=Depends(get_current_user)
):
    """Get chart of accounts"""
    query = {}
    if account_type:
        query["account_type"] = account_type
    if is_active is not None:
        query["is_active"] = is_active
    
    accounts = await db.accounts.find(query, {"_id": 0}).sort("code", 1).to_list(500)
    return _sft(accounts)  # p587-006: one legacy NaN balance blinded the chart

@router.post("/accounts", status_code=201)
async def create_account(account: dict, user=Depends(require_finance)):
    """Create a new account"""
    code = _req_text(account.get("code"), "رمز الحساب")
    name = _req_text(account.get("name"), "اسم الحساب")
    account_type = account.get("account_type")
    if account_type not in _ACCOUNT_TYPES:
        raise HTTPException(status_code=400, detail="نوع الحساب غير صالح")
    # Check for duplicate code
    existing = await db.accounts.find_one({"code": code})
    if existing:
        raise HTTPException(status_code=409, detail="Account code already exists")

    account_doc = {
        "id": str(uuid.uuid4()),
        "code": code,
        "name": name,
        "name_ar": _opt_text(account.get("name_ar"), "الاسم العربي", 300) or name,
        "account_type": account_type,
        "parent_id": account.get("parent_id"),
        "description": _opt_text(account.get("description"), "الوصف", 1000),
        "balance": 0,
        "is_active": True,
        "created_by": user["id"],
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    
    await db.accounts.insert_one(account_doc)
    account_doc.pop("_id", None)
    return account_doc

# ============ JOURNAL ENTRIES ============

@router.get("/journal-entries")
async def get_journal_entries(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    status: Optional[str] = None,
    page: int = 1,
    limit: int = 50,
    user=Depends(get_current_user)
):
    """Get journal entries"""
    query = {}
    # p603-006: P575-007 doctrine — garbage bounds are rejected, never a
    # silent wrong window (validation only; the original string keeps the
    # exact window semantics)
    if start_date:
        _iso_date(start_date, "تاريخ البداية")
        query["date"] = {"$gte": start_date}
    if end_date:
        _iso_date(end_date, "تاريخ النهاية")
        query.setdefault("date", {})["$lte"] = end_date
    if status:
        query["status"] = status

    page, limit = _page_limit(page, limit)
    skip = (page - 1) * limit
    entries = await db.journal_entries.find(query, {"_id": 0}).sort("date", -1).skip(skip).limit(limit).to_list(limit)
    total = await db.journal_entries.count_documents(query)

    # p587-006: one legacy-poisoned line blinded the whole journal list
    return {"items": _sft(entries), "total": total, "page": page, "limit": limit}

@router.post("/journal-entries", status_code=201)
async def create_journal_entry(entry: dict, user=Depends(require_finance)):
    """Create a new journal entry"""
    # p495: validate every line (real accounts, finite one-sided non-negative
    # amounts) BEFORE any write; NaN can no longer slip past the balance check.
    lines = await _validated_lines(entry.get("lines"))
    total_debit = round(sum(line["debit"] for line in lines), 2)
    total_credit = round(sum(line["credit"] for line in lines), 2)
    
    if abs(total_debit - total_credit) > 0.01:
        raise HTTPException(status_code=400, detail="Journal entry must be balanced")

    date = _iso_date(entry.get("date"), "تاريخ القيد")
    description = _req_text(entry.get("description"), "وصف القيد")

    # p209: entries dated in a closed fiscal year are forbidden
    _yr = date[:4]
    if _yr in await _closed_fiscal_years(db):
        raise HTTPException(status_code=403, detail=f"السنة المالية {_yr} مقفلة — لا يمكن إضافة قيود إليها")

    # p495: atomic counter — 4 workers can no longer draw the same JE number
    entry_number = await next_code(db, "journal_entries", "JE", 6, False, "entry_number")

    entry_doc = {
        "id": str(uuid.uuid4()),
        "entry_number": entry_number,
        "date": date,
        "reference": (entry.get("reference") or "")[:200],
        "description": description,
        "lines": lines,
        "total_debit": total_debit,
        "total_credit": total_credit,
        "status": "pending",
        "attachments": [_opt_text(a, "المرفق", 500)
                        for a in (entry.get("attachments") or [])[:20]]
        if isinstance(entry.get("attachments") or [], list) else [],
        "created_by": user["id"],
        "created_by_name": user.get("name", ""),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat()
    }
    
    # p495: entry insert + account mirror updates commit or abort together
    async def _work(_tx):
        entry_doc.pop("_id", None)
        await db.journal_entries.insert_one(entry_doc, session=_tx)
        for line in lines:
            balance_change = line["debit"] - line["credit"]
            await db.accounts.update_one(
                {"id": line["account_id"]},
                {"$inc": {"balance": balance_change}},
                session=_tx,
            )
    await _tx_retry(_work)

    entry_doc.pop("_id", None)  # p196: insert_one mutates the doc — ObjectId breaks JSON serialization (500)
    return entry_doc

@router.put("/journal-entries/{entry_id}/approve")
async def approve_journal_entry(entry_id: str, user=Depends(require_finance)):
    """Approve a journal entry"""
    # p209: approving an entry dated in a closed fiscal year is forbidden
    _doc = await db.journal_entries.find_one({"id": entry_id, "status": "pending"}, {"date": 1})
    _yr = str((_doc or {}).get("date", ""))[:4]
    if _doc and _yr in await _closed_fiscal_years(db):
        raise HTTPException(status_code=403, detail=f"السنة المالية {_yr} مقفلة — لا يمكن الاعتماد")
    result = await db.journal_entries.update_one(
        {"id": entry_id, "status": "pending"},
        {
            "$set": {
                "status": "approved",
                "approved_by": user["id"],
                "approved_at": datetime.now(timezone.utc).isoformat(),
                "updated_at": datetime.now(timezone.utc).isoformat()
            }
        }
    )
    
    if result.modified_count == 0:
        raise HTTPException(status_code=404, detail="Entry not found or already approved")
    
    return {"success": True, "message": "Entry approved"}

# ============ INVOICES ============

@router.get("/invoices")
async def get_invoices(
    invoice_type: Optional[str] = None,
    status: Optional[str] = None,
    customer_id: Optional[str] = None,
    supplier_id: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    page: int = 1,
    limit: int = 50,
    user=Depends(get_current_user)
):
    """Get invoices"""
    query = {}
    if invoice_type:
        query["invoice_type"] = invoice_type
    if status:
        query["status"] = status
    if customer_id:
        query["customer_id"] = customer_id
    if supplier_id:
        query["supplier_id"] = supplier_id
    if start_date:
        _iso_date(start_date, "تاريخ البداية")  # p603-006
        query["issue_date"] = {"$gte": start_date}
    if end_date:
        _iso_date(end_date, "تاريخ النهاية")  # p603-006
        query.setdefault("issue_date", {})["$lte"] = end_date

    page, limit = _page_limit(page, limit)
    skip = (page - 1) * limit
    invoices = await db.invoices.find(query, {"_id": 0}).sort("issue_date", -1).skip(skip).limit(limit).to_list(limit)
    total = await db.invoices.count_documents(query)

    return {"items": _sft(invoices), "total": total, "page": page, "limit": limit}  # p587-006

@router.post("/invoices", status_code=201)
async def create_invoice(invoice: dict, user=Depends(require_finance)):
    """Create a new invoice"""
    # p495: validate parties, items, money and dates BEFORE any write
    invoice_type = invoice.get("invoice_type") or "sales"
    if invoice_type not in ("sales", "purchase"):
        raise HTTPException(status_code=400, detail="نوع الفاتورة غير صالح")
    items = invoice.get("items")
    if not isinstance(items, list) or not items:
        raise HTTPException(status_code=400, detail="الفاتورة بلا بنود")
    clean_items = []
    for item in items:
        if not isinstance(item, dict):
            raise HTTPException(status_code=400, detail="بند فاتورة غير صالح")
        qty = _money(item.get("quantity", 1), "كمية البند")
        price = _money(item.get("unit_price", 0), "سعر البند", allow_zero=True)
        clean_items.append({**item, "quantity": qty, "unit_price": price})
    subtotal = round(sum(i2["quantity"] * i2["unit_price"] for i2 in clean_items), 2)
    tax_amount = _money(invoice.get("tax_amount", 0), "مبلغ الضريبة", allow_zero=True)
    discount_amount = _money(invoice.get("discount_amount", 0), "مبلغ الخصم", allow_zero=True)
    total = round(subtotal + tax_amount - discount_amount, 2)
    # p603-005: overflow wall — finite-but-huge items saturated the stored
    # total to inf (proven: SAT x2 -> inf total committed, write-then-500)
    if not math.isfinite(subtotal) or not math.isfinite(total):
        raise HTTPException(status_code=400, detail="إجمالي الفاتورة يتجاوز الحد الأقصى المسموح")
    if total < 0:
        raise HTTPException(status_code=400, detail="إجمالي الفاتورة لا يمكن أن يكون سالباً")
    issue_date = _iso_date(invoice.get("issue_date"), "تاريخ الإصدار")
    due_date = _iso_date(invoice.get("due_date"), "تاريخ الاستحقاق")

    # Get customer/supplier name — the referenced party must exist
    customer_name = ""
    supplier_name = ""
    if invoice.get("customer_id"):
        customer = await db.customers.find_one({"id": invoice["customer_id"]}, {"_id": 0, "name": 1})
        if not customer:
            raise HTTPException(status_code=404, detail="الزبون غير موجود")
        customer_name = customer.get("name", "")
    if invoice.get("supplier_id"):
        supplier = await db.suppliers.find_one({"id": invoice["supplier_id"]}, {"_id": 0, "name": 1})
        if not supplier:
            raise HTTPException(status_code=404, detail="المورد غير موجود")
        supplier_name = supplier.get("name", "")

    # p495: atomic per-type numbering (was count+1 — duplicated under 4 workers)
    prefix = "INV" if invoice_type == "sales" else "BILL"
    invoice_number = await next_code(db, "invoices", prefix, 6, False, "invoice_number")

    invoice_doc = {
        "id": str(uuid.uuid4()),
        "invoice_number": invoice_number,
        "invoice_type": invoice_type,
        "customer_id": invoice.get("customer_id"),
        "customer_name": customer_name,
        "supplier_id": invoice.get("supplier_id"),
        "supplier_name": supplier_name,
        "issue_date": issue_date,
        "due_date": due_date,
        "items": clean_items,
        "subtotal": subtotal,
        "tax_amount": tax_amount,
        "discount_amount": discount_amount,
        "total": total,
        "paid_amount": 0,
        "balance_due": total,
        "status": "draft",
        "notes": _opt_text(invoice.get("notes"), "الملاحظات", 2000),
        "terms": _opt_text(invoice.get("terms"), "الشروط", 2000),
        "currency": invoice.get("currency", "DZD"),
        "created_by": user["id"],
        "created_at": datetime.now(timezone.utc).isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat()
    }

    await db.invoices.insert_one(invoice_doc)
    invoice_doc.pop("_id", None)  # p495: insert_one mutates the doc — ObjectId broke JSON (500 after commit)
    return invoice_doc

# p495: only document fields are client-editable; money/state fields
# (paid_amount, balance_due, status, invoice_number, subtotal, total) are
# server-owned and rejected explicitly.
_INVOICE_EDITABLE = {"items", "tax_amount", "discount_amount", "notes", "terms",
                     "issue_date", "due_date", "currency", "customer_id",
                     "supplier_id"}


@router.put("/invoices/{invoice_id}")
async def update_invoice(invoice_id: str, updates: dict, user=Depends(require_finance)):
    """Update an invoice"""
    rejected = sorted(set(updates) - _INVOICE_EDITABLE)
    if rejected:
        raise HTTPException(status_code=400,
                            detail=f"حقول غير قابلة للتعديل: {', '.join(rejected)}")
    current = await db.invoices.find_one({"id": invoice_id})
    if not current:
        raise HTTPException(status_code=404, detail="Invoice not found")

    merged = {**current, **updates}
    if "issue_date" in updates:
        updates["issue_date"] = _iso_date(updates["issue_date"], "تاريخ الإصدار")
        merged["issue_date"] = updates["issue_date"]
    if "due_date" in updates:
        updates["due_date"] = _iso_date(updates["due_date"], "تاريخ الاستحقاق")
        merged["due_date"] = updates["due_date"]
    if "customer_id" in updates and updates["customer_id"]:
        customer = await db.customers.find_one({"id": updates["customer_id"]}, {"_id": 0, "name": 1})
        if not customer:
            raise HTTPException(status_code=404, detail="الزبون غير موجود")
        updates["customer_name"] = customer.get("name", "")
        merged["customer_name"] = updates["customer_name"]
    if "supplier_id" in updates and updates["supplier_id"]:
        supplier = await db.suppliers.find_one({"id": updates["supplier_id"]}, {"_id": 0, "name": 1})
        if not supplier:
            raise HTTPException(status_code=404, detail="المورد غير موجود")
        updates["supplier_name"] = supplier.get("name", "")
        merged["supplier_name"] = updates["supplier_name"]
    if "tax_amount" in updates:
        updates["tax_amount"] = _money(updates["tax_amount"], "مبلغ الضريبة", allow_zero=True)
        merged["tax_amount"] = updates["tax_amount"]
    if "discount_amount" in updates:
        updates["discount_amount"] = _money(updates["discount_amount"], "مبلغ الخصم", allow_zero=True)
        merged["discount_amount"] = updates["discount_amount"]

    money_touched = {"items", "tax_amount", "discount_amount"} & set(updates)
    if money_touched:
        items = merged.get("items") or []
        if not isinstance(items, list) or not items:
            raise HTTPException(status_code=400, detail="الفاتورة بلا بنود")
        clean_items = []
        for item in items:
            if not isinstance(item, dict):
                raise HTTPException(status_code=400, detail="بند فاتورة غير صالح")
            qty = _money(item.get("quantity", 1), "كمية البند")
            price = _money(item.get("unit_price", 0), "سعر البند", allow_zero=True)
            clean_items.append({**item, "quantity": qty, "unit_price": price})
        subtotal = round(sum(i2["quantity"] * i2["unit_price"] for i2 in clean_items), 2)
        # p495: recompute from the MERGED document — stored tax/discount are
        # no longer silently zeroed when only items change
        total = round(subtotal + float(merged.get("tax_amount") or 0)
                      - float(merged.get("discount_amount") or 0), 2)
        if total < 0:
            raise HTTPException(status_code=400, detail="إجمالي الفاتورة لا يمكن أن يكون سالباً")
        paid = round(float(current.get("paid_amount") or 0), 2)
        if paid > total + 0.005:
            raise HTTPException(status_code=400, detail="الإجمالي الجديد أقل من المبلغ المدفوع")
        updates["items"] = clean_items
        updates["subtotal"] = subtotal
        updates["total"] = total
        updates["balance_due"] = round(max(0.0, total - paid), 2)
        if paid > 0:
            updates["status"] = "paid" if total - paid <= 0.005 else "partial"

    updates["updated_at"] = datetime.now(timezone.utc).isoformat()

    result = await db.invoices.update_one(
        {"id": invoice_id},
        {"$set": updates}
    )

    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Invoice not found")

    return {"success": True}

@router.put("/invoices/{invoice_id}/send")
async def send_invoice(invoice_id: str, user=Depends(require_finance)):
    """Mark invoice as sent"""
    result = await db.invoices.update_one(
        {"id": invoice_id, "status": "draft"},
        {"$set": {"status": "sent", "sent_at": datetime.now(timezone.utc).isoformat()}}
    )
    if result.modified_count == 0:
        raise HTTPException(status_code=404, detail="Invoice not found or not in draft status")
    return {"success": True}

# ============ PAYMENTS ============

@router.get("/payments")
async def get_payments(
    payment_type: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    page: int = 1,
    limit: int = 50,
    user=Depends(get_current_user)
):
    """Get payments"""
    query = {}
    if payment_type:
        query["payment_type"] = payment_type
    if start_date:
        _iso_date(start_date, "تاريخ البداية")  # p603-006
        query["payment_date"] = {"$gte": start_date}
    if end_date:
        _iso_date(end_date, "تاريخ النهاية")  # p603-006
        query.setdefault("payment_date", {})["$lte"] = end_date

    page, limit = _page_limit(page, limit)
    skip = (page - 1) * limit
    payments = await db.payments.find(query, {"_id": 0}).sort("payment_date", -1).skip(skip).limit(limit).to_list(limit)
    total = await db.payments.count_documents(query)

    return {"items": _sft(payments), "total": total, "page": page, "limit": limit}  # p587-006

@router.post("/payments", status_code=201)
async def create_payment(payment: dict, user=Depends(require_finance)):
    """Record a payment"""
    # p495: full validation first — no more ghost invoices, ghost boxes,
    # negative amounts or overpayments moving cash.
    payment_type = payment.get("payment_type") or "received"
    if payment_type not in ("received", "made"):
        raise HTTPException(status_code=400, detail="نوع الدفعة غير صالح")
    amount = _money(payment.get("amount"), "مبلغ الدفعة")
    pay_date = _iso_date(payment.get("payment_date"), "تاريخ الدفعة")
    # p587-001: the auto journal entry below is dated pay_date — a payment
    # dated inside a CLOSED fiscal year used to mutate the locked books
    # (the p209 guard covered only manual entries and approve). Reject it
    # before the box, the document or the ledger move.
    _yr = pay_date[:4]
    if _yr in await _closed_fiscal_years(db):
        raise HTTPException(status_code=403,
                            detail=f"السنة المالية {_yr} مقفلة — لا يمكن تسجيل دفعة بتاريخ داخلها")
    method = (payment.get("payment_method") or "cash")
    method = method.strip() if isinstance(method, str) else ""
    if not await db.cash_boxes.find_one({"id": method}, {"_id": 0, "id": 1}):
        raise HTTPException(status_code=400, detail="الصندوق غير موجود")

    # Get customer/supplier name
    customer_name = ""
    supplier_name = ""
    invoice_number = ""

    if payment.get("customer_id"):
        customer = await db.customers.find_one({"id": payment["customer_id"]}, {"_id": 0, "name": 1})
        if not customer:
            raise HTTPException(status_code=404, detail="الزبون غير موجود")
        customer_name = customer.get("name", "")
    if payment.get("supplier_id"):
        supplier = await db.suppliers.find_one({"id": payment["supplier_id"]}, {"_id": 0, "name": 1})
        if not supplier:
            raise HTTPException(status_code=404, detail="المورد غير موجود")
        supplier_name = supplier.get("name", "")
    invoice_id = payment.get("invoice_id")
    if invoice_id:
        invoice = await db.invoices.find_one({"id": invoice_id}, {"_id": 0, "invoice_number": 1})
        if not invoice:
            raise HTTPException(status_code=404, detail="الفاتورة غير موجودة")
        invoice_number = invoice.get("invoice_number", "")

    prefix = "RCP" if payment_type == "received" else "PMT"
    # p495: atomic per-type numbering (was count+1 — duplicated under 4 workers)
    payment_number = await next_code(db, "payments", prefix, 6, False, "payment_number")

    payment_doc = {
        "id": str(uuid.uuid4()),
        "payment_number": payment_number,
        "payment_type": payment_type,
        "invoice_id": invoice_id,
        "invoice_number": invoice_number,
        "customer_id": payment.get("customer_id"),
        "customer_name": customer_name,
        "supplier_id": payment.get("supplier_id"),
        "supplier_name": supplier_name,
        "amount": amount,
        "payment_method": method,
        "payment_date": pay_date,
        "reference": _opt_text(payment.get("reference"), "المرجع", 200),
        "notes": _opt_text(payment.get("notes"), "الملاحظات", 2000),
        "status": "completed",
        "created_by": user["id"],
        "created_at": datetime.now(timezone.utc).isoformat()
    }

    balance_change = amount if payment_type == "received" else -amount
    now = datetime.now(timezone.utc).isoformat()

    async def _work(_tx):
        payment_doc.pop("_id", None)
        # Re-read inside the transaction: concurrent payments re-evaluate the
        # remaining balance after each transient-conflict retry.
        if invoice_id:
            inv = await db.invoices.find_one({"id": invoice_id}, session=_tx)
            if not inv:
                raise HTTPException(status_code=404, detail="الفاتورة غير موجودة")
            due = round(float(inv.get("balance_due") or 0), 2)
            if amount > due + 0.005:
                raise HTTPException(status_code=400, detail="المبلغ يتجاوز المتبقي على الفاتورة")
        await db.payments.insert_one(payment_doc, session=_tx)
        if invoice_id:
            new_paid = round(float(inv.get("paid_amount") or 0) + amount, 2)
            new_balance = round(float(inv.get("total") or 0) - new_paid, 2)
            new_status = "paid" if new_balance <= 0.005 else "partial"
            await db.invoices.update_one(
                {"id": invoice_id},
                {"$set": {"paid_amount": new_paid,
                          "balance_due": max(0.0, new_balance),
                          "status": new_status,
                          "updated_at": now}},
                session=_tx,
            )
        moved = await db.cash_boxes.update_one(
            {"id": method},
            {"$inc": {"balance": balance_change}, "$set": {"updated_at": now}},
            session=_tx,
        )
        if moved.matched_count != 1:
            raise HTTPException(status_code=400, detail="الصندوق غير موجود")
        await db.transactions.insert_one(
            {"id": str(uuid.uuid4()), "cash_box_id": method,
             "type": "income" if payment_type == "received" else "expense",
             "amount": amount,
             "description": f"دفعة {payment_number}" + (f" — فاتورة {invoice_number}" if invoice_number else ""),
             "reference_type": "accounting_payment",
             "reference_id": payment_doc["id"],
             "created_at": now, "created_by": user.get("name", "")},
            session=_tx,
        )
    await _tx_retry(_work)

    # Post the journal entry (cash-basis: collection is revenue, disbursement
    # is operating expense). The sparse unique (reference_id, source_tag)
    # index keeps redelivery idempotent.
    try:
        accounts = await ensure_accounts(db)
        box_code = BOX_ACCOUNT.get(method, "530")
        if payment_type == "received":
            lines = [_line(accounts[box_code], debit=amount),
                     _line(accounts["700"], credit=amount)]
        else:
            lines = [_line(accounts["610"], debit=amount),
                     _line(accounts[box_code], credit=amount)]
        await _insert_entry(
            db,
            reference=payment_number,
            reference_id=payment_doc["id"],
            source_tag="accounting_payment",
            description=f"قيد تلقائي — دفعة {payment_number}",
            lines=lines,
            date=pay_date,
        )
    except Exception:
        logger.exception("accounting payment journal post failed")

    payment_doc.pop("_id", None)  # p495: ObjectId broke JSON (500 after commit)
    return payment_doc

# ============ EXPENSES ============

@router.get("/expenses")
async def get_expenses(
    category: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    page: int = 1,
    limit: int = 50,
    user=Depends(get_current_user)
):
    """Get expenses"""
    query = {}
    if category:
        query["category"] = category
    date_cond = {}
    if start_date:
        _iso_date(start_date, "تاريخ البداية")  # p603-006
        date_cond["$gte"] = start_date
    if end_date:
        _iso_date(end_date, "تاريخ النهاية")  # p603-006
        date_cond["$lte"] = end_date
    if date_cond:
        query["$or"] = [{"date": date_cond}, {"expense_date": date_cond}]

    page, limit = _page_limit(page, limit)
    skip = (page - 1) * limit
    expenses = await db.expenses.find(query, {"_id": 0}).sort([("date", -1), ("expense_date", -1)]).skip(skip).limit(limit).to_list(limit)
    total = await db.expenses.count_documents(query)

    return {"items": _sft(expenses), "total": total, "page": page, "limit": limit}  # p587-006

@router.post("/expenses", status_code=201)
async def create_expense(expense: dict, user=Depends(require_finance)):
    """Record an expense (legacy accounting form — hardened in p495 to the
    same standard as expenses_routes: validated, atomic, journaled)."""
    category = _req_text(expense.get("category"), "فئة المصروف")
    description = _req_text(expense.get("description"), "وصف المصروف")
    amount = _money(expense.get("amount"), "مبلغ المصروف")
    exp_date = _iso_date(expense.get("date") or expense.get("expense_date"), "تاريخ المصروف")
    method = expense.get("payment_method") or "cash"
    method = method.strip() if isinstance(method, str) else ""
    if not await db.cash_boxes.find_one({"id": method}, {"_id": 0, "id": 1}):
        raise HTTPException(status_code=400, detail="الصندوق غير موجود")

    # p495: atomic numbering (was count+1 — duplicated under 4 workers)
    expense_number = await next_code(db, "expenses", "EXP", 6, False, "expense_number")

    expense_doc = {
        "id": str(uuid.uuid4()),
        "expense_number": expense_number,
        "category": category,
        "description": description,
        "title": description,
        "date": exp_date,
        "amount": amount,
        "expense_date": exp_date,
        "payment_method": method,
        "vendor": _opt_text(expense.get("vendor"), "المورّد", 300),
        "receipt_url": _opt_text(expense.get("receipt_url"), "رابط الإيصال", 500),
        "account_id": expense.get("account_id"),
        "notes": _opt_text(expense.get("notes"), "الملاحظات", 2000),
        "is_recurring": expense.get("is_recurring", False),
        "recurring_frequency": expense.get("recurring_frequency"),
        "currency": "DZD",
        "status": "recorded",
        "created_by": user["id"],
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    now = datetime.now(timezone.utc).isoformat()

    async def _work(_tx):
        expense_doc.pop("_id", None)
        await db.expenses.insert_one(expense_doc, session=_tx)
        moved = await db.cash_boxes.update_one(
            {"id": method},
            {"$inc": {"balance": -amount}, "$set": {"updated_at": now}},
            session=_tx,
        )
        if moved.matched_count != 1:
            raise HTTPException(status_code=400, detail="الصندوق غير موجود")
        await db.transactions.insert_one(
            {"id": str(uuid.uuid4()), "cash_box_id": method, "type": "expense",
             "amount": amount, "description": f"مصروف - {description}",
             "reference_type": "expense", "reference_id": expense_doc["id"],
             "created_at": now, "created_by": user.get("name", "")},
            session=_tx,
        )
        # p495: outbox → auto journal entry (expense.created) — cash out is
        # no longer invisible to the books
        await outbox_write(
            _main_db,
            "expense.created",
            {"expense_id": expense_doc["id"], "code": expense_number,
             "title": description, "amount": amount, "currency": "DZD",
             "payment_method": method, "category": category},
            tenant_id=user.get("tenant_id") or "platform",
            source="accounting_routes",
            session=_tx,
        )
    await _tx_retry(_work)

    expense_doc.pop("_id", None)  # p495: ObjectId broke JSON (500 after commit)
    return expense_doc

# ============ FINANCIAL REPORTS ============

# p212: shared helper — per-account debit-positive nets from journal LINES
async def _jl_window_nets(tdb, start: str = None, end: str = None) -> dict:
    date_q = {}
    if start:
        date_q["$gte"] = start
    if end:
        date_q["$lte"] = end
    pipeline = ([{"$match": {"date": date_q}}] if date_q else []) + [
        {"$unwind": "$lines"},
        {"$match": _FIN_LINE},  # p582-006
        {"$group": {"_id": "$lines.account_code",
                    "d": {"$sum": "$lines.debit"}, "c": {"$sum": "$lines.credit"}}},
    ]
    agg = await tdb.journal_entries.aggregate(pipeline).to_list(None)
    return {r["_id"]: round(r["d"] - r["c"], 2) for r in agg}


@router.get("/reports/profit-loss")
async def get_profit_loss_report(
    start_date: str,
    end_date: str,
    user=Depends(get_current_user)
):
    """p212: P&L from journal-entry LINES (was SmartReporterAgent document
    math: it summed every sales doc in the window and matched expenses on
    the nonexistent expense_date field). Same response keys as legacy."""
    # p575: official reports reject garbage dates (P573-006 doctrine)
    start_date = _iso_date(start_date, "تاريخ البداية")
    end_date = _iso_date(end_date, "تاريخ النهاية")
    nets = await _jl_window_nets(db, start_date, end_date)
    revenue_accounts = {c: round(-n, 2) for c, n in nets.items() if c.startswith("7")}
    total_revenue = round(sum(revenue_accounts.values()), 2)
    total_cogs = round(nets.get("600", 0.0), 2)
    operating = {c: n for c, n in nets.items() if c.startswith("6") and c != "600"}
    total_expenses = round(sum(operating.values()), 2)
    return _sft({  # p603-004: P593-005 doctrine — banded finite lines
        # still saturate Mongo $sum to inf; raw output killed strict-JSON
        "period_start": start_date,
        "period_end": end_date,
        "revenue": {"sales": total_revenue, "total": total_revenue, "accounts": revenue_accounts},
        "cost_of_goods_sold": {"purchases": total_cogs, "total": total_cogs},
        "gross_profit": round(total_revenue - total_cogs, 2),
        "operating_expenses": operating,
        "total_operating_expenses": total_expenses,
        "operating_income": round(total_revenue - total_cogs - total_expenses, 2),
        "net_income": round(total_revenue - total_cogs - total_expenses, 2),
        "basis": "journal_lines",
        "generated_at": datetime.now(timezone.utc).isoformat()
    })  # p603-004


@router.get("/reports/balance-sheet")
async def get_balance_sheet(
    as_of_date: str,
    user=Depends(get_current_user)
):
    """p212: balance sheet from journal-entry LINES as of the date (was
    SmartReporterAgent mirror/document snapshot that ignored as_of_date).
    Same response keys as legacy."""
    as_of_date = _iso_date(as_of_date, "تاريخ المرجع")
    nets = await _jl_window_nets(db, None, as_of_date)
    cash = round(sum(n for c, n in nets.items() if c.startswith("5")), 2)
    receivables = round(nets.get("411", 0.0), 2)
    inventory = round(nets.get("380", 0.0), 2)
    prepaid = round(nets.get("402", 0.0), 2)
    total_assets = round(cash + receivables + inventory + prepaid, 2)
    payables = round(-nets.get("401", 0.0), 2)
    deposits = round(-sum(n for c, n in nets.items() if c.startswith("2")), 2)
    total_liabilities = round(payables + deposits, 2)
    capital = round(-sum(n for c, n in nets.items() if c.startswith("1")), 2)
    result = round(-sum(n for c, n in nets.items() if c[:1] in ("6", "7")), 2)
    total_equity = round(capital + result, 2)
    return _sft({  # p603-004: saturation doctrine (P593-005)
        "as_of_date": as_of_date,
        "assets": {
            "current_assets": {
                "cash": cash,
                "accounts_receivable": receivables,
                "inventory": inventory,
                "prepaid_expenses": prepaid
            },
            "total_current_assets": total_assets,
            "total_assets": total_assets
        },
        "liabilities": {
            "current_liabilities": {
                "accounts_payable": payables,
                "customer_deposits": deposits
            },
            "total_current_liabilities": total_liabilities,
            "total_liabilities": total_liabilities
        },
        "equity": {
            "capital": capital,
            "retained_earnings": result,
            "total_equity": total_equity
        },
        "total_liabilities_and_equity": round(total_liabilities + total_equity, 2),
        "balanced": abs(total_assets - total_liabilities - total_equity) <= 0.01,
        "basis": "journal_lines",
        "generated_at": datetime.now(timezone.utc).isoformat()
    })  # p603-004


@router.get("/reports/cash-flow")
async def get_cash_flow_report(
    start_date: str,
    end_date: str,
    user=Depends(get_current_user)
):
    """p212: cash flow from journal-entry LINES — every movement on the 5xx
    box accounts, classified by the counter accounts of its entry:
    financing = capital 1xx, investing = fixed/inventory 3xx, else operating.
    (Was SmartReporterAgent doc math with the nonexistent expense_date field.)
    Same response keys as legacy."""
    start_date = _iso_date(start_date, "تاريخ البداية")
    end_date = _iso_date(end_date, "تاريخ النهاية")
    cursor = db.journal_entries.find(
        {"date": {"$gte": start_date, "$lte": end_date}},
        {"_id": 0, "entry_number": 1, "lines": 1})
    op_detail = {"sales": 0.0, "receivables_collected": 0.0, "expenses": 0.0,
                 "purchases": 0.0, "deposits": 0.0, "other": 0.0}
    inv_net = fin_net = 0.0
    async for entry in cursor:
        lines = entry.get("lines", [])
        # p603-002: P582-006 doctrine on the PYTHON loop too — a raw legacy
        # line crashed here (text credit -> TypeError 500) or leaked NaN into
        # the financing/investing nets (NaN is truthy: `if not box` passed)
        box = round(sum(_fz(line.get("debit", 0)) - _fz(line.get("credit", 0))
                        for line in lines if str(line.get("account_code", "")).startswith("5")), 2)
        if not box:
            continue
        counters = [line for line in lines if not str(line.get("account_code", "")).startswith("5")]
        classes = {str(c.get("account_code", ""))[:1] for c in counters}
        if "1" in classes:
            fin_net += box
            continue
        if "3" in classes:
            inv_net += box
            continue
        for c in counters:
            flow = round(_fz(c.get("credit", 0)) - _fz(c.get("debit", 0)), 2)  # cash mirror of this line (p603-002)
            code = str(c.get("account_code", ""))
            if code.startswith("7"):
                op_detail["sales"] += flow
            elif code.startswith("411"):
                op_detail["receivables_collected"] += flow
            elif code.startswith("6"):
                op_detail["expenses"] += flow
            elif code.startswith("40"):
                op_detail["purchases"] += flow
            elif code.startswith("203"):
                op_detail["deposits"] += flow
            else:
                op_detail["other"] += flow
    op_net = round(sum(op_detail.values()), 2)
    return _sft({  # p603-004: saturation doctrine (P593-005)
        "period_start": start_date,
        "period_end": end_date,
        "operating_activities": {
            "cash_from_sales": round(op_detail["sales"] + op_detail["receivables_collected"], 2),
            "cash_paid_for_expenses": round(op_detail["expenses"], 2),
            "cash_paid_for_purchases": round(op_detail["purchases"], 2),
            "customer_deposits": round(op_detail["deposits"], 2),
            "other_operating": round(op_detail["other"], 2),
            "net_cash_from_operating": op_net
        },
        "investing_activities": {"net_cash_from_investing": round(inv_net, 2)},
        "financing_activities": {"net_cash_from_financing": round(fin_net, 2)},
        "net_cash_flow": round(op_net + inv_net + fin_net, 2),
        "basis": "journal_lines",
        "generated_at": datetime.now(timezone.utc).isoformat()
    })  # p603-004

@router.get("/reports/trial-balance")
async def get_trial_balance(
    as_of_date: str,
    user=Depends(get_current_user)
):
    """Generate Trial Balance.

    p196: computed from journal-entry LINES with date <= as_of_date (the
    as-of date is honoured; previously the live account mirror was returned
    regardless of the requested date). Response shape is a superset of the
    original: same keys plus gross totals, per-account line counts and
    auto/manual entry breakdown.
    """
    as_of_date = _iso_date(as_of_date, "تاريخ المرجع")
    accounts = await db.accounts.find({"is_active": True}, {"_id": 0}).to_list(500)

    # gross debit/credit per account from journal lines within the window
    pipeline = [
        {"$match": {"date": {"$lte": as_of_date}}},
        {"$unwind": "$lines"},
        {"$match": _FIN_LINE},  # p582-006
        {"$group": {
            "_id": "$lines.account_id",
            "account_code": {"$first": "$lines.account_code"},
            "total_debit": {"$sum": {"$ifNull": ["$lines.debit", 0]}},
            "total_credit": {"$sum": {"$ifNull": ["$lines.credit", 0]}},
            "lines_count": {"$sum": 1},
        }},
    ]
    movement = {}
    async for row in db.journal_entries.aggregate(pipeline):
        movement[row["_id"]] = row

    date_q = {"date": {"$lte": as_of_date}}
    entries_count = await db.journal_entries.count_documents(date_q)
    auto_entries = await db.journal_entries.count_documents({**date_q, "source": "auto"})

    def _row(code, name, atype, mov):
        td = round(mov["total_debit"], 2) if mov else 0.0
        tc = round(mov["total_credit"], 2) if mov else 0.0
        balance = round(td - tc, 2)
        return {
            "account_code": code,
            "account_name": name,
            "account_type": atype,
            "total_debit": td,
            "total_credit": tc,
            "balance": balance,
            "debit": balance if balance > 0 else 0,
            "credit": -balance if balance < 0 else 0,
            "entries_count": mov["lines_count"] if mov else 0,
        }

    trial_balance = []
    seen = set()
    for account in accounts:
        seen.add(account.get("id"))
        trial_balance.append(_row(
            account.get("code"),
            account.get("name_ar") or account.get("name"),
            account.get("account_type"),
            movement.get(account.get("id")),
        ))
    # lines pointing at deactivated/deleted accounts still surface honestly
    for acc_id, mov in movement.items():
        if acc_id in seen:
            continue
        trial_balance.append(_row(mov.get("account_code") or "?", "(حساب غير نشط)", None, mov))

    trial_balance.sort(key=lambda r: str(r["account_code"] or ""))
    total_debit = round(sum(r["debit"] for r in trial_balance), 2)
    total_credit = round(sum(r["credit"] for r in trial_balance), 2)

    return _sft({  # p603-004: saturation doctrine (P593-005)
        "as_of_date": as_of_date,
        "accounts": trial_balance,
        "total_debit": total_debit,
        "total_credit": total_credit,
        "is_balanced": abs(total_debit - total_credit) < 0.01,
        "entries_count": entries_count,
        "auto_entries": auto_entries,
        "manual_entries": entries_count - auto_entries,
        "basis": "journal_lines",
        "generated_at": datetime.now(timezone.utc).isoformat()
    })  # p603-004

@router.get("/reports/income-statement")
async def get_income_statement(
    start_date: str,
    end_date: str,
    user=Depends(get_current_user)
):
    """p197: Income statement computed from journal-entry LINES within
    [start_date, end_date]. Class 7 = revenue (credit-nature),
    class 60x = COGS, other class 6 = operating expenses (debit-nature)."""
    start_date = _iso_date(start_date, "تاريخ البداية")
    end_date = _iso_date(end_date, "تاريخ النهاية")
    pipeline = [
        {"$match": {"date": {"$gte": start_date, "$lte": end_date}}},
        {"$unwind": "$lines"},
        {"$match": _FIN_LINE},  # p582-006
        {"$group": {
            "_id": "$lines.account_id",
            "account_code": {"$first": "$lines.account_code"},
            "account_name": {"$first": "$lines.account_name"},
            "total_debit": {"$sum": {"$ifNull": ["$lines.debit", 0]}},
            "total_credit": {"$sum": {"$ifNull": ["$lines.credit", 0]}},
        }},
    ]
    revenue, cogs_accounts, operating = [], [], []
    async for row in db.journal_entries.aggregate(pipeline):
        code = str(row.get("account_code") or "")
        name = row.get("account_name") or ""
        if code.startswith("7"):
            amount = round(row["total_credit"] - row["total_debit"], 2)
            if amount:
                revenue.append({"account_code": code, "account_name": name, "amount": amount})
        elif code.startswith("6"):
            amount = round(row["total_debit"] - row["total_credit"], 2)
            if not amount:
                continue
            item = {"account_code": code, "account_name": name, "amount": amount}
            (cogs_accounts if code.startswith("60") else operating).append(item)
    revenue.sort(key=lambda r: r["account_code"])
    cogs_accounts.sort(key=lambda r: r["account_code"])
    operating.sort(key=lambda r: r["account_code"])
    revenue_total = round(sum(r["amount"] for r in revenue), 2)
    cogs_total = round(sum(r["amount"] for r in cogs_accounts), 2)
    operating_total = round(sum(r["amount"] for r in operating), 2)
    gross_profit = round(revenue_total - cogs_total, 2)
    net_profit = round(gross_profit - operating_total, 2)
    entries_count = await db.journal_entries.count_documents({"date": {"$gte": start_date, "$lte": end_date}})

    return _sft({  # p603-004: saturation doctrine (P593-005)
        "start_date": start_date,
        "end_date": end_date,
        "revenue_accounts": revenue,
        "revenue_total": revenue_total,
        "cogs_accounts": cogs_accounts,
        "cogs_total": cogs_total,
        "gross_profit": gross_profit,
        "operating_accounts": operating,
        "operating_total": operating_total,
        "net_profit": net_profit,
        "entries_count": entries_count,
        "basis": "journal_lines",
        "generated_at": datetime.now(timezone.utc).isoformat()
    })  # p603-004

@router.get("/reports/balance-sheet-journal")
async def get_balance_sheet_journal(
    as_of_date: str,
    user=Depends(get_current_user)
):
    """p198: Balance sheet (financial position) from journal-entry LINES as of
    a date. Assets = 3xx/4xx(debit-nature)/5xx boxes; liabilities = 401;
    equity = period result (7xx net − 6xx net). Double-entry guarantees
    assets == liabilities + equity; is_balanced reports the live check."""
    as_of_date = _iso_date(as_of_date, "تاريخ المرجع")
    pipeline = [
        {"$match": {"date": {"$lte": as_of_date}}},
        {"$unwind": "$lines"},
        {"$match": _FIN_LINE},  # p582-006
        {"$group": {
            "_id": "$lines.account_id",
            "account_code": {"$first": "$lines.account_code"},
            "account_name": {"$first": "$lines.account_name"},
            "total_debit": {"$sum": {"$ifNull": ["$lines.debit", 0]}},
            "total_credit": {"$sum": {"$ifNull": ["$lines.credit", 0]}},
        }},
    ]
    assets, liabilities, equity_accounts = [], [], []
    result = 0.0
    async for row in db.journal_entries.aggregate(pipeline):
        code = str(row.get("account_code") or "")
        name = row.get("account_name") or ""
        net = round(row["total_debit"] - row["total_credit"], 2)
        if code.startswith("7"):
            result -= net  # credit-nature: negative net = revenue
        elif code.startswith("6"):
            result -= net  # debit-nature: positive net = expense
        elif code.startswith("401"):
            if net:
                liabilities.append({"account_code": code, "account_name": name, "amount": round(-net, 2)})
        elif code[:1] == "2":
            # p206: class-2 liabilities (203 customer deposits, credit-nature)
            if net:
                liabilities.append({"account_code": code, "account_name": name, "amount": round(-net, 2)})
        elif code[:1] == "1":
            # p199: capital & other class-1 equity accounts (credit-nature)
            if net:
                equity_accounts.append({"account_code": code, "account_name": name, "amount": round(-net, 2)})
        elif code[:1] in ("3", "4", "5"):
            if net:
                assets.append({"account_code": code, "account_name": name, "amount": net})
    assets.sort(key=lambda r: r["account_code"])
    liabilities.sort(key=lambda r: r["account_code"])
    equity_accounts.sort(key=lambda r: r["account_code"])
    assets_total = round(sum(a["amount"] for a in assets), 2)
    liabilities_total = round(sum(a["amount"] for a in liabilities), 2)
    result = round(result, 2)
    equity_capital = round(sum(e["amount"] for e in equity_accounts), 2)
    equity_total = round(equity_capital + result, 2)
    return _sft({  # p603-004: saturation doctrine (P593-005)
        "as_of_date": as_of_date,
        "assets": assets,
        "assets_total": assets_total,
        "liabilities": liabilities,
        "liabilities_total": liabilities_total,
        "equity_accounts": equity_accounts,
        "equity_capital": equity_capital,
        "equity_result": result,
        "equity_total": equity_total,
        "is_balanced": abs(assets_total - (liabilities_total + equity_total)) < 0.01,
        "basis": "journal_lines",
        "generated_at": datetime.now(timezone.utc).isoformat()
    })  # p603-004

# ============ p199: OPENING BALANCES ============

OPENING_SOURCE_TAG = "opening"


async def _compute_opening(tdb):
    """Actual pre-auto-entry balances vs current journal nets → delta lines.

    Targets (what the journal SHOULD mirror today):
      380 inventory     = Σ qty × purchase_price (stockable products)
      5xx cash boxes    = live cash_boxes balances
      411 receivables   = Σ remaining > 0 on sales
      401 payables      = Σ remaining > 0 on purchases (credit-nature)
      101 capital       = balancing figure
    Each delta = target − current journal net (debit-positive), so the entry
    never double-counts movements the journal already recorded.
    """
    inv = {"val": 0.0, "n": 0}
    async for r in tdb.products.aggregate([
        {"$match": {"is_non_stockable": {"$ne": True},
                    # p603-008: P581/P593-005 doctrine — a TEXT quantity used
                    # to kill the $multiply (500), and finite-but-huge pairs
                    # saturated the stock value to inf (then committed by
                    # apply). Band + convert: poison reads as 0, like /stats.
                    "quantity": dict(_FINITE_BAND),
                    "purchase_price": dict(_FINITE_BAND)}},
        {"$group": {"_id": None, "n": {"$sum": 1}, "val": {"$sum": {
            "$multiply": [
                {"$convert": {"input": "$quantity", "to": "double", "onError": 0, "onNull": 0}},
                {"$convert": {"input": "$purchase_price", "to": "double", "onError": 0, "onNull": 0}}]}}}},
    ]):
        inv = {"val": round(r["val"], 2) if math.isfinite(r["val"]) else 0.0, "n": r["n"]}

    boxes = []
    box_totals = {}
    async for b in tdb.cash_boxes.find({}, {"_id": 0}).sort("id", 1):
        # p575: resolve with the JOURNAL's rule (box_account_code) and
        # accumulate per account — custom tills book to 530, so the target
        # for 530 is cash + every custom till. The old BOX_ACCOUNT-only
        # lookup skipped custom boxes entirely: the preview cried "excess
        # cash" on healthy books and apply posted a false correction.
        code = box_account_code(b.get("id"))
        # p603-008: raw float(x or 0) crashed on TEXT ("abc" -> ValueError
        # -> preview 500) and NaN is truthy (nan deltas -> committed poison)
        bal = round(_fz(b.get("balance")), 2)
        boxes.append({"box_id": b.get("id"), "account_code": code,
                      "name": b.get("name"), "balance": bal})
        box_totals[code] = round(box_totals.get(code, 0.0) + bal, 2)

    recv = {"val": 0.0, "n": 0}
    async for r in tdb.sales.aggregate([
        # p603-008: banded — two finite 1.7e308 remainders saturated $sum
        {"$match": {"remaining": {"$gt": 0, **dict(_FINITE_BAND)}}},
        {"$group": {"_id": None, "n": {"$sum": 1}, "val": {"$sum": "$remaining"}}},
    ]):
        recv = {"val": round(r["val"], 2) if math.isfinite(r["val"]) else 0.0, "n": r["n"]}

    payb = {"val": 0.0, "n": 0}
    async for r in tdb.purchases.aggregate([
        {"$match": {"remaining": {"$gt": 0, **dict(_FINITE_BAND)}}},  # p603-008
        {"$group": {"_id": None, "n": {"$sum": 1}, "val": {"$sum": "$remaining"}}},
    ]):
        payb = {"val": round(r["val"], 2) if math.isfinite(r["val"]) else 0.0, "n": r["n"]}

    nets = {}
    async for r in tdb.journal_entries.aggregate([
        {"$unwind": "$lines"},
        {"$match": _FIN_LINE},  # p582-006
        {"$group": {"_id": "$lines.account_code", "net": {"$sum": {
            "$subtract": [{"$ifNull": ["$lines.debit", 0]}, {"$ifNull": ["$lines.credit", 0]}]}}}},
    ]):
        nets[r["_id"]] = round(r["net"], 2)

    deltas = {"380": round(inv["val"] - nets.get("380", 0.0), 2),
              "411": round(recv["val"] - nets.get("411", 0.0), 2),
              "401": round(-payb["val"] - nets.get("401", 0.0), 2)}
    for code, total in box_totals.items():
        deltas[code] = round(total - nets.get(code, 0.0), 2)

    deltas = {k: v for k, v in deltas.items() if abs(v) >= 0.005}
    # The new entry must balance itself: capital offsets this entry's deltas.
    # Existing books are already balanced, so 101's current net is NOT part
    # of the delta (a prior opening entry already carries it).
    capital = round(-sum(deltas.values()), 2)
    if abs(capital) >= 0.005:
        deltas["101"] = capital

    return {
        "inventory_value": inv["val"], "inventory_products": inv["n"],
        "boxes": boxes,
        "boxes_total": round(sum(b["balance"] for b in boxes), 2),
        "receivables": recv["val"], "receivables_count": recv["n"],
        "payables": payb["val"], "payables_count": payb["n"],
        "journal_nets": nets,
        "deltas": deltas,
        "capital": capital,
    }


@router.get("/opening-balance/preview")
async def opening_balance_preview(user=Depends(get_current_user)):
    """p199: preview of the opening-balance entry (no writes)."""
    tdb = db
    accounts = await ensure_accounts(tdb)
    calc = await _compute_opening(tdb)

    lines = []
    for code, delta in sorted(calc["deltas"].items()):
        acc = accounts.get(code) or await tdb.accounts.find_one({"code": code})
        if not acc:
            continue
        lines.append({
            "account_code": code,
            "account_name": acc.get("name_ar") or acc.get("name"),
            "debit": delta if delta > 0 else 0.0,
            "credit": round(-delta, 2) if delta < 0 else 0.0,
        })
    openings = await tdb.journal_entries.count_documents({"source_tag": OPENING_SOURCE_TAG})
    return _sft({  # p603-008: saturated targets display 0, never a 500
        **{k: v for k, v in calc.items() if k != "deltas"},
        "lines": lines,
        "total_debit": round(sum(line["debit"] for line in lines), 2),
        "total_credit": round(sum(line["credit"] for line in lines), 2),
        "in_sync": not lines,
        "already_applied": openings > 0,
        "opening_entries": openings,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    })  # p603-008


@router.post("/opening-balance/apply")
async def opening_balance_apply(body: Optional[dict] = None, user=Depends(require_finance)):
    """p199: post the opening-balance entry. Idempotent via the unique
    (reference_id, source_tag) index; force=true posts a delta adjustment
    under a fresh OPENING-n reference."""
    tdb = db
    force = bool((body or {}).get("force"))
    openings = await tdb.journal_entries.count_documents({"source_tag": OPENING_SOURCE_TAG})
    if openings and not force:
        raise HTTPException(409, "القيد الافتتاحي مُرحَّل مسبقاً — استخدم force=true لقيد تسوية بالفرق")

    accounts = await ensure_accounts(tdb)
    calc = await _compute_opening(tdb)
    if not calc["deltas"]:
        raise HTTPException(400, "الأرصدة متطابقة أصلاً — لا حاجة لقيد")
    # p603-008: fail CLOSED before any write — a saturated legacy aggregate
    # (inf delta) used to be committed as a real opening entry (proven:
    # write-then-500 with inf lines). Writes never sanitize; they refuse.
    if not math.isfinite(calc["capital"]) or any(
            not math.isfinite(v) for v in calc["deltas"].values()):
        raise HTTPException(409, "قيم غير صالحة في الأرصدة المحسوبة — راجع البيانات الموروثة قبل الترحيل")

    lines = []
    for code, delta in sorted(calc["deltas"].items()):
        acc = accounts.get(code)
        if not acc:
            raise HTTPException(500, f"حساب مفقود: {code}")
        lines.append(_line(acc, debit=delta if delta > 0 else 0.0,
                           credit=-delta if delta < 0 else 0.0))

    reference_id = f"OPENING-{openings + 1}"
    try:
        entry = await _insert_entry(
            tdb,
            reference=reference_id,
            reference_id=reference_id,
            source_tag=OPENING_SOURCE_TAG,
            description=("قيد تسوية افتتاحية — " if openings else "قيد افتتاحي — ")
                        + "ترحيل أرصدة ما قبل القيود الآلية (مخزون/صناديق/ذمم/رأس مال)",
            lines=lines,
        )
    except DuplicateKeyError:
        # 4 uvicorn workers: a concurrent apply won the race
        raise HTTPException(409, "القيد الافتتاحي مُرحَّل مسبقاً (تعارض متزامن)")
    return {"applied": True, "force": force, "reference_id": reference_id,
            "entry": entry, "capital": calc["capital"]}


# ============ p200: GENERAL LEDGER ============

@router.get("/ledger/{account_code}")
async def get_account_ledger(
    account_code: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    user=Depends(get_current_user)
):
    """p200: general ledger for one account, from journal-entry LINES only.
    Opening balance (net of lines before start_date), every line in the
    window with a running balance, then the closing balance.
    basis=journal_lines — mirrors never consulted."""
    acc = await db.accounts.find_one({"code": account_code}, {"_id": 0})
    if not acc:
        raise HTTPException(status_code=404, detail="Account not found")
    today = datetime.now(timezone.utc).date().isoformat()
    # p575: garbage window bounds are rejected, never silently widened
    if start_date is not None:
        start_date = _iso_date(start_date, "تاريخ البداية")
    if end_date is not None:
        end_date = _iso_date(end_date, "تاريخ النهاية")
    end_date = end_date or today
    if start_date and start_date > end_date:
        raise HTTPException(status_code=400, detail="start_date must be <= end_date")

    acc_id = acc["id"]
    opening = 0.0
    if start_date:
        async for row in db.journal_entries.aggregate([
            {"$match": {"date": {"$lt": start_date}}},
            {"$unwind": "$lines"},
            {"$match": {"lines.account_id": acc_id, **_FIN_LINE}},  # p582-006
            {"$group": {"_id": None, "net": {"$sum": {"$subtract": [
                {"$ifNull": ["$lines.debit", 0]},
                {"$ifNull": ["$lines.credit", 0]}]}}}},
        ]):
            opening = round(row["net"], 2)

    date_q = {"date": {"$lte": end_date}}
    if start_date:
        date_q["date"]["$gte"] = start_date
    rows = []
    async for entry in db.journal_entries.find(
        date_q, {"_id": 0}
    ).sort([("date", 1), ("created_at", 1)]):
        for line in entry.get("lines", []):
            if line.get("account_id") != acc_id:
                continue
            # p582-006: a poisoned legacy line displays as 0 — it must never
            # crash the ledger (ValueError on "abc") nor poison the running
            # balance (NaN is truthy, `or 0` never saved us)
            debit = round(_fz(line.get("debit")), 2)
            credit = round(_fz(line.get("credit")), 2)
            rows.append({
                "entry_id": entry.get("id"),
                "entry_number": entry.get("entry_number"),
                "date": entry.get("date"),
                "reference": entry.get("reference", ""),
                "description": entry.get("description", ""),
                "source": entry.get("source", "manual"),
                "debit": debit,
                "credit": credit,
            })

    running = opening
    for r in rows:
        running = round(running + r["debit"] - r["credit"], 2)
        r["running_balance"] = running

    return _sft({  # p603-004: saturation doctrine (P593-005)
        "account_code": acc.get("code"),
        "account_name": acc.get("name_ar") or acc.get("name"),
        "account_type": acc.get("account_type"),
        "start_date": start_date,
        "end_date": end_date,
        "opening_balance": opening,
        "lines": rows,
        "lines_count": len(rows),
        "total_debit": round(sum(r["debit"] for r in rows), 2),
        "total_credit": round(sum(r["credit"] for r in rows), 2),
        "closing_balance": running,
        "basis": "journal_lines",
        "generated_at": datetime.now(timezone.utc).isoformat()
    })  # p603-004

@router.get("/reports/tax-summary")
async def get_tax_summary(
    period: str,
    user=Depends(get_current_user)
):
    """p207: tax summary from journal-entry LINES (was document-based via
    TaxAssistantAgent — counted every sales doc of the year and matched a
    non-existent expense_date field, so expenses always came out 0).
    period = YYYY or YYYY-MM. Response keeps the legacy keys and adds the
    journal detail."""
    if len(period) == 4 and period.isdigit():
        start, end = f"{period}-01-01", f"{period}-12-31"
        end_excl = f"{int(period) + 1}-01-01"
    elif (len(period) == 7 and period[4] == "-" and period[:4].isdigit() and period[5:].isdigit()
          and 1 <= int(period[5:]) <= 12):  # p545: "2026-13" used to return a zero report (200)
        start, end = f"{period}-01", f"{period}-31"  # end kept for legacy display
        _yy, _mm = int(period[:4]), int(period[5:7])
        end_excl = f"{_yy + 1}-01-01" if _mm == 12 else f"{_yy}-{_mm + 1:02d}-01"
    else:
        raise HTTPException(status_code=400, detail="period بصيغة YYYY أو YYYY-MM")

    pipeline = [
        {"$match": {"date": {"$gte": start, "$lt": end_excl}}},
        {"$unwind": "$lines"},
        {"$match": _FIN_LINE},  # p582-006
        {"$group": {
            "_id": "$lines.account_code",
            "account_name": {"$first": "$lines.account_name"},
            "total_debit": {"$sum": {"$ifNull": ["$lines.debit", 0]}},
            "total_credit": {"$sum": {"$ifNull": ["$lines.credit", 0]}},
        }},
    ]
    revenue_accounts, expense_accounts = [], []
    revenue_total = cogs_total = operating_total = 0.0
    turnover_caht_70 = 0.0
    entries_count = await db.journal_entries.count_documents({"date": {"$gte": start, "$lt": end_excl}})
    async for row in db.journal_entries.aggregate(pipeline):
        code = str(row.get("_id") or "")
        if code[:1] == "7":
            amt = round(row["total_credit"] - row["total_debit"], 2)
            revenue_total += amt
            if amt:
                revenue_accounts.append({"account_code": code, "account_name": row.get("account_name"), "amount": amt})
            if code.startswith("70"):
                turnover_caht_70 += amt
        elif code.startswith("600"):
            amt = round(row["total_debit"] - row["total_credit"], 2)
            cogs_total += amt
            if amt:
                expense_accounts.append({"account_code": code, "account_name": row.get("account_name"), "amount": amt})
        elif code[:1] == "6":
            amt = round(row["total_debit"] - row["total_credit"], 2)
            operating_total += amt
            if amt:
                expense_accounts.append({"account_code": code, "account_name": row.get("account_name"), "amount": amt})

    revenue_total = round(revenue_total, 2)
    turnover_caht_70 = round(turnover_caht_70, 2)
    cogs_total = round(cogs_total, 2)
    operating_total = round(operating_total, 2)
    deductible = round(cogs_total + operating_total, 2)
    taxable_income = round(max(0.0, revenue_total - deductible), 2)
    import math as _math
    try:
        _rates_docs = await db.tax_rates.find(
            {"is_active": {"$ne": False}}, {"_id": 0, "type": 1, "rate": 1, "name": 1}
        ).sort("rate", -1).to_list(50)
    except Exception:
        _rates_docs = []

    def _pick_rate(_types, _fallback_pct):
        for _d in _rates_docs:
            if _d.get("type") in _types:
                _rv = _d.get("rate")
                if isinstance(_rv, (int, float)) and not isinstance(_rv, bool) and _math.isfinite(_rv) and _rv >= 0:
                    return float(_rv) / 100.0
        return _fallback_pct

    _tap_r = _pick_rate({"professional", "tap"}, 0.02)
    _tva_r = _pick_rate({"vat"}, 0.19)
    _ibs_r = _pick_rate({"income"}, 0.26)
    # Legacy key kept; estimated_tax computed from tenant IBS rate, breakdown exposes all three.
    tax_rate = round(_ibs_r, 4)
    return _sft({  # p603-004: saturation doctrine (P593-005)
        "period": period,
        "window": {"start_date": start, "end_date": end, "end_exclusive": end_excl},
        "total_revenue": revenue_total,
        "total_deductible_expenses": deductible,
        "cogs_total": cogs_total,
        "operating_total": operating_total,
        "taxable_income": taxable_income,
        "tax_rate": tax_rate,
        "estimated_tax": round(taxable_income * tax_rate, 2),
        "tax_breakdown": {
            "TAP": round(turnover_caht_70 * _tap_r, 2),
            "turnover_caht": turnover_caht_70,
            "non_turnover_class7_total": round(revenue_total - turnover_caht_70, 2),
            "tap_base": "turnover_caht_70",
            "TVA": round(revenue_total * _tva_r, 2),
            "IBS": round(taxable_income * _ibs_r, 2),
        },
        "rates_used": {"TAP": _tap_r, "TVA": _tva_r, "IBS": _ibs_r},
        "basis": "journal_lines",
        "revenue_accounts": revenue_accounts,
        "expense_accounts": expense_accounts,
        "entries_count": entries_count,
        "recommendations": [
            "تأكد من توثيق جميع المصروفات القابلة للخصم",
            "احتفظ بجميع الفواتير لمدة 10 سنوات",
        ],
        "generated_at": datetime.now(timezone.utc).isoformat(),
    })  # p603-004

# ============ AUDIT LOG ============

@router.get("/audit-log")
async def get_audit_log(
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    action: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    page: int = 1,
    limit: int = 100,
    user=Depends(get_current_user)
):
    """Get audit log entries"""
    query = {}
    if entity_type:
        query["entity_type"] = entity_type
    if entity_id:
        query["entity_id"] = entity_id
    if action:
        query["action"] = action
    if start_date:
        _iso_date(start_date, "تاريخ البداية")  # p603-006
        query["created_at"] = {"$gte": start_date}
    if end_date:
        _iso_date(end_date, "تاريخ النهاية")  # p603-006
        query.setdefault("created_at", {})["$lte"] = end_date

    page, limit = _page_limit(page, limit)
    skip = (page - 1) * limit
    logs = await db.audit_logs.find(query, {"_id": 0}).sort("created_at", -1).skip(skip).limit(limit).to_list(limit)
    total = await db.audit_logs.count_documents(query)

    # p603-003: p587-006 doctrine — one legacy NaN doc blinded the log
    return {"items": _sft(logs), "total": total, "page": page, "limit": limit}

# ============ p209: FISCAL YEAR CLOSE ============

FISCAL_CLOSE_TAG = "fiscal_close"


async def _closed_fiscal_years(tdb) -> set:
    """Years with a posted closing entry (the closing entry IS the lock)."""
    years = await tdb.journal_entries.distinct("fiscal_year", {"source_tag": FISCAL_CLOSE_TAG})
    return {y for y in (years or []) if y}


async def _fiscal_year_nets(tdb, year: str) -> dict:
    """Debit-positive nets of 6xx/7xx lines within the year, EXCLUDING
    closing entries — so the preview stays stable after closing."""
    agg = await tdb.journal_entries.aggregate([
        {"$match": {"date": {"$gte": f"{year}-01-01", "$lte": f"{year}-12-31"},
                    "source_tag": {"$ne": FISCAL_CLOSE_TAG}}},
        {"$unwind": "$lines"},
        {"$match": {"lines.account_code": {"$regex": "^(6|7)"}, **_FIN_LINE}},  # p582-006
        {"$group": {"_id": "$lines.account_code",
                    "d": {"$sum": "$lines.debit"}, "c": {"$sum": "$lines.credit"}}},
    ]).to_list(None)
    return {r["_id"]: round(r["d"] - r["c"], 2) for r in agg if round(r["d"] - r["c"], 2)}


def _fiscal_close_payload(nets: dict) -> dict:
    """Split nets into closing lines + the result carried to capital 101."""
    revenue_total = round(sum(-n for n in nets.values() if n < 0), 2)
    expense_total = round(sum(n for n in nets.values() if n > 0), 2)
    result = round(revenue_total - expense_total, 2)
    return {"revenue_total": revenue_total, "expense_total": expense_total, "result": result}


@router.get("/fiscal-close")
async def list_fiscal_closes(user=Depends(get_current_user)):
    """p209: list of closed fiscal years."""
    return {"closed_years": sorted(await _closed_fiscal_years(db))}


@router.get("/fiscal-close/preview")
async def fiscal_close_preview(year: str, user=Depends(get_current_user)):
    """p209: result of the year (7xx − 6xx) + the closing lines. No writes."""
    if not (len(year) == 4 and year.isdigit()):
        raise HTTPException(status_code=400, detail="year بصيغة YYYY")
    accounts = await ensure_accounts(db)
    nets = await _fiscal_year_nets(db, year)
    closed = year in await _closed_fiscal_years(db)
    detail = []
    for code, net in sorted(nets.items()):
        acc = accounts.get(code) or await db.accounts.find_one({"code": code})
        detail.append({
            "account_code": code,
            "account_name": (acc or {}).get("name_ar") or (acc or {}).get("name") or code,
            "net": net,
            "close_debit": round(-net, 2) if net < 0 else 0.0,
            "close_credit": net if net > 0 else 0.0,
        })
    return _sft({  # p603-009: saturated nets display 0, never a 500
        "year": year,
        "closed": closed,
        **_fiscal_close_payload(nets),
        "accounts": detail,
        "basis": "journal_lines",
        "generated_at": datetime.now(timezone.utc).isoformat(),
    })


@router.post("/fiscal-close")
async def fiscal_close_apply(body: dict, user=Depends(require_finance)):
    """p209: close a fiscal year — carry the result to capital 101 and zero
    7xx/6xx via one approved entry dated YYYY-12-31. Idempotent per year."""
    year = str((body or {}).get("year", ""))
    if not (len(year) == 4 and year.isdigit()):
        raise HTTPException(status_code=400, detail="year بصيغة YYYY")
    if year in await _closed_fiscal_years(db):
        raise HTTPException(status_code=409, detail=f"السنة المالية {year} مقفلة مسبقاً")
    accounts = await ensure_accounts(db)
    nets = await _fiscal_year_nets(db, year)
    if not nets:
        raise HTTPException(status_code=400, detail=f"لا حركات على حسابات 6xx/7xx في {year} — لا نتيجة للترحيل")
    # p603-009: fail CLOSED before any write — saturated legacy lines (inf
    # net) used to be committed as the CLOSING ENTRY of a fiscal year
    # (proven: write-then-500 with inf lines). Writes refuse; reads sanitize.
    if not all(math.isfinite(n) for n in nets.values()):
        raise HTTPException(status_code=409, detail="قيم غير صالحة في قيود السنة — راجع البيانات الموروثة قبل الإقفال")
    payload = _fiscal_close_payload(nets)

    lines = []
    for code, net in sorted(nets.items()):
        acc = accounts.get(code)
        if not acc:
            raise HTTPException(status_code=500, detail=f"حساب مفقود: {code}")
        lines.append(_line(acc, debit=round(-net, 2) if net < 0 else 0.0,
                           credit=net if net > 0 else 0.0))
    capital = accounts.get("101")
    if not capital:
        raise HTTPException(status_code=500, detail="حساب رأس المال 101 مفقود")
    result = payload["result"]
    lines.append(_line(capital, debit=round(-result, 2) if result < 0 else 0.0,
                       credit=result if result > 0 else 0.0))

    reference_id = f"CLOSE-{year}"
    try:
        entry = await _insert_entry(
            db,
            reference=reference_id,
            reference_id=reference_id,
            source_tag=FISCAL_CLOSE_TAG,
            description=f"قيد إقفال السنة المالية {year} — ترحيل النتيجة ({result}) إلى رأس المال وتصفير حسابات النتائج",
            lines=lines,
            date=f"{year}-12-31",
            extra={"fiscal_year": year},
        )
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail=f"السنة المالية {year} مقفلة مسبقاً (تعارض متزامن)")
    return {"applied": True, "year": year, **payload, "entry": entry}
