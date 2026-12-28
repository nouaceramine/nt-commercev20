"""
Feature-gate middleware — canonical server-side enforcement of per-tenant feature toggles.

Keeps module-level `get_effective_features` and `registry` bindings so fault-injection
contract tests (503 on resolver failure) continue to patch them directly.
"""
import jwt
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from config.database import main_db
from core import registry
from core.business_profiles import get_effective_features, gate_default
from utils.jwt_config import SECRET_KEY, ALGORITHM


def _enabled_flag(val, gate: str) -> bool:
    if val is None:
        return gate_default(gate)
    if isinstance(val, dict):
        return val.get("enabled", True) is not False
    if isinstance(val, str):
        return val.strip().lower() not in ("false", "0", "off", "no")
    return bool(val)


class FeatureGateMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        path = request.url.path
        # Public unauthenticated resources (menus, kiosks, public job boards, screens):
        # protected by public tokens/codes, never hidden from a logged-in user by tenant flags.
        if "/public/" in path:
            return await call_next(request)
        try:
            comp = registry.find_by_path(path)
        except Exception:
            comp = None
        if comp is None or not comp.gate:
            return await call_next(request)

        auth = request.headers.get("authorization") or ""
        if not auth.lower().startswith("bearer "):
            return await call_next(request)
        try:
            payload = jwt.decode(auth[7:].strip(), SECRET_KEY, algorithms=[ALGORITHM])
        except Exception:
            return await call_next(request)
        if payload.get("type") != "tenant" or not payload.get("tenant_id"):
            return await call_next(request)

        try:
            feats = await get_effective_features(main_db, payload["tenant_id"])
        except Exception:
            return JSONResponse(
                status_code=503,
                content={"detail": "feature_resolution_unavailable"},
            )

        enabled = feats.get(comp.gate) if isinstance(feats, dict) else None
        if not _enabled_flag(enabled, comp.gate):
            return JSONResponse(
                status_code=403,
                content={
                    "detail": "feature_disabled",
                    "feature": comp.gate,
                    "module": comp.key,
                    "module_name_ar": comp.name_ar,
                },
            )
        return await call_next(request)
