# -*- coding: utf-8 -*-
"""p661/F11: purchase-unit conversion — factor guard + base-unit math."""
import os
import sys

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from routes.purchases_routes import _conversion_factor, _to_base_units
from models.schemas.catalog import ProductCreate, ProductUpdate


class TestFactor:
    def test_missing_defaults_one(self):
        assert _conversion_factor({}) == 1.0
        assert _conversion_factor({"conversion_factor": None}) == 1.0

    def test_valid(self):
        assert _conversion_factor({"conversion_factor": 12}) == 12.0

    def test_poisoned_falls_back_one(self):
        for bad in (0, -5, float("nan"), float("inf"), 1e12, "abc"):
            assert _conversion_factor({"conversion_factor": bad}) == 1.0


class TestToBaseUnits:
    def test_factor_one_passthrough(self):
        assert _to_base_units(5, 120, {"conversion_factor": 1}) == (5, 120)

    def test_carton_of_12(self):
        q, p = _to_base_units(2, 1200, {"conversion_factor": 12})
        assert q == 24 and p == 100.0

    def test_fractional_factor(self):
        q, p = _to_base_units(3, 90, {"conversion_factor": 2.5})
        assert q == 7.5 and p == 36.0

    def test_zero_price(self):
        q, p = _to_base_units(2, 0, {"conversion_factor": 10})
        assert q == 20 and p == 0.0

    def test_overflow_walls_409(self):
        with pytest.raises(HTTPException) as exc:
            _to_base_units(1e308, 1, {"conversion_factor": 1e6})
        assert exc.value.status_code == 409

    def test_no_product_doc(self):
        assert _to_base_units(7, 70, None) == (7, 70)


class TestSchemas:
    def test_create_accepts_valid(self):
        p = ProductCreate(name_en="xx", name_ar="س", purchase_price=1,
                          retail_price=1, purchase_unit="كرتون",
                          base_unit="علبة", conversion_factor=12)
        assert p.conversion_factor == 12

    def test_create_defaults_none(self):
        p = ProductCreate(name_en="xx", name_ar="س",
                          purchase_price=1, retail_price=1)
        assert p.conversion_factor is None

    @pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf"), 1e6 + 1])
    def test_create_rejects_bad_factor(self, bad):
        with pytest.raises(ValidationError):
            ProductCreate(name_en="xx", name_ar="س", purchase_price=1,
                          retail_price=1, conversion_factor=bad)

    def test_update_accepts_boundary(self):
        u = ProductUpdate(conversion_factor=1e6)
        assert u.conversion_factor == 1e6

    def test_update_rejects_zero(self):
        with pytest.raises(ValidationError):
            ProductUpdate(conversion_factor=0)
