# -*- coding: utf-8 -*-
"""p652/F8: وضع الرواتب للمطعم — يومي (افتراضي) أو شهري.

- daily:   تقارير الأجور تقرأ workers / worker_attendance (أجر يومي × حضور).
- monthly: تقارير الأجور تقرأ employees / payrolls (راتب شهري ÷ أيام الشهر).

للتفعيل الشهري: PUT /restaurant/settings/orders {"payroll_mode": "monthly"}
(يُخزَّن في restaurant_settings.order_settings).
"""
import math


def payroll_mode(settings_doc):
    """يرجع "daily" إلا إذا طُلب "monthly" صراحة — الافتراضي يحفظ السلوك القديم."""
    return "monthly" if (settings_doc or {}).get("payroll_mode") == "monthly" else "daily"


def monthly_daily_wages(employees, days_in_month, days_count=1):
    """حصة الأجر اليومية في الوضع الشهري: الراتب ÷ أيام الشهر.

    employees: [{id, name, salary}] — الموظفون الفعّالون.
    يرجع (rows, total) حيث rows=[{employee_id, name, daily_wage, days, amount}].
    """
    rows, total = [], 0.0
    dim = max(1, int(days_in_month or 30))
    dc = max(1, int(days_count or 1))
    for e in employees or []:
        sal = e.get("salary") or 0
        if (not isinstance(sal, (int, float)) or isinstance(sal, bool)
                or not math.isfinite(float(sal)) or float(sal) <= 0):
            continue
        share = round(float(sal) / dim, 2)
        amount = round(share * dc, 2)
        rows.append({"employee_id": e.get("id"), "name": e.get("name") or "",
                     "daily_wage": share, "days": dc, "amount": amount})
        total += amount
    return rows, round(total, 2)
