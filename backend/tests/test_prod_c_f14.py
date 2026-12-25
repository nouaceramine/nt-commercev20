# -*- coding: utf-8 -*-
"""p663/F14: safe deposit — schema + money guard."""
import math
import os
import sys

import pytest
from pydantic import ValidationError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from routes.cashbox_routes import _MONEY_CEILING, create_cashbox_routes


class TestWiring:
    def test_route_registered_with_locked_destination(self):
        import inspect
        src = inspect.getsource(create_cashbox_routes)
        assert '"/cash-boxes/deposit-safe"' in src
        # الوجهة مقفلة — لا to_box من العميل
        assert '"to_box": "safe"' in src
        assert "to_box: str" not in src.split("deposit-safe")[0][-800:]

    def test_uses_atomic_claim_pattern(self):
        import inspect
        src = inspect.getsource(create_cashbox_routes)
        deposit = src.split("deposit-safe", 1)[1]
        assert 'claim_filter["balance"] = {"$gte": amount}' in deposit
        assert 'reference_type": "safe_deposit"' in deposit
        assert '"cashbox.transfer"' in deposit  # نفس حدث دفتر الأستاذ

    def test_money_ceiling_doctrine(self):
        # نفس سقف P641-007 المشترك مع transfer/adjust
        assert _MONEY_CEILING == 1e12
        assert math.isfinite(_MONEY_CEILING)

    def test_personal_may_go_negative_others_not(self):
        import inspect
        src = inspect.getsource(create_cashbox_routes)
        deposit = src.split("deposit-safe", 1)[1]
        assert 'if from_box != "personal"' in deposit

    def test_note_bounded(self):
        import inspect
        src = inspect.getsource(create_cashbox_routes)
        assert "[:300]" in src.split("deposit-safe", 1)[1]
