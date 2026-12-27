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


# p649/F4: صيغة متوقع الصندوق في مكان واحد — افتتاحي + نقدية المبيعات
# + تحصيلات الديون − تسديداتها − مصروفات الحصة النقدية − مشترياتها النقدية.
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


# p671: session profit helpers — non-double-counted accrual + separate cash flow
_SESS_WAGE_DIV = {"daily": 1, "weekly": 6, "monthly": 30}


def _sess_parse_dt(value):
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _sess_in_window(value, start_dt, end_dt) -> bool:
    dt = _sess_parse_dt(value)
    return bool(dt is not None and start_dt <= dt <= end_dt)


def _sess_date_or_dt_in_window(value, start_dt, end_dt) -> bool:
    # date-only "YYYY-MM-DD" rows are local Algeria dates: compare against local dates of window
    if isinstance(value, str) and len(value.strip()) == 10 and value.strip()[4] == "-":
        try:
            from zoneinfo import ZoneInfo
            d = datetime.fromisoformat(value.strip()).date()
            dz = ZoneInfo("Africa/Algiers")
            return start_dt.astimezone(dz).date() <= d <= end_dt.astimezone(dz).date()
        except ValueError:
            return False
    return _sess_in_window(value, start_dt, end_dt)


def _sess_is_worker_cash_cat(cat) -> bool:
    c = str(cat or "").strip()
    if c in ("أجور عمال", "سلف عمال", "أجور العمال", "رواتب"):
        return True
    return ("أجور" in c) or ("سلف عمال" in c) or ("رواتب" in c)


def _sess_worker_daily_rate(w: dict) -> float:
    base = w.get("wage_amount") if w.get("wage_amount") is not None else w.get("daily_wage")
    val = _fc(base)
    if val <= 0:
        return 0.0
    div = _SESS_WAGE_DIV.get(str(w.get("wage_period") or "daily"), 1)
    return round(val / div, 2)


def _sess_compute_totals(sales_rows, exp_rows, pur_rows, wages, wages_workers, cogs):
    """Pure non-double-counted totals:
    operating profit = sales - COGS - non-wage operating expenses - attendance labor cost.
    Cash movements (wage payouts/advances and inventory purchases) are reported separately."""
    active = [s for s in sales_rows if s.get("status") not in ("returned", "cancelled")]
    total_sales = round(sum(_fc(s.get("total")) for s in active), 2)
    cash_sales = round(sum(_fc(s.get("paid_amount")) for s in active if s.get("payment_method") == "cash"), 2)
    credit_sales = round(sum(_fc(s.get("remaining")) for s in active), 2)
    dzd_exp = [e for e in exp_rows if (e.get("currency") or "DZD") == "DZD"]
    non_tpl_exp = [e for e in dzd_exp if not e.get("recurring")]
    all_exp = round(sum(_fc(e.get("amount")) for e in non_tpl_exp), 2)
    worker_cash_exp = round(sum(_fc(e.get("amount")) for e in dzd_exp if _sess_is_worker_cash_cat(e.get("category"))), 2)
    op_exp = round(sum(_fc(e.get("amount")) for e in dzd_exp
                       if not e.get("recurring") and not _sess_is_worker_cash_cat(e.get("category"))), 2)
    pur_paid = round(sum(_fc(p.get("paid_amount")) for p in pur_rows if p.get("status") != "cancelled"), 2)
    profit = round(total_sales - cogs - op_exp - wages, 2)
    net_cash = round(cash_sales - all_exp - pur_paid, 2)
    return {
        "total_sales": total_sales, "cash_sales": cash_sales, "credit_sales": credit_sales,
        "sales_count": len(active), "expenses_total": all_exp, "operating_expenses": op_exp,
        "worker_cash_expenses": worker_cash_exp, "purchases_paid": pur_paid,
        "wages": _fc(wages), "wages_workers": wages_workers, "cogs": round(cogs, 2),
        "profit": profit, "net_cash_movement": net_cash,
    }, active, dzd_exp


# ---------- p672: unified session drawer & activity report helpers ----------
_SESS_CASH_REF_EXCLUDE = ("reset", "session_close")


def _wide_dt_q(field: str, start_dt: datetime, end_dt: datetime) -> dict:
    return {"$or": [
        {field: {"$gte": start_dt, "$lte": end_dt}},
        {field: {"$gte": start_dt.isoformat(), "$lte": end_dt.isoformat()}},
    ]}


def _sess_sale_owner(row: dict, uid, name) -> bool:
    uid_s = str(uid or "").strip()
    name_s = str(name or "").strip()
    eid = row.get("employee_id")
    if uid_s and isinstance(eid, str) and eid and eid == uid_s:
        return True
    if eid in (None, ""):
        cb = row.get("created_by")
        if isinstance(cb, str) and cb and (cb == name_s or cb == uid_s):
            return True
        if uid_s and row.get("user_id") == uid_s:
            return True
    return False


def _sess_row_owner(row: dict, uid, name, session_id: str = "") -> bool:
    if session_id and row.get("session_id") == session_id:
        return True
    uid_s = str(uid or "").strip()
    name_s = str(name or "").strip()
    for k in ("user_id", "employee_id"):
        v = row.get(k)
        if uid_s and isinstance(v, str) and v and v == uid_s:
            return True
    cb = row.get("created_by")
    if isinstance(cb, str) and cb and (cb == name_s or cb == uid_s):
        return True
    return False


def _sale_credit_amount(s: dict) -> float:
    rem = s.get("remaining")
    if rem is not None and isinstance(rem, (int, float)) and not isinstance(rem, bool) and math.isfinite(rem):
        return max(0.0, _fc(rem))
    return round(max(0.0, _fc(s.get("total")) - _fc(s.get("paid_amount"))), 2)


def _sale_item_unit_price(item: dict) -> float:
    v = item.get("unit_price")
    if v is None:
        v = item.get("price")
    return _fc(v)


def _build_session_summary(doc: dict, sales_all, exp_rows, pur_rows, cash_txs,
                           prod_map=None, fam_map=None, now_dt=None):
    """Pure, non-double-counted session report.
    expected_cash is reconciled from actual cash-box ledger movements in the window
    (captures sale refunds/deletions, worker advances, cash purchases, debt settlements
    and reversals — nothing forgotten)."""
    prod_map = prod_map or {}
    fam_map = fam_map or {}
    now_dt = now_dt or datetime.now(timezone.utc)
    status = str(doc.get("status") or "open")
    opened_dt = _sess_parse_dt(doc.get("opened_at"))
    closed_dt = _sess_parse_dt(doc.get("closed_at"))
    ref_end = (closed_dt if (closed_dt and status == "closed") else now_dt)
    duration_min = 0
    if opened_dt and ref_end and ref_end >= opened_dt:
        duration_min = int(round((ref_end - opened_dt).total_seconds() / 60.0))

    active = [x for x in (sales_all or []) if x.get("status") not in ("returned", "cancelled")]
    inactive = [x for x in (sales_all or []) if x.get("status") in ("returned", "cancelled")]
    total_sales = round(sum(_fc(x.get("total")) for x in active), 2)
    paid_total = round(sum(_fc(x.get("paid_amount")) for x in active), 2)
    credit_total = round(sum(_sale_credit_amount(x) for x in active), 2)
    inactive_total = round(sum(_fc(x.get("total")) for x in inactive), 2)

    pm_groups = {}
    cogs_sum = 0.0
    fam_groups = {}
    top_map = {}
    for sale in active:
        pm = str(sale.get("payment_method") or sale.get("payment_type") or "cash")
        g = pm_groups.setdefault(pm, {"key": pm, "count": 0, "total": 0.0, "paid": 0.0, "remaining": 0.0})
        g["count"] += 1
        g["total"] += _fc(sale.get("total"))
        g["paid"] += _fc(sale.get("paid_amount"))
        g["remaining"] += _sale_credit_amount(sale)
        for it in (sale.get("items") or []):
            if not isinstance(it, dict):
                continue
            q = _fc(it.get("quantity")) if it.get("quantity") is not None else 1.0
            if q <= 0:
                q = 1.0
            up = _sale_item_unit_price(it)
            line_rev = _fc(it.get("total")) if it.get("total") is not None else round(up * q, 2)
            ip = _fc(it.get("purchase_price"))
            if ip > 0:
                cu = ip
            else:
                prod = prod_map.get(it.get("product_id")) or {}
                cu = _est_cost(prod, up)
            cogs_sum += cu * q
            pid = it.get("product_id") or ""
            prod = prod_map.get(pid) or {}
            fam_id = prod.get("family_id") or ""
            fam_label = (fam_map.get(fam_id) if fam_id else "") or prod.get("family_name") or it.get("family_name") or "أخرى"
            fg = fam_groups.setdefault(str(fam_label), {"family": str(fam_label), "qty": 0.0, "total": 0.0})
            fg["qty"] += q
            fg["total"] += line_rev
            pname = it.get("product_name") or prod.get("name_ar") or prod.get("name") or "—"
            tk = str(pid or pname)
            tp = top_map.setdefault(tk, {"product_id": pid, "name": pname, "qty": 0.0, "total": 0.0})
            tp["qty"] += q
            tp["total"] += line_rev
    payment_methods = sorted(
        [{**g, "total": round(g["total"], 2), "paid": round(g["paid"], 2), "remaining": round(g["remaining"], 2)}
         for g in pm_groups.values()],
        key=lambda x: -x["total"],
    )
    by_family = sorted(
        [{**g, "qty": round(g["qty"], 2), "total": round(g["total"], 2)} for g in fam_groups.values()],
        key=lambda x: -x["total"],
    )
    top_products = sorted(
        [{**g, "qty": round(g["qty"], 2), "total": round(g["total"], 2)} for g in top_map.values()],
        key=lambda x: -x["total"],
    )[:10]
    cogs = round(cogs_sum, 2)

    dzd_exp = [e for e in (exp_rows or []) if (e.get("currency") or "DZD") == "DZD"
               and e.get("status") not in ("cancelled", "deleted")]
    non_tpl_exp = [e for e in dzd_exp if not e.get("recurring")]
    worker_cash_exp = round(sum(_fc(e.get("amount")) for e in non_tpl_exp if _sess_is_worker_cash_cat(e.get("category"))), 2)
    op_exp = round(sum(_fc(e.get("amount")) for e in non_tpl_exp
                       if not _sess_is_worker_cash_cat(e.get("category"))), 2)
    expenses_total = round(worker_cash_exp + op_exp, 2)
    pur_ok = [x for x in (pur_rows or [])
              if x.get("status") != "cancelled" and x.get("financial_status") != "inactive"]
    pur_total = round(sum(_fc(x.get("total")) for x in pur_ok), 2)
    pur_paid = round(sum(_fc(x.get("paid_amount")) for x in pur_ok), 2)

    # Cash drawer ledger bridge (cash_txs already filtered to cash box & window & non-reset/non-close)
    net_cash = 0.0
    cash_sales_in_net = 0.0
    sale_refunds_out = 0.0
    cash_exp_out = 0.0
    cash_pur_net_out = 0.0
    debt_net_in = 0.0
    for t in (cash_txs or []):
        amt = _fc(t.get("amount"))
        tt = t.get("type")
        sgn = 1.0 if tt == "income" else (-1.0 if tt == "expense" else 0.0)
        if sgn == 0.0:
            continue
        net_cash += sgn * amt
        rt = str(t.get("reference_type") or "other")
        if rt in ("sale", "sale_payment") and sgn > 0:
            cash_sales_in_net += sgn * amt
        elif rt in ("sale_delete", "sale_return", "sale_refund"):
            sale_refunds_out += (-sgn * amt)
        elif rt == "expense":
            cash_exp_out += (-sgn * amt)
        elif rt in ("purchase", "purchase_reversal"):
            cash_pur_net_out += (-sgn * amt)
        elif rt == "debt_payment":
            debt_net_in += sgn * amt
    net_cash = round(net_cash, 2)
    cash_sales_in_net = round(cash_sales_in_net, 2)
    sale_refunds_out = round(sale_refunds_out, 2)
    cash_exp_out = round(cash_exp_out, 2)
    cash_pur_net_out = round(cash_pur_net_out, 2)
    debt_net_in = round(debt_net_in, 2)
    # Residual category (transfers/adjustments/incomes on non-standard refs) — exact bridge sum
    other_net = round(net_cash - (cash_sales_in_net - sale_refunds_out - cash_exp_out - cash_pur_net_out + debt_net_in), 2)

    opening_cash = round(_fc(doc.get("opening_cash")), 2)
    expected_cash = round(opening_cash + net_cash, 2)
    closing_cash = round(_fc(doc.get("closing_cash")), 2) if doc.get("closing_cash") is not None else None
    difference = round(closing_cash - expected_cash, 2) if (status == "closed" and closing_cash is not None) else None
    uncounted_close = bool(status == "closed" and (closing_cash is None or abs(closing_cash) < 1e-9) and expected_cash > 1.0)
    counted_difference = 0.0 if (uncounted_close or difference is None) else difference

    return {
        "status": status,
        "duration_minutes": duration_min,
        "opening_cash": opening_cash,
        "closing_cash": closing_cash,
        "cash_transferred_to_safe": round(_fc(doc.get("cash_transferred_to_safe")), 2) if doc.get("cash_transferred_to_safe") else 0.0,
        "expected_cash": expected_cash,
        "difference": difference,
        "uncounted_close": uncounted_close,
        "counted_difference": round(counted_difference, 2),
        "net_cash_movement": net_cash,
        "bridge": {
            "opening_cash": opening_cash,
            "cash_sales_in": cash_sales_in_net,
            "sale_refunds_out": sale_refunds_out,
            "cash_expenses_out": cash_exp_out,
            "cash_purchases_net_out": cash_pur_net_out,
            "debt_collections_net_in": debt_net_in,
            "other_net": other_net,
            "net_cash_movement": net_cash,
            "expected_cash": expected_cash,
        },
        "total_sales": total_sales,
        "sales_count": len(active),
        "paid_total": paid_total,
        "credit_total": credit_total,
        "cancelled_count": len(inactive),
        "cancelled_total": inactive_total,
        "cash_collected_on_sales": round(sum(g["paid"] for g in pm_groups.values() if g["key"] == "cash"), 2),
        "payment_methods": payment_methods,
        "by_family": by_family,
        "top_products": top_products,
        "expenses_total": expenses_total,
        "operating_expenses": op_exp,
        "worker_cash_expenses": worker_cash_exp,
        "expenses_count": len(non_tpl_exp),
        "purchases_total": pur_total,
        "purchases_paid": pur_paid,
        "purchases_count": len(pur_ok),
        "cogs": cogs,
        "gross_profit": round(total_sales - cogs, 2),
        "operating_profit": round(total_sales - cogs - op_exp, 2),
    }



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
        cash_expenses: Optional[float] = 0
        cash_purchases: Optional[float] = 0
        # p672: live-reconciled extras (default None so old consumers unaffected)
        expected_cash: Optional[float] = None
        uncounted_close: Optional[bool] = None
        live_total_sales: Optional[float] = None
        live_cash_sales: Optional[float] = None
        live_sales_count: Optional[int] = None

    def _fix_session_fields(s, fallback_user_id="", fallback_name="") -> dict:
        if "user_id" not in s:
            s["user_id"] = fallback_user_id
        if "user_name" not in s:
            s["user_name"] = s.get("created_by", fallback_name)
        # p672: legacy sessions stored null / None in numeric & string fields which
        # crashed DailySessionResponse validation (500 on GET /daily-sessions).
        for k in ("opening_cash", "total_sales", "cash_sales", "credit_sales", "total_profit",
                  "debt_collections", "debt_payouts", "cash_expenses", "cash_purchases"):
            if s.get(k) is None:
                s[k] = 0.0
            else:
                s[k] = _fc(s[k])
        if s.get("closing_cash") is not None:
            s["closing_cash"] = _fc(s["closing_cash"])
        if s.get("sales_count") is None:
            s["sales_count"] = 0
        s["sales_count"] = int(s.get("sales_count") or 0)
        for k in ("code", "notes", "created_by", "user_name", "opened_at"):
            if s.get(k) is None:
                s[k] = ""
        return s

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

    async def _load_session_context(docs):
        """Batch-fetch candidate rows once for a set of session docs, then compute
        each session's exact report via Python window filtering."""
        docs = list(docs or [])
        if not docs:
            return [], {}, {}
        now_dt = datetime.now(timezone.utc)
        starts, ends = [], []
        for d in docs:
            od = _sess_parse_dt(d.get("opened_at")) or now_dt
            cd = _sess_parse_dt(d.get("closed_at")) if d.get("status") == "closed" else None
            ed = cd if (cd and cd >= od) else now_dt
            starts.append(od)
            ends.append(ed)
        w0 = min(starts) - timedelta(days=1)
        w1 = max(ends) + timedelta(days=1)
        min_key = w0.astimezone(timezone.utc).strftime("%Y-%m-%d")
        max_key = w1.astimezone(timezone.utc).strftime("%Y-%m-%d")

        def _in_win(v, od, ed):
            return _sess_in_window(v, od, ed)

        raw_sales, raw_exp, raw_pur, raw_txs, prod_ids, fam_ids = [], [], [], [], set(), set()
        async for r in db.sales.find(_wide_dt_q("created_at", w0, w1), {"_id": 0}):
            raw_sales.append(r)
        for r in raw_sales:
            for it in (r.get("items") or []):
                if isinstance(it, dict) and it.get("product_id"):
                    prod_ids.add(it["product_id"])
        exp_or = [_wide_dt_q("created_at", w0, w1), {"date": {"$gte": min_key, "$lte": max_key}}]
        # flatten $or wrappers into one list
        exp_clauses = []
        for clause in exp_or:
            if "$or" in clause:
                exp_clauses.extend(clause["$or"])
            else:
                exp_clauses.append(clause)
        async for r in db.expenses.find({"$or": exp_clauses}, {"_id": 0}):
            raw_exp.append(r)
        async for r in db.purchases.find({"$or": exp_clauses + [{"session_id": {"$in": [d.get("id") for d in docs if d.get("id")]}}]}, {"_id": 0}):
            raw_pur.append(r)
        tx_q = {"cash_box_id": {"$in": ["cash", "", None]}, "reference_type": {"$nin": list(_SESS_CASH_REF_EXCLUDE)}}
        # cash_box_id may be absent -> include missing via $or
        tx_q = {"reference_type": {"$nin": list(_SESS_CASH_REF_EXCLUDE)},
                "$and": [{"$or": [{"cash_box_id": "cash"}, {"cash_box_id": ""}, {"cash_box_id": None}, {"cash_box_id": {"$exists": False}}]}]}
        tx_wide = _wide_dt_q("created_at", w0, w1)
        async for r in db.transactions.find({"$and": [tx_q, tx_wide]}, {"_id": 0}):
            raw_txs.append(r)
        prod_map = {}
        if prod_ids:
            for p in await db.products.find({"id": {"$in": list(prod_ids)}}, {"_id": 0, "id": 1, "purchase_price": 1, "retail_price": 1, "estimated_margin_pct": 1, "family_id": 1, "family_name": 1, "name": 1, "name_ar": 1}).to_list(10000):
                prod_map[p["id"]] = p
        fam_map = {}
        for f in await db.product_families.find({}, {"_id": 0, "id": 1, "name_ar": 1, "name": 1, "name_en": 1}).to_list(1000):
            if f.get("id"):
                fam_map[f["id"]] = f.get("name_ar") or f.get("name") or f.get("name_en") or ""
        out = {}
        for d in docs:
            sid = d.get("id")
            od = _sess_parse_dt(d.get("opened_at")) or now_dt
            cd = _sess_parse_dt(d.get("closed_at")) if d.get("status") == "closed" else None
            ed = cd if (cd and cd >= od) else now_dt
            uid = d.get("user_id")
            uname = d.get("user_name") or d.get("created_by") or ""
            s_all = [x for x in raw_sales if _in_win(x.get("created_at"), od, ed) and _sess_sale_owner(x, uid, uname)]
            s_all.sort(key=lambda x: str(x.get("created_at") or ""))
            ex = [e for e in raw_exp if e.get("status") not in ("cancelled", "deleted")
                  and (_sess_in_window(e.get("created_at"), od, ed) or _sess_date_or_dt_in_window(e.get("date"), od, ed) or (sid and e.get("session_id") == sid))
                  and _sess_row_owner(e, uid, uname, sid)]
            # Remove items belonging to a DIFFERENT explicit session_id when only date matched
            ex = [e for e in ex if not (e.get("session_id") and sid and e.get("session_id") != sid)]
            pur = [x for x in raw_pur if (_sess_in_window(x.get("created_at"), od, ed) or (sid and x.get("session_id") == sid))
                   and _sess_row_owner(x, uid, uname, sid)]
            pur = [x for x in pur if not (x.get("session_id") and sid and x.get("session_id") != sid)]
            txs = [t for t in raw_txs if _in_win(t.get("created_at"), od, ed)]
            summ = _build_session_summary(d, s_all, ex, pur, txs, prod_map, fam_map, now_dt)
            active_sales = [x for x in s_all if x.get("status") not in ("returned", "cancelled")]
            cancelled_sales = [x for x in s_all if x.get("status") in ("returned", "cancelled")]
            out[sid] = {
                "summary": summ, "sales": active_sales, "all_sales": s_all,
                "cancelled_sales": cancelled_sales, "expenses": ex, "purchases": pur,
            }
        return raw_sales, out, {"prod_map": prod_map, "fam_map": fam_map}

    @router.get("")
    async def get_daily_sessions(all_users: bool = False, user: dict = Depends(require_permission("daily_sessions.view"))):
        query = {}
        if not all_users or user.get("role") not in ("admin", "super_admin", "manager"):
            query["user_id"] = user["id"]
        sessions = await db.daily_sessions.find(query, {"_id": 0}).sort("opened_at", -1).to_list(5000)  # p647-011
        for s in sessions:
            _fix_session_fields(s)
        # p672: attach live reconciled expected cash & uncounted-close flag without changing schema fields
        if sessions and len(sessions) <= 500:
            try:
                _, ctx, _ = await _load_session_context(sessions[:500])
                for s in sessions:
                    info = ctx.get(s.get("id"))
                    if info:
                        summ = info["summary"]
                        s["expected_cash"] = summ["expected_cash"]
                        s["uncounted_close"] = summ["uncounted_close"]
                        if s.get("status") == "open":
                            s["live_total_sales"] = summ["total_sales"]
                            s["live_sales_count"] = summ["sales_count"]
                            s["live_cash_sales"] = summ["bridge"]["cash_sales_in"]
            except Exception:
                pass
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
        # p671: non-double-counted operating profit + separate cash-flow summary
        session = await db.daily_sessions.find_one({"user_id": user["id"], "status": "open"}, {"_id": 0})
        if not session:
            return {"session": None}
        opened_at = session["opened_at"]
        start_dt = _sess_parse_dt(opened_at) or (datetime.now(timezone.utc) - timedelta(hours=12))
        now_dt = datetime.now(timezone.utc)
        ws = (start_dt - timedelta(days=1)).isoformat()
        we = (now_dt + timedelta(days=1)).isoformat()
        wdt0, wdt1 = start_dt - timedelta(days=1), now_dt + timedelta(days=1)
        session_user_id = session.get("user_id", user["id"])
        session_user_name = session.get("user_name") or session.get("created_by", "")

        raw_sales = await db.sales.find(
            {"$or": [{"created_at": {"$gte": wdt0, "$lt": wdt1}}, {"created_at": {"$gte": ws, "$lt": we}}]},
            {"_id": 0, "total": 1, "paid_amount": 1, "remaining": 1, "status": 1, "payment_method": 1,
             "created_at": 1, "employee_id": 1, "created_by": 1, "items": 1},
        ).to_list(10000)
        sales = [s for s in raw_sales
                 if _sess_in_window(s.get("created_at"), start_dt, now_dt)
                 and (s.get("employee_id") == session_user_id
                      or (s.get("employee_id") in (None, "") and s.get("created_by") == session_user_name))]

        # COGS: prefer stored item purchase_price snapshot; fall back to product estimate
        pids = {it.get("product_id") for s in sales for it in (s.get("items") or []) if isinstance(it, dict) and it.get("product_id")}
        pmap = {}
        if pids:
            pmap = {p["id"]: p async for p in db.products.find(
                {"id": {"$in": list(pids)}},
                {"_id": 0, "id": 1, "purchase_price": 1, "family_id": 1, "family_name": 1})}
        cogs = 0.0
        fam = {}
        active_for_fam = [s for s in sales if s.get("status") not in ("returned", "cancelled")]
        for sale in active_for_fam:
            for item in (sale.get("items") or []):
                if not isinstance(item, dict):
                    continue
                qty = _fc(item.get("quantity"))
                sell = item.get("unit_price") if item.get("unit_price") is not None else item.get("price", 0)
                pp = item.get("purchase_price")
                unit_cost = pp if isinstance(pp, (int, float)) and not isinstance(pp, bool) and math.isfinite(pp) and pp >= 0 else _est_cost(pmap.get(item.get("product_id")) or {}, sell)
                cogs += unit_cost * qty
                prod = pmap.get(item.get("product_id")) or {}
                key = prod.get("family_id") or prod.get("family_name") or ""
                f = fam.setdefault(key, {"family": prod.get("family_name") or "أخرى",
                                         "family_id": prod.get("family_id") or "", "qty": 0.0, "amount": 0.0})
                f["qty"] += qty
                f["amount"] += (_fc(item.get("total")) if item.get("total") is not None else _fc(sell) * qty)
        fam_ids = [f["family_id"] for f in fam.values() if f["family_id"]]
        fam_docs = (await db.product_families.find(
            {"id": {"$in": fam_ids}}, {"_id": 0, "id": 1, "name": 1, "name_ar": 1}).to_list(500)) if fam_ids else []
        fam_ar = {d["id"]: (d.get("name_ar") or d.get("name") or "") for d in fam_docs}
        families = sorted(
            ({"family": f["family"], "family_ar": fam_ar.get(f["family_id"]) or f["family"],
              "qty": round(f["qty"], 2), "amount": round(f["amount"], 2)} for f in fam.values()),
            key=lambda x: -x["amount"])

        raw_exp = await db.expenses.find(
            {"$or": [{"date": {"$gte": wdt0, "$lt": wdt1}}, {"date": {"$gte": ws, "$lt": we}}]},
            {"_id": 0, "category": 1, "amount": 1, "currency": 1, "date": 1, "recurring": 1},
        ).to_list(10000)
        exp_docs = [e for e in raw_exp if _sess_date_or_dt_in_window(e.get("date"), start_dt, now_dt)]

        raw_pur = await db.purchases.find(
            {"$or": [{"created_at": {"$gte": wdt0, "$lt": wdt1}}, {"created_at": {"$gte": ws, "$lt": we}}]},
            {"_id": 0, "paid_amount": 1, "status": 1, "created_at": 1},
        ).to_list(5000)
        pur_docs = [p for p in raw_pur if _sess_in_window(p.get("created_at"), start_dt, now_dt)]

        from zoneinfo import ZoneInfo
        dz = ZoneInfo("Africa/Algiers")
        od = start_dt.astimezone(dz).date()
        td = now_dt.astimezone(dz).date()
        days = []
        dcur = od
        while dcur <= td and len(days) < 62:
            days.append(dcur.isoformat())
            dcur += timedelta(days=1)
        from utils.payroll_mode import payroll_mode as _payroll_mode, monthly_daily_wages as _mdw
        _pm_doc = await db.restaurant_settings.find_one(
            {"_id": "order_settings"}, {"_id": 0, "payroll_mode": 1}) or {}
        if _payroll_mode(_pm_doc) == "monthly":
            import calendar as _cal
            _emps = await db.employees.find(
                {"active": {"$ne": False}}, {"_id": 0, "id": 1, "name": 1, "salary": 1}).to_list(500)
            wages_workers, wages = _mdw(_emps, _cal.monthrange(td.year, td.month)[1], len(days))
        else:
            att = await db.worker_attendance.find(
                {"date": {"$in": days}, "present": True}, {"_id": 0, "worker_id": 1, "date": 1}).to_list(2000)
            w_days = {}
            for a in att:
                wid = a.get("worker_id")
                if wid and isinstance(a.get("date"), str):
                    w_days.setdefault(wid, set()).add(a["date"][:10])  # dedup same-day attendance
            w_docs = (await db.workers.find(
                {"id": {"$in": list(w_days)}, "active": {"$ne": False}},
                {"_id": 0, "id": 1, "name": 1, "daily_wage": 1, "wage_amount": 1, "wage_period": 1}).to_list(1000)) if w_days else []
            wages_workers = []
            for w in w_docs:
                rate = _sess_worker_daily_rate(w)
                dn_ = len(w_days.get(w["id"], set()))
                wages_workers.append({"worker_id": w["id"], "name": w.get("name") or "",
                                      "daily_wage": rate, "days": dn_, "amount": round(rate * dn_, 2)})
            wages = round(sum(w["amount"] for w in wages_workers), 2)

        totals, _, dzd_exp = _sess_compute_totals(sales, exp_docs, pur_docs, wages, wages_workers, cogs)
        by_cat = {}
        for e in dzd_exp:
            if e.get("recurring") or _sess_is_worker_cash_cat(e.get("category")):
                continue
            c = str(e.get("category") or "أخرى").strip() or "أخرى"
            by_cat[c] = round(by_cat.get(c, 0.0) + _fc(e.get("amount")), 2)
        totals["expenses_by_category"] = [{"category": k, "amount": v}
                                          for k, v in sorted(by_cat.items(), key=lambda kv: -kv[1])]
        totals["families"] = families
        # p672: المتوقع الفعلي في الصندوق حسب دفتر حركات الصندوق النقدية في نافذة الحصة
        _od_exp = _sess_parse_dt(opened_at) or datetime.now(timezone.utc)
        _cash_txs = await db.transactions.find(
            {"reference_type": {"$nin": list(_SESS_CASH_REF_EXCLUDE)},
             "$and": [{"$or": [{"cash_box_id": "cash"}, {"cash_box_id": ""}, {"cash_box_id": None}, {"cash_box_id": {"$exists": False}}]}]},
            {"_id": 0, "type": 1, "amount": 1, "created_at": 1}).to_list(20000)
        _net_c = sum((_fc(t.get("amount")) if t.get("type") == "income" else -_fc(t.get("amount")) if t.get("type") == "expense" else 0.0)
                     for t in _cash_txs if _sess_in_window(t.get("created_at"), _od_exp, datetime.now(timezone.utc)))
        _exp_cash = round(_fc(session.get("opening_cash")) + _net_c, 2)
        totals["expected_cash"] = _exp_cash
        totals["session"] = {"id": session.get("id"), "code": session.get("code") or "",
                             "opened_at": opened_at, "opening_cash": _fc(session.get("opening_cash")),
                             "expected_cash": _exp_cash}
        return totals

    @router.get("/summary")
    async def get_sessions_summary(
        days: int = Query(7, ge=1, le=366),
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        admin: dict = Depends(require_permission("daily_sessions.edit")),
    ):
        """p672: exact local-date range presets/custom + live reconciled numbers per session,
        separating uncounted closes (closing_cash=0) from real drawer discrepancies."""
        from zoneinfo import ZoneInfo as _ZI
        dz = _ZI("Africa/Algiers")
        now_dt = datetime.now(timezone.utc)
        if start_date or end_date:
            try:
                sd = datetime.fromisoformat(str(start_date)).date() if start_date else now_dt.astimezone(dz).date()
                ed = datetime.fromisoformat(str(end_date)).date() if end_date else now_dt.astimezone(dz).date()
            except (TypeError, ValueError):
                raise HTTPException(status_code=422, detail="صيغة التاريخ غير صالحة — YYYY-MM-DD")
            if sd > ed or (ed - sd).days > 366:
                raise HTTPException(status_code=422, detail="نطاق التاريخ غير صالح")
            range_start = datetime(sd.year, sd.month, sd.day, tzinfo=dz).astimezone(timezone.utc)
            range_end_excl = datetime(ed.year, ed.month, ed.day, tzinfo=dz).astimezone(timezone.utc) + timedelta(days=1)
            period_label = f"{sd.isoformat()} → {ed.isoformat()}"
        else:
            range_start = now_dt - timedelta(days=days)
            range_end_excl = now_dt
            period_label = f"آخر {days} يوم"
        wide_s = (range_start - timedelta(days=2)).isoformat()
        wide_e = (range_end_excl + timedelta(days=2)).isoformat()
        cand = await db.daily_sessions.find(
            {"$or": [{"opened_at": {"$gte": wide_s, "$lte": wide_e}}, {"closed_at": {"$gte": wide_s, "$lte": wide_e}}]},
            {"_id": 0}).to_list(5000)
        in_range = []
        for d in cand:
            od = _sess_parse_dt(d.get("opened_at"))
            if not od:
                continue
            cd = _sess_parse_dt(d.get("closed_at")) if d.get("status") == "closed" else None
            ref_end = cd if (cd and cd >= od) else now_dt
            # session overlaps the selected local period
            if od < range_end_excl and ref_end >= range_start:
                in_range.append(d)
        in_range.sort(key=lambda d: str(d.get("opened_at") or ""), reverse=True)
        _, ctx, _ = await _load_session_context(in_range)

        rows = []
        user_stats = {}
        for d in in_range:
            info = ctx.get(d.get("id")) or {}
            summ = info.get("summary") or {}
            uid = str(d.get("user_id") or "unknown")
            uname = d.get("user_name") or d.get("created_by") or "غير معروف"
            is_closed = d.get("status") == "closed"
            row = {
                "id": d.get("id"), "code": d.get("code") or "", "user_id": uid, "user_name": uname,
                "status": d.get("status") or "open", "opened_at": d.get("opened_at"), "closed_at": d.get("closed_at"),
                "opening_cash": summ.get("opening_cash", 0.0), "closing_cash": summ.get("closing_cash"),
                "cash_transferred_to_safe": summ.get("cash_transferred_to_safe", 0.0),
                "duration_minutes": summ.get("duration_minutes", 0),
                "total_sales": summ.get("total_sales", 0.0), "sales_count": summ.get("sales_count", 0),
                "cash_sales": summ.get("bridge", {}).get("cash_sales_in", 0.0),
                "credit_sales": summ.get("credit_total", 0.0),
                "operating_expenses": summ.get("operating_expenses", 0.0),
                "worker_cash_expenses": summ.get("worker_cash_expenses", 0.0),
                "expenses_total": summ.get("expenses_total", 0.0),
                "purchases_paid": summ.get("purchases_paid", 0.0),
                "expected_cash": summ.get("expected_cash", 0.0),
                "difference": summ.get("difference"),
                "uncounted_close": summ.get("uncounted_close", False),
                "counted_difference": summ.get("counted_difference", 0.0),
                "operating_profit": summ.get("operating_profit", 0.0),
            }
            rows.append(row)
            st = user_stats.setdefault(uid, {
                "user_id": uid, "user_name": uname, "sessions_count": 0, "closed_count": 0, "open_count": 0,
                "total_sales": 0.0, "cash_sales": 0.0, "credit_sales": 0.0,
                "total_difference": 0.0, "counted_difference": 0.0, "uncounted_count": 0,
                "expenses_total": 0.0, "purchases_paid": 0.0, "operating_profit": 0.0,
            })
            st["sessions_count"] += 1
            st["total_sales"] += row["total_sales"]
            st["cash_sales"] += row["cash_sales"]
            st["credit_sales"] += row["credit_sales"]
            st["expenses_total"] += row["expenses_total"]
            st["purchases_paid"] += row["purchases_paid"]
            st["operating_profit"] += row["operating_profit"]
            if is_closed:
                st["closed_count"] += 1
                if row["difference"] is not None:
                    st["total_difference"] += row["difference"]
                st["counted_difference"] += row["counted_difference"]
                if row["uncounted_close"]:
                    st["uncounted_count"] += 1
            else:
                st["open_count"] += 1

        closed_rows = [r for r in rows if r["status"] == "closed"]
        open_rows = [r for r in rows if r["status"] != "closed"]
        counted_rows = [r for r in closed_rows if not r["uncounted_close"]]
        by_user = sorted(user_stats.values(), key=lambda x: -x["total_sales"])
        for u in by_user:
            for k in ("total_sales", "cash_sales", "credit_sales", "total_difference",
                      "counted_difference", "expenses_total", "purchases_paid", "operating_profit"):
                u[k] = round(u[k], 2)
        overall = {
            "period_label": period_label,
            "start_date": range_start.astimezone(dz).date().isoformat(),
            "end_date": (range_end_excl.astimezone(dz).date() - timedelta(days=1)).isoformat() if start_date else range_end_excl.astimezone(dz).date().isoformat(),
            "total_sessions": len(rows),
            "closed_count": len(closed_rows), "open_count": len(open_rows),
            "counted_closed_count": len(counted_rows),
            "uncounted_count": len(closed_rows) - len(counted_rows),
            "total_sales": round(sum(r["total_sales"] for r in rows), 2),
            "closed_sales": round(sum(r["total_sales"] for r in closed_rows), 2),
            "open_sales": round(sum(r["total_sales"] for r in open_rows), 2),
            "total_cash_sales": round(sum(r["cash_sales"] for r in closed_rows), 2),
            "total_credit_sales": round(sum(r["credit_sales"] for r in closed_rows), 2),
            "total_expenses": round(sum(r["expenses_total"] for r in closed_rows), 2),
            "total_operating_expenses": round(sum(r["operating_expenses"] for r in closed_rows), 2),
            "total_worker_cash_expenses": round(sum(r["worker_cash_expenses"] for r in closed_rows), 2),
            "total_purchases_paid": round(sum(r["purchases_paid"] for r in closed_rows), 2),
            "total_operating_profit": round(sum(r["operating_profit"] for r in closed_rows), 2),
            # legacy key kept = sum of raw closed differences; new counted_difference excludes uncounted 0 closes
            "total_difference": round(sum((r["difference"] or 0.0) for r in closed_rows), 2),
            "counted_difference": round(sum(r["counted_difference"] for r in closed_rows), 2),
        }
        return {"period_days": days, "period_label": period_label, "overall": overall, "by_user": by_user, "sessions": rows}

    @router.get("/{session_id}/full")
    async def get_full_session(session_id: str, user: dict = Depends(require_permission("daily_sessions.view"))):
        """كل حقول الحصة + تقرير الحصة الموحّد (مفواتير + مصاريف + مشتريات + حركة الصندوق الفعلية)."""
        doc = await db.daily_sessions.find_one({"id": session_id}, {"_id": 0})
        if not doc:
            raise HTTPException(status_code=404, detail="الحصة غير موجودة")
        if user.get("role") not in ("admin", "super_admin", "manager") and doc.get("user_id") != user.get("id"):
            raise HTTPException(status_code=403, detail="غير مصرح بعرض هذه الحصة")
        _, ctx, _ = await _load_session_context([doc])
        info = (ctx or {}).get(session_id) or {}
        summ = info.get("summary") or _build_session_summary(doc, [], [], [], [])
        expected = summ["expected_cash"]
        return {
            "session": doc,
            "sales": info.get("sales", []),
            "all_sales": info.get("all_sales", []),
            "cancelled_sales": info.get("cancelled_sales", []),
            "expenses": info.get("expenses", []),
            "purchases": info.get("purchases", []),
            "summary": summ,
            "computed": {
                "expected_cash": expected,
                "difference": summ.get("difference"),
                "related_sales_count": summ.get("sales_count", 0),
                "related_sales_total": summ.get("total_sales", 0.0),
                "related_paid_total": summ.get("paid_total", 0.0),
                "summary": summ,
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
            # p672: نفس نافذة الغلق ومصدر الحقيقة (دفتر الصندوق الفعلي) — Python datetime
            # matching يتقبّل Z و +00:00 و BSON datetime ويستبعد الملغاة والمرتجعة معاً.
            _, ctx_close, _ = await _load_session_context([session])
            c_info = (ctx_close or {}).get(session_id) or {}
            summ = c_info.get("summary") or _build_session_summary(session, [], [], [], [])
            br = summ.get("bridge") or {}
            total_sales = summ["total_sales"]
            cash_sales = br.get("cash_sales_in", 0.0)
            credit_sales = summ["credit_total"]
            total_profit = summ["gross_profit"]
            debt_collections = 0.0
            debt_payouts = 0.0
            # debt net bridge: extract collections & payouts separately for stored fields
            _od = _sess_parse_dt(session.get("opened_at")) or datetime.now(timezone.utc)
            _cd = _parse_iso(closing_data.closed_at, "closed_at").astimezone(timezone.utc)
            if _cd.tzinfo is None:
                _cd = _cd.replace(tzinfo=timezone.utc)
            async for _t in db.transactions.find({"reference_type": "debt_payment"}, {"_id": 0, "type": 1, "amount": 1, "created_at": 1}):
                if _sess_in_window(_t.get("created_at"), _od, _cd):
                    if _t.get("type") == "income":
                        debt_collections += _fc(_t.get("amount"))
                    elif _t.get("type") == "expense":
                        debt_payouts += _fc(_t.get("amount"))
            debt_collections = round(debt_collections, 2)
            debt_payouts = round(debt_payouts, 2)
            expected_cash_close = round(summ["expected_cash"], 2)
            closing_cash_num = round(float(closing_data.closing_cash), 2)

            update_data = {
                "closing_cash": closing_data.closing_cash, "closed_at": closing_data.closed_at,
                "notes": closing_data.notes or "", "status": "closed",
                "total_sales": total_sales, "cash_sales": cash_sales,
                "credit_sales": credit_sales, "sales_count": summ["sales_count"], "total_profit": total_profit,
                "debt_collections": debt_collections, "debt_payouts": debt_payouts,
                "cash_expenses": br.get("cash_expenses_out", 0.0),
                "cash_purchases": br.get("cash_purchases_net_out", 0.0),
                "expected_cash": expected_cash_close,  # p672: reconciled drawer expectation at close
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
            expected_cash = expected_cash_close  # p672: reconciled ledger-based expected cash
            difference = closing_cash_num - expected_cash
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
