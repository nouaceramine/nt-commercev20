# p322: شاشات العرض (TV) — إقران بكود قصير + تحكم مركزي من واجهة المستأجر
#
# التدفق:
#   1) التلفاز يفتح /tv ← الواجهة تطلب POST /restaurant/public/screens/pair
#      ← يُنشأ كود من 6 أرقام صالح 15 دقيقة (display_pairings في قاعدة المنصة)
#   2) المدير يُدخل الكود في /screens ← POST /restaurant/screens/claim
#      ← تُنشأ الشاشة في قاعدة المستأجر (display_screens) بتوكن دائم TVS-…
#   3) التلفاز يستلم التوكن ويحفظه محلياً، ثم يستعلم GET …/screens/{token}
#      كل 10 ث لمعرفة الوضع الحالي (طلبات/قائمة/شرائح) — التغيير من لوحة
#      التحكم ينعكس على التلفاز تلقائياً، ويبقى بعد إطفائه وإعادة تشغيله
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime, timezone, timedelta
import logging
import secrets
import uuid

from pymongo.errors import PyMongoError

logger = logging.getLogger(__name__)

PAIR_TTL_SECONDS = 15 * 60
ONLINE_SECONDS = 45
PAIR_MAX_PER_MINUTE = 20  # p519: حد إغراق طلبات الإقران العامة
MODES = ("catalog", "slider", "orders", "menu")  # p329: catalog/slider لكل الأنشطة — orders/menu للمطاعم


def create_display_routes(db, main_db, get_tenant_db, get_current_user, get_tenant_admin) -> dict:
    router = APIRouter(prefix="/restaurant", tags=["display-screens"])

    def _now():
        return datetime.now(timezone.utc)

    def _aware(dt):
        """pymongo يعيد تواريخ ساذجة (UTC ضمنياً) — نوحّدها قبل أي مقارنة"""
        if dt is None:
            return None
        if isinstance(dt, str):
            dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt

    def _screens():
        # resolve per-call: _TenantDBProxy routes via ContextVar
        return db.display_screens

    def _screen_out(s: dict) -> dict:
        s.pop("_id", None)
        s.pop("token", None)  # لا يُكشف التوكن في القوائم
        ls = _aware(s.get("last_seen"))
        s["online"] = bool(ls) and (_now() - ls) < timedelta(seconds=ONLINE_SECONDS)
        return s

    class ClaimBody(BaseModel):
        code: str

    class ScreenUpdate(BaseModel):
        name: Optional[str] = None
        mode: Optional[str] = None
        product_ids: Optional[List[str]] = None   # p333: تحديد منتجات الشاشة (فارغ = الكل)
        grid_layout: Optional[int] = None         # p333: 1/4/6/8 خانات — 0/None = تلقائي
        menu_families: Optional[List[str]] = None # p552: عائلات المنيو لهذه الشاشة (فارغ = الكل)
        menu_families_left: Optional[List[str]] = None  # p562: عائلات العمود الأيسر عند تقسيم الشاشة

    _pair_idx_ready = False  # p519: فهارس display_pairings تُنشأ كسولًا مرة واحدة

    async def _ensure_pairing_indexes():
        """p519: TTL على expires_at (تنظيف آلي للأكواد المنتهية) + فهرس screen_token
        (حلّ التوكن O(1) بدل مسح كل قواعد المستأجرين). كسول ومتماثل."""
        nonlocal _pair_idx_ready
        if _pair_idx_ready:
            return
        try:
            await main_db.display_pairings.create_index(
                "expires_at", expireAfterSeconds=0, name="p519_pairings_ttl")
            await main_db.display_pairings.create_index(
                "screen_token", name="p519_screen_token", sparse=True)
        except PyMongoError as exc:  # إنشاء الفهارس محاولة متماثلة — لا تُسقط الطلب
            logger.warning("display pairings indexes: %s", exc)
        _pair_idx_ready = True

    async def _find_screen_by_token(token: str):
        """-> (tenant, screen). التوكن سرّي فترتيب المسح لا يهم."""
        # p519: الادعاء يخزّن screen_token→tenant_id في display_pairings — جرّب
        # الخريطة المفهرسة أولًا، ثم اسقط للمسح الكامل للتوكنات القديمة
        try:
            mapping = await main_db.display_pairings.find_one(
                {"screen_token": token}, {"_id": 0, "tenant_id": 1})
        except PyMongoError as exc:
            logger.warning("screen token map lookup: %s", exc)
            mapping = None
        if mapping and mapping.get("tenant_id"):
            t = await main_db.saas_tenants.find_one(
                {"id": mapping["tenant_id"], "is_active": {"$ne": False}},
                {"_id": 0, "id": 1, "name": 1, "company_name": 1, "features_override": 1})
            if t:
                s = await get_tenant_db(t["id"]).display_screens.find_one({"token": token})
                if s:
                    return t, s
        # p329: كل المستأجرين النشطين — الشاشات صارت لكل الأنشطة
        tenants = await main_db.saas_tenants.find(
            {"is_active": {"$ne": False}},
            {"_id": 0, "id": 1, "name": 1, "company_name": 1, "features_override": 1},
        ).to_list(500)
        for t in tenants:
            s = await get_tenant_db(t["id"]).display_screens.find_one({"token": token})
            if s:
                return t, s
        return None, None

    # ---------- جانب المستأجر (مصادق عليه) ----------
    @router.get("/screens")
    async def list_screens(admin: dict = Depends(get_tenant_admin)):
        out = []
        async for s in _screens().find({}).sort("created_at", 1):
            out.append(_screen_out(s))
        return out

    @router.post("/screens/claim", status_code=201)
    async def claim_screen(body: ClaimBody, admin: dict = Depends(get_tenant_admin)):
        code = (body.code or "").strip()
        if not (code.isdigit() and len(code) == 6):
            raise HTTPException(status_code=400, detail="الكود 6 أرقام")
        pending = await main_db.display_pairings.find_one({"code": code})
        if not pending or pending.get("claimed"):
            raise HTTPException(status_code=404, detail="كود غير صالح أو مستعمل")
        exp = _aware(pending.get("expires_at"))
        if exp and exp < _now():
            raise HTTPException(status_code=410, detail="انتهت صلاحية الكود — اطلب كوداً جديداً على التلفاز")
        # المستأجر الحالي من سياق المصادقة
        tenant_id = admin.get("tenant_id") or admin.get("tenant")
        doc = {
            "id": f"scr_{uuid.uuid4().hex[:12]}",
            "token": "TVS-" + secrets.token_hex(12),
            "name": "شاشة عرض",
            "mode": "catalog",  # p329: الافتراضي كتالوج عام
            "last_seen": None,
            "created_at": _now(),
            "created_by": admin.get("email") or admin.get("username"),
        }
        # p494f: ادعاء ذرّي للكود قبل إدراج الشاشة — ادعاءان متزامنان كانا
        # ينجحان معًا (201/201) وتُنشأ شاشتان لكود واحد
        claimed = await main_db.display_pairings.update_one(
            {"code": code, "claimed": {"$ne": True}},
            {"$set": {"claimed": True, "screen_token": doc["token"], "tenant_id": tenant_id},
             "$unset": {"expires_at": ""}},  # p519: لا TTL على خريطة شاشة حيّة
        )
        if not claimed.matched_count:
            raise HTTPException(status_code=404, detail="كود غير صالح أو مستعمل")
        await _screens().insert_one(doc)
        return _screen_out(dict(doc))

    @router.put("/screens/{screen_id}")
    async def update_screen(screen_id: str, body: ScreenUpdate, admin: dict = Depends(get_tenant_admin)):
        s = await _screens().find_one({"id": screen_id})
        if not s:
            raise HTTPException(status_code=404, detail="الشاشة غير موجودة")
        upd = {}
        if body.name is not None:
            if not body.name.strip():
                raise HTTPException(status_code=400, detail="اسم الشاشة مطلوب")
            upd["name"] = body.name.strip()
        if body.mode is not None:
            if body.mode not in MODES:
                raise HTTPException(status_code=400, detail="وضع غير صالح")
            upd["mode"] = body.mode
        if body.grid_layout is not None:  # p333
            if body.grid_layout not in (0, 1, 4, 6, 8):
                raise HTTPException(status_code=400, detail="تقسيم غير صالح — القيم المسموحة: 1، 4، 6، 8")
            upd["grid_layout"] = body.grid_layout
        if body.product_ids is not None:  # p333
            ids = []
            for pid in body.product_ids:
                pid = str(pid).strip()
                if pid and pid not in ids:
                    ids.append(pid)
            if len(ids) > 200:
                raise HTTPException(status_code=400, detail="200 منتج كحد أقصى لكل شاشة")
            upd["product_ids"] = ids
        if body.menu_families is not None:  # p552
            fams = []
            for f in body.menu_families:
                f = str(f).strip()
                if f and f not in fams:
                    fams.append(f)
            if len(fams) > 50:
                raise HTTPException(status_code=400, detail="50 عائلة كحد أقصى لكل شاشة")
            upd["menu_families"] = fams
        if body.menu_families_left is not None:  # p562
            fams_l = []
            for f in body.menu_families_left:
                f = str(f).strip()
                if f and f not in fams_l:
                    fams_l.append(f)
            if len(fams_l) > 50:
                raise HTTPException(status_code=400, detail="50 عائلة كحد أقصى لكل شاشة")
            upd["menu_families_left"] = fams_l
        if upd:
            await _screens().update_one({"id": screen_id}, {"$set": upd})
        return _screen_out(await _screens().find_one({"id": screen_id}))

    @router.delete("/screens/{screen_id}")
    async def delete_screen(screen_id: str, admin: dict = Depends(get_tenant_admin)):
        s = await _screens().find_one({"id": screen_id}, {"_id": 0, "token": 1})
        res = await _screens().delete_one({"id": screen_id})
        if not res.deleted_count:
            raise HTTPException(status_code=404, detail="الشاشة غير موجودة")
        if s and s.get("token"):  # p519: أزل خريطة التوكن من قاعدة المنصة
            await main_db.display_pairings.delete_many({"screen_token": s["token"]})
        return {"ok": True}

    # ---------- جانب التلفاز (عمومي، بلا حساب) ----------
    @router.post("/public/screens/pair", status_code=201)
    async def public_pair_request():
        await _ensure_pairing_indexes()
        # p519: حد معدل — النقطة عمومية بلا مصادقة وكانت تزرع مستندات بلا سقف
        minute_ago = _now() - timedelta(seconds=60)
        recent = await main_db.display_pairings.count_documents(
            {"created_at": {"$gte": minute_ago}})
        if recent >= PAIR_MAX_PER_MINUTE:
            raise HTTPException(status_code=429, detail="طلبات إقران كثيرة — انتظر قليلاً")
        # كود فريد من 6 أرقام، صالح 15 دقيقة
        for _ in range(10):
            code = f"{secrets.randbelow(1000000):06d}"
            if not await main_db.display_pairings.find_one({"code": code, "claimed": {"$ne": True}}):
                break
        doc = {
            "code": code,
            "claimed": False,
            "created_at": _now(),
            "expires_at": _now() + timedelta(seconds=PAIR_TTL_SECONDS),
        }
        await main_db.display_pairings.insert_one(doc)
        return {"code": code, "expires_in": PAIR_TTL_SECONDS}

    @router.get("/public/screens/pair/{code}")
    async def public_pair_poll(code: str):
        if not ((code or "").isdigit() and len(code) == 6):
            raise HTTPException(status_code=400, detail="الكود 6 أرقام")  # p519
        pending = await main_db.display_pairings.find_one(
            {"code": code}, {"_id": 0, "claimed": 1, "expires_at": 1, "screen_token": 1}
        )
        if not pending:
            raise HTTPException(status_code=404, detail="كود غير موجود")
        exp = _aware(pending.get("expires_at"))
        if exp and exp < _now() and not pending.get("claimed"):
            raise HTTPException(status_code=410, detail="انتهت الصلاحية")
        if pending.get("claimed"):
            return {"paired": True, "token": pending.get("screen_token")}
        return {"paired": False}

    @router.get("/public/screens/{token}")
    async def public_screen_config(token: str):
        t, s = await _find_screen_by_token(token)
        if not s:
            raise HTTPException(status_code=404, detail="شاشة غير موجودة")
        await get_tenant_db(t["id"]).display_screens.update_one(
            {"token": token}, {"$set": {"last_seen": _now()}}
        )
        from core.business_profiles import get_effective_features as _get_eff_disp
        _has_rest_eff = bool((await _get_eff_disp(main_db, t["id"])).get("restaurant"))
        _biz = t.get("company_name") or t.get("name") or ""
        return {
            "name": s.get("name") or "شاشة عرض",
            "mode": s.get("mode") or "catalog",
            "tenant_id": t["id"],
            "restaurant_name": _biz,   # توافق p322
            "business_name": _biz,     # p329
            "has_restaurant": _has_rest_eff,  # p329 / P679: canonical effective features
            "product_ids": s.get("product_ids") or [],   # p333
            "grid_layout": s.get("grid_layout") or 0,    # p333
            "menu_families": s.get("menu_families") or [],  # p552
            "menu_families_left": s.get("menu_families_left") or [],  # p562
        }

    # ---------- p329: لوحة كتالوج عامة لأي نشاط ----------
    @router.get("/public/catalog-board/{tenant_id}")
    async def public_catalog_board(tenant_id: str, screen: Optional[str] = None):  # p333: توكن شاشة اختياري للتقييد بمنتجاتها
        """منتجات أي مستأجر نشط بأسعارها + توفر حي من المخزون — لشاشات العرض العامة."""
        t = await main_db.saas_tenants.find_one(
            {"id": tenant_id, "is_active": {"$ne": False}},
            {"_id": 0, "name": 1, "company_name": 1},
        )
        if not t:
            raise HTTPException(status_code=404, detail="غير موجود")
        # p333: لو مُرّر توكن شاشة صالح لنفس المستأجر → قيّد بمنتجاتها وأرجع تقسيمها
        wanted = None
        grid_layout = 0
        if screen:
            t2, s2 = await _find_screen_by_token(screen)
            if s2 and t2 and t2["id"] == tenant_id:
                wanted = set(s2.get("product_ids") or []) or None
                try:
                    grid_layout = int(s2.get("grid_layout") or 0)
                except (TypeError, ValueError):
                    grid_layout = 0
        tdb = get_tenant_db(tenant_id)
        fams = {
            f["id"]: (f.get("name_ar") or f.get("name") or "")
            for f in await tdb.families.find({}, {"_id": 0, "id": 1, "name": 1, "name_ar": 1}).to_list(500)
        }
        prods = await tdb.products.find(
            {"retail_price": {"$gt": 0}, "is_active": {"$ne": False}, "is_blocked": {"$ne": True}},
            {"_id": 0, "id": 1, "name": 1, "name_ar": 1, "name_en": 1, "retail_price": 1,
             "family_id": 1, "image_url": 1, "images": 1, "stock_quantity": 1, "quantity": 1,
             "is_stockable": 1},
        ).to_list(1000)
        items = []
        for p_ in prods:
            stockable = p_.get("is_stockable") is not False
            qty = p_.get("stock_quantity", p_.get("quantity")) or 0
            try:
                qty = float(qty)
            except (TypeError, ValueError):
                qty = 0
            _pid = p_.get("id")  # p348: منتج قديم بلا حقل id كان يُسقط اللوحة كلها بـKeyError
            if not _pid:
                continue
            items.append({
                "id": _pid,

                "name": p_.get("name_ar") or p_.get("name") or p_.get("name_en"),
                "price": p_.get("retail_price") or 0,
                "family": fams.get(p_.get("family_id")) or "",
                "image_url": p_.get("image_url"),
                "images": [i for i in (p_.get("images") or []) if i][:5],
                "available": (not stockable) or qty > 0,
                "remaining": int(qty) if stockable else None,
            })
        if wanted is not None:  # p333
            items = [i for i in items if i["id"] in wanted]
        items.sort(key=lambda x: (x["family"], x["name"] or ""))
        return {
            "business_name": t.get("company_name") or t.get("name") or "",
            "items": items,
            "grid_layout": grid_layout,  # p333
            "generated_at": _now().isoformat(),
        }

    return {"router": router}
