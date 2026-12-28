"""P680 tests: agent/bulk/org-tree canonical overrides + unconfigured-mock email visibility.

Uses a private synchronous pymongo client for seed/cleanup and `requests` against the
live in-container server (127.0.0.1:8001) — never touches Motor or TestClient loops.
All write operations target isolated TEST-P680-* tenants / TEST-P680 agents only.
"""
import asyncio
import os
import uuid
from urllib.parse import urlparse

import pymongo
import pytest
import requests

from utils.auth import create_access_token

_BASE = "http://127.0.0.1:8001"
_RUN = uuid.uuid4().hex[:8]
_TID_A = f"TEST-P680-A-{_RUN}"
_TID_B = f"TEST-P680-B-{_RUN}"
_AGENT_ID = f"TEST-P680-AGENT-{_RUN}"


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
def tokens(main_mdb):
    sa = main_mdb.users.find_one({"role": {"$in": ["super_admin", "saas_admin"]}, "id": {"$exists": True}})
    assert sa, "No super_admin user in users collection"
    sa_tok = create_access_token({"sub": sa["id"], "role": "super_admin", "type": "super_admin",
                                  "pwv": sa.get("password_version", 0)})
    agent_tok = create_access_token({"sub": _AGENT_ID, "role": "agent", "type": "agent"})
    return {"sa": sa_tok, "agent": agent_tok}


@pytest.fixture(scope="module")
def seeded(main_mdb, tokens):
    main_mdb.saas_agents.insert_one({
        "id": _AGENT_ID, "name": "TEST-P680 Agent", "email": f"{_AGENT_ID.lower()}@example.test",
        "is_active": True, "permissions": {"can_manage_features": True}, "level": 1,
    })
    main_mdb.saas_tenants.insert_many([
        {
            "id": _TID_A, "name": "TEST-P680 Alpha", "company_name": "TEST-P680 Alpha",
            "email": f"{_TID_A.lower()}@example.test", "business_type": "restaurant",
            "is_active": True, "features_override": {},
            "features_manual_override": {"restaurant": False}, "agent_id": _AGENT_ID,
        },
        {
            "id": _TID_B, "name": "TEST-P680 Beta", "company_name": "TEST-P680 Beta",
            "email": f"{_TID_B.lower()}@example.test", "business_type": "restaurant",
            "is_active": True, "features_override": {"restaurant": False},
            "features_manual_override": {}, "agent_id": _AGENT_ID,
        },
    ])
    yield True
    main_mdb.saas_tenants.delete_many({"id": {"$in": [_TID_A, _TID_B]}})
    main_mdb.saas_agents.delete_many({"id": _AGENT_ID})
    main_mdb.audit_log.delete_many({"tenant_id": {"$in": [_TID_A, _TID_B]}})


def test_org_tree_uses_canonical_effective_features(seeded, main_mdb, tokens):
    r = requests.get(f"{_BASE}/api/saas/org-tree", headers={"Authorization": f"Bearer {tokens['sa']}"}, timeout=30)
    assert r.status_code == 200, r.text[:300]
    tmap = {t["id"]: t for t in r.json()["tenants"]}
    ga = tmap[_TID_A]["gates"]["restaurant"]
    assert ga["value"] is False and ga["source"] == "override"
    # Tenant B has legacy override False — agent PUT True must beat manual/profile via manual map
    gb = tmap[_TID_B]["gates"]["restaurant"]
    assert gb["value"] is False and gb["source"] == "override"


def test_agent_toggle_writes_manual_override_not_masked_legacy(seeded, main_mdb, tokens):
    h = {"Authorization": f"Bearer {tokens['agent']}"}
    # A currently manual restaurant=False; agent sets True -> manual must become True and effective True
    r = requests.put(f"{_BASE}/api/saas/agent/my-tenants/{_TID_A}/features/restaurant",
                     json={"value": True}, headers=h, timeout=30)
    assert r.status_code == 200, r.text[:300]
    d = main_mdb.saas_tenants.find_one({"id": _TID_A})
    assert (d.get("features_manual_override") or {}).get("restaurant") is True
    assert "restaurant" not in (d.get("features_override") or {})

    # value=None clears manual override -> restaurant profile True
    r2 = requests.put(f"{_BASE}/api/saas/agent/my-tenants/{_TID_A}/features/restaurant",
                      json={"value": None}, headers=h, timeout=30)
    assert r2.status_code == 200, r2.text[:300]
    d2 = main_mdb.saas_tenants.find_one({"id": _TID_A})
    assert "restaurant" not in (d2.get("features_manual_override") or {})
    r3 = requests.get(f"{_BASE}/api/saas/org-tree", headers={"Authorization": f"Bearer {tokens['sa']}"}, timeout=30)
    tmap = {t["id"]: t for t in r3.json()["tenants"]}
    ga = tmap[_TID_A]["gates"]["restaurant"]
    assert ga["value"] is True and ga["source"] == "profile"


def test_bulk_toggle_writes_manual_override_and_clears_both_on_null(seeded, main_mdb, tokens):
    h = {"Authorization": f"Bearer {tokens['sa']}"}
    r = requests.put(f"{_BASE}/api/saas/features/bulk",
                     json={"tenant_ids": [_TID_A, _TID_B], "gate": "restaurant", "value": False},
                     headers=h, timeout=30)
    assert r.status_code == 200, r.text[:300]
    for tid in (_TID_A, _TID_B):
        d = main_mdb.saas_tenants.find_one({"id": tid})
        assert (d.get("features_manual_override") or {}).get("restaurant") is False
        assert "restaurant" not in (d.get("features_override") or {})

    r2 = requests.put(f"{_BASE}/api/saas/features/bulk",
                      json={"tenant_ids": [_TID_A, _TID_B], "gate": "restaurant", "value": None},
                      headers=h, timeout=30)
    assert r2.status_code == 200, r2.text[:300]
    for tid in (_TID_A, _TID_B):
        d = main_mdb.saas_tenants.find_one({"id": tid})
        assert "restaurant" not in (d.get("features_manual_override") or {})
        assert "restaurant" not in (d.get("features_override") or {})


def test_unconfigured_mock_records_failure_and_explicit_mock_does_not(monkeypatch):
    from services.email_service import EmailService

    rec_email = f"p680-unconf-{_RUN}@gmail.com"
    expl_email = f"p680-expl-{_RUN}@gmail.com"

    class _FakeFailures:
        def __init__(self):
            self.docs = {}

        async def update_one(self, filt, upd, upsert=False):
            k = filt["email"]
            if k not in self.docs:
                if not upsert:
                    return None
                self.docs[k] = {"email": k, "count": 0}
            self.docs[k].update(upd.get("$set") or {})
            for f, inc in (upd.get("$inc") or {}).items():
                self.docs[k][f] = self.docs[k].get(f, 0) + inc
            return None

    fake_col = _FakeFailures()

    class _FakeMDB:
        email_delivery_failures = fake_col

    # Patch module attribute so `from config.database import main_db` inside send_email
    # never touches the global Motor client (no Motor loop binding at all).
    monkeypatch.setattr("config.database.main_db", _FakeMDB())

    svc = EmailService()

    async def cfg_unconf():
        return {"resend_key": "", "sendgrid_key": "", "brevo_key": "", "sender": "x", "preference": "auto"}

    async def cfg_explicit_mock():
        return {"resend_key": "", "sendgrid_key": "", "brevo_key": "", "sender": "x", "preference": "mock"}

    async def _run_all():
        svc._resolved_config = cfg_unconf
        ok = await svc.send_email(rec_email, "P680 test", "<p>hi</p>")
        assert ok is True  # return contract preserved
        # second call within 1h is throttled -> count stays 1
        await svc.send_email(rec_email, "P680 test", "<p>hi</p>")
        svc._resolved_config = cfg_explicit_mock
        await svc.send_email(expl_email, "P680 explicit", "<p>hi</p>")

    asyncio.run(_run_all())
    doc = fake_col.docs.get(rec_email)
    assert doc and doc.get("last_event") == "provider_not_configured"
    assert doc.get("count") == 1
    assert expl_email not in fake_col.docs
