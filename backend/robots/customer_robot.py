"""
Customer Analysis Robot
Analyzes customer behavior, segments customers, generates recommendations
"""
import asyncio
from datetime import datetime, timezone, timedelta
import logging
import uuid
from core.db_naming import resolve_db_name  # p348
from robots._finite import MONGO_NUMERIC_BAND, ff  # p617-006

logger = logging.getLogger(__name__)


class CustomerRobot:
    def __init__(self, db, client, notification_service):
        self.db = db
        self.client = client
        self.notification = notification_service
        self.name = "روبوت العملاء"
        self.is_running = False
        self.check_interval = 3600 * 12  # every 12 hours
        self.last_run = None
        self.stats = {"checks": 0, "segments_updated": 0, "inactive_found": 0, "vip_found": 0}

    async def start(self) -> dict:
        self.is_running = True
        logger.info("Customer Robot started")
        while self.is_running:
            try:
                await self.run_analysis()
                self.last_run = datetime.now(timezone.utc).isoformat()
                await asyncio.sleep(self.check_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Customer Robot error: {e}")
                await asyncio.sleep(300)

    async def stop(self) -> dict:
        self.is_running = False

    async def run_analysis(self) -> dict:
        self.stats["checks"] += 1
        tenants = await self.db.saas_tenants.find({"is_active": True}, {"_id": 0}).to_list(500)
        for tenant in tenants:
            try:
                tid = tenant["id"].replace("-", "_")
                tdb = self.client[resolve_db_name(tid)]  # p348: كان يشتق الاسم القديم ويقرأ قاعدة فارغة
                await self._segment_customers(tenant, tdb)
                await self._find_inactive(tenant, tdb)
                await self._find_vip(tenant, tdb)
            except Exception as e:
                logger.error(f"Customer analysis failed for {tenant.get('id')}: {e}")

    async def _segment_customers(self, tenant, tdb) -> dict:
        """Segment customers by purchase frequency and value"""
        ninety_days = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
        pipeline = [
            # p617-006: the band excludes poison docs BEFORE grouping — one
            # NaN sale turned the whole group's total_spent into NaN and the
            # robot wrote it into the customer doc (measured).
            {"$match": {"created_at": {"$gte": ninety_days},
                        "customer_id": {"$ne": None},
                        "total": MONGO_NUMERIC_BAND}},
            {"$group": {
                "_id": "$customer_id",
                "name": {"$first": "$customer_name"},
                "total_spent": {"$sum": "$total"},
                "order_count": {"$sum": 1},
                "avg_order": {"$avg": "$total"},
                "last_purchase": {"$max": "$created_at"},
            }},
        ]
        customer_data = await tdb.sales.aggregate(pipeline).to_list(5000)
        if not customer_data:
            return
        # p617-006: belt-and-braces — even a slipped-through non-finite figure
        # is excluded from the averages and never written back to the
        # customer document.
        clean = [c for c in customer_data if ff(c.get("total_spent")) is not None]
        if not clean:
            return
        avg_spent = sum(c["total_spent"] for c in clean) / len(clean)
        avg_freq = sum(c["order_count"] for c in clean) / len(clean)
        segments = []
        for c in clean:
            if c["total_spent"] > avg_spent * 2 and c["order_count"] > avg_freq * 1.5:
                seg = "vip"
            elif c["total_spent"] > avg_spent:
                seg = "high_value"
            elif c["order_count"] > avg_freq:
                seg = "frequent"
            elif c["order_count"] == 1:
                seg = "one_time"
            else:
                seg = "regular"
            segments.append({
                "customer_id": c["_id"],
                "customer_name": c.get("name", ""),
                "segment": seg,
                "total_spent": round(c["total_spent"], 2),
                "order_count": c["order_count"],
                "avg_order": round(ff(c.get("avg_order"), 0), 2),
                "last_purchase": c["last_purchase"],
            })
            await tdb.customers.update_one(
                {"id": c["_id"]},
                {"$set": {"segment": seg, "total_spent_90d": round(c["total_spent"], 2)}},
            )
        self.stats["segments_updated"] += len(segments)
        await tdb.customer_segments.delete_many({"tenant_id": tenant["id"]})
        if segments:
            for s in segments:
                # p173: unique id per segment — the collection has a unique `id` index;
                # docs without it collided on null and spammed E11000 at every startup
                s.setdefault("id", str(uuid.uuid4()))
                s["tenant_id"] = tenant["id"]
                s["updated_at"] = datetime.now(timezone.utc).isoformat()
            try:
                await tdb.customer_segments.insert_many(segments, ordered=False)
            except Exception as exc:  # noqa: BLE001
                if "E11000" in str(exc) or "duplicate key" in str(exc).lower():
                    logger.info("customer_robot: skipped %s duplicate segments", len(segments))
                else:
                    raise

    async def _find_inactive(self, tenant, tdb) -> dict:
        """Find customers who haven't purchased in 60+ days"""
        sixty_days = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
        pipeline = [
            {"$match": {"customer_id": {"$ne": None}, "total": MONGO_NUMERIC_BAND}},  # p617-006
            {"$group": {"_id": "$customer_id", "name": {"$first": "$customer_name"}, "last": {"$max": "$created_at"}, "total": {"$sum": "$total"}}},
            {"$match": {"last": {"$lt": sixty_days}}},
            {"$sort": {"total": -1}},
            {"$limit": 20},
        ]
        inactive = await tdb.sales.aggregate(pipeline).to_list(20)
        if inactive:
            self.stats["inactive_found"] += len(inactive)
            total_value = sum(c["total"] for c in inactive)
            await self.notification.send_to_admins(
                tenant["id"],
                f"عملاء غير نشطين: {len(inactive)}",
                f"عملاء بقيمة {total_value:,.0f} دج لم يشتروا منذ 60 يوم",
                severity="warning", category="customers",
            )

    async def _find_vip(self, tenant, tdb) -> dict:
        """Find top VIP customers for special attention"""
        thirty_days = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        pipeline = [
            {"$match": {"created_at": {"$gte": thirty_days}, "customer_id": {"$ne": None}, "total": MONGO_NUMERIC_BAND}},  # p617-006
            {"$group": {"_id": "$customer_id", "name": {"$first": "$customer_name"}, "total": {"$sum": "$total"}, "count": {"$sum": 1}}},
            {"$sort": {"total": -1}},
            {"$limit": 5},
        ]
        vips = await tdb.sales.aggregate(pipeline).to_list(5)
        if vips:
            self.stats["vip_found"] += len(vips)

    async def run_once(self) -> dict:
        await self.run_analysis()
        self.last_run = datetime.now(timezone.utc).isoformat()
        return self.stats
