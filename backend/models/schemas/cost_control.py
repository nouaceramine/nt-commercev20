"""Cost-control settings and report requests (phase 1).

The stored reports intentionally remain dictionaries: their rows and source
references are immutable calculation evidence, while these models validate all
client-controlled writes.
"""
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class CostControlSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    gap_warning_pct: float = Field(default=3.0, ge=0, le=1000, allow_inf_nan=False)
    gap_critical_pct: float = Field(default=5.0, ge=0, le=1000, allow_inf_nan=False)
    food_cost_target_pct: float = Field(default=30.0, ge=0, le=1000, allow_inf_nan=False)
    waste_target_pct: float = Field(default=3.0, ge=0, le=1000, allow_inf_nan=False)
    daily_random_min: int = Field(default=8, ge=1, le=500)
    daily_random_max: int = Field(default=12, ge=1, le=500)
    tracked_product_ids: list[str] = Field(default_factory=list, max_length=5000)
    tracked_family_ids: list[str] = Field(default_factory=list, max_length=500)
    timezone: str = Field(default="Africa/Algiers", min_length=1, max_length=80)
    week_start: Literal["monday"] = "monday"

    @model_validator(mode="after")
    def validate_limits(self):
        if self.gap_critical_pct < self.gap_warning_pct:
            raise ValueError("حد الفجوة الحرج يجب ألا يقل عن حد التنبيه")
        if self.daily_random_max < self.daily_random_min:
            raise ValueError("الحد الأعلى للجرد العشوائي يجب ألا يقل عن الحد الأدنى")
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            ZoneInfo(self.timezone)
        except ZoneInfoNotFoundError:
            raise ValueError("المنطقة الزمنية غير معروفة")
        self.tracked_product_ids = sorted({v.strip() for v in self.tracked_product_ids if v.strip()})
        self.tracked_family_ids = sorted({v.strip() for v in self.tracked_family_ids if v.strip()})
        return self


class CostControlSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gap_warning_pct: Optional[float] = Field(default=None, ge=0, le=1000, allow_inf_nan=False)
    gap_critical_pct: Optional[float] = Field(default=None, ge=0, le=1000, allow_inf_nan=False)
    food_cost_target_pct: Optional[float] = Field(default=None, ge=0, le=1000, allow_inf_nan=False)
    waste_target_pct: Optional[float] = Field(default=None, ge=0, le=1000, allow_inf_nan=False)
    daily_random_min: Optional[int] = Field(default=None, ge=1, le=500)
    daily_random_max: Optional[int] = Field(default=None, ge=1, le=500)
    tracked_product_ids: Optional[list[str]] = Field(default=None, max_length=5000)
    tracked_family_ids: Optional[list[str]] = Field(default=None, max_length=500)
    timezone: Optional[str] = Field(default=None, min_length=1, max_length=80)
    week_start: Optional[Literal["monday"]] = None


class UsageReportGenerate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period_type: Literal["daily", "weekly", "monthly"]
    anchor_date: Optional[str] = None

    @field_validator("anchor_date")
    @classmethod
    def validate_anchor_date(cls, value):
        if value is None:
            return value
        from datetime import date
        try:
            parsed = date.fromisoformat(value)
        except (TypeError, ValueError):
            raise ValueError("تاريخ التقرير يجب أن يكون بصيغة YYYY-MM-DD")
        if parsed.isoformat() != value:
            raise ValueError("تاريخ التقرير يجب أن يكون بصيغة YYYY-MM-DD")
        return value


GapReason = Literal[
    "unclassified", "waste", "theft", "portioning", "count_error",
    "unrecorded_purchase", "supplier_measurement", "other",
]


class GapClassificationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gap_reason: GapReason
    reason_note: str = Field(default="", max_length=2000)

    @field_validator("reason_note")
    @classmethod
    def strip_note(cls, value):
        return value.strip()
