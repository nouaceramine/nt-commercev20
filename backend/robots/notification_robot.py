"""
Smart Notification Robot
Generates smart notifications based on system events, thresholds, and patterns
"""
import asyncio
from datetime import datetime, timezone, timedelta
import logging
import uuid
from core.db_naming import is_tenant_db  # p348
from routes.saas.helpers import real_tenants_q  # p623
from ._finite import ff, BAND  # p623

logger = logging.getLogger(__name__)


class NotificationRobot:
    def __init__(self, db, client, notification_service):
        self.db = db
        self.client = client
        self.notification = notification_service
        self.name = "روبوت الإشعارات"
        self.is_running = False
        self.check_interval = 3600  # hourly
        self.last_run = None
        self.stats = {"checks": 0, "notifications_sent": 0}

    async def start(self) -> dict:
        self.is_running = True
        logger.info("Notification Robot started")
        while self.is_running:
            try:
                await self.run_checks()
                self.last_run = datetime.now(timezone.utc).isoformat()
                await asyncio.sleep(self.check_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Notification Robot error: {e}")
                await asyncio.sleep(300)

    async def stop(self) -> dict:
        self.is_running = False

    async def run_once(self, **kwargs) -> dict:
        return await self.run_checks()

    async def run_checks(self) -> dict:
        self.stats["checks"] += 1
        notifications = []

        # Check expired subscriptions
        expired = await self._check_expired_subscriptions()
        notifications.extend(expired)

        # Check overdue debts
        debts = await self._check_overdue_debts()
        notifications.extend(debts)

        # Check overdue repairs
        repairs = await self._check_overdue_repairs()
        notifications.extend(repairs)

        # Check pending tasks
        tasks = await self._check_pending_tasks()
        notifications.extend(tasks)

        self.stats["notifications_sent"] += len(notifications)

        # Store notifications. p625-001: tenant-scoped alerts must be written
        # to their OWN tenant DB. The old code wrote every debt/repair/task
        # alert into main_db.notifications, where /smart-notifications (tenant
        # DB) could never read it; worse, the upsert key omitted tenant/db, so
        # the same customer id in two tenants collapsed into one alert.
        for target_db_name, n in notifications:
            try:
                target_db = self.client[target_db_name] if target_db_name else self.db
                doc = {**n, "channel": "smart"}
                if target_db_name:
                    doc["tenant_db"] = target_db_name
                await target_db.notifications.update_one(
                    {"reference_id": n.get("reference_id"), "type": n.get("type"), "channel": "smart"},
                    {"$set": doc, "$setOnInsert": {"id": str(uuid.uuid4()), "read": False}},
                    upsert=True
                )
            except Exception:
                pass

        return {"notifications_generated": len(notifications), "breakdown": {
            "expired_subscriptions": len(expired),
            "overdue_debts": len(debts),
            "overdue_repairs": len(repairs),
            "pending_tasks": len(tasks),
        }}

    async def _check_expired_subscriptions(self) -> list:
        notifications = []
        try:
            soon = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
            # p623-003: this check read self.db.tenants.subscription_end — an
            # EMPTY collection with a non-existent field — so it never fired.
            # Canonical source (monitoring_routes): saas_tenants with
            # subscription_ends_at, real subscribers only (p621 doctrine).
            tenants = await self.db.saas_tenants.find(
                real_tenants_q({"is_active": True,
                                "subscription_ends_at": {"$lte": soon}}),
                {"_id": 0, "id": 1, "name": 1, "subscription_ends_at": 1}
            ).to_list(100)
            for t in tenants:
                if not t.get("id"):
                    continue
                notifications.append((None, {
                    "type": "subscription_expiring",
                    "severity": "warning",
                    "title_ar": f"اشتراك {t.get('name', '')} ينتهي قريباً",
                    "title_fr": f"Abonnement de {t.get('name', '')} expire bientôt",
                    "reference_id": t["id"],
                    "tenant_id": t["id"],
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }))
        except Exception:
            pass
        return notifications

    async def _check_overdue_debts(self) -> list:
        notifications = []
        try:
            dbs = await self.client.list_database_names()
            for db_name in [d for d in dbs if is_tenant_db(d)]:
                try:  # p623-005: one corrupt doc/DB must never kill the sweep
                    tdb = self.client[db_name]
                    customers = await tdb.customers.find(
                        {"balance": {"$gte": -BAND, "$lt": -1000}},  # p623: -inf never leaves the DB
                        {"_id": 0, "id": 1, "name": 1, "balance": 1}
                    ).to_list(50)
                    for c in customers:
                        if not c.get("id"):
                            continue  # p623-005: was c["id"] — KeyError killed ALL DBs
                        bal = ff(c.get("balance"))
                        if bal is None:
                            continue  # p623-005: -inf used to be written as "inf" in the title
                        notifications.append((db_name, {
                            "type": "overdue_debt",
                            "severity": "high",
                            "title_ar": f"ديون مرتفعة: {c.get('name', '')} ({abs(bal):,.0f} DA)",
                            "title_fr": f"Dette élevée: {c.get('name', '')} ({abs(bal):,.0f} DA)",
                            "reference_id": c["id"],
                            "created_at": datetime.now(timezone.utc).isoformat(),
                        }))
                except Exception:
                    continue
        except Exception:
            pass
        return notifications

    async def _check_overdue_repairs(self) -> list:
        notifications = []
        try:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
            dbs = await self.client.list_database_names()
            for db_name in [d for d in dbs if is_tenant_db(d)]:
                try:
                    tdb = self.client[db_name]
                    tickets = await tdb.repair_tickets.find(
                        {"status": {"$in": ["received", "diagnosed"]}, "received_at": {"$lt": cutoff}},
                        {"_id": 0, "id": 1, "ticket_number": 1, "customer_name": 1}
                    ).to_list(50)
                    for t in tickets:
                        if not t.get("id"):
                            continue
                        notifications.append((db_name, {
                            "type": "overdue_repair",
                            "severity": "medium",
                            "title_ar": f"تذكرة إصلاح متأخرة: {t.get('ticket_number', '')} - {t.get('customer_name', '')}",
                            "title_fr": f"Réparation en retard: {t.get('ticket_number', '')}",
                            "reference_id": t["id"],
                            "created_at": datetime.now(timezone.utc).isoformat(),
                        }))
                except Exception:
                    continue
        except Exception:
            pass
        return notifications

    async def _check_pending_tasks(self) -> list:
        notifications = []
        try:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
            dbs = await self.client.list_database_names()
            for db_name in [d for d in dbs if is_tenant_db(d)]:
                try:
                    tdb = self.client[db_name]
                    tasks = await tdb.tasks.find(
                        {"status": "pending", "created_at": {"$lt": cutoff}},
                        {"_id": 0, "id": 1, "task_number": 1, "title_ar": 1}
                    ).to_list(50)
                    for t in tasks:
                        if not t.get("id"):
                            continue
                        notifications.append((db_name, {
                            "type": "pending_task",
                            "severity": "low",
                            "title_ar": f"مهمة معلقة: {t.get('title_ar', '')}",
                            "title_fr": f"Tâche en attente: {t.get('task_number', '')}",
                            "reference_id": t["id"],
                            "created_at": datetime.now(timezone.utc).isoformat(),
                        }))
                except Exception:
                    continue
        except Exception:
            pass
        return notifications
