# -*- coding: utf-8 -*-
"""p660/F12: kitchen_orders/recipes index spec — structure + wiring."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.kitchen_recipes_indexes import (
    KITCHEN_RECIPES_INDEXES, create_kitchen_recipes_indexes)
from utils import enhanced_indexes as _agg


class TestSpec:
    def test_collections_covered(self):
        assert set(KITCHEN_RECIPES_INDEXES) == {"kitchen_orders", "recipes"}

    def test_unique_id_on_kitchen(self):
        uniq = [i for i in KITCHEN_RECIPES_INDEXES["kitchen_orders"]
                if i["options"].get("unique")]
        assert len(uniq) == 1 and uniq[0]["keys"] == [("id", 1)]

    def test_unique_product_on_recipes(self):
        uniq = [i for i in KITCHEN_RECIPES_INDEXES["recipes"]
                if i["options"].get("unique")]
        assert len(uniq) == 1 and uniq[0]["keys"] == [("product_id", 1)]

    def test_reverse_component_lookup_index(self):
        keys = [tuple(k for k, _ in i["keys"])
                for i in KITCHEN_RECIPES_INDEXES["recipes"]]
        assert ("components.product_id",) in keys

    def test_status_time_compound(self):
        keys = [tuple(k for k, _ in i["keys"])
                for i in KITCHEN_RECIPES_INDEXES["kitchen_orders"]]
        assert ("status", "created_at") in keys

    def test_wired_into_aggregator(self):
        import inspect
        src = inspect.getsource(_agg.create_all_enhanced_indexes)
        assert "create_kitchen_recipes_indexes" in src


class _FakeColl:
    def __init__(self):
        self.calls = []

    async def create_index(self, keys, **options):
        self.calls.append((tuple(keys), options))


class _FakeDB:
    def __init__(self):
        self._cols = {}

    def __getitem__(self, name):
        return self._cols.setdefault(name, _FakeColl())


class TestCreate:
    def test_creates_all_and_counts(self):
        db = _FakeDB()
        res = asyncio.run(create_kitchen_recipes_indexes(db))
        assert res == {"kitchen_orders": 3, "recipes": 2}

    def test_failure_isolated_per_index(self):
        class _BadColl(_FakeColl):
            async def create_index(self, keys, **options):
                raise RuntimeError("dup key")

        db = _FakeDB()
        db._cols["kitchen_orders"] = _BadColl()
        res = asyncio.run(create_kitchen_recipes_indexes(db))
        assert res["kitchen_orders"] == 0  # فشل معزول
        assert res["recipes"] == 2         # لا يوقف البقية
