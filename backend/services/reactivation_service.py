"""p357: إعادة تنشيط الزبائن الغائبين — كشف الخاملين + إرسال SMS.

النشاط = آخر بيع (sales) أو آخر كسب ولاء (loyalty_transactions) — يغطي
زبائن الكاشير وزبائن المطعم بالهاتف معاً. المنطق واحد يتقاسمه الروبوت
اليومي ونقاط المعاينة/التشغيل اليدوي.

بوابة: reactivation_settings {"id": "global", enabled: False افتراضياً}.
تبريد: لا رسالة ثانية لنفس الزبون قبل cooldown_days (افتراضي = dormant_days).

p623-006: الإرسال كان فحص-ثم-تصرف على reactivation_log — تشغيلان متزامنان
(المسار اليدوي /loyalty/reactivation/run بلا إجارة، أو يدوي+مجدول) أرسلا
SMS مكررة لنفس الزبون (مقاس: 2 رسائل لزبون واحد). الآن ادعاء ذري لكل زبون
في reactivation_claims (فهرس فريد على customer_id): الفائز يرسل، والخاسر
يتخطى، والادعاء يُحرَّر عند فشل الإرسال فيُعاد المحاولة في الدورة القادمة،
ويبقى عند النجاح كعلامة تبريد.

p623-007: إعدادات موروثة مسمومة (dormant_days=1e308 ⇒ OverflowError داخل
timedelta؛ نص ⇒ ValueError) كانت تقتل دورة المستأجر كلها، ووثيقة بيع
بتاريخ BSON datetime كانت تقتل find_dormant بـTypeError (ونقطة المعاينة
معها 500). القيم تُقصّ الآن إلى حدود آمنة والتواريخ تُطبَّع نصياً.
"""
from datetime import datetime, timezone, timedelta
import math
import uuid

from pymongo.errors import DuplicateKeyError

DEFAULT_MSG = "مرحباً {name}، اشتقنا لك في {company}! عد وزورنا — يسعدنا خدمتك من جديد."


def _now():
    return datetime.now(timezone.utc).isoformat()


def _bounded_int(v, default, lo, hi):
    """p623-007: coerce legacy/poisoned settings to a safe bounded int."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(f):
        return default
    return max(lo, min(hi, int(f)))


def _iso(v):
    """p623-007: BSON datetime (or any non-str) -> comparable ISO text."""
    if isinstance(v, datetime):
        return v.isoformat()
    return str(v or "")


async def find_dormant(tdb, dormant_days: int, limit: int = 500):
    """زبائن لهم هاتف وآخر نشاط لهم أقدم من dormant_days يوماً."""
    dormant_days = _bounded_int(dormant_days, 30, 7, 3650)  # p623-007
    cutoff = (datetime.now(timezone.utc) - timedelta(days=dormant_days)).isoformat()

    last_sale = {}
    async for s in tdb.sales.aggregate([
        {"$match": {"customer_id": {"$nin": [None, ""]}}},
        {"$group": {"_id": "$customer_id", "last": {"$max": "$created_at"}}},
    ]):
        last_sale[s["_id"]] = _iso(s.get("last"))

    last_loyalty = {}
    async for t in tdb.loyalty_transactions.aggregate([
        {"$match": {"type": "earn"}},
        {"$group": {"_id": "$customer_id", "last": {"$max": "$created_at"}}},
    ]):
        last_loyalty[t["_id"]] = _iso(t.get("last"))

    out = []
    async for c in tdb.customers.find(
            {"phone": {"$exists": True, "$nin": ["", None]}},
            {"_id": 0, "id": 1, "name": 1, "phone": 1}):
        last = max(last_sale.get(c["id"]) or "", last_loyalty.get(c["id"]) or "")
        if not last:
            continue  # بلا أي نشاط موثق — لا دليل أنه كان زبوناً فاعلاً
        if last < cutoff:
            out.append({"customer_id": c["id"], "name": c.get("name", ""),
                        "phone": c["phone"], "last_activity": last})
            if len(out) >= limit:
                break
    out.sort(key=lambda d: d["last_activity"])
    return out


async def get_settings(tdb):
    st = await tdb.reactivation_settings.find_one({"id": "global"}, {"_id": 0})
    return st or {"id": "global", "enabled": False, "dormant_days": 30,
                  "cooldown_days": 30, "message": DEFAULT_MSG,
                  "max_per_run": 50}


async def _ensure_claims_index(tdb):
    """Unique per-customer claim key — idempotent and race-safe."""
    try:
        await tdb.reactivation_claims.create_index("customer_id", unique=True)
    except Exception:
        pass


async def run_reactivation(tdb, tenant, sms, max_per_run=None):
    """يرسل لكل خامل لم يُراسل ضمن فترة التبريد. يرجع ملخصاً."""
    st = await get_settings(tdb)
    if not st.get("enabled"):
        return {"enabled": False, "dormant": 0, "sent": 0}
    days = _bounded_int(st.get("dormant_days"), 30, 7, 3650)  # p623-007
    cooldown = _bounded_int(st.get("cooldown_days"), days, 7, 3650)
    cap = _bounded_int(max_per_run if max_per_run is not None else st.get("max_per_run"),
                       50, 1, 10000)
    msg_tpl = st.get("message") or DEFAULT_MSG
    company = tenant.get("company_name") or ""

    dormant = await find_dormant(tdb, days)
    cooldown_cut = (datetime.now(timezone.utc) - timedelta(days=cooldown)).isoformat()
    await _ensure_claims_index(tdb)

    sent = 0
    for d in dormant:
        if sent >= cap:
            break
        already = await tdb.reactivation_log.find_one(
            {"customer_id": d["customer_id"]}, {"_id": 0, "sent_at": 1},
            sort=[("sent_at", -1)])
        if already and (already.get("sent_at") or "") > cooldown_cut:
            continue
        # p623-006: atomic per-customer claim. Exactly one concurrent run
        # wins; a fresh claim by another run raises DuplicateKeyError.
        token = uuid.uuid4().hex
        try:
            await tdb.reactivation_claims.find_one_and_update(
                {"customer_id": d["customer_id"],
                 "claimed_at": {"$lte": cooldown_cut}},
                {"$set": {"claimed_at": _now(), "token": token}},
                upsert=True,
            )
        except DuplicateKeyError:
            continue  # claimed (or freshly sent) by a concurrent run
        msg = msg_tpl.replace("{name}", d["name"]).replace("{company}", company)
        try:
            ok = await sms.send_sms(d["phone"], msg, tdb)
        except Exception:
            ok = False
        if ok:
            sent += 1
            await tdb.reactivation_log.insert_one({
                "id": str(uuid.uuid4()), "customer_id": d["customer_id"],
                "name": d["name"], "phone": d["phone"], "message": msg,
                "last_activity": d["last_activity"], "sent_at": _now()})
        else:
            # release the claim so the next cycle retries this customer
            await tdb.reactivation_claims.delete_one(
                {"customer_id": d["customer_id"], "token": token})
    return {"enabled": True, "dormant": len(dormant), "sent": sent}
