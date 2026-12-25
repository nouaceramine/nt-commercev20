# -*- coding: utf-8 -*-
"""p654/F1: stock ledger — movement doc builder validation."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.stock_ledger import SOURCES, _movement_doc


class TestMovementDoc:
    def test_basic_sale_movement(self):
        d = _movement_doc(product_id="p1", change=-2, qty_after=8,
                          source="sale", reference_id="s1", unit_cost=125)
        assert d["change"] == -2
        assert d["qty_before"] == 10
        assert d["qty_after"] == 8
        assert d["total_cost"] == 250
        assert d["source"] == "sale"
        assert d["id"].startswith("smv_")

    def test_purchase_positive_with_cost(self):
        d = _movement_doc(product_id="p1", change=10, qty_after=6,
                          source="purchase", unit_cost=100)
        assert d["qty_before"] == -4  # رصيد مرن سالب قبل الوارد
        assert d["total_cost"] == 1000

    def test_unknown_source_falls_to_adjust(self):
        d = _movement_doc(product_id="p1", change=1, qty_after=1, source="hack")
        assert d["source"] == "adjust"

    def test_no_cost_gives_none(self):
        d = _movement_doc(product_id="p1", change=1, qty_after=1, source="sale")
        assert d["unit_cost"] is None and d["total_cost"] is None

    def test_rejects_bad_values(self):
        for kw in (dict(product_id="", change=1, qty_after=1),
                   dict(product_id="p", change=0, qty_after=1),
                   dict(product_id="p", change=float("nan"), qty_after=1),
                   dict(product_id="p", change=float("inf"), qty_after=1),
                   dict(product_id="p", change=1, qty_after=float("nan")),
                   dict(product_id="p", change=1, qty_after=1, unit_cost=float("inf"))):
            with pytest.raises(ValueError):
                _movement_doc(source="sale", **kw)

    def test_all_sources_accepted(self):
        for s in SOURCES:
            d = _movement_doc(product_id="p", change=1, qty_after=5, source=s)
            assert d["source"] == s

    def test_note_stripped(self):
        d = _movement_doc(product_id="p", change=1, qty_after=1,
                          source="return", note="  إرجاع  ")
        assert d["note"] == "إرجاع"
