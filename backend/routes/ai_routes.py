"""
AI Routes — Google Gemini API Endpoints
"""
from fastapi import APIRouter, Depends, HTTPException
import os
import asyncio
import ipaddress
import socket
import urllib.parse
import urllib.request as _urlreq
import json as _json
from services.ai_service import AIService

from services.ai_service import ai_service

from main import get_tenant_admin

router = APIRouter(prefix="/ai", tags=["AI"])
MAX_GENERATED_IMAGE_BYTES = 20 * 1024 * 1024


def _image_extension(content: bytes) -> str:
    if not content or len(content) > MAX_GENERATED_IMAGE_BYTES:
        raise ValueError("generated image is empty or exceeds the size limit")
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if content.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "webp"
    raise ValueError("generated content is not a supported image")


class _NoRedirect(_urlreq.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _read_remote_image(url: str) -> bytes:
    parsed = urllib.parse.urlparse(str(url or ""))
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("image URL must be HTTPS without embedded credentials")
    addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
    if not addresses:
        raise ValueError("image host did not resolve")
    for address in addresses:
        ip = ipaddress.ip_address(address[4][0])
        if not ip.is_global:
            raise ValueError("image host resolves to a non-public address")
    request = _urlreq.Request(parsed.geturl(), headers={"User-Agent": "NTCommerce/1.0"})
    opener = _urlreq.build_opener(_NoRedirect)
    with opener.open(request, timeout=60) as response:
        content_type = (response.headers.get("Content-Type") or "").split(";", 1)[0].lower()
        if content_type not in {"image/png", "image/jpeg", "image/webp"}:
            raise ValueError("remote response is not a supported image")
        content = response.read(MAX_GENERATED_IMAGE_BYTES + 1)
    _image_extension(content)
    return content

@router.post("/generate-description")
async def generate_description(data: dict, admin: dict = Depends(get_tenant_admin)):
    """يولد وصف منتج بالذكاء الاصطناعي"""
    # p608-005: P590-009 ceiling doctrine — unbounded fields were forwarded
    # verbatim into the LLM prompt (50KB accepted, measured)
    for _f in ("name", "category", "features"):
        if len(str(data.get(_f) or "")) > 4000:
            raise HTTPException(status_code=400, detail=f"الحقل {_f} أطول من الحد المسموح (4000 حرف)")
    result = await ai_service.generate_product_description(
        name=data.get("name", ""),
        category=data.get("category", ""),
        features=data.get("features", "")
    )
    return result

@router.post("/product-images")
async def product_images(data: dict, admin: dict = Depends(get_tenant_admin)):
    """
    جلب صور حقيقية للمنتج بناءً على اسمه:
    1) Gemini يحوّل الاسم (أي لغة) إلى عبارة بحث إنجليزية محسّنة — مع fallback للاسم نفسه
    2) Openverse API (مجاني، بلا مفتاح) يرجع صوراً مرخّصة للاستخدام التجاري
    ملاحظة: توليد صور Gemini متعطّل حالياً بسبب استنفاد حصة المفتاح (429) — صور حقيقية أفضل للمنتجات أصلاً
    """
    name = (data.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="أدخل اسم المنتج أولاً")

    query = name
    try:
        r = await AIService.generate_content(
            f'Product name (may be Arabic or French): "{name}"\n'
            'Write ONE short English image-search query (3-6 words) to find professional e-commerce product photos of this item. '
            'Reply with the query ONLY — no quotes, no punctuation, no explanation.'
        )
        q = (r.text or "").strip().strip('"').strip()
        if 2 <= len(q) <= 80:
            query = q
    except Exception:
        pass

    images = []
    error = None

    def _search(q):
        params = urllib.parse.urlencode({"q": q, "page_size": 12, "license_type": "commercial", "filter_dead": "false"})
        req = _urlreq.Request(
            f"https://api.openverse.org/v1/images/?{params}",
            headers={"User-Agent": "NTCommerce/1.0 (product-image-search)"},
        )
        # The request target is a fixed HTTPS Openverse endpoint; only the query varies.
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
        with _urlreq.urlopen(req, timeout=12) as resp:  # nosec B310 - fixed HTTPS Openverse endpoint
            payload = _json.loads(resp.read().decode("utf-8"))
        return [it for it in payload.get("results", []) if it.get("url") and it.get("thumbnail")]

    try:
        # تبسيط تدريجي: عبارة Gemini قد تكون أدقّ من فهرس Openverse (مطابقة كل الكلمات)
        candidates = [query]
        words = query.split()
        while len(words) > 2:
            words = words[:-1]
            candidates.append(" ".join(words))
        if name not in candidates:
            candidates.append(name)
        results = []
        for cand in candidates:
            results = await asyncio.to_thread(_search, cand)
            if results:
                query = cand
                break
        for it in results[:5]:
            images.append({
                "url": it["url"],
                "thumb": it["thumbnail"],
                "title": (it.get("title") or "")[:80],
                "license": it.get("license") or "",
                "source": it.get("source") or "",
            })
    except Exception as e:
        error = str(e)[:120]

    return {"success": bool(images), "query": query, "images": images, "error": error}


@router.post("/translate")
async def translate_text(data: dict, admin: dict = Depends(get_tenant_admin)):
    """يترجم نص إلى الفرنسية"""
    # p608-005: P590-009 ceiling doctrine (50KB accepted, measured)
    if len(str(data.get("text") or "")) > 4000:
        raise HTTPException(status_code=400, detail="النص أطول من الحد المسموح (4000 حرف)")
    result = await ai_service.translate_to_french(text=data.get("text", ""))
    return result

@router.post("/social-post")
async def generate_social_post(data: dict, admin: dict = Depends(get_tenant_admin)):
    """ينشئ منشوراً لوسائل التواصل"""
    # p608-005: P590-009 ceiling doctrine (50KB accepted, measured)
    for _f in ("product_name", "store_name"):
        if len(str(data.get(_f) or "")) > 4000:
            raise HTTPException(status_code=400, detail=f"الحقل {_f} أطول من الحد المسموح (4000 حرف)")
    result = await ai_service.generate_social_media_post(
        product_name=data.get("product_name", ""),
        price=data.get("price", 0),
        store_name=data.get("store_name", "متجري")
    )
    return result

@router.get("/status")
async def ai_status(admin: dict = Depends(get_tenant_admin)):
    """يتحقق من حالة AI"""
    return {
        "configured": ai_service.is_configured(),
        "model": ai_service.MODEL if ai_service.is_configured() else None,
        "message": "AI جاهز" if ai_service.is_configured() else "أضف GEMINI_API_KEY في .env"
    }


# ============ p149: AI product-image GENERATION — Gemini image -> OpenAI fallback ============
@router.post("/generate-product-image")
async def generate_product_image(data: dict, admin: dict = Depends(get_tenant_admin)):
    """توليد صورة منتج بالذكاء الاصطناعي وحفظها في static/uploads.
    السلسلة: نماذج صور Gemini (مجانية عند توفر الحصة) <- OpenAI Images — أول نموذج ينجح يُعتمد."""
    import uuid as _uuid
    from pathlib import Path as _Path

    name = (data.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="أدخل اسم المنتج أولاً")

    prompt = (
        f'Professional e-commerce product photo of: "{name}". '
        'Single product centered on a clean pure-white studio background, soft even lighting, '
        'realistic, high detail, no text, no watermark, no people, no hands.'
    )
    errors = []
    content = None
    used_model = ""  # p233
    # p233: cap check before generation + metering after (same hooks as LLM calls)
    from config.database import main_db as _main_db
    from services.ai.usage_meter import check_ai_cap, record_ai_image_usage
    await check_ai_cap(_main_db)

    # 1) Gemini image models
    if os.environ.get("GEMINI_API_KEY"):
        for mn in ("gemini-3.1-flash-lite-image", "gemini-2.5-flash-image"):
            try:
                r = await AIService.generate_content(prompt, model=mn)
                for part in r.candidates[0].content.parts:
                    idata = getattr(part, "inline_data", None)
                    if idata and idata.data:
                        content = idata.data
                        used_model = mn  # p233
                        break
                if content:
                    break
            except Exception as e:
                errors.append(f"Gemini {mn}: {str(e)[:60]}")

    # 2) OpenAI Images fallback
    if not content and os.environ.get("AI_INTEGRATIONS_OPENAI_API_KEY"):
        try:
            import base64 as _b64
            from openai import AsyncOpenAI
            client = AsyncOpenAI(
                api_key=os.environ["AI_INTEGRATIONS_OPENAI_API_KEY"],
                base_url=os.environ.get("AI_INTEGRATIONS_OPENAI_BASE_URL") or None,
            )
            resp = await client.images.generate(model="gpt-image-1", prompt=prompt, size="1024x1024", n=1)
            item = resp.data[0]
            if getattr(item, "b64_json", None):
                content = _b64.b64decode(item.b64_json)
                used_model = 'gpt-image-1'  # p233
            elif getattr(item, "url", None):
                content = await asyncio.to_thread(_read_remote_image, item.url)
                used_model = 'gpt-image-1'  # p233
        except Exception as e:
            errors.append(f"OpenAI: {str(e)[:60]}")

    if not content:
        raise HTTPException(
            status_code=503,
            detail="حصة توليد الصور مستنفدة حالياً — فعّل الفوترة على مفتاح Gemini أو أضف مفتاح OpenAI مدفوعاً",
        )

    try:
        extension = _image_extension(content)
    except ValueError:
        raise HTTPException(status_code=502, detail="خدمة التوليد أعادت صورة غير صالحة أو كبيرة جداً")

    if used_model:  # p233: meter the successful generation
        await record_ai_image_usage(_main_db, model=used_model, count=1, feature="product_image")

    upload_dir = _Path(__file__).resolve().parent.parent / "static" / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    fname = f"{_uuid.uuid4()}.{extension}"
    import asyncio as _aio
    await _aio.to_thread((upload_dir / fname).write_bytes, content)
    return {"success": True, "url": f"/api/static/uploads/{fname}", "filename": fname}


# ── p151: AI column mapping for the import wizard ──
# Field synonym hints help both the AI prompt and the heuristic fallback.
_IMPORT_FIELD_HINTS = {
    "name_ar": "Arabic name / الاسم / designation / libellé / produit",
    "name_en": "Latin/English name / nom / item name / reference name",
    "barcode": "barcode / code-barres / الباركود / ean / code barre",
    "article_code": "article/ref code / référence / المرجع / ref / code article",
    "retail_price": "sell/retail price / prix de vente / سعر البيع / pv / price",
    "wholesale_price": "wholesale price / prix de gros / سعر الجملة",
    "purchase_price": "purchase/cost price / prix d'achat / سعر الشراء / pa / cost",
    "quantity": "quantity/stock / quantité / الكمية / qty / stock / qte",
    "min_stock": "minimum stock / stock min / الحد الأدنى",
    "category": "category / catégorie / الفئة / famille / rubrique",
    "family_id": "family id (internal)",
    "unit": "unit / unité / الوحدة",
    "tax_rate": "tax rate / TVA / الضريبة",
    "name": "name / nom / الاسم / raison sociale",
    "phone": "phone / téléphone / الهاتف / tel / mobile",
    "email": "email / بريد / e-mail / mail",
    "address": "address / adresse / العنوان",
    "city": "city / ville / المدينة / commune",
    "wilaya": "wilaya / ولاية / province",
    "notes": "notes / ملاحظات / remarques / observation",
    "position": "position / poste / المنصب / fonction",
    "salary": "salary / salaire / الراتب",
    "hire_date": "hire date / date d'embauche / تاريخ التوظيف",
    "invoice_number": "invoice number / n° facture / رقم الفاتورة / numero",
    "customer_name": "customer name / client / الزبون",
    "supplier_name": "supplier name / fournisseur / المورد",
    "total": "total / الإجمالي / montant total",
    "discount": "discount / remise / الخصم",
    "payment_method": "payment method / mode de paiement / طريقة الدفع",
    "payment_type": "payment type / نوع الدفع",
    "status": "status / statut / الحالة / etat",
    "created_at": "date / التاريخ / created",
    "note": "note / ملاحظة",
    "title": "title / titre / العنوان / libelle",
    "amount": "amount / montant / المبلغ",
    "date": "date / التاريخ",
    "recurring": "recurring / متكرر",
    "company": "company / société / الشركة / entreprise",
    "tax_id": "tax id / NIF / الرقم الجبائي / rc",
    "remaining": "remaining / reste / المتبقي",
    "type": "type / النوع",
    "due_date": "due date / échéance / تاريخ الاستحقاق",
}


def _norm_header(h):
    return "".join(ch for ch in str(h or "").strip().lower() if ch.isalnum() or ord(ch) > 127)


def _heuristic_map(headers, fields):
    """Direct/normalized matching fallback when AI is unavailable."""
    mapping = {}
    norm_fields = {f: _norm_header(f) for f in fields}
    for h in headers:
        nh = _norm_header(h)
        target = ""
        for f, nf in norm_fields.items():
            if nh == nf:
                target = f
                break
        if not target:
            # substring match against hint tokens
            for f in fields:
                hint = _IMPORT_FIELD_HINTS.get(f, "")
                for tok in hint.split("/"):
                    tok = _norm_header(tok)
                    if tok and len(tok) > 2 and nh == tok:
                        target = f
                        break
                if target:
                    break
        mapping[h] = target
    return mapping


@router.post("/map-columns")
async def map_columns(data: dict, admin: dict = Depends(get_tenant_admin)):
    """Map source-file columns (from any accounting software) to target fields.

    body: {collection: str, headers: [str], sample_rows: [[...]] (optional)}
    returns {mapping: {source: target|""}, fields: [...], ai_used: bool}
    """
    from routes.import_export_routes import EXPORTABLE_COLLECTIONS

    collection = (data.get("collection") or "").strip()
    headers = [str(h) for h in (data.get("headers") or [])][:60]
    if collection not in EXPORTABLE_COLLECTIONS:
        raise HTTPException(status_code=400, detail=f"Collection '{collection}' غير مدعومة")
    if not headers:
        raise HTTPException(status_code=400, detail="لم يتم العثور على أعمدة في الملف")

    fields = EXPORTABLE_COLLECTIONS[collection]["fields"]
    mapping = _heuristic_map(headers, fields)
    ai_used = False

    if AIService.is_configured():
        try:
            sample = data.get("sample_rows") or []
            sample_txt = ""
            for row in sample[:3]:
                sample_txt += " | ".join(str(v)[:30] for v in row[:len(headers)]) + "\n"
            fields_desc = "\n".join(f"- {f}: {_IMPORT_FIELD_HINTS.get(f, f)}" for f in fields)
            prompt = (
                "You map spreadsheet column headers exported from arbitrary accounting/inventory software "
                "to a target database schema. Reply with ONLY valid JSON, no markdown, no explanation.\n"
                f"TARGET FIELDS (with meaning hints):\n{fields_desc}\n\n"
                f"SOURCE HEADERS:\n" + "\n".join(f"- {h}" for h in headers) + "\n\n"
                + (f"SAMPLE ROWS (same order as headers):\n{sample_txt}\n" if sample_txt else "")
                + 'Return JSON object mapping EACH source header exactly as given to the best target field name, '
                'or "" if no reasonable match. Example: {"source header": "retail_price", "other": ""}'
            )
            resp = await AIService.generate_content(prompt)
            text = (resp.text or "").strip()
            import re as _re3
            m = _re3.search(r"\{.*\}", text, _re3.S)
            ai_map = _json.loads(m.group(0)) if m else None
            if isinstance(ai_map, dict):
                for h in headers:
                    t = ai_map.get(h)
                    if isinstance(t, str) and t in fields:
                        mapping[h] = t
                    elif h not in mapping or mapping[h] not in fields:
                        mapping.setdefault(h, "")
                ai_used = True
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning("map-columns AI fallback: %s", e)

    unmatched = [h for h in headers if not mapping.get(h)]
    return {"mapping": mapping, "fields": fields, "unmatched": unmatched, "ai_used": ai_used}
