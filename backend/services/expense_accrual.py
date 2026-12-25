# -*- coding: utf-8 -*-
"""p656/F5: استحقاق المصروفات الثابتة (المتكررة) تلقائيًا عند استحقاقها.

النموذج: المصروف المتكرر = قالب. عند بلوغ تاريخ الاستحقاق يُنشأ مصروف فعلي
(ابن) بنفس البيانات وتاريخ الاستحقاق، ويُقدَّم تاريخ القالب للدورة التالية.
- idempotent: (accrued_from + accrue_period) فريد — لا استحقاق مزدوج للدورة.
- المصروفات بالدولار (currency=USD) تُتخطّى — سعر الصرف مجهول وقت الاستحقاق.
- التفعيل الكسول داخل GET /expenses خلف علم settings.general.auto_accrue_expenses
  (افتراضيًا معطّل)؛ والمسار اليدوي POST /expenses/accrue-due يعمل دائمًا.
"""
import math
import uuid
from datetime import datetime, timezone, timedelta

PERIOD_DAYS = {"weekly": 7, "quarterly": 90, "yearly": 365}


def parse_expense_date(date_str, fallback=None):
    """يحوّل تاريخ المصروف المخزن (ISO أو YYYY-MM-DD) إلى datetime واعٍ."""
    now = fallback or datetime.now(timezone.utc)
    try:
        s = str(date_str or "")
        if "T" in s:
            return (datetime.fromisoformat(s.replace("Z", "+00:00"))
                    if ("+" in s or "Z" in s)
                    else datetime.fromisoformat(s).replace(tzinfo=timezone.utc))
        return datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except Exception:
        return now


def next_recurring_due(last_date, period):
    """الاستحقاق التالي للدورة — منطق نقي قابل للاختبار.

    monthly: نفس اليوم من الشهر التالي (يوم 31 يسقط على 28 عند اللزوم).
    weekly/quarterly/yearly: إضافة أيام/سنة. غير معروف → 30 يومًا."""
    if period == "monthly":
        nm = last_date.month % 12 + 1
        ny = last_date.year if nm > 1 else last_date.year + 1
        try:
            return last_date.replace(month=nm, year=ny)
        except ValueError:
            return last_date.replace(month=nm, year=ny, day=28)
    if period == "yearly":
        return last_date.replace(year=last_date.year + 1)
    return last_date + timedelta(days=PERIOD_DAYS.get(period, 30))


def build_accrued_doc(template, due, new_id, code, now):
    """وثيقة المصروف المستحق (الابن) من القالب — منطق نقي.

    يرجع None إن كان القالب غير صالح للاستحقاق (مبلغ فاسد/USD)."""
    amount = template.get("amount")
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(amount) or amount <= 0:
        return None
    if (template.get("currency") or "DZD").upper() == "USD":
        return None  # سعر الصرف مجهول وقت الاستحقاق — يُدخل يدويًا
    due_iso = due.isoformat()
    return {
        "id": new_id,
        "title": template.get("title") or "مصروف ثابت",
        "category": template.get("category") or "أخرى",
        "amount": round(amount, 2),
        "currency": "DZD",
        "exchange_rate": None,
        "payment_method": template.get("payment_method") or "cash",
        "date": due_iso,
        "notes": template.get("notes") or "",
        "recurring": False,
        "accrued_from": template.get("id"),
        "accrue_period": due_iso,
        "code": code,
        "expense_number": code,
        "created_at": now.isoformat(),
        "created_by": "system",
        "auto_accrued": True,
    }


async def accrue_due(db, tenant_id=None, now=None):
    """يستحقق القوالب المستحقة: ينشئ الابن + حركة الصندوق + دفتر الحركات
    + تقديم تاريخ القالب — لكل قالب على حدة، والفاشل لا يوقف الباقي.

    tenant_id من سياق الطلب (user.tenant_id) — حدث outbox بلا معرّف مستأجر
    حقيقي يتجاهله مستهلك القيد المحاسبي.
    يرجع {"posted": [ids], "skipped": n, "errors": n}."""
    from services.code_generator import generate_code
    from services.outbox import outbox_write
    from config.database import client as _client, main_db as _main_db
    _tid = tenant_id or "platform"

    now = now or datetime.now(timezone.utc)
    out = {"posted": [], "skipped": 0, "errors": 0}
    templates = await db.expenses.find(
        {"recurring": True}, {"_id": 0}).to_list(200)
    for tpl in templates:
        try:
            last = parse_expense_date(tpl.get("date"), fallback=now)
            period = tpl.get("recurring_period") or "monthly"
            due = next_recurring_due(last, period)
            if due > now:
                continue  # لم يحن الاستحقاق
            due_iso = due.isoformat()
            # منع الازدواج: دورة واحدة = ابن واحد
            exists = await db.expenses.find_one(
                {"accrued_from": tpl.get("id"), "accrue_period": due_iso},
                {"_id": 0, "id": 1})
            if exists:
                # قدّم تاريخ القالب حتى لا يُفحص مجددًا كل مرة
                await db.expenses.update_one(
                    {"id": tpl["id"]}, {"$set": {"date": due_iso}})
                out["skipped"] += 1
                continue
            code = await generate_code(db, "expenses", "CH", 5, with_year=True)
            doc = build_accrued_doc(tpl, due, str(uuid.uuid4()), code, now)
            if doc is None:
                out["skipped"] += 1
                continue
            async with await _client.start_session() as _tx:
                async with _tx.start_transaction():
                    await db.expenses.insert_one(dict(doc), session=_tx)
                    pm = doc["payment_method"]
                    moved = await db.cash_boxes.update_one(
                        {"id": pm},
                        {"$inc": {"balance": -doc["amount"]},
                         "$set": {"updated_at": now.isoformat()}},
                        session=_tx)
                    if moved.matched_count == 1:
                        await db.transactions.insert_one(
                            {"id": str(uuid.uuid4()), "cash_box_id": pm,
                             "type": "expense", "amount": doc["amount"],
                             "description": "استحقاق تلقائي - " + doc["title"],
                             "reference_type": "expense",
                             "reference_id": doc["id"],
                             "created_at": now.isoformat(),
                             "created_by": "system"},
                            session=_tx)
                    await outbox_write(
                        _main_db, "expense.created",
                        {"expense_id": doc["id"], "code": doc["code"],
                         "title": doc["title"], "amount": doc["amount"],
                         "currency": "DZD", "category": doc["category"],
                         "payment_method": pm, "auto_accrued": True},
                        tenant_id=_tid, source="expense_accrual",
                        session=_tx)
                    # تقديم القالب للدورة التالية داخل نفس المعاملة
                    await db.expenses.update_one(
                        {"id": tpl["id"]}, {"$set": {"date": due_iso}},
                        session=_tx)
            out["posted"].append(doc["id"])
        except Exception:
            out["errors"] += 1
            continue
    return out
