# p190: Auto-accounting — journal entries generated from domain events.
# Called from event consumers; writes into the TENANT database.
# Entries mirror the manual create_journal_entry logic (balanced lines +
# account balance mirrors), but are born approved and tagged source='auto'.
import asyncio
import logging
import math
import uuid
from datetime import datetime, timezone

log = logging.getLogger("accounting_auto")

# code → (name_ar, account_type, cash_box_id or None)
DEFAULT_ACCOUNTS = [
    ("101", "رأس المال", "equity", None),
    ("530", "الصندوق", "asset", "cash"),
    ("514", "البنك", "asset", "bank"),
    ("531", "المحفظة", "asset", "wallet"),
    ("532", "الخزنة", "asset", "safe"),
    ("533", "المال الخاص", "asset", "personal"),
    ("534", "المتجر الإلكتروني", "asset", "ecom_store"),
    ("203", "ودائع أمانات العملاء", "liability", None),
    ("401", "الموردون", "liability", None),
    ("402", "سلف الموردين", "asset", None),
    ("411", "الزبائن", "asset", None),
    ("610", "مصاريف التشغيل", "expense", None),
    ("380", "المخزون", "asset", None),
    ("700", "إيرادات المبيعات", "revenue", None),
    ("701", "إيرادات التأجير", "revenue", None),
    ("600", "تكلفة البضاعة المباعة", "expense", None),
    ("658", "مصاريف العمولات", "expense", None),  # p221
    ("421", "عمولات مستحقة الدفع", "liability", None),  # p221
    ("761", "إيرادات فوائد التقسيط", "revenue", None),  # p494c
    ("659", "عجز وفروقات الصناديق", "expense", None),   # p567
    ("613", "وجبات الموظفين", "expense", None),          # p651/F7
    ("759", "زيادات وفروقات الصناديق", "revenue", None),  # p567
]

BOX_ACCOUNT = {box: code for code, _, _, box in DEFAULT_ACCOUNTS if box}

# p624-001: central money ceiling — finite is not enough. A balanced
# 1e308 entry used to commit and flip account mirrors to ±1e308 (probe).
MAX_MONEY = 1e12


def box_account_code(box_id):
    """p575: THE box→account resolution rule. Custom worker tills (p167,
    box_* ids) are cash-equivalent and book to 530 — every journal poster
    already resolves them via the 530 default below, and the opening-balance
    reconciliation must use the SAME rule or it "corrects" real till cash
    out of the books."""
    return BOX_ACCOUNT.get(box_id, "530")


async def ensure_accounts(tdb, session=None) -> dict:
    """Lazily seed the default chart of accounts. Returns {code: account_doc}."""
    out = {}
    for code, name, atype, _box in DEFAULT_ACCOUNTS:
        acc = await tdb.accounts.find_one({"code": code}, session=session)
        if not acc:
            acc = {
                "id": str(uuid.uuid4()),
                "code": code,
                "name": name,
                "name_ar": name,
                "account_type": atype,
                "parent_id": None,
                "description": "حساب تلقائي (نظام)",
                "balance": 0,
                "is_active": True,
                "created_by": "system",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            try:
                await tdb.accounts.insert_one(acc, session=session)
            except Exception:
                # p193: concurrent events may seed the chart simultaneously —
                # the unique code index rejects the loser; re-fetch the winner
                acc = await tdb.accounts.find_one({"code": code}, session=session)
        out[code] = acc
    return out


async def _insert_entry(tdb, *, reference, reference_id, source_tag, description, lines,
                        date: str = None, extra: dict = None, session=None):
    """Insert a balanced, approved auto journal entry + update balances.
    p209: optional date override (e.g. fiscal close dated YYYY-12-31) and
    extra doc fields (e.g. fiscal_year)."""
    # p613-003: the balance check itself is NaN-blind (abs(nan-nan) > 0.01
    # is False) — a non-finite line used to be COMMITTED and $inc the account
    # mirrors to NaN. Reject it before anything is written.
    for _l in lines:
        if (not math.isfinite(_l["debit"]) or not math.isfinite(_l["credit"])
                or abs(_l["debit"]) > MAX_MONEY or abs(_l["credit"]) > MAX_MONEY):
            raise ValueError(
                f"journal line amount outside the money ceiling: {_l['debit']!r}/{_l['credit']!r} ({source_tag})")
    total_debit = round(sum(line["debit"] for line in lines), 2)
    total_credit = round(sum(line["credit"] for line in lines), 2)
    if abs(total_debit - total_credit) > 0.01:
        raise ValueError(f"unbalanced auto entry: {total_debit} != {total_credit}")
    now = datetime.now(timezone.utc).isoformat()
    doc = {
        "id": str(uuid.uuid4()),
        # entry_number is assigned in the retry loop below (p206 race guard)
        "date": date or now[:10],
        "reference": reference,
        "description": description,
        "lines": lines,
        "total_debit": total_debit,
        "total_credit": total_credit,
        "status": "approved",
        "attachments": [],
        "created_by": "system",
        "created_by_name": "النظام (تلقائي)",
        "source": "auto",
        "source_tag": source_tag,
        "reference_id": reference_id,
        "created_at": now,
        "updated_at": now,
    }
    if extra:
        doc.update(extra)
    # p495: manual entries draw from the atomic _code_counters sequence since
    # p495b — auto entries MUST use the same sequence or the two numbering
    # schemes collide (seen live: auto RCP entry and a UI entry both numbered
    # JE000008 on a tenant DB missing the entry_number unique index).
    # The auto_entry_unique dup guard still propagates.
    async def _write_entry_atomic(_sess):
        from services.code_generator import next_code
        doc["entry_number"] = await next_code(
            tdb, "journal_entries", "JE", 6, False, "entry_number", session=_sess)
        await tdb.journal_entries.insert_one(doc, session=_sess)
        for line in lines:
            change = line["debit"] - line["credit"]
            if change:
                await tdb.accounts.update_one({"id": line["account_id"]}, {"$inc": {"balance": change}}, session=_sess)

    if session is not None:
        await _write_entry_atomic(session)
    else:
        async with await tdb.client.start_session() as _own_sess:
            async with _own_sess.start_transaction():
                await _write_entry_atomic(_own_sess)
    doc.pop("_id", None)
    return doc


async def already_posted(tdb, reference_id: str, source_tag: str) -> bool:
    return bool(await tdb.journal_entries.find_one({"reference_id": reference_id, "source_tag": source_tag}))


def _line(acc, debit=0.0, credit=0.0):
    return {
        "account_id": acc["id"],
        "account_code": acc["code"],
        "account_name": acc.get("name_ar") or acc.get("name"),
        "debit": round(float(debit), 2),
        "credit": round(float(credit), 2),
    }


async def post_sale_entry(tdb, payload: dict):
    """sale.completed → Dr cash-box(paid) + Dr AR(remaining) / Cr revenue(total);
    plus Dr COGS / Cr inventory when cost is known. Idempotent per sale."""
    sale_id = payload.get("sale_id")
    if not sale_id or await already_posted(tdb, sale_id, "sale"):
        return None
    accounts = await ensure_accounts(tdb)
    total = float(payload.get("total", 0) or 0)
    paid = float(payload.get("paid_amount", 0) or 0)
    remaining = float(payload.get("remaining", max(0.0, total - paid)) or 0)
    cogs = float(payload.get("cogs", 0) or 0)
    box_code = box_account_code(payload.get("cash_box_id") or "cash")

    lines = []
    if paid > 0:
        lines.append(_line(accounts[box_code], debit=paid))
    if remaining > 0:
        lines.append(_line(accounts["411"], debit=remaining))
    if total > 0:
        lines.append(_line(accounts["700"], credit=total))
    if cogs > 0:
        lines.append(_line(accounts["600"], debit=cogs))
        lines.append(_line(accounts["380"], credit=cogs))
    if not lines:
        return None

    return await _insert_entry(
        tdb,
        reference=payload.get("invoice_number", ""),
        reference_id=sale_id,
        source_tag="sale",
        description=f"قيد تلقائي — فاتورة بيع {payload.get('invoice_number', '')}",
        lines=lines,
    )


async def post_sale_reversal(tdb, payload: dict, source_tag: str, label: str):
    """sale.refunded / sale.deleted → exact mirror of the sale entry."""
    sale_id = payload.get("sale_id")
    tag = f"{source_tag}"
    if not sale_id or await already_posted(tdb, sale_id, tag):
        return None
    accounts = await ensure_accounts(tdb)
    total = float(payload.get("total", 0) or 0)
    paid = float(payload.get("paid_amount", 0) or 0)
    remaining = float(payload.get("remaining", 0) or 0)
    cogs = float(payload.get("cogs", 0) or 0)
    box_code = box_account_code(payload.get("cash_box_id") or "cash")

    lines = []
    if total > 0:
        lines.append(_line(accounts["700"], debit=total))
    if paid > 0:
        lines.append(_line(accounts[box_code], credit=paid))
    if remaining > 0:
        lines.append(_line(accounts["411"], credit=remaining))
    if cogs > 0:
        lines.append(_line(accounts["380"], debit=cogs))
        lines.append(_line(accounts["600"], credit=cogs))
    if not lines:
        return None

    return await _insert_entry(
        tdb,
        reference=payload.get("invoice_number", ""),
        reference_id=sale_id,
        source_tag=tag,
        description=f"قيد عكسي تلقائي — {label} {payload.get('invoice_number', '')}",
        lines=lines,
    )


# ── p193: purchases & expenses ───────────────────────────────────────────────

async def post_purchase_entry(tdb, payload: dict):
    """purchase.recorded → Dr inventory(total) / Cr cash-box(paid) + Cr AP(remaining)."""
    purchase_id = payload.get("purchase_id")
    if not purchase_id or await already_posted(tdb, purchase_id, "purchase"):
        return None
    accounts = await ensure_accounts(tdb)
    total = float(payload.get("total", 0) or 0)
    paid = float(payload.get("paid_amount", 0) or 0)
    remaining = float(payload.get("remaining", max(0.0, total - paid)) or 0)
    box_code = box_account_code(payload.get("payment_method") or "cash")

    lines = []
    if total > 0:
        lines.append(_line(accounts["380"], debit=total))
    if paid > 0:
        lines.append(_line(accounts[box_code], credit=paid))
    if remaining > 0:
        lines.append(_line(accounts["401"], credit=remaining))
    if not lines:
        return None

    return await _insert_entry(
        tdb,
        reference=payload.get("invoice_number", ""),
        reference_id=purchase_id,
        source_tag="purchase",
        description=f"قيد تلقائي — فاتورة شراء {payload.get('invoice_number', '')}",
        lines=lines,
    )


async def post_purchase_payment_adjustment(tdb, payload: dict):
    """purchase.payment_adjusted → move the paid/debt split without touching inventory."""
    purchase_id = payload.get("purchase_id")
    adjustment_id = payload.get("adjustment_id")
    diff = float(payload.get("payment_diff", 0) or 0)
    if not purchase_id or not adjustment_id or abs(diff) < 1e-9:
        return None
    tag = f"purchase_payment:{adjustment_id}"
    if await already_posted(tdb, purchase_id, tag):
        return None
    accounts = await ensure_accounts(tdb)
    box_code = box_account_code(payload.get("payment_method") or "cash")
    amount = abs(diff)
    if diff > 0:
        # More paid now: less supplier debt and less cash.
        lines = [_line(accounts["401"], debit=amount), _line(accounts[box_code], credit=amount)]
    else:
        # Payment reduced: restore cash and restore supplier debt.
        lines = [_line(accounts[box_code], debit=amount), _line(accounts["401"], credit=amount)]
    return await _insert_entry(
        tdb,
        reference=payload.get("invoice_number", ""),
        reference_id=purchase_id,
        source_tag=tag,
        description=f"تسوية دفعة شراء {payload.get('invoice_number', '')}",
        lines=lines,
    )


async def post_purchase_edit_adjustment(tdb, payload: dict):
    """purchase.updated → balanced delta entry (inventory 380, box accounts, residual AP 401).
    Idempotent per edit_id via unique source_tag."""
    purchase_id = payload.get("purchase_id")
    edit_id = payload.get("edit_id")
    if not purchase_id or not edit_id:
        return None
    tag = f"purchase_edit:{edit_id}"
    if await already_posted(tdb, purchase_id, tag):
        return None
    accounts = await ensure_accounts(tdb)
    delta_total = round(float(payload.get("delta_total", 0) or 0), 2)
    lines = []
    debit_sum = 0.0
    credit_sum = 0.0
    if abs(delta_total) >= 0.01:
        if delta_total > 0:
            lines.append(_line(accounts["380"], debit=delta_total))
        else:
            lines.append(_line(accounts["380"], credit=abs(delta_total)))
    for method, d_paid in (payload.get("box_deltas") or {}).items():
        d = round(float(d_paid or 0), 2)
        if abs(d) < 0.01:
            continue
        bcode = box_account_code(method)
        if bcode not in accounts:
            continue
        if d > 0:
            lines.append(_line(accounts[bcode], credit=d))  # more cash out -> credit cash box
        else:
            lines.append(_line(accounts[bcode], debit=abs(d)))
    for l in lines:
        debit_sum += l["debit"]
        credit_sum += l["credit"]
    residual = round(debit_sum - credit_sum, 2)  # >0: need more credit on AP; <0: need more debit on AP
    if abs(residual) >= 0.01:
        if residual > 0:
            lines.append(_line(accounts["401"], credit=residual))
        else:
            lines.append(_line(accounts["401"], debit=abs(residual)))
    if not lines:
        return None
    return await _insert_entry(
        tdb, reference=payload.get("invoice_number", ""), reference_id=purchase_id,
        source_tag=tag, description=f"قيد تسوية تعديل فاتورة شراء {payload.get('invoice_number', '')}",
        lines=lines,
    )


async def post_purchase_reactivation(tdb, payload: dict):
    """purchase.reactivated → activate the current financial values after a reopen."""
    purchase_id = payload.get("purchase_id")
    activation_id = payload.get("activation_id")
    if not purchase_id or not activation_id:
        return None
    tag = f"purchase_reactivate:{activation_id}"
    if await already_posted(tdb, purchase_id, tag):
        return None
    accounts = await ensure_accounts(tdb)
    total = float(payload.get("total", 0) or 0)
    paid = float(payload.get("paid_amount", 0) or 0)
    remaining = float(payload.get("remaining", max(0.0, total - paid)) or 0)
    box_code = box_account_code(payload.get("payment_method") or "cash")
    lines = []
    if total > 0:
        lines.append(_line(accounts["380"], debit=total))
    if paid > 0:
        lines.append(_line(accounts[box_code], credit=paid))
    if remaining > 0:
        lines.append(_line(accounts["401"], credit=remaining))
    if not lines:
        return None
    return await _insert_entry(
        tdb, reference=payload.get("invoice_number", ""), reference_id=purchase_id,
        source_tag=tag, description=f"قيد إعادة تنشيط شراء {payload.get('invoice_number', '')}",
        lines=lines,
    )


async def _post_purchase_net_reversal(tdb, payload: dict, tag: str, description: str):
    """Reverse the currently active net across every purchase lifecycle cycle."""
    purchase_id = payload.get("purchase_id")
    if not purchase_id or await already_posted(tdb, purchase_id, tag):
        return None
    entries = await tdb.journal_entries.find({
        "reference_id": purchase_id,
        "$or": [
            {"source_tag": "purchase"},
            {"source_tag": {"$regex": "^purchase_payment:"}},
            {"source_tag": {"$regex": "^purchase_reopen:"}},
            {"source_tag": {"$regex": "^purchase_reactivate:"}},
        ],
    }).to_list(10000)
    net_by_account = {}
    for entry in entries:
        for line in entry.get("lines") or []:
            account_id = line.get("account_id")
            if not account_id:
                continue
            row = net_by_account.setdefault(account_id, {
                "id": account_id, "code": line.get("account_code"),
                "name_ar": line.get("account_name"), "net": 0.0,
            })
            row["net"] += float(line.get("debit") or 0) - float(line.get("credit") or 0)
    lines = []
    for row in net_by_account.values():
        net = round(row["net"], 2)
        if abs(net) < 0.001:
            continue
        account = {"id": row["id"], "code": row["code"], "name_ar": row["name_ar"]}
        lines.append(_line(account, credit=net) if net > 0 else _line(account, debit=-net))
    if not lines:
        return None
    return await _insert_entry(
        tdb, reference=payload.get("invoice_number", ""), reference_id=purchase_id,
        source_tag=tag, description=description, lines=lines,
    )


async def post_purchase_reopen(tdb, payload: dict):
    """purchase.reopened → reverse the active net, including earlier lifecycle cycles."""
    reversal_id = payload.get("reversal_id")
    if not reversal_id:
        return None
    return await _post_purchase_net_reversal(
        tdb, payload, f"purchase_reopen:{reversal_id}",
        f"قيد عكسي تلقائي — إعادة فتح فاتورة شراء {payload.get('invoice_number', '')}",
    )


async def post_purchase_reversal(tdb, payload: dict):
    """purchase.deleted → reverse the active net of the complete purchase lifecycle."""
    return await _post_purchase_net_reversal(
        tdb, payload, "purchase_delete",
        f"قيد عكسي تلقائي — حذف فاتورة شراء {payload.get('invoice_number', '')}",
    )


async def post_expense_entry(tdb, payload: dict):
    """expense.created → Dr operating expenses / Cr cash-box."""
    expense_id = payload.get("expense_id")
    if not expense_id or await already_posted(tdb, expense_id, "expense"):
        return None
    # USD expenses: cash moved at the dollar-purchase moment — no double count
    if (payload.get("currency") or "DZD") != "DZD":
        return None
    if not payload.get("payment_method"):
        return None
    accounts = await ensure_accounts(tdb)
    amount = float(payload.get("amount", 0) or 0)
    if amount <= 0:
        return None
    box_code = box_account_code(payload.get("payment_method"))
    lines = [
        _line(accounts["610"], debit=amount),
        _line(accounts[box_code], credit=amount),
    ]
    return await _insert_entry(
        tdb,
        reference=payload.get("code", ""),
        reference_id=expense_id,
        source_tag="expense",
        description=f"قيد تلقائي — مصروف {payload.get('title', '')}",
        lines=lines,
    )


async def _wait_for_source_entry(tdb, reference_id: str, source_tag: str,
                                  expected: bool, timeout_s: float = 8.0) -> bool:
    """Wait out short outbox fan-out reordering for a prerequisite entry."""
    if not reference_id:
        return False
    if await already_posted(tdb, reference_id, source_tag):
        return True
    if not expected:
        return False
    for _ in range(max(1, int(timeout_s / 0.25))):
        await asyncio.sleep(0.25)
        if await already_posted(tdb, reference_id, source_tag):
            return True
    return False


async def post_expense_reversal(tdb, payload: dict):
    """expense.deleted → mirror of the expense entry (if one was posted)."""
    expense_id = payload.get("expense_id")
    if not expense_id or await already_posted(tdb, expense_id, "expense_reversal"):
        return None
    amount = float(payload.get("amount", 0) or 0)
    expects_original = (
        (payload.get("currency") or "DZD") == "DZD"
        and bool(payload.get("payment_method")) and amount > 0
    )
    if not await _wait_for_source_entry(tdb, expense_id, "expense", expects_original):
        return None  # no entry was ever posted (USD / no payment method / legacy)
    if not payload.get("payment_method"):
        return None  # p495: deleted legacy/ghost-box expense has no real box refund
    accounts = await ensure_accounts(tdb)
    amount = float(payload.get("amount", 0) or 0)
    if amount <= 0:
        return None
    box_code = box_account_code(payload.get("payment_method"))
    lines = [
        _line(accounts[box_code], debit=amount),
        _line(accounts["610"], credit=amount),
    ]
    return await _insert_entry(
        tdb,
        reference=payload.get("code", ""),
        reference_id=expense_id,
        source_tag="expense_reversal",
        description=f"قيد عكسي تلقائي — حذف مصروف {payload.get('title', '')}",
        lines=lines,
    )

# ── p204: installment payments ──────────────────────────────────────────────

async def post_installment_payment_entry(tdb, payload: dict):
    """installment.paid → Dr cash-box / Cr accounts receivable (411).
    The installment sale already posted its receivable via sale.completed, so
    paying an installment is a receivable collection (same shape as p195).
    Idempotent per installment_id (an installment is paid once)."""
    payment_id = payload.get("payment_id")
    if not payment_id or await already_posted(tdb, payment_id, "installment_payment"):
        return None
    accounts = await ensure_accounts(tdb)
    amount = float(payload.get("amount", 0) or 0)
    if amount <= 0:
        return None
    box_code = box_account_code(payload.get("payment_method") or "cash")
    # p494c: split principal vs interest — the sale booked only the PRINCIPAL
    # as receivable (411), so crediting 411 with the full amount used to leave
    # the AR account net-credited by the interest forever. Interest is revenue.
    principal = payload.get("principal_share")
    if principal is None:
        principal = round(amount - float(payload.get("interest_share", 0) or 0), 2)
    principal = round(float(principal), 2)
    interest = round(amount - principal, 2)
    lines = [_line(accounts[box_code], debit=amount)]
    if principal > 0:
        lines.append(_line(accounts["411"], credit=principal))
    if interest > 0:
        lines.append(_line(accounts["761"], credit=interest))
    return await _insert_entry(
        tdb,
        reference=payload.get("invoice_number", ""),
        reference_id=payment_id,
        source_tag="installment_payment",
        description=f"قيد تلقائي — تحصيل قسط من العميل {payload.get('customer_name', '')}",
        lines=lines,
    )


# ── p206: rental deposits & close-out ───────────────────────────────────────

async def post_rental_deposit_held(tdb, payload: dict):
    """rental.deposit_held → Dr cash-box / Cr customer deposits (203).
    A held deposit is a LIABILITY (أمانة), not revenue."""
    payment_id = payload.get("payment_id")
    if not payment_id or await already_posted(tdb, payment_id, "rental_deposit"):
        return None
    accounts = await ensure_accounts(tdb)
    amount = float(payload.get("amount", 0) or 0)
    if amount <= 0:
        return None
    box_code = box_account_code(payload.get("cash_box_id") or "cash")
    return await _insert_entry(
        tdb, reference=payload.get("contract_code", ""), reference_id=payment_id,
        source_tag="rental_deposit",
        description=f"قيد تلقائي — وديعة أمانة عقد كراء {payload.get('contract_code', '')}",
        lines=[_line(accounts[box_code], debit=amount),
               _line(accounts["203"], credit=amount)],
    )


async def post_rental_deposit_refund(tdb, payload: dict):
    """rental.deposit_refunded → Dr 203 / Cr cash-box (أمانة مسترجعة)."""
    payment_id = payload.get("payment_id")
    if not payment_id or await already_posted(tdb, payment_id, "rental_deposit_refund"):
        return None
    accounts = await ensure_accounts(tdb)
    amount = float(payload.get("amount", 0) or 0)
    if amount <= 0:
        return None
    box_code = box_account_code(payload.get("cash_box_id") or "cash")
    return await _insert_entry(
        tdb, reference=payload.get("contract_code", ""), reference_id=payment_id,
        source_tag="rental_deposit_refund",
        description=f"قيد تلقائي — استرجاع وديعة عقد كراء {payload.get('contract_code', '')}",
        lines=[_line(accounts["203"], debit=amount),
               _line(accounts[box_code], credit=amount)],
    )


async def post_rental_deposit_kept(tdb, payload: dict):
    """rental.deposit_kept → Dr 203 / Cr rental revenue (701) — وديعة مصادَرة."""
    payment_id = payload.get("payment_id")
    if not payment_id or await already_posted(tdb, payment_id, "rental_deposit_kept"):
        return None
    accounts = await ensure_accounts(tdb)
    amount = float(payload.get("amount", 0) or 0)
    if amount <= 0:
        return None
    return await _insert_entry(
        tdb, reference=payload.get("contract_code", ""), reference_id=payment_id,
        source_tag="rental_deposit_kept",
        description=f"قيد تلقائي — مصادرة وديعة عقد كراء {payload.get('contract_code', '')}",
        lines=[_line(accounts["203"], debit=amount),
               _line(accounts["701"], credit=amount)],
    )


async def post_rental_close_billed(tdb, payload: dict):
    """rental.close_billed → Dr receivables (411) / Cr rental revenue (701).
    Collected parts already hit 701 on payment (p202/p206); at close only the
    UNPAID remainder (incl. late fees) is recognised against the customer."""
    payment_id = payload.get("payment_id")
    if not payment_id or await already_posted(tdb, payment_id, "rental_close"):
        return None
    accounts = await ensure_accounts(tdb)
    amount = float(payload.get("amount", 0) or 0)
    if amount <= 0:
        return None
    return await _insert_entry(
        tdb, reference=payload.get("contract_code", ""), reference_id=payment_id,
        source_tag="rental_close",
        description=f"قيد تلقائي — متبقّي عقد كراء {payload.get('contract_code', '')} (دين على العميل)",
        lines=[_line(accounts["411"], debit=amount),
               _line(accounts["701"], credit=amount)],
    )


# ── p203: supplier advance payments ─────────────────────────────────────────

async def post_supplier_advance_entry(tdb, payload: dict):
    """supplier.advance_paid → Dr supplier advances (402) / Cr cash-box.
    An advance is a prepaid ASSET (tracked per supplier, never netted against
    purchases), not a debt settlement — debts use supplier.payment_made.
    Idempotent per payment_id."""
    payment_id = payload.get("payment_id")
    if not payment_id or await already_posted(tdb, payment_id, "supplier_advance"):
        return None
    accounts = await ensure_accounts(tdb)
    amount = float(payload.get("amount", 0) or 0)
    if amount <= 0:
        return None
    box_code = box_account_code(payload.get("payment_method") or "cash")
    lines = [
        _line(accounts["402"], debit=amount),
        _line(accounts[box_code], credit=amount),
    ]
    return await _insert_entry(
        tdb,
        reference=payload.get("supplier_name", ""),
        reference_id=payment_id,
        source_tag="supplier_advance",
        description=f"قيد تلقائي — دفعة مسبقة للمورد {payload.get('supplier_name', '')}",
        lines=lines,
    )


# ── p202: rental payments ────────────────────────────────────────────────────

async def post_rental_payment_entry(tdb, payload: dict):
    """rental.payment_received → Dr cash-box / Cr rental revenue (701).
    Contracts never post receivables, so rent is recognised on collection.
    Idempotent per payment_id."""
    payment_id = payload.get("payment_id")
    if not payment_id or await already_posted(tdb, payment_id, "rental_payment"):
        return None
    accounts = await ensure_accounts(tdb)
    amount = float(payload.get("amount", 0) or 0)
    if amount <= 0:
        return None
    box_code = box_account_code(payload.get("cash_box_id") or "cash")
    lines = [
        _line(accounts[box_code], debit=amount),
        _line(accounts["701"], credit=amount),
    ]
    return await _insert_entry(
        tdb,
        reference=payload.get("contract_code", ""),
        reference_id=payment_id,
        source_tag="rental_payment",
        description=f"قيد تلقائي — دفعة عقد كراء {payload.get('contract_code', '')}",
        lines=lines,
    )


# ── p201: expense edits ──────────────────────────────────────────────────────

async def post_expense_adjustment(tdb, payload: dict):
    """expense.updated → one balanced adjustment entry: reversal of the old
    posted entry (if one exists) + a fresh entry for the new amount/box (if
    applicable). Idempotent per adjustment_id."""
    adj_id = payload.get("adjustment_id")
    expense_id = payload.get("expense_id")
    if not adj_id or await already_posted(tdb, adj_id, "expense_adjustment"):
        return None
    currency = payload.get("currency") or "DZD"
    old_amount = float(payload.get("old_amount", 0) or 0)
    new_amount = float(payload.get("new_amount", 0) or 0)
    old_method = payload.get("old_payment_method")
    new_method = payload.get("new_payment_method")
    expects_original = (
        currency == "DZD" and bool(old_method) and old_amount > 0
    )
    had_entry = bool(expense_id) and await _wait_for_source_entry(
        tdb, expense_id, "expense", expects_original)
    # USD expenses never touch the journal (cash moved at the dollar purchase)
    can_post_new = currency == "DZD" and bool(new_method) and new_amount > 0
    if not had_entry and not can_post_new:
        return None
    accounts = await ensure_accounts(tdb)
    lines = []
    if had_entry and old_amount > 0 and old_method:
        old_box = box_account_code(old_method)
        lines.append(_line(accounts[old_box], debit=old_amount))
        lines.append(_line(accounts["610"], credit=old_amount))
    if can_post_new:
        new_box = box_account_code(new_method)
        lines.append(_line(accounts["610"], debit=new_amount))
        lines.append(_line(accounts[new_box], credit=new_amount))
    if not lines:
        return None
    return await _insert_entry(
        tdb,
        reference=payload.get("code", ""),
        reference_id=adj_id,
        source_tag="expense_adjustment",
        description=f"قيد تسوية تلقائي — تعديل مصروف {payload.get('title', '')}",
        lines=lines,
    )


# ── p195: debt settlements ───────────────────────────────────────────────────

async def post_customer_payment_entry(tdb, payload: dict):
    """customer.payment_received → Dr cash-box / Cr accounts receivable (411)."""
    payment_id = payload.get("payment_id")
    if not payment_id or await already_posted(tdb, payment_id, "customer_payment"):
        return None
    accounts = await ensure_accounts(tdb)
    amount = float(payload.get("amount", 0) or 0)
    if amount <= 0:
        return None
    box_code = box_account_code(payload.get("payment_method") or "cash")
    lines = [
        _line(accounts[box_code], debit=amount),
        _line(accounts["411"], credit=amount),
    ]
    return await _insert_entry(
        tdb,
        reference=payload.get("customer_name", ""),
        reference_id=payment_id,
        source_tag="customer_payment",
        description=f"قيد تلقائي — تحصيل دين من العميل {payload.get('customer_name', '')}",
        lines=lines,
    )


async def post_supplier_payment_entry(tdb, payload: dict):
    """supplier.payment_made → Dr accounts payable (401) / Cr cash-box."""
    payment_id = payload.get("payment_id")
    if not payment_id or await already_posted(tdb, payment_id, "supplier_payment"):
        return None
    accounts = await ensure_accounts(tdb)
    amount = float(payload.get("amount", 0) or 0)
    if amount <= 0:
        return None
    box_code = box_account_code(payload.get("payment_method") or "cash")
    lines = [
        _line(accounts["401"], debit=amount),
        _line(accounts[box_code], credit=amount),
    ]
    return await _insert_entry(
        tdb,
        reference=payload.get("supplier_name", ""),
        reference_id=payment_id,
        source_tag="supplier_payment",
        description=f"قيد تلقائي — سداد دين للمورد {payload.get('supplier_name', '')}",
        lines=lines,
    )


# ── p221: commission engine journal entries ──

async def post_commission_entry(tdb, *, commission_id: str, amount: float, beneficiary: str, invoice_number: str = ""):
    """Commission accrued → Dr 658 (commissions expense) / Cr 421 (commissions payable)."""
    # p613-002: NaN slips `amount <= 0` — a NaN commission used to post a NaN
    # entry and poison both mirrors.
    if not commission_id or not math.isfinite(amount) or amount <= 0 \
            or await already_posted(tdb, commission_id, "commission"):
        return None
    accounts = await ensure_accounts(tdb)
    lines = [
        _line(accounts["658"], debit=amount),
        _line(accounts["421"], credit=amount),
    ]
    return await _insert_entry(
        tdb,
        reference=f"COM-{invoice_number or commission_id[:8]}",
        reference_id=commission_id,
        source_tag="commission",
        description=f"قيد تلقائي — عمولة مستحقة لـ {beneficiary} (فاتورة {invoice_number})",
        lines=lines,
    )


async def reverse_commission_entry(tdb, *, commission_id: str, amount: float, beneficiary: str):
    """Commission cancelled (sale refunded/deleted) → Dr 421 / Cr 658."""
    if not commission_id or not math.isfinite(amount) or amount <= 0 \
            or await already_posted(tdb, commission_id, "commission_reversal"):
        return None
    accounts = await ensure_accounts(tdb)
    lines = [
        _line(accounts["421"], debit=amount),
        _line(accounts["658"], credit=amount),
    ]
    return await _insert_entry(
        tdb,
        reference=f"COMC-{commission_id[:8]}",
        reference_id=commission_id,
        source_tag="commission_reversal",
        description=f"قيد تلقائي — إلغاء عمولة {beneficiary} (مرتجع/حذف بيع)",
        lines=lines,
    )


async def post_commission_payout(tdb, *, commission_id: str, amount: float, beneficiary: str, payment_method: str):
    """Commission paid → Dr 421 / Cr cash-box."""
    if not commission_id or not math.isfinite(amount) or amount <= 0 \
            or await already_posted(tdb, commission_id, "commission_payout"):
        return None
    accounts = await ensure_accounts(tdb)
    box_code = box_account_code(payment_method or "cash")
    lines = [
        _line(accounts["421"], debit=amount),
        _line(accounts[box_code], credit=amount),
    ]
    return await _insert_entry(
        tdb,
        reference=f"COMP-{commission_id[:8]}",
        reference_id=commission_id,
        source_tag="commission_payout",
        description=f"قيد تلقائي — دفع عمولة لـ {beneficiary}",
        lines=lines,
    )


async def post_box_transfer(tdb, payload: dict):
    """cashbox.transfer → Dr destination box account / Cr source box account.
    p567-003: physical cash movements between boxes were invisible to the
    books — the 53x ledger drifted from the boxes (its own truth source)."""
    transfer_id = payload.get("transfer_id")
    if not transfer_id or await already_posted(tdb, transfer_id, "cashbox_transfer"):
        return None
    amount = float(payload.get("amount", 0) or 0)
    if not math.isfinite(amount) or amount <= 0:
        return None
    accounts = await ensure_accounts(tdb)
    src_code = box_account_code(payload.get("from_box"))
    dst_code = box_account_code(payload.get("to_box"))
    if src_code == dst_code:
        return None  # one account hosts both boxes — nothing to move
    lines = [
        _line(accounts[dst_code], debit=amount),
        _line(accounts[src_code], credit=amount),
    ]
    return await _insert_entry(
        tdb,
        reference="TRF-BOX",
        reference_id=transfer_id,
        source_tag="cashbox_transfer",
        description=f"قيد تلقائي — تحويل {amount} من صندوق {payload.get('from_box')} إلى {payload.get('to_box')}",
        lines=lines,
    )


async def post_box_adjustment(tdb, payload: dict):
    """cashbox.adjusted → surplus: Dr box / Cr 759; deficit: Dr 659 / Cr box.
    p567-003: manual inventory corrections moved cash without a journal trace."""
    adj_id = payload.get("adjustment_id")
    if not adj_id or await already_posted(tdb, adj_id, "cashbox_adjustment"):
        return None
    diff = round(float(payload.get("difference", 0) or 0), 2)
    if not math.isfinite(diff) or abs(diff) < 0.005:
        return None
    accounts = await ensure_accounts(tdb)
    box_code = box_account_code(payload.get("box_id"))
    if diff > 0:
        lines = [_line(accounts[box_code], debit=diff),
                 _line(accounts["759"], credit=diff)]
        kind = "زيادة"
    else:
        lines = [_line(accounts["659"], debit=-diff),
                 _line(accounts[box_code], credit=-diff)]
        kind = "عجز"
    return await _insert_entry(
        tdb,
        reference="ADJ-BOX",
        reference_id=adj_id,
        source_tag="cashbox_adjustment",
        description=f"قيد تلقائي — تسوية {kind} لصندوق {payload.get('box_id')} ({payload.get('reason', '')})",
        lines=lines,
    )
