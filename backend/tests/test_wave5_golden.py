"""P677 Wave 5 tests: golden template filters, index manifest, migrations, report-only robot."""
import asyncio
import copy
import uuid

import pytest

_LOOP = asyncio.new_event_loop()


def _run(coro):
    return _LOOP.run_until_complete(coro)

from config.database import client
from services import tenant_template as tt


class _FakeMainDb:
    saas_tenants = None


def test_is_tenant_collection_excludes_platform():
    for bad in ("wallets", "leads", "saas_tenants", "platform_features", "wallet_transactions", "agent_tasks"):
        assert tt._is_tenant_collection(bad) is False, bad
    for good in ("products", "sales", "settings", "customers", "loyalty_settings"):
        assert tt._is_tenant_collection(good) is True, good


def test_copy_and_material_filter_platform_collections(monkeypatch):
    suffix = uuid.uuid4().hex[:10]
    tpl_name = f"TEST_P677_W5_TPL_{suffix}"
    tdb_name = f"TEST_P677_W5_TEN_{suffix}"
    tdb_id = f"TEST-P677-W5-{suffix}"
    tpl = client[tpl_name]
    tdb = client[tdb_name]

    real_client = tt.client

    class _ClientWrap:
        def __getitem__(self, k):
            return tpl if k == "template_tenant" else real_client[k]

    async def fake_migrate(dbname):
        return []

    async def fake_store(tid):
        return {"skipped": True}

    async def scenario():
        try:
            await tpl.wallets.insert_one({"id": "leak-wallet", "balance": 999})
            await tpl.leads.insert_one({"id": "leak-lead"})
            await tpl.products.create_index([("barcode", 1)], name="w5_test_barcode_idx")
            await tpl.products.insert_one({"id": "p-seed", "code": "PSEED", "name": "SeedProd"})

            monkeypatch.setattr(tt, "client", _ClientWrap())
            monkeypatch.setattr(tt, "get_tenant_db", lambda tid: tdb)
            import services.migrations_runner as mr
            monkeypatch.setattr(mr, "migrate_database", fake_migrate)
            import services.store_template as st
            monkeypatch.setattr(st, "copy_store_to_tenant", fake_store)

            stats = await tt.copy_template_to_tenant(tdb_id)
            assert "wallets" not in await tdb.list_collection_names(), "wallets leaked into tenant DB"
            assert "leads" not in await tdb.list_collection_names(), "leads leaked into tenant DB"
            assert stats["docs"] >= 1
            assert "non_tenant_collections_present" in stats

            # Pre-existing leaked collections in tenant DB are reported, never dropped
            await tdb.leads.insert_one({"id": "existing-lead"})
            stats2 = await tt.copy_template_to_tenant(tdb_id)
            assert "leads" in stats2["non_tenant_collections_present"]
            assert await tdb.leads.count_documents({}) == 1, "must NOT drop pre-existing collections"

            mat = await tt._material_collections(tpl)
            assert "wallets" not in mat and "leads" not in mat and "products" in mat
        finally:
            await client.drop_database(tpl_name)
            await client.drop_database(tdb_name)

    _run(scenario())


def test_index_manifest_is_code_owned_and_clean():
    from core.index_manifest import get_index_manifest, INDEX_MANIFEST_VERSION
    m = get_index_manifest()
    assert isinstance(m, dict) and len(m) > 100 and INDEX_MANIFEST_VERSION >= 1
    for col in m:
        assert tt._is_tenant_collection(col)


def test_migrations_002_003_preserve_protected_docs_and_settings():
    import importlib

    suffix = uuid.uuid4().hex[:10]
    dbname = f"TEST_P677_W5_MIG_{suffix}"
    tdb = client[dbname]
    protected = ("journal_entries", "accounts", "cash_boxes", "kitchen_orders")

    async def scenario():
        try:
            # Seed protected docs (fake test-only DB) + pre-existing settings with custom values
            for p in protected:
                await tdb[p].insert_many([{"id": f"{p}-1", "total_debit": 100, "total_credit": 100, "qty": 5}, {"id": f"{p}-2", "balance": 42}])
            await tdb.settings.insert_one({"id": "general", "low_stock_threshold": 77, "currency": "EUR"})
            from bson.json_util import dumps as _jd
            before_docs = {p: sorted([_jd(d) for d in await tdb[p].find({}).to_list(100)]) for p in protected}

            m001 = importlib.import_module("migrations.001_ensure_counters")
            m002 = importlib.import_module("migrations.002_index_sync")
            m003 = importlib.import_module("migrations.003_defaults_sync")
            await m001.up(tdb)
            r2 = await m002.up(tdb)
            r3 = await m003.up(tdb)
            # Run second time -> idempotent, nothing left to add in 003
            r3_bis = await m003.up(tdb)

            after_docs = {p: sorted([_jd(d) for d in await tdb[p].find({}).to_list(100)]) for p in protected}
            assert before_docs == after_docs, "Protected collection documents were modified!"
            st = await tdb.settings.find_one({"id": "general"})
            assert st["low_stock_threshold"] == 77, "Existing setting value overwritten!"
            assert st["currency"] == "EUR"
            assert st["debt_reminder_days"] == 30 and st["language"] == "ar"
            assert r3_bis["settings_missing_defaults_added"] == 0
            assert r2["indexes_created"] >= 0
            # Index creation actually applied a canonical products index
            idx_names = {i["name"] async for i in tdb.products.list_indexes()}
            assert len(idx_names) > 1
        finally:
            await client.drop_database(dbname)

    _run(scenario())


def test_robot_report_only_and_db_name_resolution():
    from robots.data_integrity_robot import DataIntegrityRobot

    suffix = uuid.uuid4().hex[:10]
    tdb_name = f"TEST_P677_W5_ROB_{suffix}"
    tdb = client[tdb_name]

    class _Notif:
        def __init__(self): self.msgs = []
        async def send_to_admins(self, *args, **kw): self.msgs.append((args, kw))

    async def scenario():
        try:
            sale = {"id": "s1", "total_amount": 500, "items": [{"quantity": 2, "unit_price": 100}]}
            await tdb.sales.insert_one(dict(sale))
            await tdb.products.insert_one({"id": "pr1", "quantity": -7})
            notif = _Notif()
            robot = DataIntegrityRobot(None, client, notif)
            await robot._fix_sale_totals({"id": "TEST-x"}, tdb)
            await robot._fix_negative_quantities({"id": "TEST-x"}, tdb)
            after_sale = await tdb.sales.find_one({"id": "s1"})
            after_prod = await tdb.products.find_one({"id": "pr1"})
            assert after_sale["total_amount"] == 500, "Robot modified sales.total_amount!"
            assert "_integrity_fixed_at" not in after_sale
            assert after_prod["quantity"] == -7, "Robot zeroed negative stock!"
            assert robot.stats["sales_flagged"] == 1
            assert robot.stats["negative_qty_flagged"] == 1
            assert len(notif.msgs) == 2
        finally:
            await client.drop_database(tdb_name)

    _run(scenario())
