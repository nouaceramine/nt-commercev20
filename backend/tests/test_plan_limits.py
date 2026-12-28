"""P677 Wave 3 tests: plan limits helper (no real tenant writes)."""
import asyncio
import pytest
from fastapi import HTTPException

from core.feature_catalog import check_plan_limit, resolve_limits_sync


def test_starter_caps_block_only_at_cap():
    limits = {'max_products': 1000, 'max_users': 2, 'max_warehouses': 1}
    check_plan_limit(limits, 'max_products', 10, 'المنتجات')
    with pytest.raises(HTTPException) as ei:
        check_plan_limit(limits, 'max_products', 1000, 'المنتجات')
    assert ei.value.status_code == 400 and 'الحد الأقصى' in ei.value.detail
    with pytest.raises(HTTPException):
        check_plan_limit(limits, 'max_users', 2, 'المستخدمين')


def test_unlimited_and_override():
    limits = resolve_limits_sync({'features': {'max_products': -1, 'max_users': 2}}, {'limits_override': {'max_users': 50}})
    assert limits['max_products'] == -1 and limits['max_users'] == 50
    check_plan_limit(limits, 'max_products', 999999, 'المنتجات')
    check_plan_limit(limits, 'max_users', 49, 'المستخدمين')
    with pytest.raises(HTTPException):
        check_plan_limit(limits, 'max_users', 50, 'المستخدمين')


def test_enforce_plan_limit_uses_tenant_db(monkeypatch):
    from utils import plan_limits as pl
    import config.database as cd

    class FakeColl:
        def __init__(self, n): self.n = n
        async def count_documents(self, q): return self.n

    class FakeDB:
        def __init__(self, n): self.n = n
        def __getitem__(self, k): return FakeColl(self.n)

    class FakeCollQ:
        def __init__(self, doc): self.doc = doc
        async def find_one(self, q, proj=None): return self.doc

    mdb = type('MDB', (), {})()
    mdb.saas_tenants = FakeCollQ({'id': 'TEST-PL-1', 'plan_id': 'P1'})
    mdb.saas_plans = FakeCollQ({'id': 'P1', 'features': {'max_users': 2}})
    monkeypatch.setattr(cd, 'main_db', mdb)
    monkeypatch.setattr(cd, 'get_tenant_db', lambda tid: FakeDB(1))
    asyncio.run(pl.enforce_plan_limit('TEST-PL-1', 'max_users', 'users', 'المستخدمين'))

    monkeypatch.setattr(cd, 'get_tenant_db', lambda tid: FakeDB(2))
    with pytest.raises(HTTPException):
        asyncio.run(pl.enforce_plan_limit('TEST-PL-1', 'max_users', 'users', 'المستخدمين'))
