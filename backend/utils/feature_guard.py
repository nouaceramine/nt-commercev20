"""Unified feature guard (p676 Wave 1) — backed by the canonical resolver.

Both `require_feature` (legacy/compat factory) and `make_require_feature` (bound to
main.py get_current_user) resolve through the SAME canonical effective-features
map used by FeatureGateMiddleware, so route dependencies and middleware never
disagree on aliases, opt-ins, plan mappings or manual overrides.
"""
from fastapi import Depends, HTTPException
from typing import Callable

from core.feature_catalog import (
    FEATURE_KEY_ALIASES,
    OPT_IN_FEATURES,
    CANONICAL_FEATURE_KEYS,
)


def _safe_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _as_bool(v) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, dict):
        return v.get("enabled", True) is not False
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("false", "0", "no", "off"):
            return False
    return bool(v)


def _resolve_feature_val(features: dict, feature_key: str):
    if feature_key in features and features[feature_key] is not None:
        return features[feature_key], True
    for alias in FEATURE_KEY_ALIASES.get(feature_key, ()):
        if alias in features and features[alias] is not None:
            return features[alias], True
    return None, False


def evaluate_feature_access(features, feature_key: str, role: str = "") -> bool:
    """Pure predicate — canonical keys + alias fallback + canonical OPT_IN_FEATURES."""
    if role == "super_admin":
        return True
    fmap = _safe_dict(features)
    val, found = _resolve_feature_val(fmap, feature_key)
    if not found:
        return feature_key not in OPT_IN_FEATURES
    return _as_bool(val)


async def _load_tenant_features(tenant_id: str) -> dict:
    from core.business_profiles import get_effective_features
    from config.database import main_db
    return await get_effective_features(main_db, tenant_id)


async def _inner_check(feature_key: str, current_user: dict) -> dict:
    if not isinstance(current_user, dict):
        return {}
    if current_user.get("role") == "super_admin":
        return current_user
    tenant_id = current_user.get("tenant_id")
    if not tenant_id:
        return current_user

    features = current_user.get("features")
    if not isinstance(features, dict) or not features:
        features = await _load_tenant_features(tenant_id)

    if not evaluate_feature_access(features, feature_key, current_user.get("role", "")):
        raise HTTPException(status_code=403, detail="Feature disabled for this tenant.")
    return current_user


def require_feature(feature_key: str) -> Callable:
    """Legacy factory variant — keeps default `None` for direct unit-test calls."""
    async def _legacy(current_user: dict = None) -> dict:
        if current_user is None:
            return {}
        return await _inner_check(feature_key, current_user)
    return _legacy


def make_require_feature(get_current_user: Callable) -> Callable:
    def _factory(feature_key: str) -> Callable:
        async def _check(current_user: dict = Depends(get_current_user)) -> dict:
            return await _inner_check(feature_key, current_user)
        return _check
    return _factory
