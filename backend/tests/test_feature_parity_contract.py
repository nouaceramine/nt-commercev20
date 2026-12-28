"""P677 Wave 2 contract tests: every API path owned, gates canonical, profile maps complete & coherent."""
import sys
import pytest

from core.modules_map import COMPONENTS, component_for_path
from core.feature_catalog import (
    CANONICAL_FEATURE_KEYS, OPT_IN_FEATURES, resolve_features_sync, translate_plan_features,
)
from utils.feature_guard import evaluate_feature_access
from core.business_profiles import BUSINESS_PROFILES, profile_features

NON_API_OWNED_OK = {"/", "/health", "/api/health", "/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}


def test_all_module_gates_are_canonical():
    bad = sorted({c.gate for c in COMPONENTS if c.gate and c.gate not in CANONICAL_FEATURE_KEYS})
    assert not bad, f"Non-canonical module gates: {bad}"


def test_component_keys_unique():
    keys = [c.key for c in COMPONENTS]
    assert len(keys) == len(set(keys)), "Duplicate ModuleSpec keys in COMPONENTS"


def test_all_openapi_api_paths_owned():
    from main import app
    spec = app.openapi()
    unowned = []
    for path in spec.get("paths", {}):
        if path in NON_API_OWNED_OK or not path.startswith("/api/"):
            continue
        comp = component_for_path(path)
        if comp is None:
            unowned.append(path)
    assert not unowned, f"Unowned OpenAPI paths ({len(unowned)}): {unowned[:25]}"


def test_23_profiles_complete_canonical_maps():
    assert len(BUSINESS_PROFILES) == 23
    for p in BUSINESS_PROFILES:
        bt = p["key"]
        fmap = resolve_features_sync(None, {"business_type": bt, "features_override": {}, "plan_restrictions_enforced": False})
        missing = [k for k in CANONICAL_FEATURE_KEYS if k not in fmap or not isinstance(fmap[k], bool)]
        assert not missing, f"{bt} missing/non-bool canonical keys: {missing}"
        assert not [k for k in fmap if str(k).startswith("has_")], f"{bt} leaked has_* keys"
        for opt in OPT_IN_FEATURES:
            expected = bool(profile_features(bt).get(opt, False))
            assert fmap[opt] is expected, f"{bt} opt-in {opt} expected {expected} got {fmap[opt]}"
        # profile_features explicit True/False respected
        for pk, pv in profile_features(bt).items():
            assert fmap.get(pk) is pv or pk not in CANONICAL_FEATURE_KEYS, f"{bt} profile key {pk}={pv} lost in resolver -> {fmap.get(pk)}"
        # guard evaluation agrees with resolved map
        for k in CANONICAL_FEATURE_KEYS:
            assert evaluate_feature_access(fmap, k, role="admin") == fmap[k], f"{bt} guard mismatch on {k}"


def test_plan_feature_mapping_uses_dedicated_keys():
    out = translate_plan_features({"has_advanced_reports": True, "has_pos": False, "max_products": 50})
    assert out.get("advanced_reports") is True and "reports" not in out
    assert out.get("pos") is False
    assert "max_products" not in out


def test_wave2_gates_defaults_do_not_break_visible_defaults():
    # Keys used by Wave 2 gates on pages without featureKey must default True for all 23 profiles.
    default_on_gates = ["thermal_print", "van_sales", "gift_cards", "bookings", "kiosk", "quotations",
                        "purchases", "accounting", "employees"]
    for p in BUSINESS_PROFILES:
        fmap = resolve_features_sync(None, {"business_type": p["key"], "features_override": {}, "plan_restrictions_enforced": False})
        for g in default_on_gates:
            assert fmap[g] is True, f"{p['key']} default-off gate {g} would hide/block a default menu item"
