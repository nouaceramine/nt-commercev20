"""Pizzeria template routes (p675) — super-admin management + tenant clear.

Module-level `router` auto-registered by main.py (_AUTO_REG_MODULES) under /api
with NO feature gate (super-admin endpoints enforce get_super_admin; tenant
status/clear endpoints enforce get_tenant_admin + tenant_id from token).
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional

from utils.auth import get_tenant_admin
from .helpers import get_super_admin
from services.pizzeria_template import (
    DEFAULT_SOURCE_TENANT,
    build_pizzeria_template,
    get_pizzeria_template_info,
    apply_pizzeria_template,
    get_tenant_template_status,
    clear_pizzeria_template,
)
from config.database import main_db

router = APIRouter(tags=["Pizzeria Template"])


class RebuildBody(BaseModel):
    source_tenant_id: Optional[str] = None


class ApplyBody(BaseModel):
    apply_settings: bool = True


@router.get("/saas/pizzeria-template")
async def get_template_info(_admin: dict = Depends(get_super_admin)):
    return await get_pizzeria_template_info()


@router.post("/saas/pizzeria-template/rebuild-from-gostofood")
async def rebuild_template(data: Optional[RebuildBody] = None, _admin: dict = Depends(get_super_admin)):
    src = (data.source_tenant_id if data and data.source_tenant_id else DEFAULT_SOURCE_TENANT).strip()
    try:
        return await build_pizzeria_template(src)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"تعذّر بناء قالب البيتزيريا: {exc}")


@router.post("/saas/pizzeria-template/apply/{tenant_id}")
async def apply_template(tenant_id: str, data: Optional[ApplyBody] = None, _admin: dict = Depends(get_super_admin)):
    t = await main_db.saas_tenants.find_one({"id": tenant_id}, {"id": 1})
    if not t:
        raise HTTPException(status_code=404, detail="المشترك غير موجود")
    apply_settings = data.apply_settings if data is not None else True
    try:
        return await apply_pizzeria_template(tenant_id, apply_settings=apply_settings)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/pizzeria-template/status")
async def tenant_template_status(user: dict = Depends(get_tenant_admin)):
    tid = user.get("tenant_id")
    if not tid:
        raise HTTPException(status_code=400, detail="حساب مستأجر مطلوب")
    return await get_tenant_template_status(tid)


@router.post("/pizzeria-template/clear")
async def tenant_template_clear(user: dict = Depends(get_tenant_admin)):
    tid = user.get("tenant_id")
    if not tid:
        raise HTTPException(status_code=400, detail="حساب مستأجر مطلوب")
    return await clear_pizzeria_template(tid)
