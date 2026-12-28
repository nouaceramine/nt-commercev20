"""
Smart Report Robot
Auto-generates daily/weekly/monthly reports, sends notifications and emails
"""
import asyncio
from datetime import datetime, timezone, timedelta
import logging
import uuid
from core.db_naming import resolve_db_name  # p348
import io
import math

from robots._finite import BAND, MONGO_NUMERIC_BAND, ff  # p617-002

logger = logging.getLogger(__name__)

try:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import inch
    PDF_AVAILABLE = True
except ImportError:
    PDF_AVAILABLE = False
    logger.warning("reportlab not available - PDF generation disabled")


class ReportRobot:
    def __init__(self, db, client, notification_service, email_service):
        self.db = db
        self.client = client
        self.notification = notification_service
        self.email = email_service
        self.name = "روبوت التقارير"
        self.is_running = False
        self.last_run = None
        self.stats = {"checks": 0, "reports_generated": 0}
        self.check_interval = 3600  # hourly check; actual scheduling uses time-of-day inside start()

    async def start(self) -> dict:
        self.is_running = True
        logger.info("Report Robot started")
        # p297: one report row per (tenant, type, period) — concurrent workers
        # upsert the same row instead of piling up duplicates.
        try:
            await self.db.auto_reports.create_index(
                [("type", 1), ("tenant_id", 1), ("date", 1)],
                unique=True, partialFilterExpression={"type": "daily", "date": {"$type": "string"}},
                name="uniq_daily")
            await self.db.auto_reports.create_index(
                [("type", 1), ("tenant_id", 1), ("start_date", 1)],
                unique=True, partialFilterExpression={"type": "weekly", "start_date": {"$type": "string"}},
                name="uniq_weekly")
            await self.db.auto_reports.create_index(
                [("type", 1), ("tenant_id", 1), ("month", 1)],
                unique=True, partialFilterExpression={"type": "monthly", "month": {"$type": "string"}},
                name="uniq_monthly")
        except Exception as e:
            logger.error(f"Report index creation failed: {e}")
        await self._sweep_old_reports()
        while self.is_running:
            try:
                now = datetime.now(timezone.utc)
                if now.hour == 8 and now.minute < 2:
                    await self.generate_daily()
                if now.weekday() == 6 and now.hour == 9 and now.minute < 2:
                    await self.generate_weekly()
                if now.day == 1 and now.hour == 10 and now.minute < 2:
                    await self.generate_monthly()
                self.last_run = now.isoformat()
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Report Robot error: {e}")
                await asyncio.sleep(300)

    async def stop(self) -> dict:
        self.is_running = False

    async def _get_tenant_stats(self, tdb, start_iso, end_iso) -> dict:
        # p554: align with the live-endpoint doctrine —
        #  * returned sales are excluded everywhere (daily-full/profit-stats);
        #  * expenses are attributed by their user-facing `date` (a backdated
        #    expense belongs to ITS day, not the entry day's created_at);
        #  * net_profit = revenue − COGS(sale-line snapshots) − expenses —
        #    purchases are a cash→stock conversion, NOT a period cost.
        sales_window = {"created_at": {"$gte": start_iso, "$lt": end_iso},
                        "status": {"$ne": "returned"}}
        # p617-002: finite+ceiling band on every $sum — one legacy NaN doc
        # poisoned the whole report (nan stored in main_db.auto_reports and
        # /api/auto-reports 500ed for the tenant AND the super admin).
        sales_agg = await tdb.sales.aggregate([
            {"$match": {**sales_window, "total": MONGO_NUMERIC_BAND}},
            {"$group": {"_id": None, "total": {"$sum": "$total"}, "count": {"$sum": 1}}},
        ]).to_list(1)
        purchases_agg = await tdb.purchases.aggregate([
            {"$match": {"created_at": {"$gte": start_iso, "$lt": end_iso},
                        "total": MONGO_NUMERIC_BAND}},
            {"$group": {"_id": None, "total": {"$sum": "$total"}, "count": {"$sum": 1}}},
        ]).to_list(1)
        expenses_agg = await tdb.expenses.aggregate([
            {"$match": {"date": {"$gte": start_iso[:10], "$lt": end_iso[:10]},
                        "amount": MONGO_NUMERIC_BAND}},
            {"$group": {"_id": None, "total": {"$sum": "$amount"}, "count": {"$sum": 1}}},
        ]).to_list(1)
        sales = sales_agg[0] if sales_agg else {"total": 0, "count": 0}
        purchases = purchases_agg[0] if purchases_agg else {"total": 0, "count": 0}
        expenses = expenses_agg[0] if expenses_agg else {"total": 0, "count": 0}
        from services.reporting import product_price_map
        sold_docs = await tdb.sales.find(sales_window, {"_id": 0, "items": 1}).to_list(5000)
        pmap = await product_price_map(
            tdb, (it.get("product_id") for s in sold_docs for it in s.get("items", [])))
        cogs = 0.0
        for s in sold_docs:
            for it in s.get("items", []):
                pp = it.get("purchase_price")
                if pp is None:
                    pp = pmap.get(it.get("product_id"), 0)
                # p617-002: one text quantity raised ValueError here and the
                # tenant's report died silently forever (measured) — skip the
                # poisoned line, keep the sweep and the exact sound figures.
                q = ff(it.get("quantity", 0), 0)
                p = ff(pp, 0)
                cogs += q * p
        sales_total = round(sales.get("total", 0), 2)
        expenses_total = round(expenses.get("total", 0), 2)
        return {
            "sales_total": sales_total,
            "sales_count": sales.get("count", 0),
            "purchases_total": round(purchases.get("total", 0), 2),
            "purchases_count": purchases.get("count", 0),
            "expenses_total": expenses_total,
            "expenses_count": expenses.get("count", 0),
            "cogs": round(cogs, 2),
            "net_profit": round(sales_total - cogs - expenses_total, 2),
        }

    async def _top_products(self, tdb, start_iso, end_iso, limit=5) -> dict:
        pipeline = [
            {"$match": {"created_at": {"$gte": start_iso, "$lt": end_iso}, "status": {"$ne": "returned"}}},
            {"$unwind": {"path": "$items", "preserveNullAndEmptyArrays": False}},
            {"$match": {"items.total": MONGO_NUMERIC_BAND,  # p617-002
                        "items.quantity": MONGO_NUMERIC_BAND}},
            {"$group": {"_id": "$items.product_id", "name": {"$first": "$items.product_name"}, "qty": {"$sum": "$items.quantity"}, "revenue": {"$sum": "$items.total"}}},
            {"$sort": {"revenue": -1}},
            {"$limit": limit},
        ]
        results = await tdb.sales.aggregate(pipeline).to_list(limit)
        return [{k: v for k, v in r.items() if k != "_id"} for r in results]

    async def _top_customers(self, tdb, start_iso, end_iso, limit=5) -> dict:
        pipeline = [
            {"$match": {"created_at": {"$gte": start_iso, "$lt": end_iso}, "status": {"$ne": "returned"}, "customer_id": {"$ne": None}, "total": MONGO_NUMERIC_BAND}},  # p617-002
            {"$group": {"_id": "$customer_id", "name": {"$first": "$customer_name"}, "total": {"$sum": "$total"}, "count": {"$sum": 1}}},
            {"$sort": {"total": -1}},
            {"$limit": limit},
        ]
        results = await tdb.sales.aggregate(pipeline).to_list(limit)
        return [{k: v for k, v in r.items() if k != "_id"} for r in results]

    async def _employee_performance(self, tdb, start_iso, end_iso) -> dict:
        pipeline = [
            {"$match": {"created_at": {"$gte": start_iso, "$lt": end_iso}, "status": {"$ne": "returned"}, "total": MONGO_NUMERIC_BAND}},  # p617-002
            {"$group": {"_id": "$created_by", "employee_name": {"$first": "$created_by"}, "total_sales": {"$sum": "$total"}, "sales_count": {"$sum": 1}}},
            {"$sort": {"total_sales": -1}},
        ]
        results = await tdb.sales.aggregate(pipeline).to_list(50)
        return [{k: v for k, v in r.items() if k != "_id"} for r in results]

    async def _sweep_old_reports(self):
        """p297: retention — daily 90d, weekly 180d, monthly 730d."""
        try:
            now = datetime.now(timezone.utc)
            for rtype, days in (("daily", 90), ("weekly", 180), ("monthly", 730)):
                cutoff = (now - timedelta(days=days)).isoformat()
                await self.db.auto_reports.delete_many({"type": rtype, "created_at": {"$lt": cutoff}})
        except Exception as e:
            logger.error(f"Report sweep failed: {e}")

    # ───────── Daily ─────────
    async def generate_daily(self) -> dict:
        self.stats["checks"] += 1
        tenants = await self.db.saas_tenants.find({"is_active": True}, {"_id": 0}).to_list(500)
        yesterday = datetime.now(timezone.utc) - timedelta(days=1)
        start = yesterday.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        # p554: exclusive end at midnight — the old 23:59:59 cap kept now()'s
        # microsecond fraction, so the cut-off inside the last second was
        # random per run and sales there were never counted in ANY report.
        end = (yesterday + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0).isoformat()
        for tenant in tenants:
            try:
                tid = tenant["id"].replace("-", "_")
                tdb = self.client[resolve_db_name(tid)]  # p348: كان يشتق الاسم القديم ويقرأ قاعدة فارغة
                stats = await self._get_tenant_stats(tdb, start, end)
                top_prods = await self._top_products(tdb, start, end)
                day_key = yesterday.strftime("%Y-%m-%d")
                report = {
                    "id": f"daily-{tenant['id']}-{day_key}",
                    "tenant_id": tenant["id"],
                    "type": "daily",
                    "date": day_key,
                    "stats": stats,
                    "top_products": top_prods,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }
                # p297: upsert by natural key; only the worker that CREATES the
                # row sends notification/email — no duplicate side-effects.
                res = await self.db.auto_reports.update_one(
                    {"type": "daily", "tenant_id": tenant["id"], "date": day_key},
                    {"$set": report}, upsert=True)
                if res.upserted_id is None:
                    continue
                self.stats["reports_generated"] += 1
                await self.notification.send_to_admins(
                    tenant["id"],
                    f"التقرير اليومي - {day_key}",
                    f"المبيعات: {stats['sales_total']:,.0f} دج | الربح: {stats['net_profit']:,.0f} دج",
                    category="reports",
                )
                html = self._daily_html(report)
                email = tenant.get("email")
                from services.email_service import should_send_automated_tenant_email
                if should_send_automated_tenant_email(tenant, email):
                    await self.email.send_email(email, f"التقرير اليومي - {day_key}", html)
            except Exception as e:
                logger.error(f"Daily report failed for {tenant.get('id')}: {e}")
        await self._sweep_old_reports()

    # ───────── Weekly ─────────
    async def generate_weekly(self) -> dict:
        self.stats["checks"] += 1
        tenants = await self.db.saas_tenants.find({"is_active": True}, {"_id": 0}).to_list(500)
        # p554: day-aligned full days — the 7 days ending yesterday (the old
        # window carried the scheduler's time-of-day and drifted every run).
        end_dt = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        start_dt = end_dt - timedelta(days=7)
        start = start_dt.isoformat()
        end = end_dt.isoformat()
        for tenant in tenants:
            try:
                tid = tenant["id"].replace("-", "_")
                tdb = self.client[resolve_db_name(tid)]  # p348: كان يشتق الاسم القديم ويقرأ قاعدة فارغة
                stats = await self._get_tenant_stats(tdb, start, end)
                top_custs = await self._top_customers(tdb, start, end)
                top_prods = await self._top_products(tdb, start, end)
                employees = await self._employee_performance(tdb, start, end)
                week_key = start_dt.strftime("%Y-%m-%d")
                report = {
                    "id": f"weekly-{tenant['id']}-{week_key}",
                    "tenant_id": tenant["id"],
                    "type": "weekly",
                    "start_date": week_key,
                    "end_date": end_dt.strftime("%Y-%m-%d"),
                    "stats": stats,
                    "top_products": top_prods,
                    "top_customers": top_custs,
                    "employee_performance": employees,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }
                res = await self.db.auto_reports.update_one(
                    {"type": "weekly", "tenant_id": tenant["id"], "start_date": week_key},
                    {"$set": report}, upsert=True)
                if res.upserted_id is None:
                    continue
                self.stats["reports_generated"] += 1
                html = self._weekly_html(report)
                email = tenant.get("email")
                from services.email_service import should_send_automated_tenant_email
                if should_send_automated_tenant_email(tenant, email):
                    await self.email.send_email(email, f"التقرير الاسبوعي - {week_key}", html)
            except Exception as e:
                logger.error(f"Weekly report failed for {tenant.get('id')}: {e}")

    # ───────── Monthly ─────────
    async def generate_monthly(self) -> dict:
        self.stats["checks"] += 1
        tenants = await self.db.saas_tenants.find({"is_active": True}, {"_id": 0}).to_list(500)
        now = datetime.now(timezone.utc)
        # p554: exclusive end at THIS month's first midnight — the old window
        # ended at 00:00:00 of the last day, silently dropping that whole day.
        end_dt = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        start_dt = (end_dt - timedelta(days=1)).replace(day=1)
        start = start_dt.isoformat()
        end = end_dt.isoformat()
        for tenant in tenants:
            try:
                tid = tenant["id"].replace("-", "_")
                tdb = self.client[resolve_db_name(tid)]  # p348: كان يشتق الاسم القديم ويقرأ قاعدة فارغة
                stats = await self._get_tenant_stats(tdb, start, end)
                debt_agg = await tdb.sales.aggregate([
                    {"$match": {"remaining": {"$gt": 0, "$lte": BAND}}},  # p617-002
                    {"$group": {"_id": None, "total": {"$sum": "$remaining"}, "count": {"$sum": 1}}},
                ]).to_list(1)
                debts = debt_agg[0] if debt_agg else {"total": 0, "count": 0}
                cash_boxes = await tdb.cash_boxes.find({}, {"_id": 0}).to_list(10)
                for _cb in cash_boxes:  # p617-002: no non-finite float is stored
                    for _k, _v in list(_cb.items()):
                        if isinstance(_v, float) and not math.isfinite(_v):
                            _cb[_k] = None
                month_key = start_dt.strftime("%Y-%m")
                report = {
                    "id": f"monthly-{tenant['id']}-{month_key}",
                    "tenant_id": tenant["id"],
                    "type": "monthly",
                    "month": month_key,
                    "stats": stats,
                    "debts": {"total": round(debts.get("total", 0), 2), "count": debts.get("count", 0)},
                    "cash_boxes": cash_boxes,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }
                res = await self.db.auto_reports.update_one(
                    {"type": "monthly", "tenant_id": tenant["id"], "month": month_key},
                    {"$set": report}, upsert=True)
                if res.upserted_id is None:
                    continue
                self.stats["reports_generated"] += 1
                await self.notification.send_to_admins(
                    tenant["id"],
                    f"التقرير الشهري - {start_dt.strftime('%Y-%m')}",
                    f"المبيعات: {stats['sales_total']:,.0f} | الربح: {stats['net_profit']:,.0f} | ديون: {debts.get('total',0):,.0f} دج",
                    category="reports",
                )
                if PDF_AVAILABLE:
                    await self._generate_pdf(report, tenant)
            except Exception as e:
                logger.error(f"Monthly report failed for {tenant.get('id')}: {e}")

    # ───────── PDF ─────────
    async def _generate_pdf(self, report, tenant) -> dict:
        try:
            buffer = io.BytesIO()
            doc = SimpleDocTemplate(buffer, pagesize=A4)
            styles = getSampleStyleSheet()
            elements = []
            elements.append(Paragraph(f"Monthly Report - {report['month']}", styles['Title']))
            elements.append(Spacer(1, 0.25 * inch))
            elements.append(Paragraph(f"Tenant: {tenant.get('name', '')}", styles['Normal']))
            elements.append(Spacer(1, 0.25 * inch))
            fin = report.get("stats", {})
            data = [
                ["Item", "Amount (DZD)"],
                ["Sales", f"{fin.get('sales_total', 0):,.2f}"],
                ["Purchases", f"{fin.get('purchases_total', 0):,.2f}"],
                ["Expenses", f"{fin.get('expenses_total', 0):,.2f}"],
                ["Net Profit", f"{fin.get('net_profit', 0):,.2f}"],
            ]
            t = Table(data)
            t.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.grey),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
                ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
                ('GRID', (0, 0), (-1, -1), 1, colors.black),
                ('BACKGROUND', (0, 1), (-1, -1), colors.beige),
            ]))
            elements.append(t)
            doc.build(elements)
            pdf_bytes = buffer.getvalue()
            buffer.close()
            await self.db.report_pdfs.insert_one({
                "id": str(uuid.uuid4()),
                "report_id": report["id"],
                "tenant_id": report["tenant_id"],
                "month": report["month"],
                "size": len(pdf_bytes),
                "created_at": datetime.now(timezone.utc).isoformat(),
            })
            logger.info(f"PDF generated for {report['tenant_id']} ({len(pdf_bytes)} bytes)")
        except Exception as e:
            logger.error(f"PDF generation failed: {e}")

    # ───────── HTML Templates ─────────
    def _daily_html(self, report) -> dict:
        s = report.get("stats", {})
        prods_html = ""
        for p in report.get("top_products", []):
            prods_html += f"<tr><td>{p.get('name','')}</td><td>{p.get('qty',0)}</td><td>{p.get('revenue',0):,.2f}</td></tr>"
        return f"""<div dir="rtl" style="font-family:Arial;max-width:600px;margin:auto;">
<h2 style="color:#3b82f6;text-align:center;">التقرير اليومي</h2>
<p style="text-align:center;color:#666;">{report.get('date','')}</p>
<div style="background:#f0f9ff;padding:20px;border-radius:10px;margin:20px 0;">
<table style="width:100%;">
<tr><td>عدد المبيعات:</td><td><b>{s.get('sales_count',0)}</b></td></tr>
<tr><td>اجمالي المبيعات:</td><td style="color:#16a34a;font-weight:bold;">{s.get('sales_total',0):,.2f} دج</td></tr>
<tr><td>المصروفات:</td><td style="color:#dc2626;font-weight:bold;">{s.get('expenses_total',0):,.2f} دج</td></tr>
<tr><td>صافي الربح:</td><td style="color:#2563eb;font-weight:bold;">{s.get('net_profit',0):,.2f} دج</td></tr>
</table></div>
<div style="background:#fef3c7;padding:20px;border-radius:10px;">
<h3>افضل المنتجات</h3>
<table style="width:100%;"><tr style="background:#fde68a;"><th>المنتج</th><th>الكمية</th><th>الاجمالي</th></tr>
{prods_html}</table></div>
<p style="text-align:center;color:#999;margin-top:30px;">NT Commerce - تقرير تلقائي</p></div>"""

    def _weekly_html(self, report) -> dict:
        s = report.get("stats", {})
        custs = ""
        for c in report.get("top_customers", []):
            custs += f"<tr><td>{c.get('name','')}</td><td>{c.get('total',0):,.2f}</td><td>{c.get('count',0)}</td></tr>"
        emps = ""
        for e in report.get("employee_performance", [])[:5]:
            emps += f"<tr><td>{e.get('employee_name','')}</td><td>{e.get('total_sales',0):,.2f}</td><td>{e.get('sales_count',0)}</td></tr>"
        return f"""<div dir="rtl" style="font-family:Arial;max-width:600px;margin:auto;">
<h2 style="color:#3b82f6;text-align:center;">التقرير الاسبوعي</h2>
<p style="text-align:center;color:#666;">{report.get('start_date','')} - {report.get('end_date','')}</p>
<div style="background:#f0f9ff;padding:20px;border-radius:10px;margin:20px 0;">
<table style="width:100%;">
<tr><td>اجمالي المبيعات:</td><td style="color:#16a34a;font-weight:bold;">{s.get('sales_total',0):,.2f} دج</td></tr>
<tr><td>عدد المبيعات:</td><td><b>{s.get('sales_count',0)}</b></td></tr>
</table></div>
<div style="background:#fef3c7;padding:20px;border-radius:10px;margin:20px 0;">
<h3>افضل العملاء</h3>
<table style="width:100%;"><tr style="background:#fde68a;"><th>العميل</th><th>المشتريات</th><th>العدد</th></tr>
{custs}</table></div>
<div style="background:#dcfce7;padding:20px;border-radius:10px;">
<h3>اداء الموظفين</h3>
<table style="width:100%;"><tr style="background:#86efac;"><th>الموظف</th><th>المبيعات</th><th>العدد</th></tr>
{emps}</table></div></div>"""

    async def run_once(self, report_type="daily") -> dict:
        if report_type == "daily":
            await self.generate_daily()
        elif report_type == "weekly":
            await self.generate_weekly()
        elif report_type == "monthly":
            await self.generate_monthly()
        self.last_run = datetime.now(timezone.utc).isoformat()
        return self.stats
