#!/usr/bin/env python3
"""P647 probe/auditor — «المبيعات والزبائن» wave 11.

OpenAPI<->matrix comparison: zero uncovered operations in the domain (the
candidate surfaces were all covered by feature/API rows from p494-p503 but
NEVER deep-audited by the doctrine waves). The wave deepens the surfaces the
earlier doctrines did NOT reach:
  backend/routes/marketplace_routes.py   (public regex, publish poison walls,
                                          /my orphan+cap, order stored price)
  backend/routes/rental_routes.py        (stuck closing claim, stored-poison
                                          reads, cashier parity, ecom box,
                                          NaN money write, legacy paid_amount)
  backend/routes/bookings_routes.py      (cashier deposit parity, stats poison,
                                          caps)
  backend/routes/daily_sessions_routes.py (close window money caps)
  backend/routes/gift_cards_routes.py    (transactions cap)
  backend/routes/orders_routes.py        (skip/limit unvalidated)

Defect classes (all measured pre-patch, re-measured post-patch):
  D1  GET /api/marketplace/catalog?q=[ — PUBLIC unauthenticated surface with
      a raw unescaped $regex -> driver crash 500 (p580-003/P646-004 doctrine)
  D2a publish: float() raw on stored retail_price (legacy text) -> ValueError 500
  D2b publish: NaN margin_pct slips the <0/>200 guard -> NaN price STORED in
      the tenant listing and fanned out to the central catalog (stored poison
      write, P635 class)
  D3  /my listings: orphan listing WITHOUT product_id -> KeyError 500 blinds
      the whole list (P646-003 class) + silent cap to_list(500)
  D4  place order on a catalog row with STORED NaN price -> float() passes
      (NaN<=0 is False) -> stock deducted, order stored with NaN total, then
      the strict-JSON response dies (write-then-500, p605-001 class);
      D4b: stored TEXT price -> ValueError 500
  D5  rental close: the "closing" claim fires BEFORE float(c["rate"]) /
      _parse_day(c["end_date"]) — stored poison => 500/400 AND the contract
      is stuck in "closing" forever (p494c claim-revert class)
  D6  rental stored-poison reads: list blinded 400 by malformed end_date;
      stats 500 on payment without amount (KeyError) / NaN amount (strict
      JSON); extend 500 on text rate; payment on a legacy contract WITHOUT
      paid_amount -> 500 (KeyError inside the tx); NaN money write on asset
      create / contract create (rate/initial/deposit NaN stored, box NaN)
  D7  cashier parity on the UI-hidden rentals module (P646-006/007 class):
      create/payment/close MOVE MONEY with require_tenant; reads expose it
  D8  cashier deposit parity on UI-hidden bookings: create_booking posts the
      deposit journal + moves the box with get_current_user
  D9  bookings stats: malformed stored start/end -> fromisoformat ValueError
      500 blinds the whole stats (P635 class)
  D10 daily-sessions close: the window aggregation reads to_list(1000) sales
      and to_list(1000) debt txs — a session with 1005 sales is silently
      under-reported (money undercount, P646-002 class on a money surface)
  D11 silent-cap family: marketplace/my 500, rental assets/contracts/stats
      1000, bookings resources 500 / list 1000 / stats 500, sessions list
      100 / summary 500, gift-card transactions 200
  D12 orders list: skip=-1 -> ValueError 500; limit unbounded (no ceiling)
  D13 rental _add_cash accepts an ecom (store-wallet) box — the bookings
      doctrine (P503) and P645-004 reject carrier/ecom boxes for money moves

MODE=red   -> PASS means the defect REPRODUCED (pre-patch proof)
MODE=green -> PASS means the defect is FIXED (official post-patch auditor)
"""
import asyncio
import json
import math
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
import httpx
import jwt

sys.path.insert(0, "/app")
from config.database import client, main_db  # noqa: E402
from core.db_naming import resolve_db_name  # noqa: E402
from utils.jwt_config import ALGORITHM, SECRET_KEY  # noqa: E402

if os.environ.get("APP_ENV") != "staging":
    raise RuntimeError("staging only")

MODE = os.environ.get("MODE", "red")  # red | green
BASE = "http://localhost:8001"
TAG = "TEST-P647"
RUN = uuid.uuid4().hex[:8]
U = lambda n: f"{TAG}-{n}-{RUN}"  # noqa: E731
CHECKS, FAILED = [], []
PW_HASH = bcrypt.hashpw(b"P647Probe!23", bcrypt.gensalt()).decode()


def check(code, ok, detail=""):
    CHECKS.append(code)
    if not ok:
        FAILED.append(code)
    print(f"{'PASS' if ok else 'FAIL'} {code} {detail}", flush=True)


def now():
    return datetime.now(timezone.utc).isoformat()


def mktok(sub, role, tenant_id):
    payload = {"sub": sub, "role": role, "pwv": 0, "type": "tenant",
               "tenant_id": tenant_id,
               "exp": datetime.now(timezone.utc).timestamp() + 7200}
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def req(method, path, token=None, body=None, params=None):
    h = {}
    if token:
        h["Authorization"] = "Bearer " + token
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False, allow_nan=False)
        h["Content-Type"] = "application/json"
    try:
        with httpx.Client(base_url=BASE, timeout=180) as c:
            r = c.request(method, path, headers=h, content=data, params=params)
    except Exception as e:
        return -1, {"exc": str(e)[:200]}
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {"_unparsable": True}


def req_raw(method, path, token, raw):
    """Send a hand-built JSON body (carries NaN/Inf literals)."""
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    try:
        with httpx.Client(base_url=BASE, timeout=180) as c:
            r = c.request(method, path, headers=h, content=raw.encode())
    except Exception as e:
        return -1, {"exc": str(e)[:200]}
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {"_unparsable": True}


# ts sound / tm marketplace / tmo my-orphan+caps / trs rental stuck-close /
# trp rental poison reads / trcap rental caps / trc rental cashier /
# tre rental ecom box / tbk bookings cashier / tbs bookings caps+poison /
# tds sessions caps / tgc gift tx cap / tod orders / tx isolation
T = {k: U(k) for k in ("ts", "tm", "tmo", "trs", "trp", "trcap", "trc",
                       "tre", "tbk", "tbs", "tds", "tgc", "tod", "tx")}
TOK, DB, IDS = {}, {}, {}


async def _drop(tid):
    await main_db.saas_tenants.delete_many({"id": tid})
    try:
        await client.drop_database(resolve_db_name(tid))
    except Exception:
        pass


async def _mk_tenant(key, cashier=False, rental=True):
    tid = T[key]
    await _drop(tid)
    doc = {
        "id": tid, "name": f"{TAG} {key}", "company_name": TAG,
        "email": f"{key}-{RUN}@p647.local", "password": PW_HASH,
        "is_active": True, "status": "active", "database_initialized": True,
        "created_at": now(), "db_name": resolve_db_name(tid)}
    # OPT_IN gates default OFF — fixture tenants exercise rental (opt-in) and
    # gift-cards/marketplace (ecommerce_hub gate), so enable the full opt-in
    # set for every fixture (same obstacle class as P646's production gate)
    doc["features_override"] = {"rental": True, "ecommerce_hub": True,
                                "restaurant": True, "production": True,
                                "real_estate_crm": True}
    await main_db.saas_tenants.insert_one(doc)
    tdb = client[resolve_db_name(tid)]
    DB[key] = tdb
    uid = U(f"adm-{key}")
    await tdb.users.insert_one({
        "id": uid, "name": f"{TAG} adm-{key}", "role": "admin",
        "email": f"adm-{key}-{RUN}@p647.local", "is_active": True,
        "password": PW_HASH, "hashed_password": PW_HASH,
        "password_version": 0, "created_at": now()})
    TOK[key] = mktok(uid, "admin", tid)
    IDS[f"uid-{key}"] = uid
    if cashier:
        cid = U(f"csh-{key}")
        await tdb.users.insert_one({
            "id": cid, "name": f"{TAG} csh-{key}", "role": "cashier",
            "email": f"csh-{key}-{RUN}@p647.local", "is_active": True,
            "password": PW_HASH, "hashed_password": PW_HASH,
            "password_version": 0, "created_at": now()})
        TOK[f"csh-{key}"] = mktok(cid, "cashier", tid)
    return tdb


async def _mk_product(key, name, qty, price=10.0, retail=20.0):
    body = {"name_en": name, "name_ar": name, "quantity": qty,
            "purchase_price": price, "retail_price": retail}
    sc, j = req("POST", "/api/products", TOK[key], body)
    assert sc == 201, (key, name, sc, j)
    return j["id"]


async def _mk_asset(key, name, daily=100.0, monthly=0.0, token_key=None):
    sc, j = req("POST", "/api/rentals/assets", TOK[token_key or key],
                {"type": "car", "name": name, "daily_rate": daily,
                 "monthly_rate": monthly})
    assert sc == 201, (key, name, sc, j)
    return j["id"]


async def _seed_box(key, box_id="cash", balance=10000.0, btype="cash"):
    await DB[key].cash_boxes.delete_many({"id": box_id})
    await DB[key].cash_boxes.insert_one({
        "id": box_id, "name": f"{TAG} box {box_id}", "name_fr": box_id,
        "type": btype, "balance": balance, "created_at": now()})


async def _box_balance(key, box_id="cash"):
    b = await DB[key].cash_boxes.find_one({"id": box_id}, {"_id": 0})
    return (b or {}).get("balance")


async def _mk_contract_db(key, cid, asset_id, **over):
    doc = {
        "id": cid, "code": f"RNT-X-{RUN}-{cid[-4:]}",
        "asset_id": asset_id, "asset_name": f"{TAG} asset",
        "asset_type": "car", "asset_reference": "",
        "customer_id": None, "customer_name": "زبون نقدي",
        "start_date": (datetime.now(timezone.utc).date()
                       - timedelta(days=2)).isoformat(),
        "end_date": (datetime.now(timezone.utc).date()
                     + timedelta(days=2)).isoformat(),
        "rate_type": "daily", "rate": 100.0, "periods": 4,
        "expected_total": 100.0, "late_fee": 0.0, "total_due": 100.0,
        "paid_amount": 0.0, "deposit_amount": 0.0, "deposit_status": "none",
        "payments": [], "status": "active", "notes": "",
        "created_at": now(), "updated_at": now(), "created_by": TAG}
    doc.update(over)
    await DB[key].rental_contracts.insert_one(doc)
    return doc


async def _purge_all_tagged():
    """Drop EVERY TEST-P647 leftover (this run + earlier crashed runs) —
    tenant docs, their databases, and the tagged main_db catalog rows."""
    stale = await main_db.saas_tenants.find(
        {"name": {"$regex": f"^{TAG}"}}, {"_id": 0, "id": 1, "db_name": 1}
    ).to_list(None)
    for t in stale:
        try:
            await client.drop_database(t.get("db_name") or
                                       resolve_db_name(t["id"]))
        except Exception:
            pass
    await main_db.saas_tenants.delete_many({"name": {"$regex": f"^{TAG}"}})
    await main_db.marketplace_catalog.delete_many(
        {"tenant_id": {"$regex": f"^{TAG}"}})
    await main_db.marketplace_orders.delete_many(
        {"tenant_id": {"$regex": f"^{TAG}"}})


async def setup():
    await _purge_all_tagged()
    for k in T:
        await _mk_tenant(k, cashier=(k in ("trc", "tbk")))

    # ---------------- TS: sound fixtures (cash box for money surfaces)
    await _seed_box("ts", "cash", 10000.0)
    IDS["p_sound"] = await _mk_product("ts", f"SoundMP-{RUN}", 50, retail=100.0)

    # ---------------- TM: marketplace sound products + catalog poison rows
    IDS["p_tm"] = await _mk_product("tm", f"TMPub-{RUN}", 10, retail=100.0)
    IDS["p_tm_nan"] = await _mk_product("tm", f"TMNan-{RUN}", 10, retail=100.0)
    # product with a legacy TEXT retail_price (stored poison)
    IDS["p_tm_text"] = U("p-tm-text")
    await DB["tm"].products.insert_one({
        "id": IDS["p_tm_text"], "name_en": f"TMText-{RUN}",
        "name_ar": f"TMText-{RUN}", "quantity": 5, "purchase_price": 1,
        "retail_price": "نص-موروث", "created_at": now()})
    # order-flow products (stock guard measurements); the central catalog
    # rows are seeded lazily inside D4/D4b (a stored NaN price blinds the
    # public catalog itself — keeping them out of setup preserves the
    # BOUND/D1 measurements)
    IDS["p_tm_ord_nan"] = await _mk_product("tm", f"TMOrdN-{RUN}", 10,
                                            retail=50.0)
    IDS["p_tm_ord_txt"] = await _mk_product("tm", f"TMOrdT-{RUN}", 10,
                                            retail=50.0)

    # ---------------- TMO: /my orphan listing + cap seeding (505 active)
    IDS["p_tmo"] = await _mk_product("tmo", f"TMOP-{RUN}", 5, retail=10.0)
    await DB["tmo"].marketplace_listings.insert_many([
        {"id": U(f"tmo-l{i}"), "product_id": IDS["p_tmo"], "margin_pct": 0,
         "marketplace_price": 10, "active": True, "published_at": now(),
         "published_by": TAG, "created_at": now()} for i in range(505)])
    # orphan listing WITHOUT product_id (legacy)
    await DB["tmo"].marketplace_listings.insert_one({
        "id": U("tmo-orphan"), "margin_pct": 0, "marketplace_price": 5,
        "active": True, "published_at": now(), "published_by": TAG,
        "created_at": now()})

    # ---------------- TRS: rental stuck-close (claim before compute)
    await _seed_box("trs", "cash", 1000.0)
    IDS["a_trs1"] = U("a-trs1")
    await DB["trs"].rental_assets.insert_one({
        "id": IDS["a_trs1"], "type": "car", "name": f"TRSA1-{RUN}",
        "daily_rate": 100, "monthly_rate": 0, "deposit_default": 0,
        "status": "rented", "created_at": now(), "updated_at": now()})
    # c1: valid dates, TEXT rate -> ValueError AFTER the claim
    await _mk_contract_db("trs", U("c-trs1"), IDS["a_trs1"],
                          end_date=(datetime.now(timezone.utc).date()
                                    - timedelta(days=1)).isoformat(),
                          rate="نص-موروث")
    IDS["c_trs1"] = U("c-trs1")
    IDS["a_trs2"] = U("a-trs2")
    await DB["trs"].rental_assets.insert_one({
        "id": IDS["a_trs2"], "type": "car", "name": f"TRSA2-{RUN}",
        "daily_rate": 100, "monthly_rate": 0, "deposit_default": 0,
        "status": "rented", "created_at": now(), "updated_at": now()})
    # c2: malformed stored end_date -> 400 AFTER the claim (stuck)
    await _mk_contract_db("trs", U("c-trs2"), IDS["a_trs2"],
                          end_date="تاريخ-فاسد")
    IDS["c_trs2"] = U("c-trs2")
    # c3: TEXT rate, future end — extend path
    IDS["a_trs3"] = U("a-trs3")
    await DB["trs"].rental_assets.insert_one({
        "id": IDS["a_trs3"], "type": "car", "name": f"TRSA3-{RUN}",
        "daily_rate": 100, "monthly_rate": 0, "deposit_default": 0,
        "status": "rented", "created_at": now(), "updated_at": now()})
    await _mk_contract_db("trs", U("c-trs3"), IDS["a_trs3"], rate="نص-موروث")
    IDS["c_trs3"] = U("c-trs3")

    # ---------------- TRP: rental poison reads (list blind + stats poison)
    await _seed_box("trp", "cash", 1000.0)
    IDS["a_trp"] = await _mk_asset("trp", f"TRPA-{RUN}")
    # sound contract for green assertions
    await _mk_contract_db("trp", U("c-trp-ok"), IDS["a_trp"], status="closed",
                          payments=[{"id": U("pay-ok"), "amount": 7.0,
                                     "kind": "rent", "created_at": now(),
                                     "created_by": TAG}])
    # list blind: active contract with malformed end_date
    await _mk_contract_db("trp", U("c-trp-bad"), IDS["a_trp"],
                          end_date="تاريخ-فاسد")
    # stats poison: payment WITHOUT amount + payment with NaN amount
    await _mk_contract_db("trp", U("c-trp-p1"), IDS["a_trp"], status="closed",
                          payments=[{"id": U("pay-noamt"), "kind": "rent",
                                     "created_at": now(), "created_by": TAG}])
    await _mk_contract_db("trp", U("c-trp-p2"), IDS["a_trp"], status="closed",
                          payments=[{"id": U("pay-nan"), "amount": float("nan"),
                                     "kind": "rent", "created_at": now(),
                                     "created_by": TAG}])
    # legacy contract WITHOUT paid_amount (payment path)
    leg = await _mk_contract_db("trp", U("c-trp-leg"), IDS["a_trp"])
    await DB["trp"].rental_contracts.update_one(
        {"id": leg["id"]}, {"$unset": {"paid_amount": ""}})
    IDS["c_trp_leg"] = leg["id"]

    # ---------------- TRCAP: rental caps (1005 assets / 1005 contracts)
    await DB["trcap"].rental_assets.insert_many([
        {"id": U(f"tc-a{i}"), "type": "car", "name": f"{TAG} tc-a{i}",
         "daily_rate": 1, "monthly_rate": 0, "deposit_default": 0,
         "status": "available", "created_at": now(), "updated_at": now()}
        for i in range(1005)])
    await DB["trcap"].rental_contracts.insert_many([
        {"id": U(f"tc-c{i}"), "code": f"RNT-C-{RUN}-{i:05d}",
         "asset_id": "bulk", "asset_name": "bulk", "asset_type": "car",
         "customer_id": None, "customer_name": "bulk",
         "start_date": "2026-12-01", "end_date": "2026-12-02",
         "rate_type": "daily", "rate": 1, "periods": 1,
         "expected_total": 1, "late_fee": 0, "total_due": 1,
         "paid_amount": 1, "deposit_amount": 0, "deposit_status": "none",
         "payments": [{"id": U(f"tc-p{i}"), "amount": 1.0, "kind": "rent",
                       "created_at": now(), "created_by": TAG}],
         "status": "closed", "notes": "", "created_at": now(),
         "updated_at": now(), "created_by": TAG} for i in range(1005)])

    # ---------------- TRC: rental cashier parity
    await _seed_box("trc", "cash", 1000.0)
    IDS["a_trc"] = U("a-trc")
    await DB["trc"].rental_assets.insert_one({
        "id": IDS["a_trc"], "type": "car", "name": f"TRCA-{RUN}",
        "daily_rate": 100, "monthly_rate": 0, "deposit_default": 0,
        "status": "available", "created_at": now(), "updated_at": now()})
    IDS["a_trc2"] = U("a-trc2")
    await DB["trc"].rental_assets.insert_one({
        "id": IDS["a_trc2"], "type": "car", "name": f"TRCA2-{RUN}",
        "daily_rate": 100, "monthly_rate": 0, "deposit_default": 0,
        "status": "rented", "created_at": now(), "updated_at": now()})
    await _mk_contract_db("trc", U("c-trc"), IDS["a_trc2"],
                          deposit_amount=100.0, deposit_status="held")
    IDS["c_trc"] = U("c-trc")

    # ---------------- TRE: rental ecom box
    await _seed_box("tre", "ecom_store", 500.0, btype="ecom")
    IDS["a_tre"] = U("a-tre")
    await DB["tre"].rental_assets.insert_one({
        "id": IDS["a_tre"], "type": "car", "name": f"TREA-{RUN}",
        "daily_rate": 100, "monthly_rate": 0, "deposit_default": 0,
        "status": "rented", "created_at": now(), "updated_at": now()})
    await _mk_contract_db("tre", U("c-tre"), IDS["a_tre"])
    IDS["c_tre"] = U("c-tre")

    # ---------------- TBK: bookings cashier parity
    await _seed_box("tbk", "cash", 1000.0)
    sc, j = req("POST", "/api/bookings/resources", TOK["tbk"],
                {"name": f"TBKR-{RUN}", "type": "room"})
    assert sc == 201, (sc, j)
    IDS["r_tbk"] = j["id"]

    # ---------------- TBS: bookings caps + stats poison
    await DB["tbs"].booking_resources.insert_many([
        {"id": U(f"tbs-r{i}"), "name": f"{TAG} tbs-r{i}", "type": "room",
         "capacity": 1, "color": "#3b82f6", "notes": "", "active": True,
         "created_at": now(), "created_by": TAG} for i in range(505)])
    far = (datetime.now(timezone.utc) + timedelta(days=400)).isoformat()
    far2 = (datetime.now(timezone.utc) + timedelta(days=400, hours=1)
            ).isoformat()
    await DB["tbs"].bookings.insert_many([
        {"id": U(f"tbs-b{i}"), "code": f"BKG-X-{RUN}-{i:05d}",
         "resource_id": "bulk-x", "resource_name": "bulk",
         "resource_type": "room", "customer_name": "bulk",
         "customer_phone": "", "start": far, "end": far2, "status": "booked",
         "deposit": 0, "deposit_paid": False, "deposit_refunded": False,
         "notes": "", "created_at": now(), "created_by": TAG}
        for i in range(1005)])
    # poisoned booking: interval lexicographically INSIDE the stats window
    first_res = U("tbs-r0")
    await DB["tbs"].bookings.insert_one({
        "id": U("tbs-bad"), "code": f"BKG-BAD-{RUN}", "resource_id": first_res,
        "resource_name": "bad", "resource_type": "room",
        "customer_name": "bad", "customer_phone": "",
        "start": "2027-01-10T25:00:00Z", "end": "2027-01-10T26:00:00Z",
        "status": "booked", "deposit": 0, "deposit_paid": False,
        "deposit_refunded": False, "notes": "", "created_at": now(),
        "created_by": TAG})

    # ---------------- TDS: sessions caps + close undercount
    uid = IDS["uid-tds"]
    uname = f"{TAG} adm-tds"
    await DB["tds"].daily_sessions.insert_many([
        {"id": U(f"tds-s{i}"), "code": f"S-X-{RUN}-{i:05d}", "user_id": uid,
         "user_name": uname, "opening_cash": 0, "closing_cash": 0,
         "opened_at": now(), "closed_at": now(), "total_sales": 0,
         "cash_sales": 0, "credit_sales": 0, "sales_count": 0,
         "status": "closed", "notes": "", "created_by": uname}
        for i in range(505)])
    win = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    await DB["tds"].sales.insert_many([
        {"id": U(f"tds-sale{i}"), "employee_id": uid, "created_by": uname,
         "created_at": win, "status": "completed", "payment_method": "cash",
         "total": 10, "paid_amount": 10, "remaining": 0, "items": []}
        for i in range(1005)])
    await DB["tds"].transactions.insert_many([
        {"id": U(f"tds-tx{i}"), "reference_type": "debt_payment",
         "cash_box_id": "cash", "type": "income", "amount": 1,
         "created_by": uname, "created_at": win} for i in range(1005)])
    # the open session for the close-undercount measurement (via API)
    opened_at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    sc, j = req("POST", "/api/daily-sessions", TOK["tds"],
                {"opening_cash": 0, "opened_at": opened_at})
    assert sc in (200, 201), (sc, j)
    IDS["sess_tds"] = j["id"]

    # ---------------- TGC: gift-card transactions cap
    sc, j = req("POST", "/api/gift-cards", TOK["tgc"], {"balance": 100})
    assert sc == 201, (sc, j)
    IDS["gc_tgc"] = j["id"]
    await DB["tgc"].gift_card_transactions.insert_many([
        {"id": U(f"tgc-t{i}"), "card_id": IDS["gc_tgc"],
         "card_code": j["code"], "type": "topup", "amount": 1,
         "balance_after": 1, "sale_id": None, "notes": "",
         "created_by": TAG, "created_at": now()} for i in range(205)])

    # ---------------- TOD: orders params
    for i in range(3):
        sc, j = req("POST", "/api/orders", TOK["tod"],
                    {"code": f"ORD-{RUN}-{i}", "status": "new", "total": i})
        assert sc in (200, 201), (sc, j)

    # ---------------- TX: isolation (own asset + resource only)
    IDS["a_tx"] = await _mk_asset("tx", f"TXA-{RUN}")
    sc, j = req("POST", "/api/bookings/resources", TOK["tx"],
                {"name": f"TXR-{RUN}", "type": "room"})
    assert sc == 201, (sc, j)
    IDS["r_tx"] = j["id"]


# ------------------------------------------------------- standard boundaries
async def boundaries():
    anon = [("GET", "/api/marketplace/my"), ("GET", "/api/rentals/assets"),
            ("GET", "/api/rentals/contracts"), ("GET", "/api/rentals/stats"),
            ("GET", "/api/bookings"), ("GET", "/api/daily-sessions"),
            ("GET", "/api/gift-cards"), ("GET", "/api/orders")]
    n = 0
    for m, p in anon:
        sc, _ = req(m, p)
        n += (sc == 401)
    check("BOUND-ANON-401", n == len(anon), f"{n}/{len(anon)}")
    # the catalog + order placement are PUBLIC by design (mall frontend)
    sc, _ = req("GET", "/api/marketplace/catalog")
    check("BOUND-PUBLIC-CATALOG", sc == 200, f"sc={sc}")


# ------------------------------------------------------------- sound (S-axis)
async def s1_marketplace_publish():
    """TS: publish retail=100 margin=10 -> price 110; /my embeds the product;
    the outbox fan-out lands the catalog row; public q search finds it."""
    sc, j = req("POST", "/api/marketplace/publish", TOK["ts"],
                {"product_id": IDS["p_sound"], "margin_pct": 10})
    price_ok = (isinstance(j, dict)
                and abs((j.get("catalog_price") or -1) - 110) < 1e-9)
    sc2, j2 = req("GET", "/api/marketplace/my", TOK["ts"])
    rows = (j2 or {}).get("listings", []) if isinstance(j2, dict) else []
    mine = [r for r in rows if r.get("product_id") == IDS["p_sound"]]
    embed_ok = bool(mine) and (mine[0].get("product") or {}).get("id") \
        == IDS["p_sound"]
    cat_ok = False
    pub_ok = False
    for _ in range(20):  # outbox relay (~2s) + consumer
        row = await main_db.marketplace_catalog.find_one(
            {"tenant_id": T["ts"], "product_id": IDS["p_sound"]}, {"_id": 0})
        if row and abs((row.get("price") or -1) - 110) < 1e-9:
            cat_ok = True
            sc3, j3 = req("GET", "/api/marketplace/catalog",
                          params={"q": f"SoundMP-{RUN}"})
            items = (j3 or {}).get("items", []) if isinstance(j3, dict) else []
            pub_ok = sc3 == 200 and any(
                i.get("product_id") == IDS["p_sound"] for i in items)
            break
        await asyncio.sleep(1)
    ok = sc == 200 and price_ok and sc2 == 200 and embed_ok and cat_ok \
        and pub_ok
    check("S1-MP-PUBLISH-SOUND", bool(ok),
          f"publish={sc} price={j.get('catalog_price') if isinstance(j, dict) else j} "
          f"my={sc2}/{len(rows)} embed={embed_ok} catalog={cat_ok} public={pub_ok}")


async def s2_rental_lifecycle():
    """TS: asset daily 100 -> contract 3d (initial 100 + deposit 200) ->
    extend +2d -> payment 50 -> close (no late) -> asset free; box deltas."""
    box0 = await _box_balance("ts")
    aid = await _mk_asset("ts", f"TSRent-{RUN}")
    d0 = datetime.now(timezone.utc).date()
    sc, j = req("POST", "/api/rentals/contracts", TOK["ts"], {
        "asset_id": aid, "start_date": d0.isoformat(),
        "end_date": (d0 + timedelta(days=3)).isoformat(),
        "rate_type": "daily", "initial_payment": 100, "deposit_amount": 200,
        "cash_box_id": "cash"})
    cid = j.get("id") if isinstance(j, dict) else None
    exp_ok = isinstance(j, dict) and abs(j.get("expected_total", -1) - 300) < 1e-9
    sc2, j2 = req("POST", f"/api/rentals/contracts/{cid}/extend", TOK["ts"],
                  {"new_end_date": (d0 + timedelta(days=5)).isoformat()})
    ext_ok = sc2 == 200 and abs((j2 or {}).get("extra_amount", -1) - 200) < 1e-9
    sc3, j3 = req("POST", f"/api/rentals/contracts/{cid}/payment", TOK["ts"],
                  {"amount": 50, "cash_box_id": "cash"})
    pay_ok = sc3 == 200 and abs((j3 or {}).get("paid_amount", -1) - 150) < 1e-9
    sc4, j4 = req("POST", f"/api/rentals/contracts/{cid}/close", TOK["ts"],
                  {"deposit_action": "returned", "refund_cash_box_id": "cash"})
    close_ok = sc4 == 200 and abs((j4 or {}).get("late_fee", -1) - 0) < 1e-9
    asset = await DB["ts"].rental_assets.find_one({"id": aid}, {"_id": 0})
    box1 = await _box_balance("ts")
    ok = (sc == 201 and exp_ok and ext_ok and pay_ok and close_ok
          and asset and asset.get("status") == "available"
          and box0 is not None and box1 is not None
          and abs((box1 - box0) - 150) < 1e-9)  # +300 +50 -200 refund
    check("S2-RENTAL-LIFECYCLE", bool(ok),
          f"create={sc} exp={j.get('expected_total') if isinstance(j, dict) else j} "
          f"extend={sc2}/{(j2 or {}).get('extra_amount')} pay={sc3}/{(j3 or {}).get('paid_amount')} "
          f"close={sc4}/{(j4 or {}).get('late_fee')} asset={asset and asset.get('status')} "
          f"box={box0}->{box1}")


async def s3_booking_lifecycle():
    """TS: resource + future booking (no deposit) -> clash 409 -> confirm."""
    sc, j = req("POST", "/api/bookings/resources", TOK["ts"],
                {"name": f"TSRes-{RUN}", "type": "room"})
    rid = j.get("id") if isinstance(j, dict) else None
    s = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    e = (datetime.now(timezone.utc) + timedelta(days=1, hours=2)).isoformat()
    sc2, j2 = req("POST", "/api/bookings", TOK["ts"],
                  {"resource_id": rid, "customer_name": "زبون",
                   "start": s, "end": e})
    bid = j2.get("id") if isinstance(j2, dict) else None
    code_ok = str((j2 or {}).get("code", "")).startswith("BKG-")
    sc3, _ = req("POST", "/api/bookings", TOK["ts"],
                 {"resource_id": rid, "customer_name": "ثانٍ",
                  "start": s, "end": e})
    sc4, _ = req("PUT", f"/api/bookings/{bid}/status", TOK["ts"],
                 {"status": "confirmed"})
    ok = (sc == 201 and sc2 == 201 and code_ok and sc3 == 409 and sc4 == 200)
    check("S3-BOOKING-LIFECYCLE", bool(ok),
          f"res={sc} book={sc2}/{(j2 or {}).get('code')} clash={sc3} confirm={sc4}")


async def s4_session_open_close():
    """TS: open 1000 -> close 1000 (transfer) -> difference 0, boxes move."""
    cash0 = await DB["ts"].cash_boxes.find_one({"id": "cash"}, {"_id": 0})
    opened_at = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    sc, j = req("POST", "/api/daily-sessions", TOK["ts"],
                {"opening_cash": 1000, "opened_at": opened_at})
    sid = j.get("id") if isinstance(j, dict) else None
    sc2, j2 = req("PUT", f"/api/daily-sessions/{sid}/close", TOK["ts"],
                  {"closing_cash": 1000,
                   "closed_at": datetime.now(timezone.utc).isoformat(),
                   "transfer_to_safe": True})
    cash1 = await DB["ts"].cash_boxes.find_one({"id": "cash"}, {"_id": 0})
    safe1 = await DB["ts"].cash_boxes.find_one({"id": "safe"}, {"_id": 0})
    ok = (sc in (200, 201) and sc2 == 200
          and abs((cash0 or {}).get("balance", 0)
                  - (cash1 or {}).get("balance", 0) - 1000) < 1e-9
          and abs((safe1 or {}).get("balance", 0) - 1000) < 1e-9
          and abs((j2 or {}).get("cash_transferred_to_safe", -1) - 1000) < 1e-9)
    check("S4-SESSION-OPEN-CLOSE", bool(ok),
          f"open={sc} close={sc2} cash={(cash0 or {}).get('balance')}->"
          f"{(cash1 or {}).get('balance')} safe={(safe1 or {}).get('balance')}")


async def s5_giftcard_flow():
    """TS: issue 100 -> check 100 -> redeem 40 -> remaining 60."""
    sc, j = req("POST", "/api/gift-cards", TOK["ts"], {"balance": 100})
    code = j.get("code") if isinstance(j, dict) else None
    sc2, j2 = req("GET", f"/api/gift-cards/check/{code}", TOK["ts"])
    bal_ok = abs((j2 or {}).get("balance", -1) - 100) < 1e-9
    sc3, j3 = req("POST", "/api/gift-cards/redeem", TOK["ts"],
                  {"code": code, "amount": 40, "sale_id": f"SALE-{RUN}"})
    rem_ok = abs((j3 or {}).get("remaining_balance", -1) - 60) < 1e-9
    ok = sc == 201 and sc2 == 200 and bal_ok and sc3 == 200 and rem_ok
    check("S5-GIFTCARD-FLOW", bool(ok),
          f"issue={sc} check={sc2}/{(j2 or {}).get('balance')} "
          f"redeem={sc3}/{(j3 or {}).get('remaining_balance')}")


async def s6_orders_crud():
    """TOD: admin create -> listed -> patched -> deleted -> 404 on re-patch."""
    sc, j = req("POST", "/api/orders", TOK["tod"],
                {"code": f"ORD-S6-{RUN}", "status": "new", "total": 42})
    oid = (j or {}).get("id") if isinstance(j, dict) else None
    sc2, j2 = req("GET", "/api/orders", TOK["tod"])
    items = (j2 or {}).get("items", []) if isinstance(j2, dict) else []
    listed = any(i.get("code") == f"ORD-S6-{RUN}" for i in items)
    sc3, _ = req("PATCH", f"/api/orders/{oid}", TOK["tod"],
                 {"status": "done"})
    sc4, _ = req("DELETE", f"/api/orders/{oid}", TOK["tod"])
    sc5, _ = req("PATCH", f"/api/orders/{oid}", TOK["tod"],
                 {"status": "x"})
    ok = (sc in (200, 201) and oid and sc2 == 200 and listed
          and sc3 == 200 and sc4 == 200 and sc5 == 404)
    check("S6-ORDERS-CRUD", bool(ok),
          f"create={sc} list={sc2}/{listed} patch={sc3} del={sc4} re={sc5}")


# ------------------------------------------------------------- defects (D)
async def d1_mp_catalog_regex():
    """PUBLIC catalog: raw $regex on q — '[' crashes the driver (500)."""
    sc, j = req("GET", "/api/marketplace/catalog", params={"q": "["})
    if MODE == "red":
        check("D1-MP-CATALOG-REGEX", sc == 500,
              f"sc={sc} (public driver crash reproduced)")
    else:
        items = (j or {}).get("items", []) if isinstance(j, dict) else None
        ok = sc == 200 and items == []
        check("D1-MP-CATALOG-REGEX", bool(ok),
              f"sc={sc} items={items} (escaped, empty)")


async def d2a_mp_publish_text_price():
    """Publish a product whose STORED retail_price is legacy text:
    float() raw -> ValueError 500."""
    sc, j = req("POST", "/api/marketplace/publish", TOK["tm"],
                {"product_id": IDS["p_tm_text"], "margin_pct": 5})
    if MODE == "red":
        check("D2a-MP-PUBLISH-TEXT-PRICE", sc == 500,
              f"sc={sc} (float() ValueError reproduced)")
    else:
        check("D2a-MP-PUBLISH-TEXT-PRICE", sc == 400,
              f"sc={sc} detail={(j or {}).get('detail')} (fail-closed)")


async def d2b_mp_publish_nan_margin():
    """NaN margin slips the <0/>200 guard -> NaN price STORED + fanned out."""
    pid = IDS["p_tm_nan"]
    raw = json.dumps({"product_id": pid, "margin_pct": float("nan")})
    sc, j = req_raw("POST", "/api/marketplace/publish", TOK["tm"], raw)
    listing = await DB["tm"].marketplace_listings.find_one(
        {"product_id": pid}, {"_id": 0})
    stored_nan = bool(listing) and isinstance(
        listing.get("marketplace_price"), float) and math.isnan(
        listing["marketplace_price"])
    if MODE == "red":
        ok = stored_nan  # poison landed (200 or write-then-500)
        check("D2b-MP-PUBLISH-NAN-MARGIN", ok,
              f"sc={sc} stored_price={listing and listing.get('marketplace_price')} "
              f"(NaN stored)")
    else:
        ok = sc in (400, 422) and not listing
        check("D2b-MP-PUBLISH-NAN-MARGIN", bool(ok),
              f"sc={sc} listing={bool(listing)} (wall, nothing stored)")


async def d3_mp_my_orphan():
    """/my: one orphan listing WITHOUT product_id -> KeyError 500 blinds the
    whole list of 505 sound listings (also the silent cap to_list(500))."""
    sc, j = req("GET", "/api/marketplace/my", TOK["tmo"])
    if MODE == "red":
        check("D3-MP-MY-ORPHAN", sc == 500,
              f"sc={sc} (KeyError blind reproduced)")
    else:
        rows = (j or {}).get("listings", []) if isinstance(j, dict) else []
        ok = sc == 200 and len(rows) == 505
        check("D3-MP-MY-ORPHAN", bool(ok),
              f"sc={sc} n={len(rows)} skipped={(j or {}).get('skipped_malformed')} "
              f"(orphan skipped, all 505 served)")


async def _seed_catalog_row(pid, price, code_suffix):
    """Seed one tagged central-catalog row (main_db) for the order flow and
    return its UPPERCASE listing code (the handler uppercases the input)."""
    code = f"MPR-P647-{code_suffix}-{RUN}".upper()
    await main_db.marketplace_catalog.insert_one({
        "id": U(f"cat-{code_suffix.lower()}"), "tenant_id": T["tm"],
        "tenant_name": TAG, "short_id": "P647", "product_id": pid,
        "listing_code": code, "name_ar": f"TMOrd-{RUN}",
        "name_en": f"TMOrd-{RUN}", "description": "", "image_url": "",
        "category": "", "retail_price": 50, "price": price,
        "active": True, "published_at": now()})
    return code


async def d4_mp_order_nan_price():
    """PUBLIC order on a catalog row with STORED NaN price: the <=0 guard
    passes (NaN), stock is deducted, the order is stored with NaN total,
    then strict JSON dies (write-then-500)."""
    pid = IDS["p_tm_ord_nan"]
    code = await _seed_catalog_row(pid, float("nan"), "NAN")
    try:
        before = await DB["tm"].products.find_one({"id": pid}, {"_id": 0})
        sc, j = req("POST", "/api/marketplace/order", None, {
            "listing_code": code, "quantity": 1,
            "customer_name": "زبون", "phone": "0555000000"})
        after = await DB["tm"].products.find_one({"id": pid}, {"_id": 0})
        order = await DB["tm"].ecom_orders.find_one(
            {"items.product_id": pid}, {"_id": 0})
        stock_drop = (before and after
                      and abs(before.get("quantity", 0)
                              - after.get("quantity", 0) - 1) < 1e-9)
        if MODE == "red":
            ok = (sc == 500 and stock_drop and order
                  and isinstance(order.get("total"), float)
                  and math.isnan(order["total"]))
            check("D4-MP-ORDER-NAN-PRICE", bool(ok),
                  f"sc={sc} stock={before and before.get('quantity')}->"
                  f"{after and after.get('quantity')} order_total="
                  f"{order and order.get('total')} (write-then-500)")
        else:
            ok = (sc in (400, 409) and not stock_drop and not order)
            check("D4-MP-ORDER-NAN-PRICE", bool(ok),
                  f"sc={sc} stock={before and before.get('quantity')}->"
                  f"{after and after.get('quantity')} order={bool(order)} "
                  f"(fail-closed, stock intact)")
    finally:
        await main_db.marketplace_catalog.delete_many(
            {"listing_code": code})


async def d4b_mp_order_text_price():
    """Stored TEXT catalog price -> float() ValueError -> bare 500."""
    pid = IDS["p_tm_ord_txt"]
    code = await _seed_catalog_row(pid, "نص-موروث", "TXT")
    try:
        before = await DB["tm"].products.find_one({"id": pid}, {"_id": 0})
        sc, j = req("POST", "/api/marketplace/order", None, {
            "listing_code": code, "quantity": 1,
            "customer_name": "زبون", "phone": "0555000001"})
        after = await DB["tm"].products.find_one({"id": pid}, {"_id": 0})
        stock_same = (before and after
                      and abs(before.get("quantity", -1)
                              - after.get("quantity", -2)) < 1e-9)
        if MODE == "red":
            ok = sc == 500 and stock_same
            check("D4b-MP-ORDER-TEXT-PRICE", bool(ok),
                  f"sc={sc} stock={before and before.get('quantity')} (500)")
        else:
            ok = sc in (400, 409) and stock_same
            check("D4b-MP-ORDER-TEXT-PRICE", bool(ok),
                  f"sc={sc} stock={before and before.get('quantity')} "
                  f"(fail-closed)")
    finally:
        await main_db.marketplace_catalog.delete_many(
            {"listing_code": code})


async def d5_rental_stuck_close_rate():
    """Close a contract whose STORED rate is text: the 'closing' claim fires
    BEFORE float(rate) -> 500 AND the contract is stuck in 'closing'."""
    sc, j = req("POST", f"/api/rentals/contracts/{IDS['c_trs1']}/close",
                TOK["trs"], {})
    c = await DB["trs"].rental_contracts.find_one({"id": IDS["c_trs1"]},
                                                  {"_id": 0})
    asset = await DB["trs"].rental_assets.find_one({"id": IDS["a_trs1"]},
                                                   {"_id": 0})
    if MODE == "red":
        ok = sc == 500 and c and c.get("status") == "closing"
        check("D5-RENTAL-STUCK-CLOSE-RATE", bool(ok),
              f"sc={sc} status={c and c.get('status')} (stuck claim)")
    else:
        ok = (sc == 200 and c and c.get("status") == "closed"
              and abs(c.get("late_fee", -1)) < 1e-9
              and asset and asset.get("status") == "available")
        check("D5-RENTAL-STUCK-CLOSE-RATE", bool(ok),
              f"sc={sc} status={c and c.get('status')} "
              f"late_fee={c and c.get('late_fee')} "
              f"asset={asset and asset.get('status')} (sanitized close)")


async def d5b_rental_stuck_close_date():
    """Close a contract with a malformed stored end_date: claim fires, then
    _parse_day -> 400, contract stuck in 'closing'."""
    sc, j = req("POST", f"/api/rentals/contracts/{IDS['c_trs2']}/close",
                TOK["trs"], {})
    c = await DB["trs"].rental_contracts.find_one({"id": IDS["c_trs2"]},
                                                  {"_id": 0})
    if MODE == "red":
        ok = sc in (400, 500) and c and c.get("status") == "closing"
        check("D5b-RENTAL-STUCK-CLOSE-DATE", bool(ok),
              f"sc={sc} status={c and c.get('status')} (stuck claim)")
    else:
        ok = (sc == 400 and c and c.get("status") == "active")
        check("D5b-RENTAL-STUCK-CLOSE-DATE", bool(ok),
              f"sc={sc} status={c and c.get('status')} (clean pre-claim 400)")


async def d6a_rental_list_blind():
    """GET /rentals/contracts: one active contract with a malformed stored
    end_date -> _parse_day raises -> the WHOLE list dies 400."""
    sc, j = req("GET", "/api/rentals/contracts", TOK["trp"])
    if MODE == "red":
        check("D6a-RENTAL-LIST-BLIND", sc in (400, 500),
              f"sc={sc} (list blinded)")
    else:
        rows = j if isinstance(j, list) else []
        ok = (sc == 200
              and any(r.get("id") == U("c-trp-ok") for r in rows)
              and any(r.get("id") == U("c-trp-bad") for r in rows))
        check("D6a-RENTAL-LIST-BLIND", bool(ok),
              f"sc={sc} n={len(rows)} (sound served, poison tolerated)")


async def d6b_rental_stats_poison():
    """GET /rentals/stats: a payment WITHOUT amount -> KeyError 500; a NaN
    amount -> strict-JSON 500."""
    sc, j = req("GET", "/api/rentals/stats", TOK["trp"])
    if MODE == "red":
        # blinded either way: 400 from the malformed end_date in
        # _with_virtual_status, or 500 from the payment-amount classes
        check("D6b-RENTAL-STATS-POISON", sc in (400, 500),
              f"sc={sc} (stats blinded)")
    else:
        rev = (j or {}).get("month_revenue") if isinstance(j, dict) else None
        ok = sc == 200 and rev is not None and abs(rev - 7) < 1e-9
        check("D6b-RENTAL-STATS-POISON", bool(ok),
              f"sc={sc} month_revenue={rev} (sound 7 only)")


async def d6d_rental_extend_text_rate():
    """Extend a contract whose stored rate is text -> ValueError 500."""
    new_end = (datetime.now(timezone.utc).date()
               + timedelta(days=9)).isoformat()
    sc, j = req("POST", f"/api/rentals/contracts/{IDS['c_trs3']}/extend",
                TOK["trs"], {"new_end_date": new_end})
    if MODE == "red":
        check("D6d-RENTAL-EXTEND-TEXT-RATE", sc == 500,
              f"sc={sc} (ValueError reproduced)")
    else:
        ok = (sc == 200
              and abs((j or {}).get("extra_amount", -1)) < 1e-9
              and abs((j or {}).get("expected_total", -1) - 100) < 1e-9)
        check("D6d-RENTAL-EXTEND-TEXT-RATE", bool(ok),
              f"sc={sc} extra={(j or {}).get('extra_amount')} "
              f"expected={(j or {}).get('expected_total')} (rate 0-clamped)")


async def d6e_rental_payment_legacy_paid():
    """Payment on a legacy contract WITHOUT paid_amount: KeyError inside the
    transaction (aborted) -> bare 500; then the response line would crash
    too."""
    box0 = await _box_balance("trp")
    sc, j = req("POST", f"/api/rentals/contracts/{IDS['c_trp_leg']}/payment",
                TOK["trp"], {"amount": 25, "cash_box_id": "cash"})
    box1 = await _box_balance("trp")
    c = await DB["trp"].rental_contracts.find_one({"id": IDS["c_trp_leg"]},
                                                  {"_id": 0})
    if MODE == "red":
        ok = sc == 500 and box0 == box1
        check("D6e-RENTAL-PAYMENT-LEGACY-PAID", bool(ok),
              f"sc={sc} box={box0}->{box1} (500, tx aborted)")
    else:
        ok = (sc == 200 and box0 is not None and box1 is not None
              and abs(box1 - box0 - 25) < 1e-9
              and abs((c or {}).get("paid_amount", -1) - 25) < 1e-9)
        check("D6e-RENTAL-PAYMENT-LEGACY-PAID", bool(ok),
              f"sc={sc} box={box0}->{box1} "
              f"paid={c and c.get('paid_amount')} (legacy treated as 0)")


async def d6f_rental_nan_asset_rate():
    """Asset create with NaN daily_rate: the <0 guard passes (NaN), the doc
    is STORED with NaN, then strict JSON dies (write-then-500)."""
    raw = json.dumps({"type": "car", "name": f"NaNA-{RUN}",
                      "daily_rate": float("nan"), "monthly_rate": 0})
    sc, j = req_raw("POST", "/api/rentals/assets", TOK["trs"], raw)
    doc = await DB["trs"].rental_assets.find_one({"name": f"NaNA-{RUN}"},
                                                 {"_id": 0})
    stored_nan = bool(doc) and isinstance(doc.get("daily_rate"), float) \
        and math.isnan(doc["daily_rate"])
    if MODE == "red":
        ok = sc == 500 and stored_nan
        check("D6f-RENTAL-NAN-ASSET-RATE", bool(ok),
              f"sc={sc} daily_rate={doc and doc.get('daily_rate')} "
              f"(write-then-500, NaN stored)")
    else:
        ok = sc in (400, 422) and not doc
        check("D6f-RENTAL-NAN-ASSET-RATE", bool(ok),
              f"sc={sc} stored={bool(doc)} (wall)")


async def d6g_rental_nan_contract_money():
    """Contract create with NaN rate: `if body.rate` is truthy for NaN, the
    <=0 guard passes, expected_total/total_due are STORED NaN, then strict
    JSON dies AFTER the transaction committed (write-then-500) — and the
    asset is left 'rented' by the committed claim."""
    aid = U("a-nan")
    await DB["trs"].rental_assets.insert_one({
        "id": aid, "type": "car", "name": f"NanA2-{RUN}", "daily_rate": 100,
        "monthly_rate": 0, "deposit_default": 0, "status": "available",
        "created_at": now(), "updated_at": now()})
    d0 = datetime.now(timezone.utc).date()
    raw = json.dumps({"asset_id": aid, "start_date": d0.isoformat(),
                      "end_date": (d0 + timedelta(days=2)).isoformat(),
                      "rate_type": "daily", "rate": float("nan"),
                      "initial_payment": 0, "deposit_amount": 0,
                      "cash_box_id": "cash"})
    sc, j = req_raw("POST", "/api/rentals/contracts", TOK["trs"], raw)
    c = await DB["trs"].rental_contracts.find_one({"asset_id": aid},
                                                  {"_id": 0})
    exp_nan = bool(c) and isinstance(c.get("expected_total"), float) \
        and math.isnan(c["expected_total"])
    asset = await DB["trs"].rental_assets.find_one({"id": aid}, {"_id": 0})
    if MODE == "red":
        ok = sc == 500 and exp_nan
        check("D6g-RENTAL-NAN-CONTRACT-MONEY", bool(ok),
              f"sc={sc} expected_total={c and c.get('expected_total')} "
              f"asset={asset and asset.get('status')} "
              f"(write-then-500, NaN stored)")
    else:
        ok = (sc in (400, 422) and not c
              and asset and asset.get("status") == "available")
        check("D6g-RENTAL-NAN-CONTRACT-MONEY", bool(ok),
              f"sc={sc} contract={bool(c)} "
              f"asset={asset and asset.get('status')} (wall, nothing moved)")


async def d7_rental_cashier_create():
    """Cashier on the UI-HIDDEN rentals module: create a contract with
    initial 50 + deposit 100 -> money moves in the cash box (P646-006)."""
    box0 = await _box_balance("trc")
    d0 = datetime.now(timezone.utc).date()
    sc, j = req("POST", "/api/rentals/contracts", TOK["csh-trc"], {
        "asset_id": IDS["a_trc"], "start_date": d0.isoformat(),
        "end_date": (d0 + timedelta(days=2)).isoformat(),
        "rate_type": "daily", "initial_payment": 50, "deposit_amount": 100,
        "cash_box_id": "cash"})
    box1 = await _box_balance("trc")
    asset = await DB["trc"].rental_assets.find_one({"id": IDS["a_trc"]},
                                                   {"_id": 0})
    moved = box0 is not None and box1 is not None \
        and abs(box1 - box0 - 150) < 1e-9
    if MODE == "red":
        ok = sc == 201 and moved and asset and asset.get("status") == "rented"
        check("D7-RENTAL-CASHIER-CREATE", bool(ok),
              f"cashier sc={sc} box={box0}->{box1} "
              f"asset={asset and asset.get('status')} (money moved)")
    else:
        n = await DB["trc"].rental_contracts.count_documents(
            {"asset_id": IDS["a_trc"]})
        ok = (sc == 403 and box0 == box1 and asset
              and asset.get("status") == "available" and n == 0)
        check("D7-RENTAL-CASHIER-CREATE", bool(ok),
              f"cashier sc={sc} box={box0}->{box1} "
              f"asset={asset and asset.get('status')} contracts={n}")


async def d7b_rental_cashier_payment():
    box0 = await _box_balance("trc")
    sc, j = req("POST", f"/api/rentals/contracts/{IDS['c_trc']}/payment",
                TOK["csh-trc"], {"amount": 25, "cash_box_id": "cash"})
    box1 = await _box_balance("trc")
    c = await DB["trc"].rental_contracts.find_one({"id": IDS["c_trc"]},
                                                  {"_id": 0})
    if MODE == "red":
        ok = (sc == 200 and box0 is not None and box1 is not None
              and abs(box1 - box0 - 25) < 1e-9)
        check("D7b-RENTAL-CASHIER-PAYMENT", bool(ok),
              f"cashier sc={sc} box={box0}->{box1} (money moved)")
    else:
        ok = (sc == 403 and box0 == box1
              and abs((c or {}).get("paid_amount", -1)) < 1e-9)
        check("D7b-RENTAL-CASHIER-PAYMENT", bool(ok),
              f"cashier sc={sc} box={box0}->{box1} "
              f"paid={c and c.get('paid_amount')}")


async def d7c_rental_cashier_close():
    sc, j = req("POST", f"/api/rentals/contracts/{IDS['c_trc']}/close",
                TOK["csh-trc"], {"deposit_action": "kept"})
    c = await DB["trc"].rental_contracts.find_one({"id": IDS["c_trc"]},
                                                  {"_id": 0})
    asset = await DB["trc"].rental_assets.find_one({"id": IDS["a_trc2"]},
                                                   {"_id": 0})
    if MODE == "red":
        ok = (sc == 200 and c and c.get("status") == "closed"
              and asset and asset.get("status") == "available")
        check("D7c-RENTAL-CASHIER-CLOSE", bool(ok),
              f"cashier sc={sc} status={c and c.get('status')} "
              f"asset={asset and asset.get('status')}")
    else:
        ok = (sc == 403 and c and c.get("status") == "active"
              and asset and asset.get("status") == "rented")
        check("D7c-RENTAL-CASHIER-CLOSE", bool(ok),
              f"cashier sc={sc} status={c and c.get('status')} "
              f"asset={asset and asset.get('status')}")


async def d7d_rental_cashier_read():
    sc1, _ = req("GET", "/api/rentals/assets", TOK["csh-trc"])
    sc2, _ = req("GET", "/api/rentals/contracts", TOK["csh-trc"])
    sc3, _ = req("GET", "/api/rentals/stats", TOK["csh-trc"])
    if MODE == "red":
        ok = sc1 == 200 and sc2 == 200 and sc3 == 200
        check("D7d-RENTAL-CASHIER-READ", bool(ok),
              f"cashier assets={sc1} contracts={sc2} stats={sc3} "
              f"(hidden module readable)")
    else:
        ok = sc1 == 403 and sc2 == 403 and sc3 == 403
        check("D7d-RENTAL-CASHIER-READ", bool(ok),
              f"cashier assets={sc1} contracts={sc2} stats={sc3}")


async def d8_booking_cashier_deposit():
    """Cashier on UI-hidden bookings: create with deposit 150 -> deposit
    journal posts + box moves with get_current_user (P646-006 class)."""
    box0 = await _box_balance("tbk")
    s = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    e = (datetime.now(timezone.utc) + timedelta(days=1, hours=1)).isoformat()
    sc, j = req("POST", "/api/bookings", TOK["csh-tbk"],
                {"resource_id": IDS["r_tbk"], "customer_name": "زبون",
                 "start": s, "end": e, "deposit": 150, "deposit_box": "cash"})
    box1 = await _box_balance("tbk")
    moved = box0 is not None and box1 is not None \
        and abs(box1 - box0 - 150) < 1e-9
    if MODE == "red":
        ok = sc == 201 and moved
        check("D8-BOOKING-CASHIER-DEPOSIT", bool(ok),
              f"cashier sc={sc} box={box0}->{box1} (deposit moved)")
    else:
        ok = sc == 403 and box0 == box1
        check("D8-BOOKING-CASHIER-DEPOSIT", bool(ok),
              f"cashier sc={sc} box={box0}->{box1} (refused, box intact)")


async def d8b_booking_cashier_read():
    sc1, _ = req("GET", "/api/bookings", TOK["csh-tbk"])
    sc2, _ = req("GET", "/api/bookings/resources", TOK["csh-tbk"])
    sc3, _ = req("GET", "/api/bookings/stats", TOK["csh-tbk"])
    if MODE == "red":
        ok = sc1 == 200 and sc2 == 200 and sc3 == 200
        check("D8b-BOOKING-CASHIER-READ", bool(ok),
              f"cashier list={sc1} resources={sc2} stats={sc3}")
    else:
        ok = sc1 == 403 and sc2 == 403 and sc3 == 403
        check("D8b-BOOKING-CASHIER-READ", bool(ok),
              f"cashier list={sc1} resources={sc2} stats={sc3}")


async def d9_booking_stats_poison():
    """Stats: one booking with a malformed stored interval (lexicographically
    inside the window) -> fromisoformat ValueError 500 blinds stats."""
    sc, j = req("GET", "/api/bookings/stats", TOK["tbs"], params={"days": 60})
    if MODE == "red":
        check("D9-BOOKING-STATS-POISON", sc == 500,
              f"sc={sc} (stats blinded)")
    else:
        res = (j or {}).get("resources", []) if isinstance(j, dict) else []
        ok = sc == 200 and len(res) == 505 \
            and (j or {}).get("skipped_malformed", 0) >= 1
        check("D9-BOOKING-STATS-POISON", bool(ok),
              f"sc={sc} resources={len(res)} "
              f"skipped={(j or {}).get('skipped_malformed')}")


async def d10_session_close_sales_cap():
    """Close a session whose window holds 1005 cash sales (10 each) and 1005
    debt collections (1 each): to_list(1000) silently drops 5 — money
    undercount written into the session doc."""
    sc, j = req("PUT", f"/api/daily-sessions/{IDS['sess_tds']}/close",
                TOK["tds"],
                {"closing_cash": 0,
                 "closed_at": datetime.now(timezone.utc).isoformat(),
                 "transfer_to_safe": False})
    s = await DB["tds"].daily_sessions.find_one({"id": IDS["sess_tds"]},
                                                {"_id": 0})
    cnt = (s or {}).get("sales_count")
    tot = (s or {}).get("total_sales")
    debt = (s or {}).get("debt_collections")
    if MODE == "red":
        ok = (sc == 200 and cnt == 1000 and abs(tot - 10000) < 1e-9
              and abs(debt - 1000) < 1e-9)
        check("D10-SESSION-CLOSE-CAP", bool(ok),
              f"sc={sc} sales_count={cnt} total={tot} debt={debt} "
              f"(5 sales + 5 collections silently dropped)")
    else:
        ok = (sc == 200 and cnt == 1005 and abs(tot - 10050) < 1e-9
              and abs(debt - 1005) < 1e-9)
        check("D10-SESSION-CLOSE-CAP", bool(ok),
              f"sc={sc} sales_count={cnt} total={tot} debt={debt} (full)")


async def _cap(code, key, method, path, cap, total, token_key=None,
               list_getter=None, params=None):
    sc, j = req(method, path, TOK[token_key or key], params=params)
    if list_getter:
        rows = list_getter(j)
    elif isinstance(j, list):
        rows = j
    elif isinstance(j, dict):
        rows = j.get("items") or j.get("listings") or j.get("resources") or []
    else:
        rows = []
    n = len(rows or [])
    if MODE == "red":
        ok = sc == 200 and n == cap
        check(code, bool(ok), f"sc={sc} seeded {total} -> served {n} (cap)")
    else:
        ok = sc == 200 and n == total
        check(code, bool(ok), f"sc={sc} seeded {total} -> served {n} (full)")


async def d11_caps():
    await _cap("D11-CAPS-RENTAL-ASSETS", "trcap", "GET",
               "/api/rentals/assets", 1000, 1005)
    await _cap("D11-CAPS-RENTAL-CONTRACTS", "trcap", "GET",
               "/api/rentals/contracts", 1000, 1005)
    # stats month_revenue aggregates the capped to_list(1000) contracts
    sc, j = req("GET", "/api/rentals/stats", TOK["trcap"])
    rev = (j or {}).get("month_revenue") if isinstance(j, dict) else None
    if MODE == "red":
        ok = sc == 200 and rev is not None and abs(rev - 1000) < 1e-9
        check("D11-CAPS-RENTAL-STATS", bool(ok),
              f"sc={sc} month_revenue={rev} (5 contracts dropped)")
    else:
        ok = sc == 200 and rev is not None and abs(rev - 1005) < 1e-9
        check("D11-CAPS-RENTAL-STATS", bool(ok),
              f"sc={sc} month_revenue={rev} (full)")
    await _cap("D11-CAPS-BOOK-RESOURCES", "tbs", "GET",
               "/api/bookings/resources", 500, 505)
    await _cap("D11-CAPS-BOOK-LIST", "tbs", "GET",
               "/api/bookings", 1000, 1006)
    await _cap("D11-CAPS-SESS-LIST", "tds", "GET",
               "/api/daily-sessions", 100, 506,
               list_getter=lambda j: j if isinstance(j, list) else [])
    # summary aggregates the capped to_list(500) closed sessions
    sc, j = req("GET", "/api/daily-sessions/summary", TOK["tds"])
    tot = ((j or {}).get("overall") or {}).get("total_sessions") \
        if isinstance(j, dict) else None
    if MODE == "red":
        ok = sc == 200 and tot == 500
        check("D11-CAPS-SESS-SUMMARY", bool(ok),
              f"sc={sc} total_sessions={tot} (5 dropped)")
    else:
        ok = sc == 200 and tot == 506
        check("D11-CAPS-SESS-SUMMARY", bool(ok),
              f"sc={sc} total_sessions={tot} (full)")
    await _cap("D11-CAPS-GC-TX", "tgc", "GET",
               f"/api/gift-cards/{IDS['gc_tgc']}/transactions", 200, 206)


async def d12_orders_skip_negative():
    sc, j = req("GET", "/api/orders", TOK["tod"], params={"skip": -1})
    if MODE == "red":
        check("D12-ORDERS-SKIP-NEG", sc == 500,
              f"sc={sc} (ValueError reproduced)")
    else:
        check("D12-ORDERS-SKIP-NEG", sc == 422,
              f"sc={sc} (validated)")


async def d12b_orders_limit_unbounded():
    sc, j = req("GET", "/api/orders", TOK["tod"], params={"limit": 10000})
    n = len((j or {}).get("items", [])) if isinstance(j, dict) else -1
    if MODE == "red":
        ok = sc == 200 and n == 3
        check("D12b-ORDERS-LIMIT-UNBOUND", bool(ok),
              f"sc={sc} n={n} (no ceiling accepted)")
    else:
        check("D12b-ORDERS-LIMIT-UNBOUND", sc == 422,
              f"sc={sc} (bounded)")


async def d13_rental_ecom_box():
    """Payment into an ecom (store-wallet) box: bookings/P645-004 reject
    ecom boxes for money moves; rental _add_cash never checked."""
    box0 = await _box_balance("tre", "ecom_store")
    sc, j = req("POST", f"/api/rentals/contracts/{IDS['c_tre']}/payment",
                TOK["tre"], {"amount": 25, "cash_box_id": "ecom_store"})
    box1 = await _box_balance("tre", "ecom_store")
    c = await DB["tre"].rental_contracts.find_one({"id": IDS["c_tre"]},
                                                  {"_id": 0})
    if MODE == "red":
        ok = (sc == 200 and box0 is not None and box1 is not None
              and abs(box1 - box0 - 25) < 1e-9)
        check("D13-RENTAL-ECOM-BOX", bool(ok),
              f"sc={sc} ecom_box={box0}->{box1} (money into store wallet)")
    else:
        ok = (sc == 400 and box0 == box1
              and abs((c or {}).get("paid_amount", -1)) < 1e-9)
        check("D13-RENTAL-ECOM-BOX", bool(ok),
              f"sc={sc} ecom_box={box0}->{box1} "
              f"paid={c and c.get('paid_amount')} (rejected)")


async def x_isolation():
    """TX: clean tenant sees ONLY its own asset/resource despite the poison
    and bulk seeded in the sibling fixtures."""
    sc1, j1 = req("GET", "/api/rentals/assets", TOK["tx"])
    assets = j1 if isinstance(j1, list) else []
    sc2, j2 = req("GET", "/api/bookings/resources", TOK["tx"])
    res = (j2 or {}).get("items", []) if isinstance(j2, dict) else []
    sc3, j3 = req("GET", "/api/marketplace/my", TOK["tx"])
    lst = (j3 or {}).get("listings", []) if isinstance(j3, dict) else []
    ok = (sc1 == 200 and [a.get("id") for a in assets] == [IDS["a_tx"]]
          and sc2 == 200 and [r.get("id") for r in res] == [IDS["r_tx"]]
          and sc3 == 200 and lst == [])
    check("X-ISOLATION", bool(ok),
          f"assets={[a.get('id') for a in assets]} "
          f"resources={[r.get('id') for r in res]} listings={len(lst)}")


async def residue():
    left = await main_db.saas_tenants.count_documents(
        {"name": {"$regex": f"^{TAG}"}})
    names = await client.list_database_names()
    dbs = [n for n in names if any(resolve_db_name(T[k]) == n for k in T)]
    cat = await main_db.marketplace_catalog.count_documents(
        {"tenant_id": {"$in": list(T.values())}})
    mo = await main_db.marketplace_orders.count_documents(
        {"tenant_id": {"$in": list(T.values())}})
    ok = left == 0 and not dbs and cat == 0 and mo == 0
    check("RESIDUE-0", bool(ok),
          f"tenants_left={left} dbs_left={dbs} catalog={cat} mp_orders={mo}")


async def main():
    await setup()
    await boundaries()
    await s1_marketplace_publish()
    await s2_rental_lifecycle()
    await s3_booking_lifecycle()
    await s4_session_open_close()
    await s5_giftcard_flow()
    await s6_orders_crud()
    await d1_mp_catalog_regex()
    await d2a_mp_publish_text_price()
    await d2b_mp_publish_nan_margin()
    await d3_mp_my_orphan()
    await d4_mp_order_nan_price()
    await d4b_mp_order_text_price()
    await d5_rental_stuck_close_rate()
    await d5b_rental_stuck_close_date()
    await d6a_rental_list_blind()
    await d6b_rental_stats_poison()
    await d6d_rental_extend_text_rate()
    await d6e_rental_payment_legacy_paid()
    await d6f_rental_nan_asset_rate()
    await d6g_rental_nan_contract_money()
    await d7_rental_cashier_create()
    await d7b_rental_cashier_payment()
    await d7c_rental_cashier_close()
    await d7d_rental_cashier_read()
    await d8_booking_cashier_deposit()
    await d8b_booking_cashier_read()
    await d9_booking_stats_poison()
    await d10_session_close_sales_cap()
    await d11_caps()
    await d12_orders_skip_negative()
    await d12b_orders_limit_unbounded()
    await d13_rental_ecom_box()
    await x_isolation()
    # cleanup fixtures, then measure residue
    for k in T:
        await _drop(T[k])
    await main_db.marketplace_catalog.delete_many(
        {"tenant_id": {"$in": list(T.values())}})
    await main_db.marketplace_orders.delete_many(
        {"tenant_id": {"$in": list(T.values())}})
    await residue()
    print(f"\n== {len(CHECKS) - len(FAILED)}/{len(CHECKS)} "
          f"(MODE={MODE}) failed={FAILED}")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
