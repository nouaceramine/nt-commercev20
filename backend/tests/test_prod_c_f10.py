# -*- coding: utf-8 -*-
"""p658/F10: low-stock summary — severity classifier."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from routes.products_routes import _low_stock_severity


class TestSeverity:
    def test_zero_is_out(self):
        assert _low_stock_severity(0, 10) == "out"

    def test_negative_is_out(self):
        assert _low_stock_severity(-3, 10) == "out"

    def test_below_threshold_low(self):
        assert _low_stock_severity(5, 10) == "low"

    def test_at_threshold_ok(self):
        assert _low_stock_severity(10, 10) is None

    def test_above_threshold_ok(self):
        assert _low_stock_severity(50, 10) is None

    def test_default_threshold_when_missing(self):
        assert _low_stock_severity(5, None) == "low"
        assert _low_stock_severity(5, 0) == "low"

    def test_nan_quantity_is_out(self):
        assert _low_stock_severity(float("nan"), 10) == "out"

    def test_nan_threshold_defaults(self):
        assert _low_stock_severity(15, float("inf")) is None
        assert _low_stock_severity(3, float("nan")) == "low"

    def test_custom_threshold(self):
        assert _low_stock_severity(15, 20) == "low"
        assert _low_stock_severity(25, 20) is None
