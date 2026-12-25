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


def test_tenant_response_uses_pydantic_v2_config_dict():
    from routes.saas.schemas import TenantResponse
    assert TenantResponse.model_config.get("from_attributes") is True


def test_require_feature_fastapi_asgi_rbac_matrix():
    """Verify real FastAPI HTTP 403 vs 200 enforcement for opt-in & aliased features."""
    from fastapi import APIRouter, Depends, FastAPI, Header
    from fastapi.testclient import TestClient
    from utils.feature_guard import make_require_feature

    fake_users = {
        "tok_no_override": {"id": "u1", "role": "admin", "tenant_id": "t1", "features": {}},
        "tok_crm_on": {"id": "u2", "role": "admin", "tenant_id": "t2", "features": {"real_estate_crm": True}},
        "tok_super": {"id": "sa", "role": "super_admin", "tenant_id": "t1", "features": {}},
        "tok_loyalty_off": {"id": "u3", "role": "admin", "tenant_id": "t3", "features": {"loyalty_points": False}},
        "tok_cashier_core": {"id": "c1", "role": "cashier", "tenant_id": "t1", "features": {"pos": True}},
    }

    async def fake_auth(x_tok: str = Header("")):
        return fake_users[x_tok]

    req_feat = make_require_feature(fake_auth)
    test_app = FastAPI()

    crm = APIRouter(prefix="/crm", dependencies=[Depends(req_feat("real_estate_crm"))])
    @crm.get("/clients")
    async def crm_clients():
        return {"ok": True}

    loy = APIRouter(prefix="/loyalty", dependencies=[Depends(req_feat("loyalty"))])
    @loy.get("/settings")
    async def loy_settings():
        return {"ok": True}

    pos = APIRouter(prefix="/pos", dependencies=[Depends(req_feat("pos"))])
    @pos.get("/ping")
    async def pos_ping():
        return {"ok": True}

    test_app.include_router(crm)
    test_app.include_router(loy)
    test_app.include_router(pos)

    c = TestClient(test_app)
    assert c.get("/crm/clients", headers={"x-tok": "tok_no_override"}).status_code == 403
    assert c.get("/crm/clients", headers={"x-tok": "tok_crm_on"}).status_code == 200
    assert c.get("/crm/clients", headers={"x-tok": "tok_super"}).status_code == 200
    assert c.get("/loyalty/settings", headers={"x-tok": "tok_loyalty_off"}).status_code == 403
    assert c.get("/loyalty/settings", headers={"x-tok": "tok_super"}).status_code == 200
    assert c.get("/pos/ping", headers={"x-tok": "tok_cashier_core"}).status_code == 200


def test_deprecated_openapi_markers_and_active_collection_reports():
    """Static check ensuring legacy routers stay deprecated and active ones remain live."""
    pr = (BACKEND_ROOT / "routes" / "printing_routes.py").read_text(encoding="utf-8")
    pm = (BACKEND_ROOT / "routes" / "promotions_routes.py").read_text(encoding="utf-8")
    pf = (BACKEND_ROOT / "routes" / "performance_routes.py").read_text(encoding="utf-8")
    sy = (BACKEND_ROOT / "routes" / "system_sync_routes.py").read_text(encoding="utf-8")
    assert 'prefix="/barcodes", tags=["barcodes"], deprecated=True' in pr
    assert "deprecated=True" in pm
    assert "deprecated=True" in pf
    # collection-reports holds real main_db data (179 docs) and must stay active
    assert '@router.get("/collection-reports")' in sy
