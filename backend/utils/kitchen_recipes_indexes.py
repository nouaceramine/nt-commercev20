# -*- coding: utf-8 -*-
"""p660/F12: فهارس kitchen_orders و recipes.

كانت المجموعتان بلا أي فهرس — لوحة المطبخ تفحص المجموعة كاملة مع كل
استعلام حالة، واستهلاك الوصفات عند البيع يمسح components.product_id
مسحاً كاملاً لكل سطر فاتورة.

الأنماط المستهدفة (من مسح الكود الفعلي):
- kitchen_orders.find_one({"id": ...}) — فهرس فريد على id.
- kitchen_orders.find({status: {$ne: "cancelled"}}) + فرز زمني للوحة —
  (status, created_at).
- kitchen_orders.find({"code": {$regex: "^KCH-<day>"}}) — نطاق يومي عبر
  (created_at) + بادئة الكود (created_at, code).
- recipes.find_one({"product_id": ...}) — وصفة المنتج عند البيع.
- recipes.find({"components.product_id": ...}) — البحث العكسي: أي وصفة
  تستهلك المكوّن X (البيع بالوصفة، F11).

idempotent — create_index بنفس المواصفات no-op.
"""
import logging

logger = logging.getLogger(__name__)

KITCHEN_RECIPES_INDEXES = {
    "kitchen_orders": [
        {"keys": [("id", 1)], "options": {"unique": True}},
        {"keys": [("status", 1), ("created_at", -1)], "options": {}},
        {"keys": [("created_at", -1), ("code", 1)], "options": {}},
    ],
    "recipes": [
        {"keys": [("product_id", 1)], "options": {"unique": True}},
        {"keys": [("components.product_id", 1)], "options": {}},
    ],
}


async def create_kitchen_recipes_indexes(db) -> dict:
    results = {}
    for coll_name, indexes in KITCHEN_RECIPES_INDEXES.items():
        created = 0
        for idx in indexes:
            try:
                await db[coll_name].create_index(idx["keys"], **idx["options"])
                created += 1
            except Exception as exc:  # فشل فهرس واحد لا يوقف البقية
                logger.warning("kitchen/recipes index %s on %s: %s",
                               idx["keys"], coll_name, exc)
        results[coll_name] = created
    return results
