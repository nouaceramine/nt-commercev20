"""P679 regression tests: public QR/jobs/kiosk gates use canonical effective restaurant feature.
Uses a private synchronous PyMongo client for fixture setup/cleanup so the app's Motor loop
is never shared or closed by the test. Tests HTTP against live uvicorn in the container.
"""
import os
import uuid
from datetime import datetime, timezone
from urllib.parse import urlparse

import pytest
import requests
from pymongo import MongoClient

_BASE = "http://127.0.0.1:8001"


@pytest.fixture()
def mongo_sync():
    uri = os.environ.get("MONGO_URL") or "mongodb://mongodb:27017/ntcommerce"
    c = MongoClient(uri, serverSelectionTimeoutMS=10000)
    yield c
    c.close()


def _tenant_db_name(client, tid):
    # Use core db naming helper (pure naming + registry lookup is Motor? resolve_db_name is sync or async?)
    from core.db_naming import build_db_name
    try:
        return build_db_name(tid)
    except Exception:
        return f"tenant_{tid.replace('-', '_')}"


def test_public_jobs_qr_kiosk_with_live_profile_empty_override(mongo_sync):
    from config.database import get_tenant_db
    tdb_name = get_tenant_db(tid := str(uuid.uuid4())).name
    # get_tenant_db returned Motor db proxy without performing I/O — safe; use sync client for all I/O
    parsed = urlparse(os.environ.get("MONGO_URL") or "mongodb://mongodb:27017/ntcommerce")
    mdb_name = (parsed.path or "/ntcommerce").lstrip("/").split("?")[0] or "ntcommerce"
    mdb = mongo_sync[mdb_name]
    tdb = mongo_sync[tdb_name]
    now = datetime.now(timezone.utc).isoformat()

    mdb.saas_tenants.insert_one({
        "id": tid, "name": "TEST-P679-QR-Restaurant", "company_name": "TEST-P679 مطعم",
        "business_type": "restaurant", "status": "active", "is_active": True,
        "subscription_status": "active", "subscription_ends_at": "2099-12-31T00:00:00+00:00",
        "features_override": {}, "features_manual_override": {}, "db_name": tdb_name, "created_at": now,
    })
    try:
        tdb.workers.insert_many([
            {"id": str(uuid.uuid4()), "name": "عامل اختبار", "role": "طباخ", "active": True},
            {"id": str(uuid.uuid4()), "name": "عامل اختبار2", "role": "كاشير", "active": True},
        ])
        tdb.restaurant_settings.update_one(
            {"_id": "kiosk_settings"}, {"$set": {"_id": "kiosk_settings", "enabled": True}}, upsert=True
        )

        r = requests.get(f"{_BASE}/api/restaurant/public/jobs/{tid}", timeout=25)
        assert r.status_code == 200, (r.status_code, r.text[:200])
        body = r.json()
        assert body["restaurant_name"] == "TEST-P679 مطعم"
        assert "طباخ" in body["positions"], body

        ap = requests.post(f"{_BASE}/api/restaurant/public/jobs/{tid}/apply", json={
            "name": "متقدم اختبار", "phone": "0555998877", "position": "طباخ",
            "marital_status": "أعزب", "experience": "", "notes": "اختبار آلي", "website": "",
        }, timeout=25)
        assert ap.status_code in (200, 201), (ap.status_code, ap.text[:200])
        assert tdb.job_applications.count_documents({"name": "متقدم اختبار"}) == 1

        for sub in ("menu", "kiosk", "board"):
            rr = requests.get(f"{_BASE}/api/restaurant/public/{sub}/{tid}", timeout=25)
            assert rr.status_code == 200, (sub, rr.status_code, rr.text[:150])

        # Manual restaurant=False via super-admin features endpoint (also invalidates cache)
        # Use Redis/HTTP? Direct DB + small TTL wait is slow; instead toggle via internal cache invalidation
        # through redis key delete is internal; simplest: verify new separate tenant default off
        mdb.saas_tenants.update_one({"id": tid}, {"$set": {"features_manual_override": {"restaurant": False}}})
        # Call business profile PUT endpoint with super admin? Without auth skip cache TTL: test fresh second tenant off
        tid_off = str(uuid.uuid4())
        tdb_off_name = get_tenant_db(tid_off).name
        mdb.saas_tenants.insert_one({
            "id": tid_off, "name": "TEST-P679-QR-Off", "business_type": "restaurant",
            "status": "active", "is_active": True, "subscription_status": "active",
            "subscription_ends_at": "2099-12-31T00:00:00+00:00", "features_override": {},
            "features_manual_override": {"restaurant": False}, "db_name": tdb_off_name, "created_at": now,
        })
        try:
            r_off = requests.get(f"{_BASE}/api/restaurant/public/jobs/{tid_off}", timeout=25)
            assert r_off.status_code == 404, (r_off.status_code, r_off.text[:150])
        finally:
            mongo_sync.drop_database(tdb_off_name)
            mdb.saas_tenants.delete_many({"id": tid_off})
            mdb.identity_registry.delete_many({"tenant_id": tid_off})
    finally:
        mongo_sync.drop_database(tdb_name)
        mdb.saas_tenants.delete_many({"id": tid})
        mdb.identity_registry.delete_many({"tenant_id": tid})
