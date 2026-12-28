"""Business Profiles Routes (p183)

Public catalogue of business activity types + super-admin endpoint to apply
a profile to an existing tenant (sets business_type and merges the profile's
feature map into features_override — the tenant's menus/routes adapt on the
user's next login).
"""
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel

from config.database import db
from core.business_profiles import (
    list_profiles, get_profile, apply_business_profile, profile_features, KNOWN_FEATURE_KEYS,
)
from .helpers import get_super_admin

router = APIRouter(tags=["Business Profiles"])


@router.get("/saas/business-profiles")
async def get_business_profiles():
    """Public — powers the registration page & admin selects."""
    return {"profiles": list_profiles()}


@router.get("/saas/tenants/{tenant_id}/business-profile")
async def get_tenant_business_profile(tenant_id: str, _admin: dict = Depends(get_super_admin)):
    tenant = await db.saas_tenants.find_one(
        {"id": tenant_id}, {"_id": 0, "business_type": 1, "features_override": 1}
    )
    if not tenant:
        raise HTTPException(status_code=404, detail="المشترك غير موجود")
    profile = get_profile(tenant.get("business_type") or "retail")
    from utils.money import sanitize_finite_tree  # p644
    _ovr = tenant.get("features_override")  # p644: dict-guard + finite-sanitize
    _ovr = _ovr if isinstance(_ovr, dict) else {}
    return {
        "business_type": tenant.get("business_type") or "retail",
        "profile": profile,
        "features_override": sanitize_finite_tree(_ovr),
    }


class BusinessProfileApply(BaseModel):
    business_type: str


@router.post("/saas/tenants/{tenant_id}/business-profile")
async def apply_tenant_business_profile(
    tenant_id: str, body: BusinessProfileApply, _admin: dict = Depends(get_super_admin)
):
    try:
        result = await apply_business_profile(db, tenant_id, body.business_type)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except LookupError:
        raise HTTPException(status_code=404, detail="المشترك غير موجود")
    return result


@router.get("/saas/business-profiles/audit")
async def audit_business_profiles(_admin: dict = Depends(get_super_admin)):
    """P677 Wave 3 — canonical live-profile audit.

    Profile keys NOT present in overrides are following the live profile (healthy),
    not 'missing'. Only unintended deviations (legacy features_override differing
    from profile without a corresponding manual override) count as drift.
    """
    from config.database import main_db as _mdb
    from core.business_profiles import get_effective_features
    from core.feature_catalog import CANONICAL_FEATURE_KEYS, ALIAS_GROUPS

    valid_keys = set(CANONICAL_FEATURE_KEYS) | {k for grp in ALIAS_GROUPS for k in grp}
    tenants = await db.saas_tenants.find(
        {"is_active": {"$ne": False}},
        {"_id": 0, "id": 1, "name": 1, "company_name": 1, "business_type": 1,
         "features_override": 1, "features_manual_override": 1},
    ).to_list(1000)
    items = []
    counts = {"ok": 0, "drifted": 0, "missing_type": 0, "unknown_keys": 0, "manual_customized": 0}
    for t in tenants:
        btype = t.get("business_type")
        missing_type = not btype
        effective_type = btype or "retail"
        profile_feats = profile_features(effective_type)
        _raw_override = t.get("features_override")
        override = dict(_raw_override) if isinstance(_raw_override, dict) else {}
        _raw_manual = t.get("features_manual_override")
        manual_raw = dict(_raw_manual) if isinstance(_raw_manual, dict) else {}
        manual_clean = {k: v for k, v in manual_raw.items() if k in valid_keys and isinstance(v, bool)}

        eff = await get_effective_features(_mdb, t["id"])

        # True drift = legacy override still deviating from profile and not intentionally mirrored in manual
        drift = {
            k: {"profile": v, "current": override[k]}
            for k, v in profile_feats.items()
            if k in override and override[k] != v and not (k in manual_clean and manual_clean[k] == override[k])
        }
        # Effective-level unintended deviations from profile (outside explicit manual choices)
        eff_deviations = {
            k: {"profile": v, "effective": eff.get(k)}
            for k, v in profile_feats.items()
            if eff.get(k) != v and k not in manual_clean
        }
        missing_profile_keys = [k for k in CANONICAL_FEATURE_KEYS if k not in eff]
        explicit_overrides = {k: v for k, v in override.items() if k in valid_keys}
        explicit_overrides.update(manual_clean)
        manual = {k: v for k, v in explicit_overrides.items() if k not in profile_feats or profile_feats.get(k) != v}
        unknown = sorted({k for k in list(override.keys()) + list(manual_raw.keys()) if k not in valid_keys})

        if missing_type:
            status = "missing_type"
            counts["missing_type"] += 1
        elif drift or eff_deviations:
            status = "drifted"
            counts["drifted"] += 1
        else:
            status = "ok"
            counts["ok"] += 1
        if manual:
            counts["manual_customized"] += 1
        if unknown:
            counts["unknown_keys"] += 1
        items.append({
            "tenant_id": t["id"],
            "name": t.get("company_name") or t.get("name", ""),
            "business_type": btype,
            "effective_type": effective_type,
            "status": status,
            "drift": drift or eff_deviations,
            "missing_profile_keys": missing_profile_keys,
            "manual_overrides": manual,
            "unknown_keys": unknown,
            "live_profile": True,
        })
    return {"total": len(items), "counts": counts, "items": items}

