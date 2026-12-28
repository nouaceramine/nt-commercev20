"""Migration 003 — defaults-only settings merge (missing keys ONLY).

Never overwrites an existing setting value and NEVER touches protected financial
or operational collections (journal_entries, accounts, cash_boxes, kitchen_orders).
"""


async def _merge_missing(db, collection: str, doc_id: str, defaults: dict) -> int:
    col = db[collection]
    existing = await col.find_one({"id": doc_id}, {"_id": 0})
    if not existing:
        doc = {"id": doc_id, **defaults}
        await col.update_one({"id": doc_id}, {"$setOnInsert": doc}, upsert=True)
        return len(defaults)
    missing = {k: v for k, v in defaults.items() if k not in existing}
    if missing:
        await col.update_one({"id": doc_id}, {"$set": missing})
    return len(missing)


async def up(db) -> dict:
    s_added = await _merge_missing(db, "settings", "general", {
        "low_stock_threshold": 10,
        "debt_reminder_days": 30,
        "currency": "دج",
        "language": "ar",
    })
    cs_added = await _merge_missing(db, "currency_settings", "global", {
        "default_currency": "DZD",
        "show_multi_currency": False,
        "auto_convert": True,
    })
    return {"settings_missing_defaults_added": s_added, "currency_missing_defaults_added": cs_added}
