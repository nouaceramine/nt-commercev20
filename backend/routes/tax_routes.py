"""
Advanced Tax Reports Routes
VAT calculations, tax period reports, tax summaries
"""
from fastapi import APIRouter, HTTPException, Depends, Path
from pydantic import BaseModel
from typing import Optional
from datetime import datetime, timezone
import math

from utils.money import FINITE_BAND as _FINITE_BAND, finite_or_zero as _fz  # p587
import uuid
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/tax", tags=["Tax"])


class TaxRate(BaseModel):
    name: str
    name_ar: str = ""
    rate: float  # percentage, e.g., 19 for 19%
    type: str = "vat"  # vat, income, withholding
    is_active: bool = True


class TaxPeriod(BaseModel):
    start_date: str
    end_date: str
    type: str = "monthly"  # monthly, quarterly, yearly


class TaxReportResponse(BaseModel):
    period: dict
    total_sales: float
    total_purchases: float
    vat_collected: float
    vat_paid: float
    vat_due: float
    taxable_income: float
    tax_amount: float
    summary: dict


def _date_wall(value, label):
    """p614-003: P603-006 doctrine — a garbage bound must never become a
    silent all-zero official report (and a non-digit prefix used to crash
    int(start[:4]) with a bare 500 in declarations). Real calendar dates
    only; validation only, window semantics unchanged."""
    try:
        datetime.strptime(str(value)[:10], "%Y-%m-%d")
    except (TypeError, ValueError):
        raise HTTPException(status_code=400,
                            detail=f"{label} غير صالح — المطلوب YYYY-MM-DD")


def create_tax_routes(db, get_current_user, block_cashier) -> dict:  # p524: cashier block
    """Create tax routes with dependencies"""

    @router.get("/rates")
    async def get_tax_rates(current_user: dict = Depends(get_current_user)):
        """Get all tax rates for the tenant"""
        rates = await db.tax_rates.find({}, {"_id": 0}).to_list(100)
        if not rates:
            # p526-003: race-safe seed — unique name index + per-row upsert so
            # concurrent first reads collapse to one row per rate instead of
            # duplicating the whole default set.
            try:
                await db.tax_rates.create_index("name", unique=True, name="p526_tax_rates_name")
            except Exception:
                pass
            default_rates = [
                {"id": str(uuid.uuid4()), "name": "VAT Standard", "name_ar": "ضريبة القيمة المضافة", "rate": 19, "type": "vat", "is_active": True},
                {"id": str(uuid.uuid4()), "name": "VAT Reduced", "name_ar": "ضريبة مخفضة", "rate": 9, "type": "vat", "is_active": True},
                {"id": str(uuid.uuid4()), "name": "Income Tax", "name_ar": "ضريبة الدخل", "rate": 26, "type": "income", "is_active": True},
                {"id": str(uuid.uuid4()), "name": "Withholding Tax", "name_ar": "ضريبة الاقتطاع", "rate": 10, "type": "withholding", "is_active": True},
                {"id": str(uuid.uuid4()), "name": "TAP", "name_ar": "الرسم على النشاط المهني", "rate": 2, "type": "professional", "is_active": True},
            ]
            for r in default_rates:
                doc = dict(r)
                doc["created_at"] = datetime.now(timezone.utc).isoformat()
                try:
                    await db.tax_rates.update_one(
                        {"name": doc["name"]}, {"$setOnInsert": doc}, upsert=True)
                except Exception:
                    pass  # concurrent seed lost the race — the winner's row stands
            rates = await db.tax_rates.find({}, {"_id": 0}).to_list(100)
        return rates

    @router.post("/rates")
    async def create_tax_rate(
        rate: TaxRate,
        current_user: dict = Depends(block_cashier),  # p524: UI hides /tax-reports from cashiers
    ):
        # p556-001: rate must be a finite 0-100 percentage — NaN used to land
        # in BSON (500ing every report/declaration), and negative/>100 rates
        # silently zeroed or inflated the official tax math.
        if not math.isfinite(float(rate.rate)) or rate.rate < 0 or rate.rate > 100:
            raise HTTPException(status_code=400, detail="نسبة الضريبة يجب أن تكون رقماً بين 0 و 100")
        rate_doc = rate.model_dump()
        rate_doc["id"] = str(uuid.uuid4())
        rate_doc["created_at"] = datetime.now(timezone.utc).isoformat()
        await db.tax_rates.insert_one(rate_doc)
        rate_doc.pop("_id", None)
        return rate_doc

    @router.put("/rates/{rate_id}")
    async def update_tax_rate(
        rate_id: str,
        rate: TaxRate,
        current_user: dict = Depends(block_cashier),  # p526-001: UI hides /tax-reports from cashiers (P524-001 covered POST only)
    ):
        # p556-001: rate must be a finite 0-100 percentage — NaN used to land
        # in BSON (500ing every report/declaration), and negative/>100 rates
        # silently zeroed or inflated the official tax math.
        if not math.isfinite(float(rate.rate)) or rate.rate < 0 or rate.rate > 100:
            raise HTTPException(status_code=400, detail="نسبة الضريبة يجب أن تكون رقماً بين 0 و 100")
        update_data = rate.model_dump()
        update_data["updated_at"] = datetime.now(timezone.utc).isoformat()
        result = await db.tax_rates.update_one(
            {"id": rate_id}, {"$set": update_data}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Tax rate not found")
        return {"success": True}

    @router.delete("/rates/{rate_id}")
    async def delete_tax_rate(
        rate_id: str,
        current_user: dict = Depends(block_cashier),  # p526-001
    ):
        result = await db.tax_rates.delete_one({"id": rate_id})
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="Tax rate not found")
        return {"success": True}

    @router.get("/report")
    async def get_tax_report(
        start_date: str,
        end_date: str,
        report_type: str = "vat",
        current_user: dict = Depends(get_current_user),
    ):
        """Generate comprehensive tax report for a period"""
        _date_wall(start_date, "تاريخ البداية")  # p614-003
        _date_wall(end_date, "تاريخ النهاية")  # p614-003
        # p545: a date-only end_date ("2026-10-31") compares lexicographically
        # against ISO created_at WITH a time suffix, silently excluding the
        # entire end day from every pipeline below (proven: sales on the 31st
        # missing from the report). Normalize to the day's last instant.
        if end_date and len(end_date) == 10:
            end_date = end_date + "T23:59:59.999999Z"
        # p545: sales never carry "cancelled" (deletes are hard, returns set
        # "returned") — returned sales were counted as revenue (proven live).
        _excluded = ["cancelled", "returned", "deleted"]
        # Get sales data
        sales_pipeline = [
            {"$match": {
                "created_at": {"$gte": start_date, "$lte": end_date},
                "status": {"$nin": _excluded},
                "total": _FINITE_BAND,  # p587-005: one poisoned sale NaN'd the report
            }},
            {"$group": {
                "_id": None,
                "total_sales": {"$sum": "$total"},
                "total_tax": {"$sum": {"$ifNull": ["$tax_amount", 0]}},
                "count": {"$sum": 1}
            }}
        ]
        sales_result = await db.sales.aggregate(sales_pipeline).to_list(1)
        sales_data = sales_result[0] if sales_result else {"total_sales": 0, "total_tax": 0, "count": 0}

        # Get purchases data
        purchases_pipeline = [
            {"$match": {
                "created_at": {"$gte": start_date, "$lte": end_date},
                "status": {"$ne": "cancelled"},
                "total": _FINITE_BAND,  # p587-005
            }},
            {"$group": {
                "_id": None,
                "total_purchases": {"$sum": "$total"},
                "total_tax": {"$sum": {"$ifNull": ["$tax_amount", 0]}},
                "count": {"$sum": 1}
            }}
        ]
        purchases_result = await db.purchases.aggregate(purchases_pipeline).to_list(1)
        purchases_data = purchases_result[0] if purchases_result else {"total_purchases": 0, "total_tax": 0, "count": 0}

        # Get expenses data
        expenses_pipeline = [
            {"$match": {
                "created_at": {"$gte": start_date, "$lte": end_date},
                "amount": _FINITE_BAND,  # p587-005
            }},
            {"$group": {
                "_id": None,
                "total_expenses": {"$sum": "$amount"},
                "count": {"$sum": 1}
            }}
        ]
        expenses_result = await db.expenses.aggregate(expenses_pipeline).to_list(1)
        expenses_data = expenses_result[0] if expenses_result else {"total_expenses": 0, "count": 0}

        total_sales = _fz(sales_data.get("total_sales"))
        total_purchases = _fz(purchases_data.get("total_purchases"))
        total_expenses = _fz(expenses_data.get("total_expenses"))  # p587-005

        # Get active VAT rate
        vat_rate = await db.tax_rates.find_one({"type": "vat", "is_active": True, "name": "VAT Standard"})
        # p587-005: a legacy-poisoned stored rate NaN'd every figure
        # downstream — fall back to the system default (P575-001 doctrine)
        vat_pct = _fz(vat_rate.get("rate")) if vat_rate else 19
        if vat_rate is not None and vat_pct == 0 and vat_rate.get("rate") is not None:
            vat_pct = 19

        # Calculate VAT
        vat_collected = total_sales * (vat_pct / (100 + vat_pct))
        vat_paid = total_purchases * (vat_pct / (100 + vat_pct))
        vat_due = vat_collected - vat_paid

        # Taxable income
        taxable_income = total_sales - total_purchases - total_expenses

        # Get income tax rate
        income_rate = await db.tax_rates.find_one({"type": "income", "is_active": True})
        income_pct = _fz(income_rate.get("rate")) if income_rate else 26
        if income_rate is not None and income_pct == 0 and income_rate.get("rate") is not None:
            income_pct = 26
        tax_amount = max(0, taxable_income * (income_pct / 100))

        # TAP calculation
        tap_rate = await db.tax_rates.find_one({"type": "professional", "is_active": True})
        tap_pct = _fz(tap_rate.get("rate")) if tap_rate else 2
        if tap_rate is not None and tap_pct == 0 and tap_rate.get("rate") is not None:
            tap_pct = 2
        tap_amount = total_sales * (tap_pct / 100)

        report = {
            "period": {"start_date": start_date, "end_date": end_date},
            "total_sales": round(total_sales, 2),
            "sales_count": sales_data.get("count", 0),
            "total_purchases": round(total_purchases, 2),
            "purchases_count": purchases_data.get("count", 0),
            "total_expenses": round(total_expenses, 2),
            "expenses_count": expenses_data.get("count", 0),
            "vat_rate": vat_pct,
            "vat_collected": round(vat_collected, 2),
            "vat_paid": round(vat_paid, 2),
            "vat_due": round(vat_due, 2),
            "taxable_income": round(taxable_income, 2),
            "income_tax_rate": income_pct,
            "income_tax": round(tax_amount, 2),
            "tap_rate": tap_pct,
            "tap_amount": round(tap_amount, 2),
            "total_tax_liability": round(vat_due + tax_amount + tap_amount, 2),
            "summary": {
                "net_revenue": round(total_sales - total_purchases, 2),
                "operating_income": round(taxable_income, 2),
                "effective_tax_rate": round(
                    ((vat_due + tax_amount + tap_amount) / total_sales * 100) if total_sales > 0 else 0, 2
                ),
            },
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        return report

    @router.get("/declarations")
    async def get_tax_declarations(
        year: Optional[int] = None,
        current_user: dict = Depends(get_current_user),
    ):
        """Get tax declarations history"""
        query = {}
        if year:
            query["year"] = year
        declarations = await db.tax_declarations.find(query, {"_id": 0}).sort("created_at", -1).to_list(100)
        return declarations

    @router.post("/declarations")
    async def create_tax_declaration(
        period: TaxPeriod,
        current_user: dict = Depends(block_cashier),  # p524
    ):
        """Create/file a tax declaration"""
        # p614-003: wall the period BEFORE any compute/store — a garbage
        # start_date crashed int("garb") with a bare 500, and an invalid
        # calendar date stored a FABRICATED all-zero official filing
        _date_wall(period.start_date, "تاريخ البداية")
        _date_wall(period.end_date, "تاريخ النهاية")
        # Generate the report first
        report = await get_tax_report(
            start_date=period.start_date,
            end_date=period.end_date,
            current_user=current_user,
        )

        declaration = {
            "id": str(uuid.uuid4()),
            "period_type": period.type,
            "start_date": period.start_date,
            "end_date": period.end_date,
            "year": int(period.start_date[:4]),
            "status": "draft",
            "report": report,
            "vat_due": report["vat_due"],
            "income_tax": report["income_tax"],
            "tap_amount": report["tap_amount"],
            "total_due": report["total_tax_liability"],
            "filed_by": current_user.get("name", ""),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        await db.tax_declarations.insert_one(declaration)
        declaration.pop("_id", None)
        return declaration

    @router.put("/declarations/{declaration_id}/status")
    async def update_declaration_status(
        declaration_id: str,
        status: str,
        current_user: dict = Depends(block_cashier),  # p526-001
    ):
        """Update declaration status (draft, filed, paid, overdue)"""
        valid_statuses = ["draft", "filed", "paid", "overdue"]
        if status not in valid_statuses:
            raise HTTPException(status_code=400, detail=f"Invalid status. Must be one of: {valid_statuses}")

        result = await db.tax_declarations.update_one(
            {"id": declaration_id},
            {"$set": {"status": status, "updated_at": datetime.now(timezone.utc).isoformat()}}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Declaration not found")
        return {"success": True}

    @router.get("/summary/{year}")
    async def get_annual_tax_summary(
        # p614-003: absurd years (3, 99999) produced silent all-zero windows
        year: int = Path(ge=1900, le=2100),
        current_user: dict = Depends(get_current_user),
    ):
        """Get annual tax summary with quarterly breakdown"""
        quarters = [
            {"q": 1, "start": f"{year}-01-01", "end": f"{year}-03-31"},
            {"q": 2, "start": f"{year}-04-01", "end": f"{year}-06-30"},
            {"q": 3, "start": f"{year}-07-01", "end": f"{year}-09-30"},
            {"q": 4, "start": f"{year}-10-01", "end": f"{year}-12-31"},
        ]

        quarterly_data = []
        annual_totals = {
            "total_sales": 0, "total_purchases": 0, "total_expenses": 0,
            "vat_collected": 0, "vat_paid": 0, "vat_due": 0,
            "income_tax": 0, "tap_amount": 0, "total_tax_liability": 0,
        }

        for q in quarters:
            report = await get_tax_report(
                start_date=q["start"],
                end_date=q["end"],
                current_user=current_user,
            )
            quarterly_data.append({"quarter": q["q"], **report})
            for key in annual_totals:
                annual_totals[key] += report.get(key, 0)

        # Round all values
        for key in annual_totals:
            annual_totals[key] = round(annual_totals[key], 2)

        return {
            "year": year,
            "quarterly": quarterly_data,
            "annual": annual_totals,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }

    return router
