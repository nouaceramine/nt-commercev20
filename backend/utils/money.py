"""Shared money-amount validation for wallet/financial routes (p495c)."""
import math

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
