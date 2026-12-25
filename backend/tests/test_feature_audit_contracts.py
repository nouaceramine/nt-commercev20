"""Contract and regression tests from the 2026-12-25 feature reachability audit."""
from pathlib import Path
import re

from core.feature_flags import (
    FEATURE_KEY_ALIASES,
    OPT_IN_FEATURES,
    PLATFORM_FEATURES,
)
from utils.feature_guard import evaluate_feature_access

BACKEND_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_ROOT.parent


def test_platform_features_robots_count_matches_registry():
    robots_feat = next(f for f in PLATFORM_FEATURES if f["key"] == "robots")
    robot_files = list((BACKEND_ROOT / "robots").glob("*_robot.py"))
    assert len(robot_files) == 15
    assert "15" in robots_feat["desc_ar"]
    assert "15" in robots_feat["desc_fr"]


def test_opt_in_features_match_frontend_auth_context():
    auth_ctx = REPO_ROOT / "frontend" / "src" / "contexts" / "AuthContext.js"
    if not auth_ctx.exists():
        # Inside backend container frontend/ is not mounted ? skip file parity only.
        return
    txt = auth_ctx.read_text(encoding="utf-8")
    m = re.search(r"OPT_IN_FEATURES\s*=\s*new Set\(\[(.*?)\]\)", txt, re.S)
    assert m is not None
    fe_set = set(re.findall(r"['\"]([^'\"]+)['\"]", m.group(1)))
    assert fe_set == set(OPT_IN_FEATURES)


def test_feature_guard_opt_in_default_deny_and_super_admin_bypass():
    assert evaluate_feature_access({}, "real_estate_crm", role="admin") is False
    assert evaluate_feature_access({}, "rental", role="admin") is False
    assert evaluate_feature_access({}, "production", role="admin") is False
    assert evaluate_feature_access({}, "ecommerce_hub", role="admin") is False
    assert evaluate_feature_access({}, "restaurant", role="admin") is False
    assert evaluate_feature_access({}, "real_estate_crm", role="super_admin") is True
    assert evaluate_feature_access({"real_estate_crm": True}, "real_estate_crm", role="admin") is True
    assert evaluate_feature_access({"rental": {"enabled": False}}, "rental", role="admin") is False


def test_feature_guard_core_default_allow_and_poison_safe():
    assert evaluate_feature_access({}, "pos", role="admin") is True
    assert evaluate_feature_access("NOT_A_DICT", "pos", role="admin") is True
    assert evaluate_feature_access("NOT_A_DICT", "rental", role="admin") is False
    assert evaluate_feature_access({"pos": False}, "pos", role="admin") is False


def test_feature_guard_cross_vocabulary_aliases():
    assert "loyalty_points" in FEATURE_KEY_ALIASES["loyalty"]
    assert evaluate_feature_access({"loyalty_points": False}, "loyalty", role="admin") is False
    assert evaluate_feature_access({"loyalty": False}, "loyalty_points", role="admin") is False
    assert evaluate_feature_access({"maintenance": False}, "repair_tracking", role="admin") is False
    assert evaluate_feature_access({"repair_tracking": False}, "maintenance", role="admin") is False
    assert evaluate_feature_access({"ai_bots": False}, "ai_chat", role="admin") is False


def test_accounting_expenses_uses_canonical_date_field():
    acc = (BACKEND_ROOT / "routes" / "accounting" / "accounting_routes.py").read_text(encoding="utf-8")
    assert '"date"' in acc
    assert "expense_date" in acc  # legacy fallback retained


def test_dead_backend_aggregator_removed():
    assert not (BACKEND_ROOT / "routes" / "ecom_routes.py").exists()


def test_loyalty_page_uses_canonical_reactivation_endpoints():
    lp = REPO_ROOT / "frontend" / "src" / "pages" / "LoyaltyPage.js"
    if not lp.exists():
        return
    txt = lp.read_text(encoding="utf-8")
    assert "/marketing/reactivation/" not in txt
    assert "/loyalty/reactivation/settings" in txt
    assert "/loyalty/reactivation/preview" in txt
    assert "/loyalty/reactivation/run" in txt


def test_dead_tenant_tab_directory_removed():
    lp = REPO_ROOT / "frontend" / "src" / "pages" / "tenant"
    if (REPO_ROOT / "frontend").exists():
        assert not lp.exists()
