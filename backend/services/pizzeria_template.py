"""Curated Pizzeria template (p675): snapshot, apply, status, and one-click clear.

Philosophy (agreed with owner):
- Curated static snapshot stored in main_db.pizzeria_templates — never a live DB copy.
- Only clean menu data: families, products, recipes, modifier links. Never sales,
  purchases, journal entries, accounts, cash boxes, kitchen orders, workers, customers.
- Fresh UUIDs on every apply (products, families, recipes), remapped links,
  quantity = 0, barcode = "", fresh sequential article_code per target tenant.
- Identity claims seeded just like POST /products so future PUT /products/{id} never 409s.
- Clear removes unused products permanently and archives ones that already have
  invoices, without ever touching financial collections.
"""
import logging
import re
import uuid
from datetime import datetime, timezone

from pymongo import UpdateOne
from pymongo.errors import DuplicateKeyError

from config.database import main_db, get_tenant_db

logger = logging.getLogger(__name__)

TEMPLATE_KEY = "pizzeria_v1"
DEFAULT_SOURCE_TENANT = "14b0bee5-94be-4c60-b9e9-cbd0243bbde3"

_PRODUCT_WHITELIST = (
    "name", "name_ar", "name_en", "description_ar", "description_en",
    "purchase_price", "wholesale_price", "retail_price", "super_wholesale_price",
    "tariff_a", "tariff_b", "tariff_c", "tariff_d",
    "low_stock_threshold", "unit_of_measure", "qty_per_package",
    "allow_online_payment", "fixed_price", "force_qty_entry", "force_price_entry",
    "tax_rate", "internal_notes", "color", "image_url", "images",
    "sold_by_weight", "use_average_price", "avg_cost",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _is_menu_item(p: dict) -> bool:
    return _f(p.get("retail_price")) > 0


def _cost_of(p: dict) -> float:
    if not p:
        return 0.0
    if p.get("use_average_price") and _f(p.get("avg_cost")) > 0:
        return _f(p.get("avg_cost"))
    return _f(p.get("purchase_price"))


def _norm_key(v: str) -> str:
    return (v or "").strip().casefold()


def _fam_label(fam: dict) -> str:
    return fam.get("name_en") or fam.get("name") or fam.get("name_ar") or ""





async def build_pizzeria_template(source_tenant_id: str = DEFAULT_SOURCE_TENANT) -> dict:
    """Build the curated static snapshot from a source restaurant tenant."""
    sdb = get_tenant_db(source_tenant_id)
    fams = await sdb.product_families.find({}, {"_id": 0}).to_list(2000)
    fam_by_id = {f["id"]: f for f in fams if f.get("id")}

    prod_q = {
        "is_active": {"$ne": False},
        "is_blocked": {"$ne": True},
        "archived": {"$ne": True},
        "deleted_at": {"$exists": False},
    }
    all_products = await sdb.products.find(prod_q, {"_id": 0}).to_list(10000)
    prod_by_id = {p["id"]: p for p in all_products if p.get("id")}

    recipes_all = await sdb.recipes.find({}, {"_id": 0}).to_list(10000)
    rec_by_pid = {}
    for r in recipes_all:
        if r.get("product_id") and r["product_id"] not in rec_by_pid:
            rec_by_pid[r["product_id"]] = r

    # 1) Menu items: active, non-blocked, retail_price > 0
    selected_ids = {p["id"] for p in all_products if _is_menu_item(p)}

    # 2) Expand closure over recipe components and modifier options so links resolve
    changed = True
    while changed:
        changed = False
        for pid in list(selected_ids):
            r = rec_by_pid.get(pid)
            for c in (r.get("components") or []) if r else []:
                cid = (c or {}).get("product_id")
                if cid and cid in prod_by_id and cid not in selected_ids:
                    selected_ids.add(cid)
                    changed = True
            for opt_id in _iter_modifier_pids(prod_by_id[pid]):
                if opt_id and opt_id in prod_by_id and opt_id not in selected_ids:
                    selected_ids.add(opt_id)
                    changed = True

    # Also include component products referenced by recipes of selected items even
    # if they were soft-hidden by flags (as long as they still exist in products).
    raw_all = await sdb.products.find({}, {"_id": 0}).to_list(10000)
    for p in raw_all:
        if p.get("id") and p["id"] in selected_ids and p["id"] not in prod_by_id:
            prod_by_id[p["id"]] = p

    # Families used by selected products
    used_fam_ids = []
    seen_f = set()
    for pid in selected_ids:
        fid = (prod_by_id[pid].get("family_id") or "")
        if fid and fid in fam_by_id and fid not in seen_f:
            seen_f.add(fid)
            used_fam_ids.append(fid)
    # Deterministic order: by family name then product name
    used_fam_ids.sort(key=lambda fid: (fam_by_id[fid].get("name_ar") or fam_by_id[fid].get("name") or ""))
    family_src_id_to_bkey = {fid: f"fam_{i}" for i, fid in enumerate(used_fam_ids)}

    ordered_pids = sorted(
        selected_ids,
        key=lambda pid: (
            0 if _is_menu_item(prod_by_id[pid]) else 1,
            prod_by_id[pid].get("family_id") or "",
            prod_by_id[pid].get("name_ar") or prod_by_id[pid].get("name_en") or "",
        ),
    )
    pid_to_bkey = {pid: f"p_{i}" for i, pid in enumerate(ordered_pids)}

    bp_families = []
    for fid in used_fam_ids:
        f = fam_by_id[fid]
        bp_families.append({
            "bkey": family_src_id_to_bkey[fid],
            "name": f.get("name") or f.get("name_en") or f.get("name_ar") or "",
            "name_ar": f.get("name_ar") or f.get("name") or "",
            "name_en": f.get("name_en") or f.get("name") or "",
            "name_fr": f.get("name_fr") or f.get("name_en") or f.get("name_ar") or "",
        })

    bp_products = []
    menu_bkeys = set()
    for pid in ordered_pids:
        p = prod_by_id[pid]
        doc = {k: p[k] for k in _PRODUCT_WHITELIST if k in p and p[k] is not None}
        doc["bkey"] = pid_to_bkey[pid]
        doc["family_bkey"] = family_src_id_to_bkey.get(p.get("family_id") or "")
        doc["is_menu_item"] = _is_menu_item(p)
        doc["has_recipe"] = pid in rec_by_pid
        # Store modifier option links as bkeys in blueprint for clean remap later
        clean_mg = []
        for mg in p.get("modifier_groups") or []:
            if not isinstance(mg, dict) or not mg.get("options"):
                continue
            opts = []
            for opt in mg.get("options") or []:
                if not isinstance(opt, dict) or not (opt.get("name") or opt.get("product_id")):
                    continue
                o = {k: opt[k] for k in ("name", "price_delta", "qty", "is_default") if k in opt}
                opid = opt.get("product_id")
                if opid and opid in pid_to_bkey:
                    o["product_bkey"] = pid_to_bkey[opid]
                opts.append(o)
            if opts:
                clean_mg.append({
                    "name": mg.get("name") or "",
                    "required": bool(mg.get("required", False)),
                    "max_select": int(mg.get("max_select") or 0),
                    "options": opts,
                })
        doc["modifier_groups"] = clean_mg
        doc["modifier_groups"] = clean_mg
        # Removable ingredients (strings only — never raw product ids)
        ri = p.get("removable_ingredients")
        if isinstance(ri, list):
            doc["removable_ingredients"] = [x for x in ri if isinstance(x, str) and x][:30]
        bp_products.append(doc)
        if doc["is_menu_item"]:
            menu_bkeys.add(doc["bkey"])

    bp_recipes = []
    comp_cost = {}
    for pid in ordered_pids:
        p = prod_by_id[pid]
        cost = _cost_of(p) or _f((rec_by_pid.get(pid) or {}).get("unit_cost"))
        comp_cost[pid_to_bkey[pid]] = cost
    for pid in ordered_pids:
        r = rec_by_pid.get(pid)
        if not r:
            continue
        comps = []
        for c in r.get("components") or []:
            cid = (c or {}).get("product_id")
            if not cid or cid not in pid_to_bkey:
                continue
            cbk = pid_to_bkey[cid]
            cu = comp_cost.get(cbk) or _f(c.get("unit_cost"))
            comps.append({
                "product_bkey": cbk,
                "product_name": c.get("product_name") or prod_by_id[cid].get("name_ar") or "",
                "quantity": _f(c.get("quantity")),
                "unit_cost": round(cu, 4),
            })
        out_qty = _f(r.get("output_qty")) or 1.0
        total_c = sum(x["quantity"] * x["unit_cost"] for x in comps)
        bp_recipes.append({
            "product_bkey": pid_to_bkey[pid],
            "name": r.get("name") or prod_by_id[pid].get("name_ar") or "",
            "output_qty": out_qty,
            "components": comps,
            "unit_cost": round(total_c / out_qty, 2),
        })

    # Menu families = families holding at least one menu item
    menu_fam_bkeys = sorted({
        d["family_bkey"] for d in bp_products if d.get("is_menu_item") and d.get("family_bkey")
    })
    needs_recipe = sum(1 for d in bp_products if d["is_menu_item"] and not d["has_recipe"])
    zero_cost_recipes = sum(1 for r in bp_recipes if r["unit_cost"] <= 0)

    snapshot = {
        "_id": TEMPLATE_KEY,
        "key": TEMPLATE_KEY,
        "label_ar": "قالب بيتزيريا نموذجي (مشتق ومعتمد من منيو قوسطو فوود)",
        "source_tenant_id": source_tenant_id,
        "built_at": _now(),
        "counts": {
            "families": len(bp_families),
            "menu_products": len(menu_bkeys),
            "component_products": len(bp_products) - len(menu_bkeys),
            "total_products": len(bp_products),
            "recipes": len(bp_recipes),
            "needs_recipe": needs_recipe,
            "zero_cost_recipes": zero_cost_recipes,
        },
        "menu_family_bkeys": menu_fam_bkeys,
        "families": bp_families,
        "products": bp_products,
        "recipes": bp_recipes,
    }
    await main_db.pizzeria_templates.replace_one({"_id": TEMPLATE_KEY}, snapshot, upsert=True)
    logger.info("pizzeria template built: %s", snapshot["counts"])
    return {k: v for k, v in snapshot.items() if k not in ("products", "families", "recipes")} | {"built": True}


def _iter_modifier_pids(mgroups):
    for mg in mgroups or []:
        if isinstance(mg, dict):
            for opt in mg.get("options") or []:
                if isinstance(opt, dict) and opt.get("product_id"):
                    yield opt["product_id"]


async def get_pizzeria_template_info() -> dict:
    doc = await main_db.pizzeria_templates.find_one({"_id": TEMPLATE_KEY})
    if not doc:
        return {"exists": False, "key": TEMPLATE_KEY}
    return {
        "exists": True,
        "key": TEMPLATE_KEY,
        "label_ar": doc.get("label_ar"),
        "source_tenant_id": doc.get("source_tenant_id"),
        "built_at": doc.get("built_at"),
        "counts": doc.get("counts") or {},
    }


async def _next_article_start(tdb) -> int:
    mx = 0
    async for d in tdb.products.find({"article_code": {"$regex": "^AR[0-9]+$"}}, {"article_code": 1}):
        m = re.match(r"^AR(\d+)$", str(d.get("article_code") or ""))
        if m:
            mx = max(mx, int(m.group(1)))
    return mx + 1


async def apply_pizzeria_template(tenant_id: str, apply_settings: bool = True) -> dict:
    if not tenant_id:
        raise ValueError("tenant_id required")
    tdb = get_tenant_db(tenant_id)
    existing_tpl = await tdb.products.count_documents({"template_key": TEMPLATE_KEY})
    if existing_tpl > 0:
        active_tpl = await tdb.products.count_documents({
            "template_key": TEMPLATE_KEY, "is_active": {"$ne": False}, "archived": {"$ne": True}
        })
        return {
            "ok": True,
            "already_applied": True,
            "tenant_id": tenant_id,
            "active_template_products": active_tpl,
            "total_template_products": existing_tpl,
            "message": "قالب البيتزيريا مطبّق مسبقاً على هذا المشترك — لم يتم تكرار أي صنف.",
        }

    snap = await main_db.pizzeria_templates.find_one({"_id": TEMPLATE_KEY})
    if not snap or not snap.get("products"):
        raise ValueError("قالب البيتزيريا غير مبني بعد — ابنِه أولاً من زر إعادة بناء القالب.")

    now_iso = _now()
    existing_fams = await tdb.product_families.find({}).to_list(2000)
    fam_by_norm = {}
    for ef in existing_fams:
        for k in (ef.get("name_ar"), ef.get("name_en"), ef.get("name")):
            nk = _norm_key(k)
            if nk and nk not in fam_by_norm:
                fam_by_norm[nk] = ef

    # Resolve families: reuse by name, else create with template_key marker
    fam_bkey_to_id = {}
    fam_bkey_to_doc = {}
    fam_created = []
    for bf in snap.get("families") or []:
        nk_ar = _norm_key(bf.get("name_ar"))
        nk_en = _norm_key(bf.get("name_en"))
        match = fam_by_norm.get(nk_ar) or fam_by_norm.get(nk_en)
        if match:
            fam_bkey_to_id[bf["bkey"]] = match["id"]
            fam_bkey_to_doc[bf["bkey"]] = match
        else:
            fid = str(uuid.uuid4())
            fdoc = {
                "id": fid,
                "name": bf.get("name") or bf.get("name_ar"),
                "name_ar": bf.get("name_ar"),
                "name_en": bf.get("name_en") or bf.get("name_ar"),
                "name_fr": bf.get("name_fr") or bf.get("name_en") or bf.get("name_ar"),
                "created_at": now_iso,
                "template_key": TEMPLATE_KEY,
            }
            await tdb.product_families.insert_one(dict(fdoc))
            fam_bkey_to_id[bf["bkey"]] = fid
            fam_bkey_to_doc[bf["bkey"]] = fdoc
            fam_created.append(fid)
            fam_by_norm[_norm_key(fdoc["name_ar"])] = fdoc
            fam_by_norm[_norm_key(fdoc["name_en"])] = fdoc

    # Existing product names and article codes in target
    used_names = set()
    async for p in tdb.products.find({}, {"name_ar": 1, "name_en": 1, "name": 1}):
        for k in (p.get("name_ar"), p.get("name_en"), p.get("name")):
            nk = _norm_key(k)
            if nk:
                used_names.add(nk)

    next_ar = await _next_article_start(tdb)

    # Pre-assign new product UUIDs for non-clashing products
    bkey_to_pid = {}
    skipped_names = []
    for bp in snap.get("products") or []:
        candidates = [bp.get("name_ar"), bp.get("name_en")]
        if any(_norm_key(c) and _norm_key(c) in used_names for c in candidates):
            skipped_names.append(bp.get("name_ar") or bp.get("name_en") or bp["bkey"])
            continue
        pid = str(uuid.uuid4())
        bkey_to_pid[bp["bkey"]] = pid
        for c in candidates:
            if _norm_key(c):
                used_names.add(_norm_key(c))

    # Build product docs + identity claims
    prod_docs = []
    claim_ops = []
    cost_by_bkey = {}
    for bp in snap.get("products") or []:
        bkey = bp["bkey"]
        if bkey not in bkey_to_pid:
            continue
        pid = bkey_to_pid[bkey]
        price_cost = _f(bp.get("purchase_price"))
        cost_by_bkey[bkey] = price_cost
        fdoc = fam_bkey_to_doc.get(bp.get("family_bkey")) or {}
        fid = fam_bkey_to_id.get(bp.get("family_bkey"))
        art_code = f"AR{next_ar:04d}"
        next_ar += 1

        # Remap modifier groups from blueprint product_bkey links
        mg_out = []
        for mg in bp.get("modifier_groups") or []:
            opts = []
            for opt in mg.get("options") or []:
                o = {k: v for k, v in opt.items() if k in ("name", "price_delta", "qty", "is_default")}
                target_pid = bkey_to_pid.get(opt.get("product_bkey"))
                if target_pid:
                    o["product_id"] = target_pid
                opts.append(o)
            if opts:
                mg_out.append({
                    "name": mg.get("name", ""),
                    "required": bool(mg.get("required", False)),
                    "max_select": int(mg.get("max_select") or 0),
                    "options": opts,
                })

        name_ar = bp.get("name_ar") or ""
        name_en = bp.get("name_en") or ""
        is_menu = bool(bp.get("is_menu_item"))
        pdoc = {
            "id": pid,
            "name": name_ar or name_en,
            "name_ar": name_ar,
            "name_en": name_en,
            "family_id": fid,
            "family_name": _fam_label(fdoc),
            "retail_price": _f(bp.get("retail_price")),
            "wholesale_price": _f(bp.get("wholesale_price")),
            "purchase_price": price_cost,
            "super_wholesale_price": _f(bp.get("super_wholesale_price")),
            "tariff_a": _f(bp.get("tariff_a")),
            "tariff_b": _f(bp.get("tariff_b")),
            "tariff_c": _f(bp.get("tariff_c")),
            "tariff_d": _f(bp.get("tariff_d")),
            "quantity": 0,
            "warehouse_stock_init": 0,
            "barcode": "",
            "additional_barcodes": [],
            "article_code": art_code,
            "unit_of_measure": bp.get("unit_of_measure") or "U",
            "low_stock_threshold": bp.get("low_stock_threshold", 10),
            "qty_per_package": bp.get("qty_per_package", 1),
            "is_active": True,
            "is_blocked": False,
            "allow_online_payment": bool(bp.get("allow_online_payment", False)),
            "fixed_price": bool(bp.get("fixed_price", False)),
            "force_qty_entry": bool(bp.get("force_qty_entry", False)),
            "force_price_entry": bool(bp.get("force_price_entry", False)),
            "sold_by_weight": bool(bp.get("sold_by_weight", False)),
            "use_average_price": bool(bp.get("use_average_price", False)),
            "avg_cost": _f(bp.get("avg_cost")),
            "tax_rate": bp.get("tax_rate", 0),
            "description_ar": bp.get("description_ar", ""),
            "description_en": bp.get("description_en", ""),
            "internal_notes": bp.get("internal_notes", ""),
            "color": bp.get("color", ""),
            "image_url": bp.get("image_url", ""),
            "images": bp.get("images") if isinstance(bp.get("images"), list) else [],
            "modifier_groups": mg_out,
            "removable_ingredients": bp.get("removable_ingredients") or [],
            "sizes": [],
            "variants": [],
            "has_variants": False,
            "brand_id": "",
            "brand_name": "",
            "serial_number_tracking": False,
            "is_non_stockable": bool(bp.get("is_non_stockable", True)) if not is_menu else bool(bp.get("is_non_stockable", False)),
            "template_key": TEMPLATE_KEY,
            "template_origin_bkey": bkey,
            "template_is_component": not is_menu,
            "needs_recipe_setup": bool(is_menu and not bp.get("has_recipe")),
            "created_at": now_iso,
            "updated_at": now_iso,
        }
        prod_docs.append(pdoc)
        for field, val in (("name_en", name_en), ("name_ar", name_ar)):
            cv = _norm_key(val)
            if cv:
                claim_ops.append(UpdateOne(
                    {"_id": f"{field}:{cv}"},
                    {"$setOnInsert": {"product_id": pid, "created_at": now_iso}},
                    upsert=True,
                ))

    inserted_pids = []
    for pdoc in prod_docs:
        try:
            await tdb.products.insert_one(dict(pdoc))
            inserted_pids.append(pdoc["id"])
        except DuplicateKeyError:
            # Race on article_code or claim — retry once with a fresh article_code
            next_ar = max(next_ar, await _next_article_start(tdb))
            pdoc["article_code"] = f"AR{next_ar:04d}"
            next_ar += 1
            try:
                await tdb.products.insert_one(dict(pdoc))
                inserted_pids.append(pdoc["id"])
            except Exception as exc:
                logger.warning("pizzeria template product insert skipped %s: %s", pdoc.get("name_ar"), exc)

    for i in range(0, len(claim_ops), 200):
        try:
            await tdb.product_identity_claims.bulk_write(claim_ops[i:i + 200], ordered=False)
        except Exception:
            pass

    # Insert recipes (only for inserted products, no duplicate per product)
    rec_docs = []
    needs_cost_review = 0
    for br in snap.get("recipes") or []:
        new_pid = bkey_to_pid.get(br.get("product_bkey"))
        if not new_pid or new_pid not in inserted_pids:
            continue
        comps = []
        for c in br.get("components") or []:
            cpid = bkey_to_pid.get(c.get("product_bkey"))
            if not cpid:
                continue
            cu = cost_by_bkey.get(c.get("product_bkey")) or _f(c.get("unit_cost"))
            comps.append({
                "product_id": cpid,
                "product_name": c.get("product_name") or "",
                "quantity": _f(c.get("quantity")),
                "unit_cost": round(cu, 4),
            })
        out_qty = _f(br.get("output_qty")) or 1.0
        unit_cost = round(sum(c["quantity"] * c["unit_cost"] for c in comps) / out_qty, 2) if comps else 0.0
        if unit_cost <= 0:
            needs_cost_review += 1
        rec_docs.append({
            "_id": f"rcp_{new_pid}",
            "id": f"rcp_{uuid.uuid4().hex[:12]}",
            "product_id": new_pid,
            "name": br.get("name") or "وصفة",
            "output_qty": out_qty,
            "components": comps,
            "unit_cost": unit_cost,
            "template_key": TEMPLATE_KEY,
            "needs_cost_review": unit_cost <= 0,
            "created_at": now_iso,
            "updated_at": now_iso,
        })

    recipes_inserted = 0
    for rdoc in rec_docs:
        try:
            await tdb.recipes.update_one({"product_id": rdoc["product_id"]}, {"$setOnInsert": rdoc}, upsert=True)
            recipes_inserted += 1
        except DuplicateKeyError:
            pass

    # Flag zero-cost recipes on products too for owner visibility
    if needs_cost_review:
        zero_pids = [r["product_id"] for r in rec_docs if r.get("needs_cost_review")]
        if zero_pids:
            await tdb.products.update_many({"id": {"$in": zero_pids}}, {"$set": {"needs_cost_review": True}})

    settings_applied = False
    if apply_settings:
        # Visible menu family IDs = families holding at least one inserted menu item
        menu_fam_bkeys = set(snap.get("menu_family_bkeys") or [])
        visible_new = []
        seen_v = set()
        for bp in snap.get("products") or []:
            fbk = bp.get("family_bkey")
            if bp.get("is_menu_item") and fbk in menu_fam_bkeys and fbk not in seen_v:
                fid = fam_bkey_to_id.get(fbk)
                if fid:
                    seen_v.add(fbk)
                    visible_new.append(fid)

        existing_os = await tdb.restaurant_settings.find_one({"_id": "order_settings"}) or {}
        prev_vis = [x for x in (existing_os.get("visible_family_ids") or []) if isinstance(x, str)]
        merged_vis = prev_vis + [x for x in visible_new if x not in prev_vis]

        await tdb.restaurant_settings.update_one(
            {"_id": "order_settings"},
            {"$set": {
                "payment_mode": "postpaid",
                "require_open_session": False,
                "auto_serve_minutes": 45,
                "visible_family_ids": merged_vis,
                "updated_at": now_iso,
            }},
            upsert=True,
        )
        existing_ks = await tdb.restaurant_settings.find_one({"_id": "kiosk_settings"}) or {}
        await tdb.restaurant_settings.update_one(
            {"_id": "kiosk_settings"},
            {"$set": {
                "enabled": True,
                "counter_name": existing_ks.get("counter_name") or "كشك",
                "require_phone": False,
                "updated_at": now_iso,
            }},
            upsert=True,
        )
        # Flexible recipe mode: sales never block on ingredient stock shortages
        await tdb.settings.update_one(
            {"id": "general"},
            {"$set": {"auto_consume_recipe": True, "updated_at": now_iso}},
            upsert=True,
        )
        # Ensure restaurant & production modules enabled on tenant feature overrides
        try:
            await main_db.saas_tenants.update_one(
                {"id": tenant_id},
                {"$set": {
                    "features_override.restaurant": True,
                    "features_override.production": True,
                    "template_applied": TEMPLATE_KEY,
                    "template_applied_at": now_iso,
                }},
            )
        except Exception as exc:
            logger.warning("tenant features_override update non-fatal: %s", exc)
        settings_applied = True

    logger.info(
        "pizzeria template applied to %s: products=%d recipes=%d families_created=%d skipped_names=%d",
        tenant_id, len(inserted_pids), recipes_inserted, len(fam_created), len(skipped_names),
    )
    return {
        "ok": True,
        "already_applied": False,
        "tenant_id": tenant_id,
        "products_added": len(inserted_pids),
        "recipes_added": recipes_inserted,
        "families_created": len(fam_created),
        "families_reused": len(fam_bkey_to_id) - len(fam_created),
        "skipped_existing_names": skipped_names,
        "needs_recipe_setup": sum(1 for bp in snap.get("products") or [] if bp.get("is_menu_item") and not bp.get("has_recipe") and bp["bkey"] in bkey_to_pid),
        "needs_cost_review": needs_cost_review,
        "settings_applied": settings_applied,
    }


async def get_tenant_template_status(tenant_id: str) -> dict:
    tdb = get_tenant_db(tenant_id)
    total = await tdb.products.count_documents({"template_key": TEMPLATE_KEY})
    active = await tdb.products.count_documents({
        "template_key": TEMPLATE_KEY, "is_active": {"$ne": False}, "archived": {"$ne": True}
    })
    return {
        "has_template": active > 0,
        "active_template_products": active,
        "total_template_products": total,
    }


async def clear_pizzeria_template(tenant_id: str) -> dict:
    tdb = get_tenant_db(tenant_id)
    docs = await tdb.products.find({"template_key": TEMPLATE_KEY}, {"id": 1, "family_id": 1, "is_active": 1}).to_list(10000)
    if not docs:
        return {"deleted": 0, "archived": 0, "families_removed": 0, "message": "لا توجد أصناف قالب نموذجية في حسابك."}

    pids = [d["id"] for d in docs if d.get("id")]
    # Products referenced in sales or purchases must be archived, never hard-deleted
    referenced = set()
    for coll in ("sales", "purchases"):
        async for doc in tdb[coll].find({"items.product_id": {"$in": pids}}, {"items": 1}):
            for it in doc.get("items") or []:
                ipid = (it or {}).get("product_id")
                if ipid in set(pids):
                    referenced.add(ipid)
    # Also protect products used as recipe components by NON-template recipes
    async for r in tdb.recipes.find({"product_id": {"$nin": pids}, "components.product_id": {"$in": pids}}, {"components": 1}):
        for c in r.get("components") or []:
            cid = (c or {}).get("product_id")
            if cid in pids:
                referenced.add(cid)

    hard_ids = [pid for pid in pids if pid not in referenced]
    arch_ids = [pid for pid in pids if pid in referenced]

    deleted = 0
    if hard_ids:
        res = await tdb.products.delete_many({"id": {"$in": hard_ids}, "template_key": TEMPLATE_KEY})
        deleted = res.deleted_count
        await tdb.recipes.delete_many({"product_id": {"$in": hard_ids}})
        await tdb.product_identity_claims.delete_many({"product_id": {"$in": hard_ids}})
        await tdb.price_history.delete_many({"product_id": {"$in": hard_ids}})
        await tdb.store_products.delete_many({"product_id": {"$in": hard_ids}})
        await tdb.warehouse_stock.delete_many({"product_id": {"$in": hard_ids}})

    archived = 0
    if arch_ids:
        res = await tdb.products.update_many(
            {"id": {"$in": arch_ids}, "template_key": TEMPLATE_KEY},
            {"$set": {
                "is_active": False,
                "is_blocked": True,
                "archived": True,
                "template_cleared": True,
                "updated_at": _now(),
            }},
        )
        archived = res.modified_count

    # Remove template-marked families only when they hold zero remaining products
    tpl_fams = await tdb.product_families.find({"template_key": TEMPLATE_KEY}, {"id": 1}).to_list(2000)
    fams_removed = 0
    removed_fam_ids = []
    for f in tpl_fams:
        fid = f.get("id")
        if not fid:
            continue
        rem = await tdb.products.count_documents({"family_id": fid})
        if rem == 0:
            await tdb.product_families.delete_one({"id": fid, "template_key": TEMPLATE_KEY})
            fams_removed += 1
            removed_fam_ids.append(fid)

    # Reset visible_family_ids so owner sees ALL their own families after clearing
    os_doc = await tdb.restaurant_settings.find_one({"_id": "order_settings"})
    if os_doc is not None:
        cur_vis = os_doc.get("visible_family_ids") or []
        # Remove template family ids from visible list; if nothing else remains, set [] (show all)
        clean_vis = [x for x in cur_vis if x not in set(removed_fam_ids)]
        # If only template families were visible (or list becomes empty), reset to [] = show all
        new_vis = [] if not clean_vis else clean_vis
        await tdb.restaurant_settings.update_one({"_id": "order_settings"}, {"$set": {"visible_family_ids": new_vis}})

    logger.info("pizzeria template cleared for %s: deleted=%d archived=%d families_removed=%d",
                tenant_id, deleted, archived, fams_removed)
    return {
        "deleted": deleted,
        "archived": archived,
        "families_removed": fams_removed,
        "message": f"تم حذف {deleted} صنف نموذجي نهائياً وإخفاء {archived} صنف مرتبط بفواتير دون المساس بالفواتير.",
    }
