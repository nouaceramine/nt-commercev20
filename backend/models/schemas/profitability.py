"""Phase-2 profitability, fixed-cost and labour validation models."""
from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class FixedCostCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    name_ar: str = Field(min_length=1, max_length=200)
    category: str = Field(default="other", min_length=1, max_length=80)
    amount: float = Field(gt=0, le=1e12, allow_inf_nan=False)
    frequency: Literal["daily", "weekly", "monthly", "yearly"]
    start_date: str
    end_date: Optional[str] = None
    notes: str = Field(default="", max_length=2000)

    @field_validator("name", "name_ar", "category", "notes")
    @classmethod
    def strip_text(cls, value):
        return value.strip()

    @field_validator("start_date", "end_date")
    @classmethod
    def valid_date(cls, value):
        if value is None:
            return value
        try:
            parsed = date.fromisoformat(value)
        except (TypeError, ValueError):
            raise ValueError("التاريخ يجب أن يكون بصيغة YYYY-MM-DD")
        if parsed.isoformat() != value:
            raise ValueError("التاريخ يجب أن يكون بصيغة YYYY-MM-DD")
        return value

    @model_validator(mode="after")
    def valid_range(self):
        if self.end_date and self.end_date < self.start_date:
            raise ValueError("تاريخ نهاية التكلفة يسبق تاريخ بدايتها")
        return self


class FixedCostUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    name_ar: Optional[str] = Field(default=None, min_length=1, max_length=200)
    category: Optional[str] = Field(default=None, min_length=1, max_length=80)
    amount: Optional[float] = Field(default=None, gt=0, le=1e12, allow_inf_nan=False)
    frequency: Optional[Literal["daily", "weekly", "monthly", "yearly"]] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    notes: Optional[str] = Field(default=None, max_length=2000)


class ProfitabilitySettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    labor_cost_mode: Literal["employee_salaries", "workers_payroll", "manual_monthly", "excluded"] = "employee_salaries"
    manual_monthly_labor_cost: float = Field(default=0.0, ge=0, le=1e12, allow_inf_nan=False)
    currency: Literal["DZD"] = "DZD"


class ProfitabilitySettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    labor_cost_mode: Optional[Literal["employee_salaries", "workers_payroll", "manual_monthly", "excluded"]] = None
    manual_monthly_labor_cost: Optional[float] = Field(default=None, ge=0, le=1e12, allow_inf_nan=False)


class ProfitabilityReportGenerate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period_type: Literal["daily", "weekly", "monthly"]
    anchor_date: Optional[str] = None

    @field_validator("anchor_date")
    @classmethod
    def validate_anchor_date(cls, value):
        if value is None:
            return value
        try:
            parsed = date.fromisoformat(value)
        except (TypeError, ValueError):
            raise ValueError("تاريخ التقرير يجب أن يكون بصيغة YYYY-MM-DD")
        if parsed.isoformat() != value:
            raise ValueError("تاريخ التقرير يجب أن يكون بصيغة YYYY-MM-DD")
        return value
