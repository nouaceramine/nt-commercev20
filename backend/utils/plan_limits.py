"""P677 Wave 3: non-destructive plan-limit enforcement with grandfathering.

Only blocks NEW additions once a positive cap is reached. Never touches existing
records; -1 or missing/0 caps mean unlimited; tenant limits_override is honored.
"""
from typing import Optional


async def enforce_plan_limit(
    tenant_id: Optional[str],
    limit_key: str,
    collection_name: str,
    label_ar: str,
    query: Optional[dict] = None,
) -> None:
    if not tenant_id:
        return
    from config.database import main_db, get_tenant_db
    from core.feature_catalog import resolve_limits_sync, check_plan_limit

    tenant = await main_db.saas_tenants.find_one(
        {"id": tenant_id}, {"_id": 0, "plan_id": 1, "limits_override": 1}
    )
    if not tenant:
        return
    plan = await main_db.saas_plans.find_one(
        {"id": tenant.get("plan_id")}, {"_id": 0, "features": 1, "limits": 1}
    ) or {}
    limits = resolve_limits_sync(plan, tenant)
    raw = limits.get(limit_key)
    try:
        mx = int(raw)
    except (TypeError, ValueError):
        return
    if mx <= 0:
        return  # -1 / 0 = unlimited

    tdb = get_tenant_db(tenant_id)
    current = await tdb[collection_name].count_documents(query or {})
    check_plan_limit(limits, limit_key, current, label_ar)
