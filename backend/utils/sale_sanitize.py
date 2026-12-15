"""P577: strict-JSON read-path defense for the sales & customers surfaces.

Legacy BSON documents written BEFORE the write walls (p508/P569) can hold
NaN/Inf numbers. One poisoned document otherwise 500s the whole list or
report (the P575-001/P576-001 read-path doctrine): sanitize at the read
choke points. Write paths stay walled (422/400) — display defense only.
"""
import math


def finite_or_zero(value):
    """Non-finite / non-numeric -> 0; everything else passes through."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return 0
    return f if math.isfinite(f) else 0


SALE_NUMBER_FIELDS = (
    "total", "paid_amount", "remaining", "debt_amount", "discount",
    "subtotal", "delivery_fee", "tax",
)
SALE_ITEM_NUMBER_FIELDS = (
    "quantity", "unit_price", "discount", "purchase_price", "total",
)
CUSTOMER_NUMBER_FIELDS = (
    "balance", "total_debt", "total_purchases", "max_debt_limit",
    "special_discount", "loyalty_points",
)
INSTALLMENT_NUMBER_FIELDS = ("amount", "principal_share", "interest_share")
# P586: quotation & gift-card read surfaces (list/detail/stats/check) — the
# same legacy-poison doctrine as the sale/customer surfaces (P577)
QUOTE_NUMBER_FIELDS = ("subtotal", "discount", "total")
QUOTE_ITEM_NUMBER_FIELDS = ("quantity", "price", "discount", "total")
GIFT_CARD_NUMBER_FIELDS = ("balance", "initial_balance")


def _clamp_fields(doc, fields):
    if isinstance(doc, dict):
        for key in fields:
            if key not in doc:
                continue
            v = doc[key]
            if v is None:
                continue  # keep the response shape unchanged
            if isinstance(v, bool):
                doc[key] = 0  # P632-005: bool poison on a numeric field
                continue
            if isinstance(v, (int, float)):
                if isinstance(v, float) and not math.isfinite(v):
                    doc[key] = 0
                continue
            # P632-005: the float-only clamp let TEXT poison through verbatim
            # (a legacy text balance reached GET /api/customers as-is —
            # probe-measured). Convert like finite_or_zero ("120.5" -> 120.5)
            # or clamp ("موروث-نصي" -> 0) so read surfaces never leak text
            # where the UI expects a number (P581 display doctrine).
            try:
                f = float(v)
            except (TypeError, ValueError):
                f = None
            doc[key] = f if (f is not None and math.isfinite(f)) else 0
    return doc


def sanitize_sale_numbers(doc):
    """In-place: clamp legacy non-finite floats on a sale doc for READs."""
    _clamp_fields(doc, SALE_NUMBER_FIELDS)
    if isinstance(doc, dict):
        for item in doc.get("items") or []:
            _clamp_fields(item, SALE_ITEM_NUMBER_FIELDS)
        for pay in doc.get("payments") or []:
            _clamp_fields(pay, ("amount",))
    return doc


def sanitize_customer_numbers(doc):
    return _clamp_fields(doc, CUSTOMER_NUMBER_FIELDS)


def sanitize_installment_numbers(doc):
    return _clamp_fields(doc, INSTALLMENT_NUMBER_FIELDS)


def sanitize_quotation_numbers(doc):
    """In-place: clamp legacy non-finite floats on a quotation doc for READs."""
    _clamp_fields(doc, QUOTE_NUMBER_FIELDS)
    if isinstance(doc, dict):
        for item in doc.get("items") or []:
            _clamp_fields(item, QUOTE_ITEM_NUMBER_FIELDS)
    return doc


def sanitize_gift_card_numbers(doc):
    return _clamp_fields(doc, GIFT_CARD_NUMBER_FIELDS)
