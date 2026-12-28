"""P681 integration tests: supplier order-line product linking & receive hard stop,
plus automated tenant email policy unit tests.

Private synchronous pymongo for seed/cleanup; requests to live 127.0.0.1:8001.
Only isolated TEST-P681-* tenants are written and dropped by exact resolved DB name.
"""
import os
import uuid
from urllib.parse import urlparse

import pymongo
import pytest
import requests

from core.db_naming import resolve_db_name
from utils.auth import create_access_token

_BASE = "http://127.0.0.1:8001"
_RUN = uuid.uuid4().hex[:8]
_TID = f"TEST-P681-SUP-{_RUN}"
_UID = f"u-p681-{_RUN}"
_SUP_ID = f"sup-p681-{_RUN}"
_PROD_A = f"prod-p681-a-{_RUN}"
_PROD_B = f"prod-p681-b-{_RUN}"
_NAME_A = f"منتج اختبار P681 أ {_RUN}"


@pytest.fixture(scope="module")
def mongo_sync():
    c = pymongo.MongoClient(os.environ.get("MONGO_URL") or "mongodb://mongodb:27017/ntcommerce",
                            serverSelectionTimeoutMS=10000)
    yield c
    c.close()


@pytest.fixture(scope="module")
def main_mdb(mongo_sync):
    name = urlparse(os.environ.get("MONGO_URL") or "mongodb://mongodb:27017/ntcommerce").path.lstrip("/") or "ntcommerce"
    return mongo_sync[name]


@pytest.fixture(scope="module")
def env(main_mdb, mongo_sync):
    tdb_name = resolve_db_name(_TID)
    tdb = mongo_sync[tdb_name]
    main_mdb.saas_tenants.insert_one({
        "id": _TID, "name": _TID, "company_name": "TEST P681 Supplier",
        "email": f"{_TID.lower()}@example.test", "business_type": "retail",
        "is_active": True, "features_override": {}, "features_manual_override": {},
    })
    tdb.users.insert_one({
        "id": _UID, "email": f"{_TID.lower()}@example.test", "name": "P681 Admin",
        "role": "admin", "tenant_id": _TID, "hashed_password": "not-a-real-hash",
        "password_version": 0, "is_active": True,
    })
    tdb.suppliers.insert_one({"id": _SUP_ID, "name": f"مورد اختبار P681 {_RUN}"})
    tdb.products.insert_many([
        {"id": _PROD_A, "name": _NAME_A, "name_ar": _NAME_A, "quantity": 10.0,
         "purchase_price": 50.0, "retail_price": 100.0, "barcode": f"P681A-{_RUN}"},
        {"id": _PROD_B, "name": f"منتج اختبار P681 ب {_RUN}", "quantity": 5.0,
         "purchase_price": 20.0, "retail_price": 60.0, "barcode": f"P681B-{_RUN}"},
    ])
    tok = create_access_token({
        "sub": _UID, "tenant_id": _TID, "type": "tenant", "role": "admin", "user_type": "tenant", "pwv": 0,
    })
    try:
        yield {"tdb": tdb, "tok": tok, "headers": {"Authorization": f"Bearer {tok}"}}
    finally:
        main_mdb.saas_tenants.delete_many({"id": _TID})
        main_mdb.audit_log.delete_many({"tenant_id": _TID})
        mongo_sync.drop_database(tdb_name)


def test_name_only_line_resolves_and_receives_stock_without_protected_writes(env):
    tdb, h = env["tdb"], env["headers"]
    prot = ("journal_entries", "accounts", "cash_boxes", "kitchen_orders")
    before_prot = {c: tdb[c].count_documents({}) for c in prot}

    r = requests.post(f"{_BASE}/api/supplier-tracking/orders", headers=h, timeout=30, json={
        "supplier_id": _SUP_ID,
        "items": [{"product_name": _NAME_A, "quantity": 3, "unit_price": 50}],
        "notes": "P681 name-only UI payload",
    })
    assert r.status_code in (200, 201), r.text[:400]
    order = r.json()
    assert order["items"][0].get("product_id") == _PROD_A

    r2 = requests.put(f"{_BASE}/api/supplier-tracking/orders/{order['id']}", headers=h,
                      json={"status": "received"}, timeout=30)
    assert r2.status_code == 200, r2.text[:400]
    assert r2.json()["status"] == "received"
    assert float(tdb.products.find_one({"id": _PROD_A})["quantity"]) == 13.0
    assert {c: tdb[c].count_documents({}) for c in prot} == before_prot


def test_legacy_unmatched_line_blocks_receive_and_rolls_back(env):
    tdb, h = env["tdb"], env["headers"]
    r = requests.post(f"{_BASE}/api/supplier-tracking/orders", headers=h, timeout=30, json={
        "supplier_id": _SUP_ID,
        "items": [{"product_name": f"بند بلا مطابقة ZZZ {_RUN}", "quantity": 2, "unit_price": 10}],
    })
    assert r.status_code in (200, 201), r.text[:400]
    order = r.json()
    try:
        r2 = requests.put(f"{_BASE}/api/supplier-tracking/orders/{order['id']}", headers=h,
                          json={"status": "received"}, timeout=30)
        assert r2.status_code == 400, r2.text[:300]
        assert "بلا منتج مطابق" in r2.text
        stored = tdb.supplier_goods_orders.find_one({"id": order["id"]})
        assert stored["status"] != "received", "Receive must roll back when a line has no matching product"
    finally:
        tdb.supplier_goods_orders.delete_many({"id": order["id"]})


def test_explicit_ghost_product_id_still_rejected_404(env):
    h = env["headers"]
    r = requests.post(f"{_BASE}/api/supplier-tracking/orders", headers=h, timeout=30, json={
        "supplier_id": _SUP_ID,
        "items": [{"product_id": f"ghost-{_RUN}", "product_name": "ghost", "quantity": 1, "unit_price": 5}],
    })
    assert r.status_code == 404, r.text[:300]


def test_automated_tenant_email_policy():
    from services.email_service import should_send_automated_tenant_email as ok

    assert ok({"id": "t1", "name": "مطعم حقيقي"}, "owner@gmail.com") is True
    assert ok({"id": "t2", "name": "demo-restaurant"}, "demo-restaurant@nt-commerce.net") is False
    assert ok({"id": "t3", "name": "TEST-P1", "is_test": True}, "real@gmail.com") is False
    assert ok({"id": "t4", "name": "TEST-P2"}, "real2@gmail.com") is False
    assert ok({"id": "t5", "is_permanent_test": True}, "real3@gmail.com") is False
    assert ok({"id": "t6"}, "") is False
    assert ok({"id": "t7"}, None) is False
