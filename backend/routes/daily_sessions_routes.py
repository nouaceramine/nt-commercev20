"""
Daily Sessions Routes - Extracted from server.py
Cash session management for employees (open, close, summary)
"""
from fastapi import APIRouter, HTTPException, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from typing import Optional
from datetime import datetime, timezone, timedelta
import math
import uuid
from pymongo.errors import DuplicateKeyError

from utils.money import finite_or_zero as _fz  # p582

# p624: central money ceiling for session money (writes and legacy reads).
_MAX_MONEY = 1e12


def _fc(value):
    """finite_or_zero + clamp — two legacy 1e308 rows used to sum to inf."""
    return max(-_MAX_MONEY, min(_fz(value), _MAX_MONEY))


# p649/F4: صيغة متوقع الصندوق في مكان واحد
def _session_expected_cash(opening_cash, cash_sales, debt_collections,
                           debt_payouts, cash_expenses=0, cash_purchases=0):
    return (_fc(opening_cash) + _fc(cash_sales) + _fc(debt_collections)
            - _fc(debt_payouts) - _fc(cash_expenses) - _fc(cash_purchases))


def _est_cost(prod: dict, sell_price) -> float:
    """p642: تكلفة فعلية أو تقديرية — إن غاب سعر الشراء (وصفة ناقصة/لا بيانات)
    يُقدَّر بهامش ربح المنتج estimated_margin_pct (افتراضي 25%) من سعر البيع،
    فيصبح الربح التقريبي معروفًا لكل المنتجات."""
    pp = _fc(prod.get("purchase_price"))
    if pp > 0:
        return pp
    m = _fc(prod.get("estimated_margin_pct")) or 25.0
    m = max(0.0, min(m, 95.0))
    return round(_fc(sell_price) * (1.0 - m / 100.0), 2)



def create_daily_sessions_routes(db, get_current_user, get_tenant_admin, require_tenant) -> dict:
    from utils.permissions import create_permission_checker
    require_permission = create_permission_checker(db, get_current_user)
    router = APIRouter(prefix="/daily-sessions", tags=["daily-sessions"])

    class DailySessionCreate(BaseModel):
        opening_cash: float = Field(ge=0, le=1e12, allow_inf_nan=False)  # p494: سالب كان يمرر; p582-001: inf كانت تعبر ge=0; p624: 1e308 كانت تُخزَّن
        opened_at: str = Field(max_length=40)
        status: str = Field("open", max_length=16)
        code: Optional[str] = Field("", max_length=40)

    class DailySessionClose(BaseModel):
        closing_cash: float = Field(ge=0, le=1e12, allow_inf_nan=False)  # p494: عدّ سالب مستحيل; p582-001: inf كانت تعبر ge=0; p624: 1e308 كانت تتحول للخزنة
        closed_at: str = Field(max_length=40)
        notes: Optional[str] = Field("", max_length=2000)
        status: str = Field("closed", max_length=16)
        transfer_to_safe: bool = True  # p291: المبلغ الفعلي يُحوَّل تلقائياً من الصندوق إلى الخزنة

    class DailySessionResponse(BaseModel):
        model_config = ConfigDict(extra="ignore")
        id: str
        code: str = ""
        user_id: str = ""
        user_name: str = ""
        opening_cash: float
        closing_cash: Optional[float] = None
        opened_at: str
        closed_at: Optional[str] = None
        total_sales: float = 0
        cash_sales: float = 0
        credit_sales: float = 0
        sales_count: int = 0
        status: str
        notes: str = ""
        created_by: str = ""
        cash_transferred_to_safe: Optional[float] = None  # p291
        total_profit: float = 0
        debt_collections: float = 0
        debt_payouts: float = 0
        cash_expenses: float = 0
        cash_purchases: float = 0

    def _fix_session_fields(s, fallback_user_id="", fallback_name="") -> dict:
        if "user_id" not in s:
            s["user_id"] = fallback_user_id
        if "user_name" not in s:
            s["user_name"] = s.get("created_by", fallback_name)

    def _parse_iso(value, field_label):
        # p494c: طابع زمني غير قابل للقراءة كان يمرر ويكسر نوافذ الغلق
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (ValueError, AttributeError, TypeError):
            raise HTTPException(status_code=422,
                                detail=f"طابع زمني غير صالح في {field_label}")

    # p494: حصة مفتوحة واحدة لكل موظف — فهرس فريد جزئي يجعل الفحص ذرياً
    # تحت التزامن (كان: فحص ثم إدراج → سباق ينشئ حصتين مفتوحتين).
    _open_index_state = {"ensured": False}

    async def _ensure_open_session_index():
        if _open_index_state["ensured"]:
            return
        _open_index_state["ensured"] = True
        try:
            await db.daily_sessions.create_index(
                [("user_id", 1)], unique=True, name="uniq_open_session_per_user",
                partialFilterExpression={"status": "open"})
        except Exception:
            # بيانات قديمة فيها حصتان مفتوحتان تمنع بناء الفهرس — يبقى الفحص المنطقي
            pass

    @router.post("")
    async def create_daily_session(session: DailySessionCreate, user: dict = Depends(require_permission("daily_sessions.view"))):
        await _ensure_open_session_index()
        _parse_iso(session.opened_at, "opened_at")
        existing = await db.daily_sessions.find_one({"user_id": user["id"], "status": "open"})
        if existing:
            raise HTTPException(status_code=400, detail="لديك حصة مفتوحة بالفعل")
        session_id = str(uuid.uuid4())
        # p348: الكود يُضمن خادمياً — كود العميل الفارغ أو المكرر كان يصطدم بالفهرس الفريد p257
        _code = (session.code or "").strip()
        if not _code or await db.daily_sessions.find_one({"code": _code}, {"_id": 1}):
            from services.code_generator import next_code as _next_session_code
            _code = await _next_session_code(db, "daily_sessions", "S", 3, True)
        doc = {
            "id": session_id, "code": _code,

            "user_id": user["id"], "user_name": user.get("name", ""),
            "opening_cash": session.opening_cash, "closing_cash": None,
            "opened_at": session.opened_at, "closed_at": None,
            "total_sales": 0, "cash_sales": 0, "credit_sales": 0,
            "sales_count": 0, "status": "open", "notes": "",
            "created_by": user.get("name", "")
        }
        try:
            await db.daily_sessions.insert_one(doc)
        except DuplicateKeyError as dke:
            # p494: الاصطدام بفهرس الحصة المفتوحة يعني سباق إنشاء — 400 نظيف
            if "uniq_open_session_per_user" in str(dke):
                raise HTTPException(status_code=400, detail="لديك حصة مفتوحة بالفعل")
            # p348: سباق عاملَي uvicorn على نفس الكود — اسحب كوداً ذرياً جديداً وأعد المحاولة
            from services.code_generator import next_code as _next_session_code
            doc["code"] = await _next_session_code(db, "daily_sessions", "S", 3, True)
            await db.daily_sessions.insert_one(doc)
        doc.pop("_id", None)

        return DailySessionResponse(**doc)

    @router.get("")
    async def get_daily_sessions(all_users: bool = False, user: dict = Depends(require_permission("daily_sessions.view"))):
        query = {}
        if not all_users or user.get("role") != "admin":
            query["user_id"] = user["id"]
        sessions = await db.daily_sessions.find(query, {"_id": 0}).sort("opened_at", -1).to_list(5000)  # p647-011
        for s in sessions:
            _fix_session_fields(s)
        return [DailySessionResponse(**s) for s in sessions]

    @router.get("/current")
    async def get_current_session(user: dict = Depends(require_permission("daily_sessions.view"))):
        session = await db.daily_sessions.find_one({"user_id": user["id"], "status": "open"}, {"_id": 0})
        if not session:
            return None
        _fix_session_fields(session, user["id"], user.get("name", ""))
        return DailySessionResponse(**session)

    @router.get("/session-stats")
    async def get_session_stats(user: dict = Depends(require_permission("daily_sessions.view"))):
        # p637: إحصائيات الحصة المفتوحة مباشرة — مبيعات + تفصيل العائلات + تكاليف + أجور + فائدة
        session = await db.daily_sessions.find_one({"user_id": user["id"], "status": "open"}, {"_id": 0})
        if not session:
            return {"session": None}
        opened_at = session["opened_at"]
        now_iso = datetime.now(timezone.utc).isoformat()
        session_user_id = session.get("user_id", user["id"])
        session_user_name = session.get("user_name") or session.get("created_by", "")
        # مبيعات صاحب الحصة في النافذة — نفس منطق الغلق (p494c)
        sales = await db.sales.find(
            {"created_at": {"$gte": opened_at, "$lte": now_iso},
             "status": {"$ne": "returned"},
             "$or": [{"employee_id": session_user_id},
                     {"employee_id": {"$in": [None, ""]},
                      "created_by": session_user_name}]},
            {"_id": 0}).to_list(5000)
        total_sales = round(sum(_fc(s.get("total")) for s in sales), 2)
        cash_sales = round(sum(_fc(s.get("paid_amount")) for s in sales if s.get("payment_method") == "cash"), 2)
        credit_sales = round(sum(_fc(s.get("remaining")) for s in sales), 2)
        # تفصيل العائلات + تكلفة البضاعة المباعة
        fam = {}
        cogs = 0.0
        pcache = {}
        for sale in sales:
            for item in sale.get("items", []):
                qty = _fc(item.get("quantity"))
                sell = item.get("price") if item.get("price") is not None else item.get("unit_price", 0)
                pid = item.get("product_id")
                if pid and pid not in pcache:
                    pcache[pid] = await db.products.find_one(
                        {"id": pid}, {"_id": 0, "purchase_price": 1, "retail_price": 1,
                                      "estimated_margin_pct": 1,
                                      "family_id": 1, "family_name": 1}) or {}
                prod = pcache.get(pid) or {}
                key = prod.get("family_id") or prod.get("family_name") or ""
                f = fam.setdefault(key, {"family": prod.get("family_name") or "أخرى",
                                         "family_id": prod.get("family_id") or "",
                                         "qty": 0.0, "amount": 0.0})
                f["qty"] += qty
                f["amount"] += _fc(sell) * qty
                cogs += _est_cost(prod, sell) * qty  # p642
        cogs = round(cogs, 2)
        fam_ids = [f["family_id"] for f in fam.values() if f["family_id"]]
        fam_docs = (await db.product_families.find(
            {"id": {"$in": fam_ids}}, {"_id": 0, "id": 1, "name": 1, "name_ar": 1}).to_list(500)) if fam_ids else []
        fam_ar = {d["id"]: (d.get("name_ar") or d.get("name") or "") for d in fam_docs}
        families = sorted(
            ({"family": f["family"], "family_ar": fam_ar.get(f["family_id"]) or f["family"],
              "qty": round(f["qty"], 2), "amount": round(f["amount"], 2)} for f in fam.values()),
            key=lambda x: -x["amount"])
        # المصاريف في النافذة
        exp_docs = await db.expenses.find(
            {"date": {"$gte": opened_at, "$lte": now_iso}},
            {"_id": 0, "category": 1, "amount": 1, "currency": 1}).to_list(2000)
        by_cat = {}
        exp_total = 0.0
        for e in exp_docs:
            if (e.get("currency") or "DZD") != "DZD":
                continue
            amt = _fc(e.get("amount"))
            exp_total += amt
            c = str(e.get("category") or "أخرى").strip() or "أخرى"
            by_cat[c] = round(by_cat.get(c, 0.0) + amt, 2)
        exp_total = round(exp_total, 2)
        expenses_by_category = [{"category": k, "amount": v}
                                for k, v in sorted(by_cat.items(), key=lambda kv: -kv[1])]
        # مشتريات مدفوعة في النافذة
        pur_docs = await db.purchases.find(
            {"created_at": {"$gte": opened_at, "$lte": now_iso}},
            {"_id": 0, "paid_amount": 1}).to_list(1000)
        pur_paid = round(sum(_fc(p.get("paid_amount")) for p in pur_docs), 2)
        # أجور العمال الحاضرين — لكل يوم محلي (+1) تغطيه الحصة
        dz = timezone(timedelta(hours=1))
        try:
            od = datetime.fromisoformat(str(opened_at).replace("Z", "+00:00")).astimezone(dz).date()
        except Exception:
            od = datetime.now(dz).date()
        td = datetime.now(dz).date()
        days = []
        dcur = od
        while dcur <= td and len(days) < 62:
            days.append(dcur.isoformat())
            dcur += timedelta(days=1)
        # p652/F8: وضع الرواتب — daily (افتراضي): عمال/حضور؛ monthly: موظفون/رواتب
        from utils.payroll_mode import payroll_mode as _payroll_mode, monthly_daily_wages as _mdw
        _pm_doc = await db.restaurant_settings.find_one(
            {"_id": "order_settings"}, {"_id": 0, "payroll_mode": 1}) or {}
        if _payroll_mode(_pm_doc) == "monthly":
            # المسار الشهري — غير مفعّل لهذا المستأجر حاليًا (payroll_mode=daily)
            import calendar as _cal
            _emps = await db.employees.find(
                {"active": {"$ne": False}},
                {"_id": 0, "id": 1, "name": 1, "salary": 1}).to_list(500)
            wages_workers, wages = _mdw(
                _emps, _cal.monthrange(td.year, td.month)[1], len(days))
        else:
            att = await db.worker_attendance.find(
                {"date": {"$in": days}, "present": True}, {"_id": 0, "worker_id": 1, "date": 1}).to_list(2000)
            w_days = {}
            for a in att:
                wid = a.get("worker_id")
                if wid:
                    w_days[wid] = w_days.get(wid, 0) + 1
            w_docs = (await db.workers.find(
                {"id": {"$in": list(w_days)}, "active": {"$ne": False}},
                {"_id": 0, "id": 1, "name": 1, "daily_wage": 1}).to_list(1000)) if w_days else []
            wages_workers = [{"worker_id": w["id"], "name": w.get("name") or "",
                              "daily_wage": _fc(w.get("daily_wage")), "days": w_days.get(w["id"], 1),
                              "amount": round(_fc(w.get("daily_wage")) * w_days.get(w["id"], 1), 2)}
                             for w in w_docs]
            wages = round(sum(w["amount"] for w in wages_workers), 2)
        profit = round(total_sales - cogs - exp_total - wages - pur_paid, 2)
        return {
            "session": {"id": session.get("id"), "code": session.get("code") or "",
                        "opened_at": opened_at, "opening_cash": _fc(session.get("opening_cash"))},
            "total_sales": total_sales, "cash_sales": cash_sales, "credit_sales": credit_sales,
            "sales_count": len(sales), "families": families, "cogs": cogs,
            "expenses_total": exp_total, "expenses_by_category": expenses_by_category,
            "purchases_paid": pur_paid, "wages": wages, "wages_workers": wages_workers,
            "profit": profit,
        }

    @router.get("/summary")
    # p494c: days bounded — a negative window used to return a silently empty
    # 200, indistinguishable from "no sessions"
    async def get_sessions_summary(days: int = Query(7, ge=1, le=366), admin: dict = Depends(require_permission("daily_sessions.edit"))):
        start_date = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        sessions = await db.daily_sessions.find({"status": "closed", "closed_at": {"$gte": start_date}}, {"_id": 0}).to_list(5000)  # p647-011
        user_stats = {}
        for session in sessions:
            uid = session.get("user_id", "unknown")
            uname = session.get("user_name") or session.get("created_by", "غير معروف")
            if uid not in user_stats:
                user_stats[uid] = {"user_id": uid, "user_name": uname, "sessions_count": 0, "total_sales": 0, "cash_sales": 0, "credit_sales": 0, "total_difference": 0}
            st = user_stats[uid]
            st["sessions_count"] += 1
            st["total_sales"] += _fc(session.get("total_sales"))
            st["cash_sales"] += _fc(session.get("cash_sales"))
            st["credit_sales"] += _fc(session.get("credit_sales"))
            expected = _session_expected_cash(session.get("opening_cash"), session.get("cash_sales"), session.get("debt_collections"), session.get("debt_payouts"), session.get("cash_expenses"), session.get("cash_purchases"))  # p216/p582/p649
            st["total_difference"] += (_fc(session.get("closing_cash")) - expected)
        overall = {
            "total_sessions": len(sessions),
            "total_sales": sum(_fc(s.get("total_sales")) for s in sessions),
            "total_cash_sales": sum(_fc(s.get("cash_sales")) for s in sessions),
            "total_credit_sales": sum(_fc(s.get("credit_sales")) for s in sessions),
            "total_difference": sum((_fc(s.get("closing_cash")) - _session_expected_cash(s.get("opening_cash"), s.get("cash_sales"), s.get("debt_collections"), s.get("debt_payouts"), s.get("cash_expenses"), s.get("cash_purchases"))) for s in sessions)  # p216/p582/p649
        }
        return {"period_days": days, "overall": overall, "by_user": list(user_stats.values())}

    @router.get("/{session_id}/full")
    async def get_full_session(session_id: str, user: dict = Depends(require_permission("daily_sessions.view"))):
        """كل حقول الحصة (بلا إسقاط Pydantic) + الفواتير المرتبطة للقراءة فقط."""
        doc = await db.daily_sessions.find_one({"id": session_id}, {"_id": 0})
        if not doc:
            raise HTTPException(status_code=404, detail="الحصة غير موجودة")
        if user.get("role") not in ("admin", "super_admin") and doc.get("user_id") != user.get("id"):
            raise HTTPException(status_code=403, detail="غير مصرح بعرض هذه الحصة")
        opened_at = str(doc.get("opened_at") or "")
        end_at = str(doc.get("closed_at") or datetime.now(timezone.utc).isoformat())
        session_uid = doc.get("user_id")
        session_name = doc.get("user_name") or doc.get("created_by", "")
        owner_or = [{"employee_id": session_uid}, {"created_by": session_name}]
        if not session_uid:
            owner_or = [{"created_by": session_name}]
        sales = await db.sales.find(
            {"created_at": {"$gte": opened_at, "$lte": end_at},
             "status": {"$nin": ["returned", "cancelled"]},
             "$or": owner_or}, {"_id": 0}).sort("created_at", 1).to_list(10000)
        expected = _session_expected_cash(
            doc.get("opening_cash"), doc.get("cash_sales"), doc.get("debt_collections"),
            doc.get("debt_payouts"), doc.get("cash_expenses"), doc.get("cash_purchases"))
        return {
            "session": doc,
            "sales": sales,
            "computed": {
                "expected_cash": round(expected, 2),
                "difference": round(_fc(doc.get("closing_cash")) - expected, 2) if doc.get("status") == "closed" else None,
                "related_sales_count": len(sales),
                "related_sales_total": round(sum(_fc(x.get("total")) for x in sales), 2),
                "related_paid_total": round(sum(_fc(x.get("paid_amount")) for x in sales), 2),
            },
        }

    @router.put("/{session_id}/close")
    async def close_daily_session(session_id: str, closing_data: DailySessionClose, user: dict = Depends(require_permission("daily_sessions.view"))):
        session = await db.daily_sessions.find_one({"id": session_id})
        if not session:
            raise HTTPException(status_code=404, detail="الحصة غير موجودة")
        if session.get("user_id") != user["id"] and user.get("role") != "admin":
            raise HTTPException(status_code=403, detail="لا يمكنك إغلاق حصة موظف آخر")
        if session.get("status") == "closed":
            raise HTTPException(status_code=400, detail="الحصة مغلقة بالفعل")

        # p494c: نافذة زمنية سليمة قبل أي كتابة — غلق يسبق الفتح كان يُقبل
        opened_dt = _parse_iso(session["opened_at"], "opened_at")
        closed_dt = _parse_iso(closing_data.closed_at, "closed_at")
        if closed_dt < opened_dt:
            raise HTTPException(status_code=400, detail="وقت الغلق يسبق وقت الفتح")

        # p494c: ادعاء ذري — فحص ثم تحديث كان يسمح لفائزَين متزامنين
        # بتحويل مزدوج من الصندوق إلى الخزنة
        claimed = await db.daily_sessions.find_one_and_update(
            {"id": session_id, "status": "open"},
            {"$set": {"status": "closing"}})
        if not claimed:
            raise HTTPException(status_code=400, detail="الحصة مغلقة بالفعل")
        session = claimed

        opened_at = session["opened_at"]
        closed_at = closing_data.closed_at
        session_user_id = session.get("user_id", user["id"])
        session_user_name = session.get("user_name") or session.get("created_by", "")
        try:
            # p494c: الغلق يجمّع مبيعات صاحب الحصة فقط — employee_id منذ p494b،
            # والسجلات القديمة تسقط إلى created_by بالاسم
            sales = await db.sales.find(
                {"created_at": {"$gte": opened_at, "$lte": closed_at},
                 "status": {"$ne": "returned"},
                 "$or": [{"employee_id": session_user_id},
                         {"employee_id": {"$in": [None, ""]},
                          "created_by": session_user_name}]},
                {"_id": 0}).to_list(5000)  # p647-010
            # p582-001/p624: one legacy-poisoned or absurd sale doc must not
            # poison the close totals nor the session document itself — clamp
            # every read operand to the central money ceiling (1e12).
            total_sales = sum(_fc(s.get("total")) for s in sales)
            cash_sales = sum(_fc(s.get("paid_amount")) for s in sales if s.get("payment_method") == "cash")
            credit_sales = sum(_fc(s.get("remaining")) for s in sales)
            total_profit = 0
            for sale in sales:
                for item in sale.get("items", []):
                    pid = item.get("product_id")
                    if pid:
                        product = await db.products.find_one(
                            {"id": pid},
                            {"_id": 0, "purchase_price": 1, "retail_price": 1,
                             "estimated_margin_pct": 1})
                        if product:
                            # p494: أسطر البيع تخزن unit_price (لا price) — كان الربح
                            # يُحسب (0 - cost) فيظهر سالباً دائماً
                            _sell = item.get("price") if item.get("price") is not None else item.get("unit_price", 0)
                            total_profit += (_fc(_sell) - _est_cost(product, _sell)) * _fc(item.get("quantity"))  # p642

            # p216: debt settlements on the cash drawer within the window count
            # toward expected cash — customer collections add, supplier payments subtract
            # p494c: تسويات الديون تُحسب لصاحب الحصة فقط (created_by بالاسم)
            debt_txs = await db.transactions.find(
                {"reference_type": "debt_payment", "cash_box_id": "cash",
                 "created_by": session_user_name,
                 "created_at": {"$gte": opened_at, "$lte": closed_at}}, {"_id": 0}).to_list(5000)  # p647-010
            debt_collections = sum(_fc(t.get("amount")) for t in debt_txs if t.get("type") == "income")
            debt_payouts = sum(_fc(t.get("amount")) for t in debt_txs if t.get("type") == "expense")

            # p649/F4: المصاريف والمشتريات النقدية تُخصم من الصندوق أيضاً —
            # بقاؤها خارج الحساب كان يُظهر فائضاً وهمياً.
            # تحقق الازدواج: debt_payouts يحصي reference_type=debt_payment فقط،
            # والمصروفات النقدية تُسجَّل reference_type=expense — فلا خصم مزدوج.
            _cash_exp_docs = await db.expenses.find(
                {"session_id": session_id, "payment_method": "cash"},
                {"_id": 0, "amount": 1}).to_list(5000)
            cash_expenses = round(sum(_fc(e.get("amount")) for e in _cash_exp_docs), 2)
            _cash_pur_docs = await db.purchases.find(
                {"session_id": session_id, "payment_method": "cash"},
                {"_id": 0, "paid_amount": 1}).to_list(5000)
            cash_purchases = round(sum(_fc(p.get("paid_amount")) for p in _cash_pur_docs), 2)

            update_data = {
                "closing_cash": closing_data.closing_cash, "closed_at": closing_data.closed_at,
                "notes": closing_data.notes or "", "status": "closed",
                "total_sales": total_sales, "cash_sales": cash_sales,
                "credit_sales": credit_sales, "sales_count": len(sales), "total_profit": total_profit,
                "debt_collections": debt_collections, "debt_payouts": debt_payouts,
                "cash_expenses": cash_expenses, "cash_purchases": cash_purchases,  # p649
            }
            # p291/p624: عند الغلق يُحوَّل المبلغ الفعلي المعدود من الصندوق إلى
            # الخزنة — والوحدة كلها (حالة الحصة + الصندوقان + دفتر الحركات +
            # علامة التحويل) معاملة واحدة. القديم كان يُغلق الحصة ثم يحرك
            # المال ثم يكتب الحركات: فشل insert_many ترك حصة «مغلقة» بلا
            # cash_transferred_to_safe وبلا قيدين، والحذف كان مسموحاً لأن
            # الحارس يقرأ العلامة الغائبة (مال محوَول بلا أثر).
            from config.database import client as _client
            if not math.isfinite(float(closing_data.closing_cash)):
                raise HTTPException(status_code=400, detail="المبلغ المعدود غير صالح")
            amt = round(float(closing_data.closing_cash), 2)
            async with await _client.start_session() as _tx:
                async with _tx.start_transaction():
                    await db.daily_sessions.update_one({"id": session_id}, {"$set": update_data}, session=_tx)
                    if closing_data.transfer_to_safe and amt > 0 \
                            and not session.get("cash_transferred_to_safe"):
                        now_iso = datetime.now(timezone.utc).isoformat()
                        for box_id, box_name, box_fr, box_type in (
                                ("cash", "الصندوق النقدي", "Caisse", "cash"),
                                ("safe", "الخزنة", "Coffre-fort", "safe")):
                            await db.cash_boxes.update_one(
                                {"id": box_id},
                                {"$setOnInsert": {"name": box_name, "name_fr": box_fr,
                                                  "type": box_type, "balance": 0}},
                                upsert=True, session=_tx)
                        await db.cash_boxes.update_one({"id": "cash"}, {"$inc": {"balance": -amt}, "$set": {"updated_at": now_iso}}, session=_tx)
                        await db.cash_boxes.update_one({"id": "safe"}, {"$inc": {"balance": amt}, "$set": {"updated_at": now_iso}}, session=_tx)
                        await db.transactions.insert_many([
                            {"id": str(uuid.uuid4()), "cash_box_id": "cash", "type": "expense",
                             "amount": amt, "description": "غلق الحصة — تحويل الحصيلة الفعلية إلى الخزنة",
                             "reference_type": "session_close", "reference_id": session_id,
                             "created_at": now_iso, "created_by": user.get("name", "")},
                            {"id": str(uuid.uuid4()), "cash_box_id": "safe", "type": "income",
                             "amount": amt, "description": f"حصيلة حصة {session.get('user_name', session.get('created_by', 'موظف'))} (غلق الحصة)",
                             "reference_type": "session_close", "reference_id": session_id,
                             "created_at": now_iso, "created_by": user.get("name", "")},
                        ], session=_tx)
                        update_data["cash_transferred_to_safe"] = amt
                        await db.daily_sessions.update_one(
                            {"id": session_id}, {"$set": {"cash_transferred_to_safe": amt}}, session=_tx)

            updated = await db.daily_sessions.find_one({"id": session_id}, {"_id": 0})
            _fix_session_fields(updated, session_user_id, session.get("user_name", session.get("created_by", "")))

            # Cash difference notification — best-effort AFTER the money unit
            # committed. A notification failure must never reopen a closed
            # session (the old catch-all did exactly that).
            sys_settings = await db.system_settings.find_one({"id": "global"}, {"_id": 0})
            threshold = _fc(sys_settings.get("cash_difference_threshold", 1000)) if sys_settings else 1000
            expected_cash = _session_expected_cash(session.get("opening_cash"), cash_sales, debt_collections, debt_payouts, cash_expenses, cash_purchases)  # p216/p582/p649
            difference = closing_data.closing_cash - expected_cash
            if abs(difference) >= threshold:
                emp_name = session.get("user_name", session.get("created_by", "موظف"))
                now = datetime.now(timezone.utc).isoformat()
                ntype = "cash_deficit" if difference < 0 else "cash_surplus"
                msg_ar = f"تم تسجيل {'عجز' if difference < 0 else 'فائض'} بقيمة {abs(difference):.2f} دج في حصة {emp_name}"
                admin_users = await db.users.find({"role": "admin"}, {"_id": 0, "id": 1}).to_list(50)
                recipients = list(set([u["id"] for u in admin_users] + [session_user_id]))
                for rid in recipients:
                    # p541: reference_id makes the p518 unread-unique index correct per
                    # event+recipient (was null -> all cash_diff events collided and the
                    # index could never build on NT-0004); DuplicateKeyError = retry of
                    # the same close -> skip instead of 500 + session reopen loop.
                    try:
                        await db.notifications.insert_one({"id": str(uuid.uuid4()), "user_id": rid, "type": ntype, "title": msg_ar, "message": msg_ar, "reference_id": f"cash_diff:{session_id}:{rid}", "data": {"session_id": session_id, "difference": difference}, "read": False, "created_at": now})
                    except DuplicateKeyError:
                        pass
                    except Exception:
                        pass

        except HTTPException:
            await db.daily_sessions.update_one(
                {"id": session_id, "status": "closing"},
                {"$set": {"status": "open"}})
            raise
        except Exception:
            # p494c: فشل منتصف الغلق يعيد الحصة إلى open بدل تقييدها closing
            await db.daily_sessions.update_one(
                {"id": session_id, "status": "closing"},
                {"$set": {"status": "open"}})
            raise
        return DailySessionResponse(**updated)

    @router.delete("/{session_id}")
    async def delete_daily_session(session_id: str, admin: dict = Depends(require_permission("daily_sessions.edit"))):
        session = await db.daily_sessions.find_one({"id": session_id})
        if not session:
            raise HTTPException(status_code=404, detail="الحصة غير موجودة")
        if session["status"] == "open":
            raise HTTPException(status_code=400, detail="لا يمكن حذف حصة مفتوحة")
        # p564-009: p555-003 delete doctrine — a session that transferred its
        # counted cash to the safe owns two session_close ledger transactions;
        # deleting it orphans the ledger and hides the money movement
        if session.get("cash_transferred_to_safe"):
            raise HTTPException(status_code=400,
                                detail="لا يمكن حذف حصة حوّلت حصيلتها إلى الخزنة — القيود المالية مرتبطة بها")
        await db.daily_sessions.delete_one({"id": session_id})
        return {"message": "تم حذف الحصة بنجاح"}

    return router
