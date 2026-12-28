"""P677 Wave 4 backend tests: manager fine-grained permissions (no blanket bypass)."""
import asyncio
import pytest
from fastapi import HTTPException

from utils.permissions import create_permission_checker


def test_manager_default_permissions_enforced():
    factory = create_permission_checker(object(), lambda: None)

    async def run():
        u = {"id": "u1", "role": "manager", "permissions": {}}
        ok = await factory("products.view")(current_user=u)
        assert ok["role"] == "manager"
        with pytest.raises(HTTPException) as e1:
            await factory("products.delete")(current_user=u)
        assert e1.value.status_code == 403
        with pytest.raises(HTTPException):
            await factory("settings.edit")(current_user=u)

        u2 = {"id": "u2", "role": "manager", "permissions": {"products": {"view": True, "add": False}}}
        await factory("products.view")(current_user=u2)
        with pytest.raises(HTTPException):
            await factory("products.add")(current_user=u2)

    asyncio.run(run())


def test_admin_still_bypasses():
    factory = create_permission_checker(object(), lambda: None)
    u = {"id": "a1", "role": "admin", "permissions": {}}
    out = asyncio.run(factory("anything.delete")(current_user=u))
    assert out["role"] == "admin"
