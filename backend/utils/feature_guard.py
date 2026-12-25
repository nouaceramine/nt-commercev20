"""
Feature guard dependency factory for per-tenant feature flag enforcement.

Usage:
    from utils.feature_guard import make_require_feature
    require_feature = make_require_feature(get_current_user)
    app.include_router(router, prefix="/api",
                       dependencies=[Depends(require_feature("rental"))])

The guard reads the tenant's resolved feature set (plan defaults merged with
features_override), honors canonical cross-vocabulary aliases and OPT_IN_FEATURES
default-deny semantics, guards against legacy non-dict poison, and raises HTTP 403
when disabled. SUPER_ADMIN always bypasses.
"""
from fastapi import Depends, HTTPException
from typing import Callable

from core.feature_flags import FEATURE_KEY_ALIASES, OPT_IN_FEATURES


def _safe_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _resolve_feature_val(features: dict, feature_key: str):
    """Look up feature_key directly, then via canonical cross-vocabulary aliases."""
    if feature_key in features and features[feature_key] is not None:
        return features[feature_key], True
    for alias in FEATURE_KEY_ALIASES.get(feature_key, ()):
        if alias in features and features[alias] is not None:
            return features[alias], True
    return None, False


def _is_enabled_value(feature_val) -> bool:
    if isinstance(feature_val, bool):
        return feature_val
    if isinstance(feature_val, dict):
        return feature_val.get("enabled") is not False
    return bool(feature_val)


def evaluate_feature_access(features, feature_key: str, role: str = "") -> bool:
    """Pure predicate used by both FastAPI guards and contract tests."""
    if role == "super_admin":
        return True
    fmap = _safe_dict(features)
    val, found = _resolve_feature_val(fmap, feature_key)
    if not found:
        return feature_key not in OPT_IN_FEATURES
    return _is_enabled_value(val)


async def _load_tenant_features(tenant_id: str) -> dict:
    from config.database import main_db
    tenant = await main_db.saas_tenants.find_one(
        {"id": tenant_id}, {"_id": 0, "features_override": 1, "plan_id": 1}
    )
    if not tenant:
        return {}
    plan = await main_db.saas_plans.find_one(
        {"id": tenant.get("plan_id")}, {"_id": 0, "features": 1}
    )
    plan_features = _safe_dict((plan or {}).get("features"))
    overrides = _safe_dict(tenant.get("features_override"))
    return {**plan_features, **overrides}


async def _inner_check(feature_key: str, current_user: dict) -> dict:
    """Shared implementation used by both factory variants."""
    if not isinstance(current_user, dict):
        return {}
    if current_user.get("role") == "super_admin":
        return current_user

    tenant_id = current_user.get("tenant_id")
    if not tenant_id:
        return current_user

    features = current_user.get("features")
    if not isinstance(features, dict):
        features = await _load_tenant_features(tenant_id)

    if not evaluate_feature_access(features, feature_key, current_user.get("role", "")):
        raise HTTPException(
            status_code=403,
            detail="Feature disabled for this tenant.",
        )
    return current_user


def require_feature(feature_key: str) -> Callable:
    """Legacy factory variant (prefer make_require_feature for bound auth)."""
    async def _check(current_user: dict = None) -> dict:
        if current_user is None:
            return {}
        return await _inner_check(feature_key, current_user)
    return _check


def make_require_feature(get_current_user: Callable) -> Callable:
    """
    Bound version of require_feature that uses a specific get_current_user
    dependency. Wire in main.py or module registration files.
    """
    def _factory(feature_key: str) -> Callable:
        async def _check(current_user: dict = Depends(get_current_user)) -> dict:
            return await _inner_check(feature_key, current_user)
        return _check
    return _factory
