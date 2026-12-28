"""Canonical feature catalog and single resolver (p676 Wave 1).

One vocabulary, one precedence chain, one opt-in set — used by FeatureGateMiddleware,
feature_guard, get_current_user (both variants), login, /auth/me, impersonation and
the super-admin features endpoints.

Precedence (lowest -> highest, then platform kill-switches and opt-in defaults):
  1. Live business profile defaults: profile_features(business_type) — never frozen.
  2. Mapped plan features (has_* -> canonical), applied only when tenant.plan_restrictions_enforced is True
     (True for tenants registered after p676; False by default for pre-existing tenants so nothing breaks on deploy).
  3. Legacy tenant.features_override (transition compatibility).
  4. Explicit tenant.features_manual_override (super-admin deliberate toggles).
  5. Cross-vocabulary alias synchronization (groups get the same boolean in UI and middleware).
  6. Opt-in defaults (the canonical 5 OPT_IN_FEATURES default False when absent).
  7. Platform-wide kill-switches (platform_features enabled=False mapped to canonical gates).
"""
from typing import Optional

# Canonical feature flags (superset of former KNOWN_FEATURE_KEYS(27) + SUPPORTED_FEATURES(30) + new module toggles).
CANONICAL_FEATURE_KEYS = frozenset({
    "ai_bots", "backup", "barcode", "credit_sales", "customers", "ecommerce_hub",
    "inventory", "iptv", "loyalty_points", "maintenance", "pos", "recharge",
    "reports", "wallet", "rental", "restaurant", "production",
    "accounting", "digital_services", "employees", "expenses", "partners",
    "promotions", "purchases", "screen_recording", "sms", "whatsapp",
    # Former SUPPORTED_FEATURES-only keys now first-class canonical keys:
    "real_estate_crm", "commission", "thermal_print",
    # Plan / module toggles:
    "advanced_reports", "multi_warehouse", "woocommerce", "api_access", "email_notifications",
    "bookings", "van_sales", "quotations", "gift_cards", "kiosk",
})

OPT_IN_FEATURES = frozenset({
    "ecommerce_hub", "production", "real_estate_crm", "rental", "restaurant",
})

# Groups of mutually-equivalent keys (first entry is canonical priority when both are present).
ALIAS_GROUPS = (
    ("loyalty_points", "loyalty"),
    ("maintenance", "repair_tracking"),
    ("digital_services", "iptv"),
    ("ai_bots", "ai_chat", "ai_agents"),
    ("backup", "auto_backup"),
)

# Single alias map for callers expecting FEATURE_KEY_ALIASES dict (canonical -> tuple of aliases).
FEATURE_KEY_ALIASES = {}
for _grp in ALIAS_GROUPS:
    _canon = _grp[0]
    FEATURE_KEY_ALIASES[_canon] = tuple(_grp[1:])
    for _alt in _grp[1:]:
        FEATURE_KEY_ALIASES.setdefault(_alt, tuple(x for x in _grp if x != _alt))

_ALL_ALIAS_KEYS = {k for grp in ALIAS_GROUPS for k in grp}

# Plan has_* keys -> canonical feature keys. max_* keys are limits, not feature toggles.
PLAN_FEATURE_MAP = {
    "has_pos": "pos",
    "has_inventory": "inventory",
    "has_reports": "reports",
    "has_ecommerce": "ecommerce_hub",
    "has_employee_management": "employees",
    "has_advanced_reports": "advanced_reports",
    "has_customer_loyalty": "loyalty_points",
    "has_multi_warehouse": "multi_warehouse",
    "has_woocommerce": "woocommerce",
    "has_api_access": "api_access",
    "has_sms_notifications": "sms",
    "has_email_notifications": "email_notifications",
    "has_debt_management": "credit_sales",
}

# FeatureFlagManager global platform keys (main_db.platform_features) -> canonical feature gates.
# Only mapped where turning the global key OFF should truly disable that module platform-wide.
PLATFORM_GLOBAL_TO_CANONICAL = {
    "pos": "pos",
    "purchases": "purchases",
    "inventory": "inventory",
    "customers": "customers",
    "recharge": "recharge",
    "digital_services": "digital_services",
    "repair_tracking": "maintenance",
    "ai_chat": "ai_bots",
    "ai_agents": "ai_bots",
    "whatsapp": "whatsapp",
    "reports": "reports",
    "expenses": "expenses",
    "loyalty": "loyalty_points",
}

_PLATFORM_CACHE_KEY = "feat-eff:__platform_disabled__"


def _to_bool(v) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, dict):
        return v.get("enabled", True) is not False
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("false", "0", "no", "off", "disabled"):
            return False
        if s in ("true", "1", "yes", "on", "enabled"):
            return True
    return bool(v)


def _sync_aliases(fmap: dict) -> None:
    for grp in ALIAS_GROUPS:
        found = None
        for k in grp:
            if k in fmap:
                found = _to_bool(fmap[k])
                break
        if found is not None:
            for k in grp:
                fmap[k] = found


def _apply_layer_with_aliases(fmap: dict, layer: dict) -> None:
    """Apply one precedence layer so secondary alias keys in that layer also win."""
    if not isinstance(layer, dict) or not layer:
        return
    primaries = {grp[0] for grp in ALIAS_GROUPS}
    for grp in ALIAS_GROUPS:
        sec = [k for k in grp[1:] if k in layer and layer[k] is not None]
        if sec and grp[0] not in layer:
            layer = {**layer, grp[0]: layer[sec[-1]]}
    for k, v in layer.items():
        if v is not None and not str(k).startswith("has_"):
            fmap[k] = _to_bool(v)


def translate_plan_features(plan_features: Optional[dict]) -> dict:
    out = {}
    if not isinstance(plan_features, dict):
        return out
    for pk, ck in PLAN_FEATURE_MAP.items():
        if pk in plan_features and plan_features[pk] is not None:
            out[ck] = _to_bool(plan_features[pk])
    # Also accept already-canonical keys stored on plan features (except has_*/max_*)
    for k, v in plan_features.items():
        if k in CANONICAL_FEATURE_KEYS and v is not None:
            out[k] = _to_bool(v)
    return out


def resolve_features_sync(plan_doc: Optional[dict], tenant_doc: Optional[dict], platform_disabled: Optional[set] = None) -> dict:
    """Pure canonical effective-features map shared by middleware, route guards and auth responses."""
    from core.business_profiles import profile_features

    tenant = tenant_doc if isinstance(tenant_doc, dict) else {}
    plan = plan_doc if isinstance(plan_doc, dict) else {}
    bt = tenant.get("business_type") or "retail"
    fmap = {}
    _apply_layer_with_aliases(fmap, profile_features(bt))

    # Layer 2: mapped plan features only when explicitly enabled on the tenant
    enforce_plan = tenant.get("plan_restrictions_enforced")
    if isinstance(enforce_plan, bool) and enforce_plan:
        _apply_layer_with_aliases(fmap, translate_plan_features(plan.get("features") or {}))

    # P678: paid-plan entitlement grant — Enterprise plans include has_ecommerce=True.
    # Unlock ecommerce_hub for entitled tenants even when legacy plan_restrictions_enforced
    # is unset. Layers 3 & 4 (features_override / features_manual_override) below still win.
    _pf_grant = plan.get("features") if isinstance(plan.get("features"), dict) else {}
    if _pf_grant.get("has_ecommerce") is True:
        _apply_layer_with_aliases(fmap, {"ecommerce_hub": True})

    allowed_input = CANONICAL_FEATURE_KEYS | _ALL_ALIAS_KEYS

    # Layer 3: legacy features_override (transition — existing tenants keep explicit values)
    ovr = tenant.get("features_override")
    if isinstance(ovr, dict):
        _apply_layer_with_aliases(fmap, {k: v for k, v in ovr.items() if k in allowed_input})

    # Layer 4: explicit super-admin manual overrides (win over legacy and profile)
    movr = tenant.get("features_manual_override")
    if isinstance(movr, dict):
        _apply_layer_with_aliases(fmap, {k: v for k, v in movr.items() if k in allowed_input})

    # Emit clean flat booleans (never raw has_* plan keys)
    clean = {k: _to_bool(v) for k, v in fmap.items() if not str(k).startswith("has_")}
    _sync_aliases(clean)

    # Layer 6: complete canonical defaults (opt-in False, everything else True unless explicitly set)
    for ck in sorted(CANONICAL_FEATURE_KEYS):
        if ck not in clean:
            clean[ck] = False if ck in OPT_IN_FEATURES else True
    for opt in OPT_IN_FEATURES:
        clean.setdefault(opt, False)
    _sync_aliases(clean)

    # Layer 7: platform-wide kill-switches
    if platform_disabled:
        for k in platform_disabled:
            ck = PLATFORM_GLOBAL_TO_CANONICAL.get(k, k if k in CANONICAL_FEATURE_KEYS else None)
            if ck:
                clean[ck] = False
        _sync_aliases(clean)
        for opt in OPT_IN_FEATURES:
            clean.setdefault(opt, False)
    return clean


def resolve_limits_sync(plan_doc: Optional[dict], tenant_doc: Optional[dict]) -> dict:
    """Canonical limits resolver — reads plan.limits AND plan.features.max_* plus tenant.limits_override."""
    plan = plan_doc if isinstance(plan_doc, dict) else {}
    tenant = tenant_doc if isinstance(tenant_doc, dict) else {}
    pf = plan.get("features") if isinstance(plan.get("features"), dict) else {}
    out = {}
    for k in ("max_products", "max_users", "max_warehouses"):
        if k in pf:
            try:
                out[k] = int(pf[k])
            except (TypeError, ValueError):
                pass
    pl = plan.get("limits")
    if isinstance(pl, dict):
        for k, v in pl.items():
            try:
                out[k] = int(v)
            except (TypeError, ValueError):
                pass
    lo = tenant.get("limits_override")
    if isinstance(lo, dict):
        for k, v in lo.items():
            try:
                out[k] = int(v)
            except (TypeError, ValueError):
                pass
    return out


async def load_platform_disabled_keys() -> set:
    """Read platform-wide disabled flags (cached 60s in Redis, safe fallback to DB)."""
    import json as _json
    from config.database import main_db
    from utils.cache import cache as _cache
    try:
        raw = await _cache.get(_PLATFORM_CACHE_KEY)
        if raw:
            return set(_json.loads(raw))
    except Exception:
        pass
    disabled = set()
    try:
        async for doc in main_db.platform_features.find({"enabled": False}, {"_id": 0, "key": 1}):
            k = doc.get("key")
            if k:
                disabled.add(k)
    except Exception:
        return set()  # fail-open for global kill list on DB hiccup; tenant flags still apply
    try:
        await _cache.set(_PLATFORM_CACHE_KEY, _json.dumps(sorted(disabled)), ttl=60)
    except Exception:
        pass
    return disabled


async def invalidate_platform_disabled_cache() -> None:
    from utils.cache import cache as _cache
    try:
        await _cache.delete(_PLATFORM_CACHE_KEY)
    except Exception:
        pass


def check_plan_limit(limits: Optional[dict], key: str, current_count: int, item_label_ar: str) -> None:
    """Raise HTTPException(400) only when adding NEW records above a positive cap. -1 / 0 = unlimited."""
    from fastapi import HTTPException
    if not isinstance(limits, dict):
        return
    raw = limits.get(key)
    try:
        mx = int(raw)
    except (TypeError, ValueError):
        return
    if mx > 0 and int(current_count) >= mx:
        raise HTTPException(
            status_code=400,
            detail=f"وصل حسابك إلى الحد الأقصى لـ{item_label_ar} في خطتك الحالية ({mx}). يرجى ترقية الخطة أو التواصل مع الدعم.",
        )
