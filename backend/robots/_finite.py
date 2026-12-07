"""Shared finite-number guards for the robot fleet (p617).

Doctrine (P590/P608 generalized to the scheduled fleet):
  * detect/sweep context -> the corrupt doc is skipped and the sweep
    survives (a poisoned legacy row must never kill the whole run);
  * store context        -> nothing non-finite or over-ceiling is ever
    written into reports/alerts/recommendations/business docs;
  * money context        -> finite + |x| <= BAND, else no write at all.
"""
import math

BAND = 1e15
MONGO_NUMERIC_BAND = {"$gte": -BAND, "$lte": BAND}
NUMERIC_TYPES = ["double", "int", "long", "decimal"]


def ff(v, default=None, band=BAND):
    """finite float — returns default for text/NaN/inf/over-band/bool."""
    if isinstance(v, bool):
        return default
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) and abs(v) <= band else default
