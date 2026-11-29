"""Shared money-amount validation for wallet/financial routes (p495c)."""
import math
import sys

from fastapi import HTTPException


def parse_amount(value, allow_zero=False):
    """Coerce to a finite float; reject NaN/Inf/garbage/negatives with 400."""
    try:
        amount = float(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="المبلغ غير صالح")
    if not math.isfinite(amount):
        raise HTTPException(status_code=400, detail="المبلغ غير صالح")
    if allow_zero:
        if amount < 0:
            raise HTTPException(status_code=400, detail="المبلغ يجب ألا يكون سالباً")
    elif amount <= 0:
        raise HTTPException(status_code=400, detail="المبلغ يجب أن يكون أكبر من صفر")
    return amount


def finite_or_zero(value):
    """p580: legacy-poison read defense — NaN/Inf display as 0."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return 0.0
    return f if math.isfinite(f) else 0.0


def sanitize_finite_tree(node):
    """p580-001: replace every non-finite float in a JSON-ish tree with 0.

    A single legacy-poisoned document (NaN/Inf written before the write
    walls) used to blind an entire list endpoint via a strict-JSON 500.
    """
    if isinstance(node, bool):
        return node
    if isinstance(node, float):
        return node if math.isfinite(node) else 0.0
    if isinstance(node, dict):
        return {k: sanitize_finite_tree(v) for k, v in node.items()}
    if isinstance(node, list):
        return [sanitize_finite_tree(v) for v in node]
    return node


# p581-001: aggregation guard band — a $match range that passes every finite
# number and rejects the rest. BSON comparison order makes it exact: NaN sorts
# below all numbers (fails $gte), ±Inf exceeds the float64 extremes (fails the
# other side), and strings/dates/bool-missing sort outside the numeric band
# ($sum ignores non-numerics anyway). Merge into the $match before any $sum so
# ONE legacy-poisoned document can no longer NaN the whole aggregate.
_FIN_MAX = sys.float_info.max
FINITE_BAND = {"$gte": -_FIN_MAX, "$lte": _FIN_MAX}
