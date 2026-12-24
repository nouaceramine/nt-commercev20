"""Phase-3 procurement, forecast and daily-operations API models."""
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class OperationsSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    purchase_coverage_days: int = Field(default=7, ge=1, le=90)
    purchase_safety_pct: float = Field(default=15.0, ge=0, le=100, allow_inf_nan=False)
    usage_report_period: Literal["daily", "weekly", "monthly"] = "weekly"
    price_increase_alert_pct: float = Field(default=10.0, ge=0, le=1000, allow_inf_nan=False)
    forecast_lookback_days: int = Field(default=28, ge=7, le=90)
    low_stock_days: int = Field(default=2, ge=0, le=30)
    target_revenue_per_labor_hour: float = Field(default=5000.0, gt=0, le=1e12, allow_inf_nan=False)
    shift_hours: float = Field(default=8.0, gt=0, le=24, allow_inf_nan=False)
    min_staff: int = Field(default=1, ge=0, le=100)
    max_staff: int = Field(default=20, ge=1, le=100)
    currency: Literal["DZD"] = "DZD"

    def model_post_init(self, __context):
        if self.max_staff < self.min_staff:
            raise ValueError("الحد الأعلى للموظفين يجب ألا يقل عن الحد الأدنى")


class OperationsSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purchase_coverage_days: Optional[int] = Field(default=None, ge=1, le=90)
    purchase_safety_pct: Optional[float] = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    usage_report_period: Optional[Literal["daily", "weekly", "monthly"]] = None
    price_increase_alert_pct: Optional[float] = Field(default=None, ge=0, le=1000, allow_inf_nan=False)
    forecast_lookback_days: Optional[int] = Field(default=None, ge=7, le=90)
    low_stock_days: Optional[int] = Field(default=None, ge=0, le=30)
    target_revenue_per_labor_hour: Optional[float] = Field(default=None, gt=0, le=1e12, allow_inf_nan=False)
    shift_hours: Optional[float] = Field(default=None, gt=0, le=24, allow_inf_nan=False)
    min_staff: Optional[int] = Field(default=None, ge=0, le=100)
    max_staff: Optional[int] = Field(default=None, ge=1, le=100)
    currency: Optional[Literal["DZD"]] = None


class PurchaseRecommendationGenerate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_report_id: Optional[str] = Field(default=None, max_length=120)


class PurchaseDraftCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row_ids: list[str] = Field(min_length=1, max_length=500)
    supplier_overrides: dict[str, str] = Field(default_factory=dict, max_length=500)

    @field_validator("row_ids")
    @classmethod
    def unique_rows(cls, value):
        cleaned = sorted({item.strip() for item in value if item.strip()})
        if not cleaned:
            raise ValueError("اختر مكونًا واحدًا على الأقل")
        if any(len(item) > 120 for item in cleaned):
            raise ValueError("معرف المكوّن طويل جدًا")
        return cleaned

    @field_validator("supplier_overrides")
    @classmethod
    def clean_supplier_overrides(cls, value):
        cleaned = {key.strip(): item.strip() for key, item in value.items() if key.strip() and item.strip()}
        if any(len(key) > 120 or len(item) > 120 for key, item in cleaned.items()):
            raise ValueError("معرف المورد طويل جدًا")
        return cleaned


class ForecastAdjustment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str
    weather: Literal["clear", "rain", "cold", "heat", "other"] = "clear"
    weather_impact_pct: float = Field(default=0.0, ge=-80, le=200, allow_inf_nan=False)
    event_label: str = Field(default="", max_length=200)
    event_impact_pct: float = Field(default=0.0, ge=-80, le=200, allow_inf_nan=False)

    @field_validator("date")
    @classmethod
    def valid_date(cls, value):
        from datetime import date
        try:
            parsed = date.fromisoformat(value)
        except (TypeError, ValueError):
            raise ValueError("التاريخ يجب أن يكون بصيغة YYYY-MM-DD")
        if parsed.isoformat() != value:
            raise ValueError("التاريخ يجب أن يكون بصيغة YYYY-MM-DD")
        return value


class ForecastGenerate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_date: Optional[str] = None
    days: int = Field(default=7, ge=1, le=14)
    adjustments: list[ForecastAdjustment] = Field(default_factory=list, max_length=14)

    @field_validator("start_date")
    @classmethod
    def valid_start(cls, value):
        if value is not None:
            ForecastAdjustment(date=value).date
        return value

    @field_validator("adjustments")
    @classmethod
    def unique_adjustment_dates(cls, value):
        dates = [item.date for item in value]
        if len(dates) != len(set(dates)):
            raise ValueError("لا يمكن تكرار تعديل اليوم نفسه")
        return value
