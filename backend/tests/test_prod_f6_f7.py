# -*- coding: utf-8 -*-
"""p651/F6+F7: waste staff_meal reason + staff-meal consumption pure logic."""
import os
import sys

import pytest
from pydantic import ValidationError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from routes.production_routes import (
    StaffMealCreate, WasteCreate, _staff_meal_consumption)
from services.accounting_auto import DEFAULT_ACCOUNTS


class TestStaffMealConsumption:
    RECIPE = [  # مثال: دجاجة = 2 كويس + 2 صدر
        {"product_id": "leg", "quantity": 2, "unit_cost": 100},
        {"product_id": "breast", "quantity": 2, "unit_cost": 50},
    ]

    def test_consumption_scales_with_qty(self):
        cons, unit_cost = _staff_meal_consumption(self.RECIPE, 1, 3)
        assert cons == [
            {"product_id": "leg", "quantity": 6, "cost": 100},
            {"product_id": "breast", "quantity": 6, "cost": 50},
        ]
        assert unit_cost == 300  # 2×100 + 2×50

    def test_output_qty_division(self):
        # وصفة تنتج 4 قطع: قطعة واحدة تستهلك ربع الكميات
        cons, unit_cost = _staff_meal_consumption(self.RECIPE, 4, 1)
        assert cons[0]["quantity"] == 0.5
        assert unit_cost == 75  # (2×100+2×50)/4

    def test_zero_component_skipped(self):
        comps = self.RECIPE + [{"product_id": "zero", "quantity": 0, "unit_cost": 5}]
        cons, _ = _staff_meal_consumption(comps, 1, 2)
        assert [c["product_id"] for c in cons] == ["leg", "breast"]

    def test_total_cost_is_unit_times_qty(self):
        _, unit_cost = _staff_meal_consumption(self.RECIPE, 1, 1)
        assert round(unit_cost * 3, 2) == 900  # وجبة 3 دجاجات = 900 تكلفة


class TestSchemas:
    def test_waste_accepts_staff_meal_reason(self):  # F6
        w = WasteCreate(product_id="p1", quantity=1, reason="staff_meal")
        assert w.reason == "staff_meal"

    def test_staff_meal_schema_fields(self):
        s = StaffMealCreate(product_id="p1", quantity=2,
                            employee_name="أحمد", note="غداء")
        assert s.employee_name == "أحمد" and s.note == "غداء"

    def test_staff_meal_rejects_bad_qty(self):
        for bad in (0, -1, float("nan"), float("inf")):
            with pytest.raises(ValidationError):
                StaffMealCreate(product_id="p1", quantity=bad)

    def test_staff_meal_optionals_default_empty(self):
        s = StaffMealCreate(product_id="p1", quantity=1)
        assert s.employee_name == "" and s.note == ""


class TestChartOfAccounts:
    def test_staff_meals_account_seeded(self):  # F7: Dr 613 / Cr 380
        codes = {code: name for code, name, _, _ in DEFAULT_ACCOUNTS}
        assert codes.get("613") == "وجبات الموظفين"
        assert "380" in codes  # مخزون (دائن)
