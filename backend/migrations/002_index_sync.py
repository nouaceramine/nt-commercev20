"""Migration 002 — sync canonical tenant indexes from code manifest (non-destructive).

Creates missing indexes only. Never drops or modifies documents, never drops indexes.
Per-index conflicts (e.g. legacy duplicate values blocking a unique index) are logged
and counted in the returned summary so other indexes and later migrations proceed.
"""
import logging

from core.index_manifest import get_index_manifest
from services.tenant_template import _is_tenant_collection

logger = logging.getLogger(__name__)


def _kwargs_from_spec(spec: dict) -> dict:
    kwargs = {
        "name": spec["name"],
        "unique": bool(spec.get("unique", False)),
        "sparse": bool(spec.get("sparse", False)),
    }
    if spec.get("partial"):
        kwargs["partialFilterExpression"] = spec["partial"]
    for opt in ("weights", "default_language", "textIndexVersion", "expireAfterSeconds"):
        if spec.get(opt) is not None:
            kwargs[opt] = spec[opt]
    return kwargs


async def up(db) -> dict:
    specs = get_index_manifest()
    created = 0
    already_present = 0
    skipped = 0
    skipped_samples = []
    for col, idxs in specs.items():
        if not _is_tenant_collection(col):
            continue
        try:
            existing_names = {i["name"] async for i in db[col].list_indexes()}
        except Exception:
            existing_names = {"_id_"}
        for spec in idxs:
            if spec["name"] in existing_names:
                already_present += 1
                continue
            try:
                await db[col].create_index(list(spec["key"]), **_kwargs_from_spec(spec))
                created += 1
            except Exception as exc:
                skipped += 1
                logger.warning("002_index_sync %s.%s skipped: %s", col, spec["name"], exc)
                if len(skipped_samples) < 10:
                    skipped_samples.append(f"{col}.{spec['name']}: {str(exc)[:120]}")
    return {
        "indexes_created": created,
        "indexes_already_present": already_present,
        "indexes_skipped": skipped,
        "skipped_samples": skipped_samples,
    }
