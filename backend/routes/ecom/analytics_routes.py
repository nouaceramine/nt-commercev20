"""E-Commerce Analytics + AI Lead Categorization (iter 18.3 — P5)

Routes:
  GET  /api/ecom/analytics/revenue       — revenue per channel, time series
  GET  /api/ecom/analytics/funnel        — leads → orders → shipped → delivered conversion
  GET  /api/ecom/analytics/top-products  — best-selling items across all channels
  POST /api/ecom/leads/{lead_id}/ai-categorize  — LLM tags lead intent + score

The LLM call uses the Emergent LLM key (Gemini/OpenAI/Claude). Per-lead result
is persisted on the doc so re-clicking is free.
"""
import logging
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query

from config.database import db
from utils.auth import require_tenant

from utils.permissions import create_cashier_block
from utils.money import FINITE_BAND, finite_or_zero, sanitize_finite_tree  # p643


# p528: UI shows AccessDenied to cashier for every ecom-hub page — the
# backing tenant APIs must enforce the same boundary (defense in depth).
block_cashier = create_cashier_block(require_tenant)
from .constants import require_ecom_feature

logger = logging.getLogger(__name__)
router = APIRouter(tags=["E-Commerce Analytics"])


def _mnum(v) -> float:
    """p643: poison money read — text/NaN/±Inf read 0; jumbo finite clamps
    to the 1e12 ceiling (P642-001/P639-_mnum parity)."""
    f = finite_or_zero(v)
    return max(-1e12, min(1e12, f))


def _qty(v) -> float:
    """p643: quantity read with the legacy falsy->1 default (float(x or 1)
    parity) — poison reads 0 then defaults to 1."""
    return _mnum(v) or 1.0


@router.get("/ecom/analytics/revenue")
async def revenue_by_channel(
    days: int = Query(30, ge=1, le=365),
    user: dict = Depends(block_cashier),
):
    """Aggregate revenue and order count per channel + day for the last N days."""
    await require_ecom_feature(user)
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    pipeline = [
        {"$match": {"created_at": {"$gte": since}, "status": {"$nin": ["cancelled", "refunded"]},
                    "total": dict(FINITE_BAND)}},  # p643: one NaN total NaN'd the whole $sum
        {"$group": {
            "_id": {
                "channel": "$channel",
                "day": {"$substr": ["$created_at", 0, 10]},  # YYYY-MM-DD
            },
            "revenue": {"$sum": "$total"},
            "count": {"$sum": 1},
        }},
        {"$sort": {"_id.day": 1}},
    ]
    rows = await db.ecom_orders.aggregate(pipeline).to_list(5000)

    # Pivot into time series per channel
    series: dict = {}
    days_set: set = set()
    for r in rows:
        _rid = r.get("_id") or {}  # p528: legacy orders may lack channel/day
        ch = _rid.get("channel") or "unknown"
        day = _rid.get("day") or ""
        days_set.add(day)
        series.setdefault(ch, {})[day] = {"revenue": round(r["revenue"], 2), "count": r["count"]}

    sorted_days = sorted(days_set)
    # Channel totals
    channels = []
    for ch, by_day in series.items():
        total_rev = sum(d["revenue"] for d in by_day.values())
        total_cnt = sum(d["count"] for d in by_day.values())
        channels.append({
            "channel": ch,
            "total_revenue": round(total_rev, 2),
            "total_orders": total_cnt,
            "avg_order_value": round(total_rev / total_cnt, 2) if total_cnt else 0,
        })
    channels.sort(key=lambda x: x["total_revenue"], reverse=True)

    # p643: banded jumbo pairs saturate $sum to +inf (P593-005) — sanitize
    return sanitize_finite_tree({
        "since": since,
        "days": days,
        "labels": sorted_days,
        "series": series,           # {channel: {day: {revenue,count}}}
        "channels": channels,        # sorted by revenue
        "grand_total_revenue": round(sum(c["total_revenue"] for c in channels), 2),
        "grand_total_orders": sum(c["total_orders"] for c in channels),
    })


@router.get("/ecom/analytics/funnel")
async def conversion_funnel(
    days: int = Query(30, ge=1, le=365),
    user: dict = Depends(block_cashier),
):
    """Lead → Order → Shipped → Delivered conversion funnel for the period."""
    await require_ecom_feature(user)
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    leads = await db.ecom_leads.count_documents({"created_at": {"$gte": since}})
    converted_leads = await db.ecom_leads.count_documents({
        "created_at": {"$gte": since},
        "converted_order_id": {"$nin": [None, ""]},
    })
    orders_total = await db.ecom_orders.count_documents({"created_at": {"$gte": since}})
    confirmed = await db.ecom_orders.count_documents({
        "created_at": {"$gte": since},
        "status": {"$in": ["confirmed", "packed", "shipped", "delivered"]},
    })
    shipped = await db.ecom_orders.count_documents({
        "created_at": {"$gte": since},
        "status": {"$in": ["shipped", "delivered"]},
    })
    delivered = await db.ecom_orders.count_documents({
        "created_at": {"$gte": since},
        "status": "delivered",
    })
    cancelled = await db.ecom_orders.count_documents({
        "created_at": {"$gte": since},
        "status": {"$in": ["cancelled", "refunded"]},
    })

    def pct(num, denom):
        return round((num / denom) * 100, 1) if denom else 0

    return {
        "since": since,
        "stages": [
            {"key": "leads",     "label_ar": "عملاء محتملون", "count": leads,     "pct": 100.0},
            {"key": "orders",    "label_ar": "طلبات",          "count": orders_total, "pct": pct(orders_total, leads) if leads else 100.0},
            {"key": "confirmed", "label_ar": "مؤكَّدة",         "count": confirmed, "pct": pct(confirmed, orders_total)},
            {"key": "shipped",   "label_ar": "في الشحن أو وصلت", "count": shipped, "pct": pct(shipped, orders_total)},
            {"key": "delivered", "label_ar": "مُسلَّمة",         "count": delivered, "pct": pct(delivered, orders_total)},
        ],
        "extras": {
            "leads_converted_to_orders": converted_leads,
            "lead_to_order_pct": pct(converted_leads, leads),
            "cancelled_or_refunded": cancelled,
            "cancel_pct": pct(cancelled, orders_total),
        },
    }


@router.get("/ecom/analytics/top-products")
async def top_products(
    days: int = Query(30, ge=1, le=365),
    limit: int = Query(10, ge=1, le=100),
    user: dict = Depends(block_cashier),
):
    """Top selling items by revenue across all channels."""
    await require_ecom_feature(user)
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    pipeline = [
        {"$match": {"created_at": {"$gte": since}, "status": {"$nin": ["cancelled", "refunded"]}}},
        {"$unwind": "$items"},
        {"$match": {"items.qty": dict(FINITE_BAND),  # p643: NaN qty NaN'd
                    "items.total": dict(FINITE_BAND)}},  # the product's $sum
        {"$group": {
            "_id": "$items.name",
            "qty": {"$sum": "$items.qty"},
            "revenue": {"$sum": "$items.total"},
            "orders": {"$sum": 1},
            "skus": {"$addToSet": "$items.sku"},
        }},
        {"$sort": {"revenue": -1}},
        {"$limit": limit},
    ]
    rows = await db.ecom_orders.aggregate(pipeline).to_list(limit)
    return {
        "since": since,
        "items": [
            {
                "name": r["_id"] or "—",
                "qty": int(finite_or_zero(r["qty"])),  # p643: int(NaN) raised
                "revenue": round(finite_or_zero(r["revenue"]), 2),
                "orders": int(r["orders"]),
                "skus": [s for s in r["skus"] if s],
            } for r in rows
        ],
    }


# ─── AI Lead Categorization ─────────────────────────────────────────────────
_LEAD_CATEGORIES = ["interested", "price_inquiry", "support", "complaint", "spam", "other"]

_LEAD_SYS_PROMPT = (
    "أنت محلّل عملاء محتملين لمتجر إلكتروني في الجزائر. ستحصل على رسالة من عميل. "
    "أعد JSON صالحاً فقط بالشكل: "
    '{"category": "<one of: interested|price_inquiry|support|complaint|spam|other>", '
    '"score": <0-100 likelihood to convert>, '
    '"reason_ar": "<شرح قصير بالعربية>"}'
)


@router.get("/ecom/analytics/profitability")
async def ecom_profitability(days: int = 30, user: dict = Depends(block_cashier)):
    """p71: true COD profitability — funnel rates + realized profit − return losses − ad spend.

    Answers the merchant's real question: after funded ads, confirmation,
    packaging, shipping, deliveries and refused parcels with return fees —
    how much did we actually earn?
    """
    await require_ecom_feature(user)
    from datetime import datetime, timezone, timedelta
    days = max(1, min(int(days or 30), 365))
    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).isoformat()
    since_day = since[:10]

    orders = await db.ecom_orders.find({"created_at": {"$gte": since}}, {"_id": 0}).to_list(10000)
    fins = await db.ecom_order_financials.find({}, {"_id": 0}).to_list(10000)
    fin_by_id = {f.get("id"): f for f in fins}

    counts = {}
    for o in orders:
        counts[o.get("status", "new")] = counts.get(o.get("status", "new"), 0) + 1
    total_orders = len(orders)
    confirmed_plus = sum(counts.get(s, 0) for s in ("confirmed", "packed", "shipped", "delivered", "refunded"))
    delivered = counts.get("delivered", 0)
    refunded = counts.get("refunded", 0)
    outcome = delivered + refunded  # orders that reached a final shipping outcome

    realized_profit = losses = return_fees = 0.0
    delivered_revenue = delivered_cogs = packaging_total = shipping_total = 0.0
    for o in orders:
        f = fin_by_id.get(o.get("id"))
        if not f:
            continue
        st = f.get("status")
        if st == "realized":
            realized_profit += _mnum(f.get("realized_profit"))  # p643
            delivered_revenue += _mnum(f.get("revenue"))
            delivered_cogs += _mnum(f.get("cogs"))
            shipping_total += _mnum(f.get("shipping_fee"))
            packaging_total += _mnum(f.get("packaging_cost"))
        elif st == "returned":
            losses += _mnum(f.get("losses"))  # p643
            return_fees += _mnum(f.get("return_fee"))
            packaging_total += _mnum(f.get("packaging_cost"))

    # Funded-ads spend: recorded as expenses under the ads category (p71)
    AD_CATS = ["إعلانات ممولة", "إعلانات", "ads", "Ads", "ADs", "Publicité", "publicité"]
    ad_rows = await db.expenses.find(
        {"category": {"$in": AD_CATS},
         "$or": [{"date": {"$gte": since_day}}, {"created_at": {"$gte": since}}]},
        {"_id": 0, "amount": 1},
    ).to_list(5000)
    ad_spend = round(sum(_mnum(e.get("amount")) for e in ad_rows), 2)  # p643

    realized_profit = round(realized_profit, 2)
    losses = round(losses, 2)
    net_profit = round(realized_profit - losses - ad_spend, 2)

    def pct(a, b):
        return round((a / b) * 100, 1) if b else 0.0

    # p78: per-UTM-source breakdown (which campaign actually delivers?)
    sources: dict = {}
    for o in orders:
        key = (o.get("utm") or {}).get("utm_source") or o.get("utm_source") or "direct"
        s = sources.setdefault(key, {"source": key, "orders": 0, "delivered": 0,
                                     "refunded": 0, "revenue": 0.0, "profit": 0.0})
        s["orders"] += 1
        st = o.get("status")
        if st == "delivered":
            s["delivered"] += 1
            s["revenue"] = round(s["revenue"] + _mnum(o.get("total")), 2)  # p643
            f = fin_by_id.get(o.get("id"))
            if f and f.get("status") == "realized":
                s["profit"] = round(s["profit"] + _mnum(f.get("realized_profit")), 2)
        elif st == "refunded":
            s["refunded"] += 1
    utm_sources = sorted(sources.values(), key=lambda r: -r["revenue"])

    return sanitize_finite_tree({  # p643
        "days": days,
        "utm_sources": utm_sources,
        "total_orders": total_orders,
        "counts": counts,
        "confirmation_rate": pct(confirmed_plus, total_orders),
        "delivery_rate": pct(delivered, outcome),
        "return_rate": pct(refunded, outcome),
        "delivered_revenue": round(delivered_revenue, 2),
        "delivered_cogs": round(delivered_cogs, 2),
        "shipping_fees": round(shipping_total, 2),
        "packaging_costs": round(packaging_total, 2),
        "realized_profit": realized_profit,
        "return_losses": losses,
        "return_fees": round(return_fees, 2),
        "ad_spend": ad_spend,
        "net_profit": net_profit,
        "ad_cost_per_delivered": round(ad_spend / delivered, 2) if delivered else 0.0,
        "true_roas": round(delivered_revenue / ad_spend, 2) if ad_spend > 0 else None,
        "roi_on_ads": round((net_profit / ad_spend) * 100, 1) if ad_spend > 0 else None,
    })  # p643


@router.get("/ecom/analytics/wilaya-risk")
async def wilaya_risk(days: int = 90, user: dict = Depends(block_cashier)):
    """p92: return-rate risk per wilaya — know where parcels come back before you ship."""
    await require_ecom_feature(user)
    from datetime import datetime, timezone, timedelta
    days = max(7, min(int(days or 90), 365))
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    orders = await db.ecom_orders.find(
        {"created_at": {"$gte": since}},
        {"_id": 0, "status": 1, "customer": 1},
    ).to_list(20000)
    agg: dict = {}
    for o in orders:
        w = ((o.get("customer") or {}).get("wilaya") or "").strip() or "غير محددة"
        a = agg.setdefault(w, {"wilaya": w, "orders": 0, "delivered": 0, "refunded": 0})
        a["orders"] += 1
        if o.get("status") == "delivered":
            a["delivered"] += 1
        elif o.get("status") == "refunded":
            a["refunded"] += 1
    rows = []
    for a in agg.values():
        outcome = a["delivered"] + a["refunded"]
        rate = round((a["refunded"] / outcome) * 100, 1) if outcome else 0.0
        a["outcome"] = outcome
        a["return_rate"] = rate
        if outcome < 3:
            a["risk"] = "insufficient"
        elif rate >= 40:
            a["risk"] = "high"
        elif rate >= 20:
            a["risk"] = "medium"
        else:
            a["risk"] = "low"
        rows.append(a)
    rows.sort(key=lambda r: (-r["return_rate"], -r["orders"]))
    return {"days": days, "wilayas": rows}


@router.post("/ecom/leads/{lead_id}/ai-categorize")
async def categorize_lead(lead_id: str, user: dict = Depends(block_cashier)):
    """LLM classifies the lead message and stores the result on the lead doc.

    Iter 18.4: uses the RAG-lite categorizer which feeds channel conversion
    history + prior-leads-from-same-phone into the prompt.
    Cached on the lead — re-call returns the existing result.
    """
    await require_ecom_feature(user)
    lead = await db.ecom_leads.find_one({"id": lead_id})
    if not lead:
        raise HTTPException(status_code=404, detail="العميل المحتمل غير موجود")

    if lead.get("ai_category") and lead.get("ai_score") is not None:
        return {
            "category": lead["ai_category"],
            "score": lead["ai_score"],
            "reason_ar": lead.get("ai_reason", ""),
            "cached": True,
        }

    from services.ecom.copilot_service import categorize_lead_with_context
    result = await categorize_lead_with_context(lead, db)

    await db.ecom_leads.update_one(
        {"id": lead_id},
        {"$set": {
            "ai_category": result["category"],
            "ai_score": result["score"],
            "ai_reason": result["reason_ar"],
            "ai_source": result.get("source", "llm"),
            "ai_context": result.get("context_used"),
            "ai_categorized_at": datetime.now(timezone.utc).isoformat(),
        }},
    )
    return {**result, "cached": False}


# ─── AI Co-pilot conversational endpoint (iter 18.4) ────────────────────────
@router.post("/ecom/analytics/copilot")
async def analytics_copilot(body: dict, user: dict = Depends(block_cashier)):
    """Conversational analytics. Body: {question: str, session_id?: str, days?: int}"""
    await require_ecom_feature(user)
    from services.ecom.copilot_service import answer_copilot_question
    try:
        days = int(body.get("days", 30) or 30)  # p643: fail-closed 400
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="days غير صالح")
    days = max(1, min(days, 365))  # p643: clamp like the other analytics
    question = body.get("question", "")
    if not isinstance(question, str) or len(question) > 2000:
        # p643: bounded text before the LLM prompt (P642-012 parity)
        raise HTTPException(status_code=400,
                            detail="السؤال طويل جداً — الحد 2000 حرف")
    return await answer_copilot_question(
        question=question,
        session_id=body.get("session_id"),
        days=days,
    )


# ── p102: true ROAS per traffic source + bleeding-campaign detector ─────────────
AD_CATEGORY_KEYS = ("إعلان", "ads", "advertis", "marketing", "تسويق", "ممول")
SOURCE_KEYWORDS = {
    "facebook": ["facebook", "فيسبوك", "meta", "ميتا"],
    "instagram": ["instagram", "انستغرام", "إنستغرام"],
    "tiktok": ["tiktok", "تيك توك", "تيكتوك", "تيك_توك"],
    "google": ["google", "جوجل", "قوقل"],
    "snapchat": ["snapchat", "سناب"],
}


def _detect_ad_source(text: str) -> str:
    t = (text or "").lower()
    for src, keys in SOURCE_KEYWORDS.items():
        if any(k in t for k in keys):
            return src
    return "عام"


@router.get("/ecom/analytics/campaign-roas")
async def campaign_roas(days: int = Query(90, ge=1, le=365), user: dict = Depends(block_cashier)):
    """TRUE ROAS per traffic source: revenue/profit from DELIVERED orders only
    (never from merely-placed ones), ad spend from expenses tagged to the source."""
    await require_ecom_feature(user)
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    orders = await db.ecom_orders.find(
        {"created_at": {"$gte": since}},
        {"_id": 0, "id": 1, "status": 1, "total": 1, "utm": 1, "utm_source": 1},
    ).to_list(20000)
    fins = await db.ecom_order_financials.find(
        {}, {"_id": 0, "id": 1, "status": 1, "realized_profit": 1}
    ).to_list(20000)
    fin_by_id = {f.get("id"): f for f in fins}

    rows: dict = {}

    def _row(src: str) -> dict:
        return rows.setdefault(src, {"source": src, "orders": 0, "delivered": 0, "returned": 0,
                                     "revenue": 0.0, "profit": 0.0, "spend": 0.0})

    for o in orders:
        src = ((o.get("utm") or {}).get("utm_source") or o.get("utm_source") or "").strip().lower() or "بدون تتبع"
        r = _row(src)
        r["orders"] += 1
        if o.get("status") == "delivered":
            r["delivered"] += 1
            r["revenue"] += _mnum(o.get("total"))  # p643
            f = fin_by_id.get(o.get("id")) or {}
            if f.get("status") == "realized":
                r["profit"] += _mnum(f.get("realized_profit"))
        elif o.get("status") in ("refunded", "returned"):
            r["returned"] += 1

    expenses = await db.expenses.find(
        {"created_at": {"$gte": since}},
        {"_id": 0, "category": 1, "title": 1, "notes": 1, "amount": 1},
    ).to_list(5000)
    spend_total = 0.0
    for e in expenses:
        blob = f"{e.get('category') or ''} {e.get('title') or ''}".lower()
        if not any(k in blob for k in AD_CATEGORY_KEYS):
            continue
        src = _detect_ad_source(f"{e.get('title') or ''} {e.get('notes') or ''}")
        _row(src)["spend"] += _mnum(e.get("amount"))  # p643
        spend_total += _mnum(e.get("amount"))

    out = []
    for r in rows.values():
        outcomes = r["delivered"] + r["returned"]
        r["return_rate"] = round(r["returned"] / outcomes * 100, 1) if outcomes else None
        r["roas"] = round(r["revenue"] / r["spend"], 2) if r["spend"] > 0 else None
        r["net"] = round(r["profit"], 2)
        r["bleeding"] = bool(
            (r["orders"] >= 5 and (r["return_rate"] or 0) >= 40)
            or (r["spend"] > 0 and r["delivered"] >= 3 and r["profit"] < 0)
        )
        out.append(r)
    out.sort(key=lambda r: (r["spend"], r["revenue"]), reverse=True)
    return sanitize_finite_tree({"days": days, "rows": out,
                                 "spend_total": round(spend_total, 2)})  # p643


# ============ p105: P&L الحقيقي لكل منتج ============

@router.get("/ecom/analytics/product-pnl")
async def product_pnl(days: int = Query(90, ge=1, le=365), user: dict = Depends(block_cashier)):
    """p105+p290: ربح وخسارة حقيقي لكل منتج — الإيراد من المُسلَّم فقط، ناقص تكلفة الشراء
    والتغليف والشحن وكلفة الإرجاع (رسوم الإرجاع لدى الناقل + تغليف المرتجع) والإعلانات.

    p290: الإنفاق الإعلاني المربوط بمنتج (expense.product_id) يُنسب مباشرة لذلك المنتج،
    وغير المربوط يُوزَّع نسبياً حسب الإيراد. يُرجع أيضاً عدد المُسلَّم/المُرجَع
    وقوائم المنتجات الرابحة/الخاسرة للمقارنة."""
    await require_ecom_feature(user)
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    orders = await db.ecom_orders.find(
        {"created_at": {"$gte": since}},
        {"_id": 0, "status": 1, "total": 1, "shipping_fee": 1, "packaging_cost": 1,
         "items": 1, "courier": 1},
    ).to_list(20000)

    prod_cost = {}
    async for p in db.products.find({}, {"_id": 0, "id": 1, "purchase_price": 1}):
        prod_cost[p.get("id")] = _mnum(p.get("purchase_price"))  # p643

    # p290: رسوم الإرجاع لكل ناقل من إعدادات تكامله
    courier_return_fee: dict = {}
    async for integ in db.ecom_integrations.find({}, {"_id": 0, "channel": 1, "return_fee": 1}):
        ch = (integ.get("channel") or "").strip().lower()
        if ch:
            try:
                courier_return_fee[ch] = max(0.0, float(integ.get("return_fee") or 0))
            except (TypeError, ValueError):
                courier_return_fee[ch] = 0.0

    rows: dict = {}

    def _row(key: str, name: str) -> dict:
        return rows.setdefault(key, {
            "product_id": key if key in prod_cost else None,
            "product": name, "orders": 0, "delivered": 0, "returned": 0,
            "revenue": 0.0, "cogs": 0.0, "shipping": 0.0, "packaging": 0.0,
            "return_cost": 0.0, "ad_direct": 0.0,
        })

    def _item_total(i: dict) -> float:
        t = _mnum(i.get("total"))  # p643
        if t > 0:
            return t
        return _mnum(i.get("price")) * _qty(i.get("qty"))

    for o in orders:
        status = o.get("status")
        if status not in ("delivered", "refunded", "returned"):
            continue
        items = o.get("items") or []
        if not items:
            continue
        ship_fee = _mnum(o.get("shipping_fee"))  # p643
        pack_fee = _mnum(o.get("packaging_cost"))  # p290
        ret_fee = courier_return_fee.get((o.get("courier") or "").strip().lower(), 0.0)  # p290
        items_total = sum(_item_total(i) for i in items) or _mnum(o.get("total")) or 1.0  # p643
        for i in items:
            key = i.get("product_id") or i.get("name") or "؟"
            r = _row(key, i.get("name") or "منتج")
            r["orders"] += 1
            share = _item_total(i) / items_total if items_total else 1.0
            if status == "delivered":
                r["delivered"] += 1
                r["revenue"] += _item_total(i)
                r["cogs"] += prod_cost.get(i.get("product_id") or "", 0.0) * _qty(i.get("qty"))  # p643
                r["shipping"] += ship_fee * share
                r["packaging"] += pack_fee * share  # p290: تغليف المُسلَّم كلفة
            else:
                r["returned"] += 1
                r["return_cost"] += ship_fee * share + ret_fee * share + pack_fee * share  # p290: خسارة الإرجاع كاملة

    expenses = await db.expenses.find(
        {"created_at": {"$gte": since}},
        {"_id": 0, "category": 1, "title": 1, "amount": 1, "product_id": 1},
    ).to_list(5000)
    ad_spend = 0.0
    ad_attributed = 0.0  # p290: مربوط بمنتج مباشرة
    for e in expenses:
        blob = f"{e.get('category') or ''} {e.get('title') or ''}".lower()
        if not any(k in blob for k in AD_CATEGORY_KEYS):
            continue
        amt = _mnum(e.get("amount"))  # p643
        ad_spend += amt
        pid = e.get("product_id")  # p290: نسبة مباشرة من تبويب الإعلانات
        if pid and pid in rows:
            rows[pid]["ad_direct"] += amt
            ad_attributed += amt
    ad_pool = ad_spend - ad_attributed  # ما لم يُربط بمنتج يُوزَّع نسبياً

    total_revenue = sum(r["revenue"] for r in rows.values())
    out = []
    for r in rows.values():
        ad_alloc = r["ad_direct"] + (ad_pool * (r["revenue"] / total_revenue) if total_revenue > 0 else 0.0)
        ad_alloc = round(ad_alloc, 2)
        net = round(r["revenue"] - r["cogs"] - r["shipping"] - r["packaging"] - r["return_cost"] - ad_alloc, 2)
        outcomes = r["delivered"] + r["returned"]
        out.append({
            "product_id": r["product_id"],
            "product": r["product"],
            "orders": r["orders"], "delivered": r["delivered"], "returned": r["returned"],
            "return_rate": round(r["returned"] / outcomes * 100, 1) if outcomes else None,
            "revenue": round(r["revenue"], 2),
            "cogs": round(r["cogs"], 2),
            "shipping": round(r["shipping"], 2),
            "packaging": round(r["packaging"], 2),
            "return_cost": round(r["return_cost"], 2),
            "ad_spend": ad_alloc,
            "ad_direct": round(r["ad_direct"], 2),
            "net": net,
            "margin": round(net / r["revenue"] * 100, 1) if r["revenue"] > 0 else None,
        })
    out.sort(key=lambda r: r["net"], reverse=True)
    # p290: مقارنة الرابح/الخاسر
    winners = [r for r in out if r["net"] > 0][:3]
    losers = sorted([r for r in out if r["net"] < 0], key=lambda r: r["net"])[:3]
    return sanitize_finite_tree({"days": days, "rows": out, "winners": winners, "losers": losers,
                                 "ad_spend_total": round(ad_spend, 2),  # p643
                                 "ad_attributed": round(ad_attributed, 2)})


# ============ p290: سجل المنتج — كل الطلبات والتكاليف على منتج واحد ============

@router.get("/ecom/analytics/product-history")
async def product_history(key: str, days: int = Query(90, ge=1, le=365),
                          user: dict = Depends(block_cashier)):
    """سجل منتج واحد: كل طلب ظهر فيه مع حصته من الإيراد/التكلفة/التغليف/الشحن/الإرجاع."""
    await require_ecom_feature(user)
    if not key:
        raise HTTPException(status_code=400, detail="key مطلوب")
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    prod_cost = 0.0
    pdoc = await db.products.find_one({"id": key}, {"_id": 0, "purchase_price": 1, "name": 1})
    prod_name = None
    if pdoc:
        prod_cost = _mnum(pdoc.get("purchase_price"))  # p643
        prod_name = pdoc.get("name")

    courier_return_fee: dict = {}
    async for integ in db.ecom_integrations.find({}, {"_id": 0, "channel": 1, "return_fee": 1}):
        ch = (integ.get("channel") or "").strip().lower()
        if ch:
            try:
                courier_return_fee[ch] = max(0.0, float(integ.get("return_fee") or 0))
            except (TypeError, ValueError):
                courier_return_fee[ch] = 0.0

    orders = await db.ecom_orders.find(
        {"created_at": {"$gte": since},
         "items": {"$elemMatch": {"$or": [{"product_id": key}, {"name": key}]}}},
        {"_id": 0, "id": 1, "order_code": 1, "status": 1, "created_at": 1, "total": 1,
         "shipping_fee": 1, "packaging_cost": 1, "courier": 1, "items": 1,
         "customer.name": 1, "tracking_number": 1},
    ).sort("created_at", -1).to_list(5000)

    def _item_total(i: dict) -> float:
        t = _mnum(i.get("total"))  # p643
        if t > 0:
            return t
        return _mnum(i.get("price")) * _qty(i.get("qty"))

    history, totals = [], {"delivered": 0, "returned": 0, "pending": 0,
                           "revenue": 0.0, "cogs": 0.0, "shipping": 0.0,
                           "packaging": 0.0, "return_cost": 0.0}
    for o in orders:
        items = o.get("items") or []
        match = [i for i in items if i.get("product_id") == key or i.get("name") == key]
        if not match:
            continue
        items_total = sum(_item_total(i) for i in items) or _mnum(o.get("total")) or 1.0  # p643
        ship_fee = _mnum(o.get("shipping_fee"))
        pack_fee = _mnum(o.get("packaging_cost"))
        ret_fee = courier_return_fee.get((o.get("courier") or "").strip().lower(), 0.0)
        st = o.get("status")
        for i in match:
            qty = float(i.get("qty") or 1)
            share = _item_total(i) / items_total if items_total else 1.0
            row = {
                "order_id": o.get("id"), "order_code": o.get("order_code"),
                "date": (o.get("created_at") or "")[:10], "status": st,
                "customer": (o.get("customer") or {}).get("name") or "",
                "tracking_number": o.get("tracking_number"),
                "courier": o.get("courier"),
                "qty": qty, "item_revenue": round(_item_total(i), 2),
                "cogs": 0.0, "shipping": 0.0, "packaging": 0.0, "return_cost": 0.0,
            }
            if st == "delivered":
                row["cogs"] = round(prod_cost * qty, 2)
                row["shipping"] = round(ship_fee * share, 2)
                row["packaging"] = round(pack_fee * share, 2)
                totals["delivered"] += 1
                totals["revenue"] += row["item_revenue"]
                totals["cogs"] += row["cogs"]
                totals["shipping"] += row["shipping"]
                totals["packaging"] += row["packaging"]
            elif st in ("refunded", "returned"):
                row["return_cost"] = round(ship_fee * share + ret_fee * share + pack_fee * share, 2)
                totals["returned"] += 1
                totals["return_cost"] += row["return_cost"]
            else:
                totals["pending"] += 1
            history.append(row)
            if not prod_name:
                prod_name = i.get("name")

    # إنفاق إعلاني مربوط مباشرة بهذا المنتج
    ads = await db.expenses.find(
        {"product_id": key, "created_at": {"$gte": since}},
        {"_id": 0, "title": 1, "amount": 1, "date": 1, "created_at": 1},
    ).sort("created_at", -1).to_list(500)
    ad_rows = [{"title": a.get("title"), "amount": _mnum(a.get("amount")),  # p643
                "date": (a.get("date") or a.get("created_at") or "")[:10]} for a in ads]

    return {
        "key": key, "product": prod_name or key, "days": days,
        "history": history[:300],
        "totals": {k: (round(v, 2) if isinstance(v, float) else v) for k, v in totals.items()},
        "ad_expenses": ad_rows,
        "ad_total": round(sum(_mnum(a.get("amount")) for a in ads), 2),  # p643
    }


# ============ p106: التسعير الذكي المقترح ============

def _round50(x: float) -> int:
    return int(round(x / 50.0) * 50)


@router.get("/ecom/analytics/pricing-suggestions")
async def pricing_suggestions(days: int = Query(90, ge=1, le=365), user: dict = Depends(block_cashier)):
    """p106: سعر مقترح لكل منتج بناءً على الكلفة الحقيقية للقطعة المُسلَّمة:
    سعر الشراء + (متوسط الشحن ÷ معدل التسليم)  ← كل قطعة مُسلَّمة تحمل شحن المرتجعات
    + حصة الإعلان لكل قطعة. السعر المقترح = الكلفة الحقيقية × 1.30 (هامش 30%) مقرَّباً لأقرب 50."""
    await require_ecom_feature(user)
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    orders = await db.ecom_orders.find(
        {"created_at": {"$gte": since},
         "status": {"$in": ["delivered", "refunded", "returned"]}},
        {"_id": 0, "status": 1, "shipping_fee": 1, "items": 1},
    ).to_list(20000)

    prod_cost, prod_name = {}, {}
    async for p in db.products.find({}, {"_id": 0, "id": 1, "name": 1, "purchase_price": 1}):
        prod_cost[p.get("id")] = _mnum(p.get("purchase_price"))  # p643
        prod_name[p.get("id")] = p.get("name") or ""

    stats: dict = {}

    def _s(key: str, name: str) -> dict:
        return stats.setdefault(key, {"product": name, "delivered_qty": 0, "outcomes": 0,
                                      "returned": 0, "ship_sum": 0.0, "rev": 0.0, "price_sum": 0.0})

    def _item_total(i: dict) -> float:
        t = _mnum(i.get("total"))  # p643
        return t if t > 0 else _mnum(i.get("price")) * _qty(i.get("qty"))

    for o in orders:
        status = o.get("status")
        ship_fee = _mnum(o.get("shipping_fee"))  # p643
        items = o.get("items") or []
        if not items:
            continue
        items_total = sum(_item_total(i) for i in items) or 1.0
        for i in items:
            pid = i.get("product_id")
            if not pid:
                continue
            qty = _qty(i.get("qty"))  # p643
            s = _s(pid, i.get("name") or prod_name.get(pid) or "منتج")
            share = _item_total(i) / items_total
            s["outcomes"] += 1
            s["ship_sum"] += ship_fee * share
            if status == "delivered":
                s["delivered_qty"] += qty
                s["rev"] += _item_total(i)
                s["price_sum"] += _mnum(i.get("price")) * qty  # p643
            else:
                s["returned"] += 1

    expenses = await db.expenses.find(
        {"created_at": {"$gte": since}},
        {"_id": 0, "category": 1, "title": 1, "amount": 1},
    ).to_list(5000)
    ad_spend = 0.0
    for e in expenses:
        blob = f"{e.get('category') or ''} {e.get('title') or ''}".lower()
        if any(k in blob for k in AD_CATEGORY_KEYS):
            ad_spend += _mnum(e.get("amount"))  # p643

    total_rev = sum(s["rev"] for s in stats.values())
    out = []
    for pid, s in stats.items():
        if s["outcomes"] < 3 or s["delivered_qty"] == 0:
            continue  # لا بيانات كافية
        delivery_rate = 1.0 - (s["returned"] / s["outcomes"])
        delivery_rate = max(delivery_rate, 0.05)
        ship_avg = s["ship_sum"] / s["outcomes"]
        logistics_per_unit = ship_avg / delivery_rate
        ad_per_unit = (ad_spend * (s["rev"] / total_rev) / s["delivered_qty"]) if total_rev > 0 else 0.0
        real_cost = prod_cost.get(pid, 0.0) + logistics_per_unit + ad_per_unit
        current_price = s["price_sum"] / s["delivered_qty"] if s["delivered_qty"] else 0.0
        suggested = _round50(real_cost * 1.30)
        if current_price <= 0:
            verdict = "no_price"
        elif current_price < real_cost:
            verdict = "losing"
        elif current_price < suggested:
            verdict = "raise"
        else:
            verdict = "ok"
        out.append({
            "product_id": pid,
            "product": s["product"],
            "current_price": round(current_price, 2),
            "delivery_rate": round(delivery_rate * 100, 1),
            "real_cost": round(real_cost, 2),
            "suggested_price": suggested,
            "verdict": verdict,
        })
    order = {"losing": 0, "raise": 1, "ok": 2, "no_price": 3}
    out.sort(key=lambda r: (order.get(r["verdict"], 9), -r["real_cost"]))
    return sanitize_finite_tree({"days": days, "rows": out})  # p643
