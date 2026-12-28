"""Numbered migrations runner (p32 + P677 Wave 5).

Discovers backend/migrations/NNN_*.py modules (each exposing `async def up(db)`),
applies them in order to template_tenant and registered tenant DBs (resolved via
resolve_db_name(tenant['id'])), and records each application in the target DB's
`migration_log` collection. A failure stops that database at the failed migration
(order preserved) and is reported.

`run_migrations_locked` wraps a cross-process Mongo lease so multi-worker startups
and manual triggers never run concurrently; `auto_startup_migrations` runs once per
migration-set version and skips subsequent boots quickly.
"""
import hashlib
import importlib
import pkgutil
import uuid
from datetime import datetime, timezone, timedelta

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from config.database import client, main_db
from core.db_naming import is_tenant_db, resolve_db_name

TEMPLATE_DB = "template_tenant"
_LEASE_COLLECTION = "robot_run_claims"
_LEASE_ID = "p677_migrations_runner"
_RUN_MARKER = "platform_migration_runs"


def _discover() -> list:
    """Sorted list of migration module names (numeric-prefix only)."""
    import migrations
    names = []
    for m in pkgutil.iter_modules(migrations.__path__):
        if m.name and m.name[0].isdigit():
            names.append(m.name)
    return sorted(names)


async def _targets() -> list:
    """Target DB names: template_tenant + resolve_db_name(registered tenant ids)."""
    names = set()
    try:
        async for t in main_db.saas_tenants.find({}, {"id": 1}):
            if t.get("id"):
                names.add(resolve_db_name(t["id"]))
    except Exception:
        pass
    names.add(TEMPLATE_DB)
    existing = set(await client.list_database_names())
    # Strictly registered tenants' resolved DB names + golden template (never stray/orphan DBs on disk).
    return sorted(n for n in names if n in existing or n == TEMPLATE_DB)


def _migration_set_hash(mods: list) -> str:
    return hashlib.sha256(",".join(mods).encode("utf-8")).hexdigest()[:24]


async def _acquire_lease(ttl_seconds: int = 900):
    token = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    until = (now + timedelta(seconds=ttl_seconds)).isoformat()
    try:
        await main_db[_LEASE_COLLECTION].insert_one({
            "_id": _LEASE_ID, "token": token, "lease_until": until, "created_at": now.isoformat(),
        })
        return token
    except DuplicateKeyError:
        # Take over only if lease expired
        doc = await main_db[_LEASE_COLLECTION].find_one_and_update(
            {"_id": _LEASE_ID, "lease_until": {"$lt": now.isoformat()}},
            {"$set": {"token": token, "lease_until": until, "reclaimed_at": now.isoformat()}},
            return_document=ReturnDocument.AFTER,
        )
        return token if doc else None
    except Exception:
        # Fail-open for explicit manual calls? No — fail safe: skip concurrent run
        return None


async def _release_lease(token: str) -> None:
    try:
        await main_db[_LEASE_COLLECTION].delete_one({"_id": _LEASE_ID, "token": token})
    except Exception:
        pass


async def _apply_pending_to_db(dbname: str, mods: list) -> dict:
    tdb = client[dbname]
    applied = set()
    async for d in tdb.migration_log.find({"ok": True}, {"name": 1}):
        applied.add(d["name"])
    done = []
    summaries = {}
    failed = None
    for name in mods:
        if name in applied:
            continue
        try:
            # _discover() returns numeric-prefixed modules from local migrations package only
            mod = importlib.import_module(f"migrations.{name}")
            res = await mod.up(tdb)
            entry = {
                "name": name, "ok": True,
                "applied_at": datetime.now(timezone.utc).isoformat(),
            }
            if isinstance(res, dict):
                entry["summary"] = res
                summaries[name] = res
            await tdb.migration_log.insert_one(entry)
            done.append(name)
        except Exception as exc:
            await tdb.migration_log.insert_one({
                "name": name, "ok": False, "error": str(exc),
                "applied_at": datetime.now(timezone.utc).isoformat(),
            })
            failed = {"name": name, "error": str(exc)}
            break
    entry = {"applied_now": done, "up_to_date": not done and not failed}
    if summaries:
        entry["summaries"] = summaries
    if failed:
        entry["failed"] = failed
    return entry


async def run_migrations() -> dict:
    """Unlocked runner (kept for API compatibility); prefer run_migrations_locked."""
    mods = _discover()
    report = {"available": mods, "databases": {}}
    for dbname in await _targets():
        report["databases"][dbname] = await _apply_pending_to_db(dbname, mods)
    return report


async def run_migrations_locked(ttl_seconds: int = 900) -> dict:
    token = await _acquire_lease(ttl_seconds=ttl_seconds)
    if not token:
        return {"skipped": True, "reason": "lock_held_by_other_runner", "databases": {}}
    try:
        return await run_migrations()
    finally:
        await _release_lease(token)


async def auto_startup_migrations() -> dict:
    """Run pending migrations once per migration-set version (lease-guarded)."""
    mods = _discover()
    set_hash = _migration_set_hash(mods)
    try:
        done_marker = await main_db[_RUN_MARKER].find_one({"migration_set": set_hash})
        if done_marker and done_marker.get("completed"):
            return {"skipped": True, "reason": "migration_set_already_completed", "migration_set": set_hash}
    except Exception:
        pass
    report = await run_migrations_locked(ttl_seconds=1800)
    if not report.get("skipped"):
        any_failed = any(v.get("failed") for v in report.get("databases", {}).values())
        if not any_failed:
            try:
                await main_db[_RUN_MARKER].update_one(
                    {"migration_set": set_hash},
                    {"$set": {
                        "migration_set": set_hash, "at": datetime.now(timezone.utc).isoformat(),
                        "completed": True, "failed_dbs": 0,
                    }},
                    upsert=True,
                )
            except Exception:
                pass
    return report


async def migrate_database(dbname: str) -> list:
    """Apply pending migrations to ONE database (used right after provisioning)."""
    res = await _apply_pending_to_db(dbname, _discover())
    if res.get("failed"):
        raise RuntimeError(f"migration {res['failed']['name']} failed on {dbname}: {res['failed']['error']}")
    return res["applied_now"]


async def status() -> dict:
    mods = _discover()
    out = {"available": mods, "databases": {}}
    for dbname in await _targets():
        tdb = client[dbname]
        applied = []
        async for d in tdb.migration_log.find({"ok": True}, {"name": 1}):
            applied.append(d["name"])
        out["databases"][dbname] = {
            "applied": applied,
            "pending": [m for m in mods if m not in applied],
        }
    return out
