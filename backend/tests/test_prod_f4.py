"""p649/F4: expected_cash must deduct cash purchases & cash expenses of the session."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from routes.daily_sessions_routes import _session_expected_cash


class TestSessionExpectedCash:
    def test_brief_scenario_purchase_deducted(self):
        # افتتاحي 1000 + مبيعات نقدية 500 + شراء نقدي 200 → 1300 (وليس 1500)
        assert _session_expected_cash(1000, 500, 0, 0, 0, 200) == 1300

    def test_expense_and_purchase_deducted(self):
        assert _session_expected_cash(1000, 500, 0, 0, 50, 200) == 1250

    def test_debt_flows_still_counted(self):
        # تحصيل دين يزيد المتوقع وتسديد دين ينقصه — السلوك القديم محفوظ
        assert _session_expected_cash(1000, 500, 300, 100, 0, 0) == 1700

    def test_legacy_defaults_keep_old_formula(self):
        # حصة قديمة بلا الحقول الجديدة → نفس نتيجة الصيغة القديمة
        assert _session_expected_cash(1000, 500, 0, 0) == 1500

    def test_none_and_poison_clamped(self):
        assert _session_expected_cash(None, float("nan"), 0, 0, None, None) == 0
