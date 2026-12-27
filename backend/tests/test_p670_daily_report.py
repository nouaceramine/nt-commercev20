"""p670: pure unit tests for exact local-day report windows and debt math."""
from datetime import datetime, date, timezone

from routes.stats_routes import (
    _local_day_key, _sale_remaining_amount, _in_local_range,
    _ts_sort_value, _wide_field_window, report_date_bounds,
)


def test_local_day_key_date_only_and_bson_and_offset():
    assert _local_day_key("2026-12-08") == "2026-12-08"
    assert _local_day_key(date(2026, 12, 8)) == "2026-12-08"
    assert _local_day_key("2026-12-26T23:30:00+00:00") == "2026-12-27"
    assert _local_day_key(datetime(2026, 12, 26, 23, 30, tzinfo=timezone.utc)) == "2026-12-27"
    assert _local_day_key("garbage") == ""
    assert _local_day_key(None) == ""


def test_sale_remaining_prefers_remaining_over_zero_debt_amount():
    # GostoFood partial rows: debt_amount == 0, real unpaid balance in remaining
    s = {"total": 525, "paid_amount": 500, "remaining": 25, "debt_amount": 0}
    assert _sale_remaining_amount(s) == 25
    assert _sale_remaining_amount({"total": 100, "paid_amount": 60, "remaining": None}) == 40
    assert _sale_remaining_amount({"total": 100, "paid_amount": 120, "remaining": -20}) == 0


def test_in_local_range_boundaries_and_ts_sort():
    assert _in_local_range("2026-12-26T23:00:00+00:00", "2026-12-27", "2026-12-27") is True
    assert _in_local_range("2026-12-26T22:59:59+00:00", "2026-12-27", "2026-12-27") is False
    assert _ts_sort_value("2026-12-27T10:00:00+00:00") > _ts_sort_value(datetime(2026, 12, 27, 9, 0, tzinfo=timezone.utc))


def test_wide_field_window_pads_bounds():
    from datetime import timedelta
    s, e, sk, ek = report_date_bounds("2026-12-27", "2026-12-27", 1)
    w = _wide_field_window("date", s, e)
    dt_clause = [c for c in w["$or"] if isinstance(c["date"]["$gte"], datetime)][0]["date"]
    assert dt_clause["$gte"] == s - timedelta(days=2)
    assert dt_clause["$lt"] == e + timedelta(days=2)
