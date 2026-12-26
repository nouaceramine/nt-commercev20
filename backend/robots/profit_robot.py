"""
Smart Profit Robot
Analyzes daily/monthly/yearly profit, detects trends, generates recommendations
"""
import asyncio
from datetime import datetime, timezone, timedelta
import logging
from core.db_naming import (  # p348/p480
    drop_db_if_tenant_deleted,
    is_tenant_db,
    tenant_db_is_active,
)
from robots._finite import ff  # p617-004

logger = logging.getLogger(__name__)


class ProfitRobot:
    def __init__(self, db, client, notification_service):
        self.db = db
        self.client = client
        self.notification = notification_service
        self.name = "روبوت الأرباح"
        self.is_running = False
        self.check_interval = 86400  # daily
        self.last_run = None
        self.stats = {"checks": 0, "alerts_sent": 0, "recommendations": 0}

    async def start(self) -> dict:
        self.is_running = True
        logger.info("Profit Robot started")
        while self.is_running:
            try:
                await self.run_checks()
                self.last_run = datetime.now(timezone.utc).isoformat()
                await asyncio.sleep(self.check_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Profit Robot error: {e}")
                await asyncio.sleep(300)

    async def stop(self) -> dict:
        self.is_running = False

    async def run_once(self, **kwargs) -> dict:
        return await self.run_checks()

    async def run_checks(self) -> dict:
        self.stats["checks"] += 1
        # p554: compute PER TENANT and store PER TENANT — the old flow analysed
        # every tenant DB into ONE combined result and wrote it into EACH
        # tenant's auto_reports (cross-tenant leak of product names and
        # figures, plus wrong numbers for everyone).
        # p562-003: the old code returned the LAST tenant's full results
        # (product names, margins, revenue) — POST /robots/run/profit handed
        # them to ANY tenant admin and robot_runs persisted them where any
        # non-cashier tenant user could read them. Counts only now; the
        # per-tenant auto_reports writes below are unchanged.
        tenants_processed = 0
        reports_written = 0
        try:
            dbs = await self.client.list_database_names()
            tenant_dbs = [d for d in dbs if is_tenant_db(d)]
            now = datetime.now(timezone.utc)
            day = now.strftime("%Y-%m-%d")
            cutoff = (now - timedelta(days=90)).isoformat()
            for tdb_name in tenant_dbs:
                if not await tenant_db_is_active(self.db, tdb_name):
                    continue
                tdb = self.client[tdb_name]
                results = {
                    "daily_profit": await self._analyze_daily(tdb),
                    "low_margin_products": await self._find_low_margin(tdb),
                    "top_profitable": await self._top_profitable(tdb),
                    "recommendations": [],
                }
                # Generate recommendations
                if results["low_margin_products"]:
                    results["recommendations"].append({
                        "type": "low_margin",
                        "message_ar": f"يوجد {len(results['low_margin_products'])} منتج بهامش ربح منخفض",
                        "message_fr": f"{len(results['low_margin_products'])} produits à faible marge",
                        "count": len(results["low_margin_products"]),
                    })
                    self.stats["recommendations"] += 1
                tenants_processed += 1
                # p297: one row per (tenant, report_type, day); repeated cycles
                # within a day OVERWRITE the same row (idempotent), and rows
                # older than 90 days are swept. Stops the unbounded pile-up.
                await tdb.auto_reports.create_index(
                    [("report_type", 1), ("day", 1)],
                    unique=True,
                    partialFilterExpression={"day": {"$type": "string"}},
                    name="uniq_report_day",
                )
                await tdb.auto_reports.update_one(
                    {"report_type": "profit_analysis", "day": day},
                    {"$set": {
                        "id": f"profit-{day}",
                        "report_type": "profit_analysis",
                        "type": "profit_analysis",
                        "date": day,
                        "category": "tenant_robot",
                        "stats": {},
                        "robot_name": self.name,
                        "day": day,
                        "data": results,
                        "created_at": now.isoformat(),
                    }},
                    upsert=True,
                )
                await tdb.auto_reports.delete_many({"created_at": {"$lt": cutoff}})
                reports_written += 1
                await drop_db_if_tenant_deleted(self.db, self.client, tdb_name)
        except Exception as e:
            logger.error(f"Error storing profit report: {e}")

        return {"tenants_processed": tenants_processed,
                "reports_written": reports_written}

    async def _analyze_daily(self, tdb) -> dict:
        # p554: sale docs carry `created_at`, never `date` — the old $regex on
        # the phantom field matched nothing (permanent zeros). Exclude
        # returned sales per the reporting doctrine.
        try:
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            total_revenue = 0
            total_cost = 0
            sales = await tdb.sales.find(
                {"created_at": {"$gte": today}, "status": {"$ne": "returned"}},
                {"_id": 0}).to_list(5000)
            for sale in sales:
                # p617-004: poison lines are skipped, the sweep survives and
                # nothing non-finite reaches the stored report (measured: nan
                # revenue persisted into auto_reports).
                v = ff(sale.get("total", 0))
                if v is not None:
                    total_revenue += v
                for item in sale.get("items", []):
                    pp = ff(item.get("purchase_price", 0), 0)
                    q = ff(item.get("quantity", 0), 0)
                    total_cost += pp * q
            return {"revenue": total_revenue, "cost": total_cost, "profit": total_revenue - total_cost}
        except Exception:
            return {"revenue": 0, "cost": 0, "profit": 0}

    async def _find_low_margin(self, tdb) -> dict:
        results = []
        try:
            products = await tdb.products.find(
                {"purchase_price": {"$gt": 0}}, {"_id": 0, "id": 1, "name_ar": 1, "name_en": 1, "purchase_price": 1, "retail_price": 1, "wholesale_price": 1}
            ).to_list(1000)
            for p in products:
                sell_price = ff(p.get("retail_price", 0)) or ff(p.get("wholesale_price", 0))  # p617-004
                cost = ff(p.get("purchase_price", 0))
                if not sell_price or not cost or sell_price <= 0 or cost <= 0:
                    continue
                margin = ((sell_price - cost) / cost) * 100
                if margin < 10:
                    results.append({"id": p["id"], "name": p.get("name_ar", p.get("name_en", "")), "margin": round(margin, 2)})
        except Exception:
            pass
        return results[:20]

    async def _top_profitable(self, tdb) -> dict:
        results = []
        try:
            products = await tdb.products.find(
                {"purchase_price": {"$gt": 0}}, {"_id": 0, "id": 1, "name_ar": 1, "name_en": 1, "purchase_price": 1, "retail_price": 1, "wholesale_price": 1}
            ).to_list(1000)
            for p in products:
                sell_price = ff(p.get("retail_price", 0)) or ff(p.get("wholesale_price", 0))  # p617-004
                cost = ff(p.get("purchase_price", 0))
                if sell_price is None or cost is None or not sell_price:
                    continue
                profit = sell_price - cost
                results.append({"id": p["id"], "name": p.get("name_ar", p.get("name_en", "")), "profit_per_unit": profit})
            results.sort(key=lambda x: x["profit_per_unit"], reverse=True)
        except Exception:
            pass
        return results[:10]
