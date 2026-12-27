from datetime import datetime, timezone, timedelta
from routes.restaurant_routes import _pos_order_remaining, _edit_discount_amount
from routes.daily_sessions_routes import (
    _sess_compute_totals, _sess_is_worker_cash_cat, _sess_worker_daily_rate, _sess_date_or_dt_in_window,
)


def test_order_remaining_partial_and_discount():
    o = {'items': [{'quantity': 1, 'unit_price': 525}], 'discount': {'type': 'percent', 'value': 0, 'amount': 0},
         'payments': [{'amount': 500}], 'payment_status': 'partial'}
    assert _pos_order_remaining(o) == 25
    o2 = {'items': [{'quantity': 2, 'unit_price': 300}], 'discount': {'amount': 60}, 'payments': []}
    assert _pos_order_remaining(o2) == 540
    o3 = {'items': [{'quantity': 1, 'unit_price': 100}], 'payment_status': 'paid'}
    assert _pos_order_remaining(o3) == 0


def test_edit_discount_percent_recomputed():
    d = {'type': 'percent', 'value': 10, 'amount': 100}
    assert _edit_discount_amount(d, 2000) == 200
    assert _edit_discount_amount(d, 500) == 50
    da = {'type': 'amount', 'value': 150, 'amount': 150}
    assert _edit_discount_amount(da, 100) == 100
    assert _edit_discount_amount(da, 500) == 150


def test_session_totals_no_double_count_and_cash_separate():
    sales = [
        {'total': 15500, 'paid_amount': 15500, 'remaining': 0, 'status': 'paid', 'payment_method': 'cash'},
        {'total': 5000, 'paid_amount': 0, 'status': 'cancelled', 'payment_method': 'cash'},
        {'total': 3000, 'paid_amount': 0, 'status': 'returned'},
    ]
    exp = [
        {'category': 'أجور عمال', 'amount': 4100, 'currency': 'DZD'},
        {'category': 'سلف عمال', 'amount': 1600, 'currency': 'DZD'},
        {'category': 'غاز', 'amount': 500, 'currency': 'DZD'},
        {'category': 'إيجار', 'amount': 90000, 'recurring': True, 'currency': 'DZD'},
    ]
    pur = [{'paid_amount': 25300, 'status': 'paid'}, {'paid_amount': 999, 'status': 'cancelled'}]
    tot, active, _ = _sess_compute_totals(sales, exp, pur, 6200, [], 9980.5)
    assert tot['total_sales'] == 15500 and tot['sales_count'] == 1  # cancelled & returned excluded
    # profit = 15500 - 9980.5 - 500 gas - 6200 wages = -1180.5 (wages NOT subtracted twice, purchases NOT in profit)
    assert tot['operating_expenses'] == 500
    assert tot['worker_cash_expenses'] == 5700
    assert tot['expenses_total'] == 6200  # all non-template expenses (4100+1600+500), template 90000 excluded
    assert tot['profit'] == -1180.5
    assert tot['net_cash_movement'] == 15500 - 6200 - 25300
    # net cash movement = cash_sales 15500 - all cash expenses (4100+1600+500=6200) - purchases_paid 25300
    assert tot['purchases_paid'] == 25300


def test_worker_cats_and_period_wage():
    assert _sess_is_worker_cash_cat('أجور عمال') and _sess_is_worker_cash_cat('سلف عمال')
    assert not _sess_is_worker_cash_cat('مشتريات') and not _sess_is_worker_cash_cat('غاز')
    assert _sess_worker_daily_rate({'wage_amount': 3000, 'wage_period': 'monthly', 'daily_wage': 100}) == 100
    assert _sess_worker_daily_rate({'wage_amount': 600, 'wage_period': 'weekly'}) == 100


def test_date_only_expense_window():
    dz_offset = timezone(timedelta(hours=1))
    start = datetime(2026, 12, 27, 9, 8, tzinfo=timezone.utc)
    end = datetime(2026, 12, 27, 16, 0, tzinfo=timezone.utc)
    assert _sess_date_or_dt_in_window('2026-12-27', start, end) is True
    assert _sess_date_or_dt_in_window('2026-12-26', start, end) is False


def test_net_cash_value():
    pass
