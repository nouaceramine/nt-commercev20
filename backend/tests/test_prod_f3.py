"""p650/F3: weighted average cost — purchase updates avg_cost, COGS uses avg when enabled."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from routes.purchases_routes import _weighted_avg_cost
from services.application.sales_service import _cost_basis


class TestWeightedAvgCost:
    def test_first_purchase_sets_avg(self):
        # شراء 10 بـ 100 على رصيد 0 → avg = 100
        assert _weighted_avg_cost(0, 0, 10, 100) == 100

    def test_second_purchase_weights_avg(self):
        # شراء 10 بـ 100 ثم 10 بـ 150 → avg = 125
        avg1 = _weighted_avg_cost(0, 0, 10, 100)
        assert _weighted_avg_cost(10, avg1, 10, 150) == 125

    def test_cogs_scenario_from_brief(self):
        # بيع 5 بعد الشراءين → COGS = 5×125 = 625 (وليس 5×150 = 750)
        avg = _weighted_avg_cost(0, 0, 10, 100)
        avg = _weighted_avg_cost(10, avg, 10, 150)
        prod = {"use_average_price": True, "avg_cost": avg, "purchase_price": 150}
        assert 5 * _cost_basis(prod) == 625

    def test_negative_old_stock_takes_incoming_cost(self):
        # رصيد سالب (وضع مرن) → المتوسط = تكلفة الوارد الجديدة
        assert _weighted_avg_cost(-4, 80, 10, 150) == 150

    def test_zero_qty_keeps_avg(self):
        assert _weighted_avg_cost(10, 120, 0, 999) == 120

    def test_rounding_four_decimals(self):
        assert _weighted_avg_cost(3, 100, 2, 103.5) == round((300 + 207) / 5, 4)


class TestCostBasis:
    def test_avg_used_when_enabled_and_positive(self):
        prod = {"use_average_price": True, "avg_cost": 125, "purchase_price": 150}
        assert _cost_basis(prod) == 125

    def test_last_price_when_flag_off(self):
        prod = {"use_average_price": False, "avg_cost": 125, "purchase_price": 150}
        assert _cost_basis(prod) == 150

    def test_last_price_when_avg_zero(self):
        prod = {"use_average_price": True, "avg_cost": 0, "purchase_price": 150}
        assert _cost_basis(prod) == 150

    def test_missing_fields_fallback(self):
        assert _cost_basis({}) == 0
        assert _cost_basis({"purchase_price": None}) == 0
