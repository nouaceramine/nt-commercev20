"""
Multi-Currency Support Routes
Exchange rates, currency settings, conversions
"""
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel
from typing import List
from datetime import datetime, timezone
import math
import uuid
import logging

from utils.money import sanitize_finite_tree as _sft  # p587-008

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/currencies", tags=["Currencies"])

# Default currencies
DEFAULT_CURRENCIES = [
    {"code": "DZD", "name": "Algerian Dinar", "name_ar": "دينار جزائري", "symbol": "دج", "rate_to_dzd": 1.0, "is_default": True},
    {"code": "USD", "name": "US Dollar", "name_ar": "دولار أمريكي", "symbol": "$", "rate_to_dzd": 135.0, "is_default": False},
    {"code": "EUR", "name": "Euro", "name_ar": "يورو", "symbol": "€", "rate_to_dzd": 148.0, "is_default": False},
    {"code": "GBP", "name": "British Pound", "name_ar": "جنيه إسترليني", "symbol": "£", "rate_to_dzd": 172.0, "is_default": False},
    {"code": "SAR", "name": "Saudi Riyal", "name_ar": "ريال سعودي", "symbol": "ر.س", "rate_to_dzd": 36.0, "is_default": False},
    {"code": "AED", "name": "UAE Dirham", "name_ar": "درهم إماراتي", "symbol": "د.إ", "rate_to_dzd": 36.8, "is_default": False},
    {"code": "TRY", "name": "Turkish Lira", "name_ar": "ليرة تركية", "symbol": "₺", "rate_to_dzd": 4.2, "is_default": False},
    {"code": "MAD", "name": "Moroccan Dirham", "name_ar": "درهم مغربي", "symbol": "د.م", "rate_to_dzd": 13.5, "is_default": False},
    {"code": "TND", "name": "Tunisian Dinar", "name_ar": "دينار تونسي", "symbol": "د.ت", "rate_to_dzd": 43.5, "is_default": False},
    {"code": "CNY", "name": "Chinese Yuan", "name_ar": "يوان صيني", "symbol": "¥", "rate_to_dzd": 18.6, "is_default": False},
]


class CurrencyRate(BaseModel):
    code: str
    rate_to_dzd: float


class CurrencySettings(BaseModel):
    default_currency: str = "DZD"
    show_multi_currency: bool = False
    auto_convert: bool = True


class ConvertRequest(BaseModel):
    amount: float
    from_currency: str
    to_currency: str


def create_currency_routes(db, get_current_user) -> dict:
    """Create currency routes with dependencies"""
    from utils.permissions import create_cashier_block
    block_cashier = create_cashier_block(get_current_user)

    @router.get("")
    @router.get("/")
    async def get_currencies(current_user: dict = Depends(block_cashier)):
        """Get all currencies with exchange rates"""
        currencies = await db.currencies.find({}, {"_id": 0}).to_list(50)
        if not currencies:
            # p526-003: race-safe seed. The old code mutated the module-level
            # DEFAULT_CURRENCIES in place (insert_many stamps _id on the shared
            # dicts) and concurrent first calls duplicated the whole set (8
            # parallel GETs -> 20-30 rows + 500s on duplicate _id). Fresh
            # per-call dicts + unique code index + per-row upsert collapse
            # simultaneous seeds to exactly one row per currency.
            try:
                await db.currencies.create_index("code", unique=True, name="p526_currencies_code")
            except Exception:
                pass
            now = datetime.now(timezone.utc).isoformat()
            for c in DEFAULT_CURRENCIES:
                doc = {k: v for k, v in c.items() if k != "_id"}
                doc["id"] = str(uuid.uuid4())
                doc["is_active"] = True
                doc["updated_at"] = now
                try:
                    await db.currencies.update_one(
                        {"code": doc["code"]}, {"$setOnInsert": doc}, upsert=True)
                except Exception:
                    pass  # concurrent seed lost the race — winner's row stands
            currencies = await db.currencies.find({}, {"_id": 0}).to_list(50)
        return _sft(currencies)  # p587-008: a legacy NaN rate blinded the list

    @router.put("/rates")
    async def update_exchange_rates(
        rates: List[CurrencyRate],
        current_user: dict = Depends(block_cashier),
    ):
        """Update exchange rates"""
        # p556-002: validate EVERY rate before any write — NaN used to poison
        # the collection (convert 500s), zero divided every conversion through
        # that currency, negatives flipped money's sign, and unknown codes
        # returned success while logging ghost history rows.
        codes = []
        for rate in rates:
            if not math.isfinite(float(rate.rate_to_dzd)) or rate.rate_to_dzd <= 0:
                raise HTTPException(status_code=400, detail="سعر الصرف يجب أن يكون رقماً موجباً أكبر من صفر")
            codes.append(rate.code)
        existing = {d["code"] async for d in db.currencies.find({"code": {"$in": codes}}, {"_id": 0, "code": 1})}
        missing = [c for c in codes if c not in existing]
        if missing:
            raise HTTPException(status_code=404, detail=f"عملة غير موجودة: {', '.join(missing)}")
        for rate in rates:
            await db.currencies.update_one(
                {"code": rate.code},
                {"$set": {
                    "rate_to_dzd": rate.rate_to_dzd,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }}
            )
            # Log rate history
            await db.currency_rate_history.insert_one({
                "id": str(uuid.uuid4()),
                "code": rate.code,
                "rate_to_dzd": rate.rate_to_dzd,
                "updated_by": current_user.get("name", ""),
                "created_at": datetime.now(timezone.utc).isoformat(),
            })
        return {"success": True, "message": "تم تحديث أسعار الصرف"}

    @router.post("/convert")
    async def convert_currency(
        req: ConvertRequest,
        current_user: dict = Depends(block_cashier),
    ):
        """Convert amount between currencies"""
        from_curr = await db.currencies.find_one({"code": req.from_currency}, {"_id": 0})
        to_curr = await db.currencies.find_one({"code": req.to_currency}, {"_id": 0})

        if not from_curr or not to_curr:
            raise HTTPException(status_code=400, detail="Currency not found")

        # p556-003: amount must be finite positive (NaN used to 500 the
        # response; negatives returned negative money), and a legacy poisoned
        # rate can never divide a conversion again.
        if not math.isfinite(float(req.amount)) or req.amount <= 0:
            raise HTTPException(status_code=400, detail="المبلغ يجب أن يكون رقماً موجباً")
        for _c in (from_curr, to_curr):
            _r = float(_c.get("rate_to_dzd") or 0)
            if not math.isfinite(_r) or _r <= 0:
                raise HTTPException(status_code=400, detail="سعر الصرف غير صالح")

        # Convert via DZD as base
        amount_in_dzd = req.amount * from_curr["rate_to_dzd"]
        converted = amount_in_dzd / to_curr["rate_to_dzd"]

        return {
            "from": req.from_currency,
            "to": req.to_currency,
            "original_amount": req.amount,
            "converted_amount": round(converted, 2),
            "rate": round(from_curr["rate_to_dzd"] / to_curr["rate_to_dzd"], 6),
        }

    @router.get("/settings")
    async def get_currency_settings(current_user: dict = Depends(block_cashier)):
        settings = await db.currency_settings.find_one({}, {"_id": 0})
        if not settings:
            settings = CurrencySettings().model_dump()
            await db.currency_settings.insert_one(settings)
            settings.pop("_id", None)
        return settings

    @router.put("/settings")
    async def update_currency_settings(
        settings: CurrencySettings,
        current_user: dict = Depends(block_cashier),
    ):
        update_data = settings.model_dump()
        update_data["updated_at"] = datetime.now(timezone.utc).isoformat()
        await db.currency_settings.update_one(
            {}, {"$set": update_data}, upsert=True
        )
        return {"success": True}

    @router.get("/rate-history/{code}")
    async def get_rate_history(
        code: str,
        limit: int = 30,
        current_user: dict = Depends(block_cashier),
    ):
        """Get exchange rate history for a currency"""
        # p587-008: limit wall (P575-006 class) + sanitized rows
        if limit < 1 or limit > 200:
            raise HTTPException(status_code=400, detail="حدّ الصفوف غير صالح (1..200)")
        history = await db.currency_rate_history.find(
            {"code": code}, {"_id": 0}
        ).sort("created_at", -1).limit(limit).to_list(limit)
        return _sft(history)

    return router
