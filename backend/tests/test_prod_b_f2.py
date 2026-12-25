# -*- coding: utf-8 -*-
"""p655/F2: inventory count — variance math + schema validation."""
import os
import sys

import pytest
from pydantic import ValidationError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from routes.inventory_counts_routes import (
    CountCreateIn, CountLineIn, LinesUpdateIn, _line_variance)


class TestLineVariance:
    def test_deficit_negative(self):
        var, cost = _line_variance(10, 7, 100)
        assert var == -3 and cost == -300

    def test_surplus_positive(self):
        var, cost = _line_variance(5, 8, 50)
        assert var == 3 and cost == 150

    def test_no_variance(self):
        assert _line_variance(10, 10, 100) == (0, 0)

    def test_count_to_zero_full_deficit(self):
        var, cost = _line_variance(4, 0, 403.25)
        assert var == -4 and cost == round(-4 * 403.25, 2)

    def test_zero_cost_product(self):
        var, cost = _line_variance(10, 8, 0)
        assert var == -2 and cost == 0

    def test_fractional_rounding(self):
        var, cost = _line_variance(1.5, 1.25, 182.63)
        assert var == -0.25
        assert cost == round(-0.25 * 182.63, 2)


class TestSchemas:
    def test_line_rejects_negative_count(self):
        with pytest.raises(ValidationError):
            CountLineIn(product_id="p1", counted_qty=-1)

    def test_line_rejects_nan_inf(self):
        for bad in (float("nan"), float("inf")):
            with pytest.raises(ValidationError):
                CountLineIn(product_id="p1", counted_qty=bad)

    def test_create_defaults(self):
        c = CountCreateIn()
        assert c.note == "" and c.product_ids is None

    def test_lines_update_accepts_batch(self):
        u = LinesUpdateIn(lines=[
            CountLineIn(product_id="a", counted_qty=3),
            CountLineIn(product_id="b", counted_qty=0),
        ])
        assert len(u.lines) == 2
