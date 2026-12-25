# -*- coding: utf-8 -*-
"""p664/F1-إتمام: manual quantity edit records a stock_movements adjust entry."""
import inspect
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from routes import products_routes


class TestManualEditLedgerHook:
    def test_hook_present_in_update_flow(self):
        src = inspect.getsource(products_routes.create_products_routes)
        assert "record_movement" in src
        assert 'source="adjust"' in src
        assert 'note="تعديل يدوي عبر شاشة المنتج"' in src

    def test_hook_inside_quantity_change_guard(self):
        # الخطاف داخل if new_quantity != old_quantity — لا حركة بلا تغيّر فعلي
        src = inspect.getsource(products_routes.create_products_routes)
        guard = src.index("if new_quantity != old_quantity:")
        hook = src.index("record_movement", guard)
        update = src.index("update_data[\"updated_at\"]", guard)
        assert guard < hook < update

    def test_hook_uses_transaction_session(self):
        src = inspect.getsource(products_routes.create_products_routes)
        guard = src.index("if new_quantity != old_quantity:")
        hook_block = src[guard:src.index('update_data["updated_at"]', guard)]
        assert "session=tx_session" in hook_block

    def test_hook_signed_change(self):
        src = inspect.getsource(products_routes.create_products_routes)
        assert "change=new_quantity - old_quantity" in src

    def test_created_by_traced(self):
        src = inspect.getsource(products_routes.create_products_routes)
        assert "created_by=changed_by" in src
