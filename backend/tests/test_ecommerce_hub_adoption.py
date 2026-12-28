"""P678 E-Commerce Hub adoption tests: plan grant, override precedence, unified route guard."""
import asyncio
import pytest
from fastapi import HTTPException

from core.feature_catalog import resolve_features_sync


ENT_PLAN = {"id": "P-ENT", "name": "Enterprise", "features": {"has_ecommerce": True, "has_pos": True}}
PRO_PLAN = {"id": "P-PRO", "name": "Professional", "features": {"has_ecommerce": False}}


def test_enterprise_plan_grant_unlocks_ecommerce_hub_without_enforce_flag():
    for flag in (None, False):
        fmap = resolve_features_sync(ENT_PLAN, {"business_type": "retail", "plan_restrictions_enforced": flag, "features_override": {}}, None)
        assert fmap["ecommerce_hub"] is True, f"Enterprise tenant should get ecommerce_hub=True (flag={flag})"


def test_explicit_overrides_still_win_over_plan_grant():
    fmap1 = resolve_features_sync(ENT_PLAN, {"business_type": "retail", "features_manual_override": {"ecommerce_hub": False}}, None)
    assert fmap1["ecommerce_hub"] is False
    fmap2 = resolve_features_sync(ENT_PLAN, {"business_type": "retail", "features_override": {"ecommerce_hub": False}}, None)
    assert fmap2["ecommerce_hub"] is False
    fmap3 = resolve_features_sync(ENT_PLAN, {"business_type": "ecommerce", "features_manual_override": {"ecommerce_hub": True}}, None)
    assert fmap3["ecommerce_hub"] is True


def test_professional_plan_does_not_auto_grant():
    fmap = resolve_features_sync(PRO_PLAN, {"business_type": "retail", "features_override": {}}, None)
    assert fmap["ecommerce_hub"] is False


def test_require_ecom_feature_delegates_to_canonical_resolver(monkeypatch):
    import core.business_profiles as bp
    from routes.ecom.constants import require_ecom_feature

    calls = []
    async def fake_eff(mdb, tid):
        calls.append(tid)
        return {"ecommerce_hub": True}
    monkeypatch.setattr(bp, "get_effective_features", fake_eff)

    async def run_ok():
        u = {"id": "u1", "tenant_id": "t-ent", "role": "admin", "user_type": "tenant"}
        out = await require_ecom_feature(u)
        assert out["id"] == "u1" and calls == ["t-ent"]

    asyncio.run(run_ok())

    async def fake_eff_off(mdb, tid):
        return {"ecommerce_hub": False}
    monkeypatch.setattr(bp, "get_effective_features", fake_eff_off)
    with pytest.raises(HTTPException) as ei:
        asyncio.run(require_ecom_feature({"id": "u2", "tenant_id": "t-pro", "role": "admin", "user_type": "tenant"}))
    assert ei.value.status_code == 403
