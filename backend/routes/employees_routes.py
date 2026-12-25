# p652: مسار شهري — غير مفعّل لهذا المستأجر (payroll_mode=daily). للتفعيل: غيّر payroll_mode في restaurant_settings.
"""
Employee Routes - Extracted from server.py
CRUD, accounts, salary reports, attendance, advances, alerts
"""
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel
from typing import Optional
from datetime import datetime, timezone
import asyncio
import math
import re
import uuid
import secrets
import bcrypt

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError


def create_employees_routes(db, get_current_user, get_tenant_admin, require_tenant, DEFAULT_PERMISSIONS) -> dict:
    from utils.sale_sanitize import finite_or_zero as _f0

    def _sanitize_emp(doc):
        """p578-001: legacy-poisoned HR numbers (pre-p521 NaN salaries) blinded
        every HR read surface via strict-JSON 500s. Sanitize on read; the
        write paths keep their walls."""
        if not doc:
            return doc
        for k in ("salary", "commission_rate", "max_discount_percent",
                  "max_debt_amount", "total_advances", "total_commission"):
            if k in doc:
                doc[k] = _f0(doc[k])
        return doc

    from utils.permissions import create_permission_checker
    require_permission = create_permission_checker(db, get_current_user)
    router = APIRouter(prefix="/employees", tags=["employees"])

    class EmployeeAccountCreate(BaseModel):
        email: str
        password: str
        role: str = "seller"

    async def _create_account_for_employee(emp: dict, email: str, password: str,
                                           role: str, tenant_id) -> dict:
        """B1/p530: shared account provisioning for employees.

        Validates role + password + email availability (tenant-local and
        platform-wide), reserves the global identity atomically, inserts the
        user and claims the employee. Fully rolls back on any failure.
        """
        from config.database import main_db
        from utils.auth import email_ci
        from utils.identity import assert_email_globally_free, reserve_identity, remove_identity
        email_lower = (email or "").strip().lower()
        # p521-003: platform roles must never be handed to a tenant employee
        # account; unknown roles get zero permissions, so reject anything
        # outside the known tenant role catalogue.
        _forbidden = {"super_admin", "saas_admin", "superadmin", "tenant_admin", "owner"}
        role = (role or "seller").strip().lower()
        if role in _forbidden or role not in DEFAULT_PERMISSIONS:
            raise HTTPException(status_code=400, detail="الدور غير مسموح لحسابات الموظفين")
        if len(password or "") < 4:
            raise HTTPException(status_code=400, detail="كلمة المرور يجب أن تكون 4 أحرف على الأقل")
        if await db.users.find_one({"email": email_ci(email)}):
            raise HTTPException(status_code=400, detail="Email already registered")
        # Email must also be globally unique across the platform (owners,
        # agents, other tenants' staff)
        await assert_email_globally_free(email_lower)
        if (await main_db.tenant_user_directory.find_one({"email": email_lower})
                or await main_db.saas_tenants.find_one({"email": email_ci(email)})
                or await main_db.users.find_one({"email": email_ci(email)})
                or await main_db.saas_agents.find_one({"email": email_ci(email)})):
            raise HTTPException(status_code=400, detail="البريد الإلكتروني مستخدم مسبقاً في المنصة")
        if emp.get("user_id"):
            raise HTTPException(status_code=400, detail="Employee already has an account")
        user_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        hashed = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
        user_doc = {"id": user_id, "email": email_lower, "password": hashed,
                    "hashed_password": hashed,  # p560: both fields, one truth
                    "name": emp["name"], "role": role, "employee_id": emp["id"],
                    "permissions": DEFAULT_PERMISSIONS.get(role, {}), "created_at": now}
        # p521-004: the registry entry is the global login route for this
        # email — claim it ATOMICALLY before inserting so a concurrent create
        # with the same email loses with 400 instead of orphaning users.
        if tenant_id:
            await reserve_identity(email_lower, "employee", user_id,
                                   tenant_id=tenant_id, name=emp["name"])
        try:
            await db.users.insert_one(user_doc)
            # Atomic employee claim: a second concurrent request for the SAME
            # employee loses here and its user/identity are rolled back.
            claimed = await db.employees.find_one_and_update(
                {"id": emp["id"],
                 "$or": [{"user_id": {"$exists": False}}, {"user_id": None}, {"user_id": ""}]},
                {"$set": {"user_id": user_id, "user_email": email_lower}})
        except Exception:
            await db.users.delete_one({"id": user_id})
            await remove_identity(user_id=user_id)
            raise
        if not claimed:
            await db.users.delete_one({"id": user_id})
            await remove_identity(user_id=user_id)
            raise HTTPException(status_code=400, detail="Employee already has an account")
        return {"user_id": user_id, "email": email_lower, "role": role}

    # ── CRUD ──
    @router.post("")
    async def create_employee(employee: dict, admin: dict = Depends(require_permission("employees.edit"))):
        from models.schemas import EmployeeCreate
        e = EmployeeCreate(**employee)
        # p521-002: reject blank names and non-finite/negative money fields —
        # they used to be stored verbatim.
        name = (e.name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="اسم الموظف مطلوب")
        if len(name) > 200:
            raise HTTPException(status_code=400, detail="اسم الموظف طويل جداً")
        # p592-001: CEILING — 1e308 passed the finite/non-negative walls,
        # then one 500-DZD sale overflowed commission to +inf: salary-report
        # 500ed and payroll/generate STORED an official payslip carrying inf
        # (500 AFTER the write — the P591-001 write-path-manufactures-poison
        # class). Percents are [0,100]; money is ceilinged at 1e12.
        _MONEY_CEILING = 1e12
        for value, label, cap in ((e.salary, "الراتب", _MONEY_CEILING),
                                  (e.commission_rate, "نسبة العمولة", 100),
                                  (e.max_discount_percent, "حد الخصم", 100),
                                  (e.max_debt_amount, "حد الدين", _MONEY_CEILING)):
            if not math.isfinite(float(value or 0)) or float(value or 0) < 0:
                raise HTTPException(status_code=400, detail=f"{label} غير صالح")
            if float(value or 0) > cap:
                raise HTTPException(status_code=400, detail=f"{label} يتجاوز الحد المسموح")
        # p611-006: hire_date accepted non-date garbage verbatim ("not-a-date"
        # stored with 200) — the P571-006 calendar-wall class.
        if e.hire_date:
            try:
                datetime.strptime(e.hire_date, "%Y-%m-%d")
            except ValueError:
                raise HTTPException(status_code=400, detail="تاريخ التعيين غير صالح (YYYY-MM-DD)")
        eid = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        from services.code_generator import generate_code
        code = await generate_code(db, "employees", "EM", 5, with_year=False)
        doc = {
            "id": eid, "code": code, "name": name, "phone": e.phone or "", "email": e.email or "",
            "position": e.position or "", "salary": e.salary,
            "hire_date": e.hire_date or now[:10], "commission_rate": e.commission_rate,
            "total_advances": 0, "total_commission": 0, "created_at": now
        }
        # B1/p530: an employee created WITH an email gets a system-user account
        # automatically — the owner's #1 expectation ("عند إضافة موظف يجب أن
        # يُضاف تلقائياً في مستخدمي النظام"). The generated password is
        # returned exactly once in this response; it is never stored readable.
        account_info = None
        email_lower = (e.email or "").strip().lower()
        if email_lower and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email_lower):
            raise HTTPException(status_code=400, detail="البريد الإلكتروني غير صالح")
        await db.employees.insert_one(doc)
        if email_lower:
            temp_password = secrets.token_urlsafe(9)
            try:
                account_info = await _create_account_for_employee(
                    doc, email_lower, temp_password,
                    e.account_role or "seller", admin.get("tenant_id"))
                account_info["password"] = temp_password
                doc["user_id"] = account_info["user_id"]
                doc["user_email"] = email_lower
            except Exception:
                # invariant: no employee-with-email without its account
                await db.employees.delete_one({"id": eid})
                raise
        doc.pop("_id", None)
        doc["account"] = account_info
        return doc

    @router.get("")
    async def get_employees(admin: dict = Depends(require_permission("employees.edit"))):
        # p645-001: cap 1000 -> 5000 (the P644-007 doctrine) — 1006 sound
        # employees were measured silently served as 1000.
        return [_sanitize_emp(e) for e in await db.employees.find({}, {"_id": 0}).to_list(5000)]

    @router.get("/paginated")
    async def get_employees_paginated(
        page: int = 1, page_size: int = 20,
        admin: dict = Depends(require_permission("employees.edit"))
    ):
        from utils.pagination import paginate
        result = await paginate(db.employees, {}, page, page_size)
        for e in (result.get("items") or []):  # p578-001
            _sanitize_emp(e)
        return result

    @router.get("/salary-report")
    async def get_salary_report(month: Optional[str] = None, user: dict = Depends(require_permission("employees.view"))):
        if not month:
            month = datetime.now(timezone.utc).strftime("%Y-%m")
        # p571-006: a malformed month crashed with a bare 500 (split/int).
        if not re.match(r"^\d{4}-\d{2}$", month):
            raise HTTPException(status_code=400, detail="صيغة الشهر غير صالحة (YYYY-MM)")
        year, month_num = map(int, month.split("-"))
        if not 1 <= month_num <= 12:
            raise HTTPException(status_code=400, detail="صيغة الشهر غير صالحة (YYYY-MM)")
        # p592-003: edge years 0000/9999 passed the regex walls then crashed
        # datetime() with a bare ValueError (500) — wall them to a 400.
        try:
            start_date = datetime(year, month_num, 1, tzinfo=timezone.utc)
            end_date = datetime(year + 1, 1, 1, tzinfo=timezone.utc) if month_num == 12 else datetime(year, month_num + 1, 1, tzinfo=timezone.utc)
        except ValueError:
            raise HTTPException(status_code=400, detail="صيغة الشهر غير صالحة (YYYY-MM)")
        # p645-001: cap 100 -> 5000 — employee 101+ used to vanish from
        # the salary report silently (measured: 105 stored, 100 served).
        employees = await db.employees.find({}, {"_id": 0}).to_list(5000)
        report = []
        skipped_malformed = 0
        for emp in employees:
            # p645-002: one id-less legacy doc KeyError'd emp["id"] and
            # blinded the WHOLE report with a 500 (the P637-004 class on the
            # core HR surface). Skip-counted, never fatal.
            if not emp.get("id"):
                skipped_malformed += 1
                continue
            # p521-007: read the WRITE-side collections that record_attendance /
            # create_advance actually populate — the legacy employee_attendance /
            # employee_advances collections stay empty, so the report used to
            # show 0 days / 0 advances and an overstated net salary.
            advances = await db.advances.find({"employee_id": emp["id"], "created_at": {"$gte": start_date.isoformat(), "$lt": end_date.isoformat()}}, {"_id": 0}).to_list(100)
            total_advances = sum(_f0(a.get("amount", 0)) for a in advances)  # p578-001
            attendance = await db.attendance.find({"employee_id": emp["id"], "date": {"$gte": start_date.isoformat()[:10], "$lt": end_date.isoformat()[:10]}}, {"_id": 0}).to_list(31)
            present_days = len([a for a in attendance if a.get("status") == "present"])
            absent_days = len([a for a in attendance if a.get("status") == "absent"])
            # p573-002: match BOTH the linked account email and the display
            # name — POS writes created_by=user NAME, so with user_email set
            # the old `or` chain matched ONLY the email and silently zeroed
            # every register sale (proven: 600 of an emailed RETURNED sale
            # instead of 1400 of real ones) — and exclude returned sales (a
            # return is not commissionable revenue in any report).
            _creators = [x for x in (emp.get("user_email"), emp.get("name")) if x]
            sales = await db.sales.find({"created_by": {"$in": _creators},
                                         "status": {"$ne": "returned"},
                                         "created_at": {"$gte": start_date.isoformat(), "$lt": end_date.isoformat()}}, {"_id": 0}).to_list(1000)
            # p592-001: read-side clamp for LEGACY pre-ceiling values — a
            # finite-but-absurd stored rate (1e308) still overflows the
            # commission to +inf (500). Values beyond the write ceiling are
            # poison by definition: clamp on read (P591-004 fallback doctrine).
            total_sales = sum(min(_f0(s.get("total", 0)), 1e12) for s in sales)
            _rate = min(_f0(emp.get("commission_rate", 0)), 100)
            _base = min(_f0(emp.get("salary", 0)), 1e12)
            commission = total_sales * (_rate / 100)
            if not math.isfinite(commission):  # last-resort guard
                commission = 0.0
            _net = _base + commission - total_advances
            if not math.isfinite(_net):
                _net = 0.0
            report.append({
                "employee_id": emp["id"], "employee_name": emp.get("name", ""),  # p645-002
                "position": emp.get("position", ""),
                "base_salary": _base, "commission_rate": _rate,
                "total_sales": total_sales, "commission": round(commission, 2), "advances": total_advances,
                "net_salary": round(_net, 2),
                "attendance_days": present_days, "absence_days": absent_days, "total_working_days": present_days + absent_days
            })
        return report

    @router.get("/alerts/active")
    async def get_active_alerts(admin: dict = Depends(require_permission("employees.edit"))):
        alerts = []
        employees = await db.employees.find({"$or": [{"max_discount_percent": {"$gt": 0}}, {"max_debt_amount": {"$gt": 0}}]}, {"_id": 0}).to_list(5000)  # p645-001
        today = datetime.now(timezone.utc).date()
        month_start = datetime(today.year, today.month, 1, tzinfo=timezone.utc)
        for emp in employees:
            emp_id, emp_name = emp.get("id"), emp.get("name")
            alert_settings = await db.employee_alerts.find_one({"employee_id": emp_id})
            if not alert_settings:
                alert_settings = {"discount_threshold_percent": 80, "debt_threshold_percent": 80, "enable_discount_alert": True, "enable_debt_alert": True}
            # p625-010: write walls protect NEW settings only. A legacy
            # threshold stored as TEXT/NaN raised TypeError or collapsed the
            # comparison and blinded the active-alerts surface.
            def _pct(value, default=80):
                try:
                    v = float(value)
                except (TypeError, ValueError):
                    return default
                return v if math.isfinite(v) and 0 <= v <= 100 else default
            def _flag(value, default=True):
                return value if isinstance(value, bool) else default
            discount_threshold = _pct(alert_settings.get("discount_threshold_percent", 80))
            debt_threshold = _pct(alert_settings.get("debt_threshold_percent", 80))
            discount_enabled = _flag(alert_settings.get("enable_discount_alert", True))
            debt_enabled = _flag(alert_settings.get("enable_debt_alert", True))
            if emp.get("max_discount_percent", 0) > 0 and discount_enabled:
                sales = await db.sales.find({"employee_id": emp_id, "created_at": {"$gte": month_start.isoformat()}}).to_list(1000)
                # p585-002: raw sums crashed on string-typed legacy rows (500)
                # and NaN collapsed `pct >= threshold` False — a REAL breach
                # was silently suppressed (the P579-002 comparison-collapse
                # class). Sanitize every operand (P578-001 doctrine).
                total_disc = sum(_f0(s.get("discount", 0)) for s in sales)
                total_s = sum(_f0(s.get("subtotal", 0)) for s in sales)
                if total_s > 0:
                    pct = (total_disc / total_s) * 100
                    mx = _f0(emp.get("max_discount_percent", 0))
                    if pct >= (mx * discount_threshold / 100):
                        alerts.append({"type": "discount_limit", "severity": "high" if pct >= mx else "warning", "employee_id": emp_id, "employee_name": emp_name, "current_value": round(pct, 2), "max_value": mx})
            if emp.get("max_debt_amount", 0) > 0 and debt_enabled:
                debts = await db.debts.find({"created_by": emp_id, "paid": False}).to_list(1000)
                total_debt = sum(_f0(d.get("remaining_amount", 0)) for d in debts)  # p585-002
                mx = _f0(emp.get("max_debt_amount", 0))
                if total_debt >= (mx * debt_threshold / 100):
                    alerts.append({"type": "debt_limit", "severity": "high" if total_debt >= mx else "warning", "employee_id": emp_id, "employee_name": emp_name, "current_value": total_debt, "max_value": mx})
        return alerts

    @router.get("/{employee_id}")
    async def get_employee(employee_id: str, admin: dict = Depends(require_permission("employees.edit"))):
        emp = await db.employees.find_one({"id": employee_id}, {"_id": 0})
        if not emp:
            raise HTTPException(status_code=404, detail="Employee not found")
        return _sanitize_emp(emp)  # p578-001

    # p571-001: fields the HR UI may legitimately update. Everything else —
    # total_advances/total_commission (financial counters), user_id/user_email
    # (account link), code, id, created_at — is system-owned and unwritable.
    _EMP_UPDATABLE = {"name", "phone", "email", "position", "salary",
                      "hire_date", "commission_rate", "max_discount_percent",
                      "max_debt_amount"}

    @router.put("/{employee_id}")
    async def update_employee(employee_id: str, updates: dict, admin: dict = Depends(require_permission("employees.edit"))):
        emp = await db.employees.find_one({"id": employee_id})
        if not emp:
            raise HTTPException(status_code=404, detail="Employee not found")
        # p571-001: the raw-dict PUT bypassed every POST wall (p521-002) and
        # exposed system fields: total_advances injection, user_id re-pointing,
        # code overwrite, and NaN/blank/negative values committed BEFORE the
        # response 500'd on strict JSON. Whitelist + POST-parity validation.
        update_data = {k: v for k, v in updates.items()
                       if v is not None and k in _EMP_UPDATABLE}
        if "name" in update_data:
            nm = (update_data["name"] or "").strip() if isinstance(update_data["name"], str) else ""
            if not nm or len(nm) > 200:
                raise HTTPException(status_code=400, detail="اسم الموظف غير صالح")
            update_data["name"] = nm
        if "email" in update_data:
            em = (update_data["email"] or "").strip().lower() if isinstance(update_data["email"], str) else ""
            if em and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", em):
                raise HTTPException(status_code=400, detail="البريد الإلكتروني غير صالح")
            update_data["email"] = em
        # p611-006: PUT parity with the POST caps (the P571-001 doctrine) —
        # the raw-dict update must not bypass the length/calendar walls.
        for key, cap in (("phone", 50), ("position", 100), ("email", 200)):
            if key in update_data and len(str(update_data[key] or "")) > cap:
                raise HTTPException(status_code=400, detail=f"حقل {key} يتجاوز الحد المسموح")
        if "hire_date" in update_data:
            hd = update_data["hire_date"]
            if hd:
                try:
                    datetime.strptime(str(hd), "%Y-%m-%d")
                except ValueError:
                    raise HTTPException(status_code=400, detail="تاريخ التعيين غير صالح (YYYY-MM-DD)")
        # p592-001: same ceilings on the PUT path — the raw-dict update must
        # not bypass the POST walls (the P571-001 parity doctrine).
        _PUT_CAPS = {"salary": 1e12, "commission_rate": 100,
                     "max_discount_percent": 100, "max_debt_amount": 1e12}
        for key, label in (("salary", "الراتب"), ("commission_rate", "نسبة العمولة"),
                           ("max_discount_percent", "حد الخصم"),
                           ("max_debt_amount", "حد الدين")):
            if key in update_data:
                try:
                    val = float(update_data[key])
                except (TypeError, ValueError):
                    raise HTTPException(status_code=400, detail=f"{label} غير صالح")
                if not math.isfinite(val) or val < 0:
                    raise HTTPException(status_code=400, detail=f"{label} غير صالح")
                if val > _PUT_CAPS[key]:
                    raise HTTPException(status_code=400, detail=f"{label} يتجاوز الحد المسموح")
                update_data[key] = val
        if update_data:
            await db.employees.update_one({"id": employee_id}, {"$set": update_data})
        updated = await db.employees.find_one({"id": employee_id}, {"_id": 0})
        return updated

    @router.delete("/{employee_id}")
    async def delete_employee(employee_id: str, admin: dict = Depends(require_permission("employees.edit"))):
        # p550: deleting the employee must revoke the linked login FIRST.
        # The old flow removed only the HR row and left users/identity_registry
        # alive — the deleted employee kept logging in with full access.
        emp = await db.employees.find_one({"id": employee_id}, {"_id": 0})
        if not emp:
            raise HTTPException(status_code=404, detail="Employee not found")
        linked_user_id = emp.get("user_id")
        if linked_user_id:
            from config.database import main_db
            from utils.identity import remove_identity
            # Login routing dies first (identity + directory), then the credential
            # row; only then may the HR row disappear. Aborting keeps the employee
            # recoverable instead of leaving an orphan ACTIVE login.
            await remove_identity(user_id=linked_user_id)
            await main_db.tenant_user_directory.delete_one({"user_id": linked_user_id})
            await db.users.delete_one({"id": linked_user_id})
            await db.employees.update_one(
                {"id": employee_id}, {"$unset": {"user_id": "", "user_email": ""}})
        result = await db.employees.delete_one({"id": employee_id})
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="Employee not found")
        return {"success": True, "deleted_account": bool(linked_user_id)}

    # ── Account Management ──
    @router.post("/{employee_id}/create-account")
    async def create_employee_account(employee_id: str, account: EmployeeAccountCreate, admin: dict = Depends(require_permission("employees.edit"))):
        # B1/p530: manual fallback (employee created without email, or account
        # deleted) — same provisioning path as the automatic one.
        emp = await db.employees.find_one({"id": employee_id}, {"_id": 0})
        if not emp:
            raise HTTPException(status_code=404, detail="Employee not found")
        res = await _create_account_for_employee(emp, account.email, account.password,
                                                 account.role, admin.get("tenant_id"))
        return {"success": True, **res}

    @router.delete("/{employee_id}/delete-account")
    async def delete_employee_account(employee_id: str, admin: dict = Depends(require_permission("employees.edit"))):
        emp = await db.employees.find_one({"id": employee_id}, {"_id": 0})
        if not emp:
            raise HTTPException(status_code=404, detail="Employee not found")
        if not emp.get("user_id"):
            raise HTTPException(status_code=400, detail="Employee has no linked account")
        from config.database import main_db
        await db.users.delete_one({"id": emp["user_id"]})
        from utils.identity import remove_identity
        await remove_identity(user_id=emp["user_id"])
        await main_db.tenant_user_directory.delete_one({"user_id": emp["user_id"]})
        await db.employees.update_one({"id": employee_id}, {"$unset": {"user_id": "", "user_email": ""}})
        return {"success": True}

    # ── Attendance ──
    _attendance_idx = set()

    async def _ensure_attendance_index():
        """p521: one attendance row per employee+day. Lazy per-tenant unique
        index; on DBs whose legacy duplicates block it, the upsert path still
        prevents new duplicates for sequential writes."""
        name = getattr(db, "name", None)
        if not name or name in _attendance_idx:
            return
        try:
            await db.attendance.create_index(
                [("employee_id", 1), ("date", 1)],
                unique=True, name="p521_attendance_day")
            # p625-009: mark ONLY after success. Legacy duplicates used to
            # poison the latch forever — deleting them later never rebuilt the
            # index, and concurrent posts duplicated the same employee+day.
            _attendance_idx.add(name)
        except Exception:
            pass

    @router.post("/attendance")
    async def record_attendance(attendance: dict, admin: dict = Depends(require_permission("employees.edit"))):
        from models.schemas import AttendanceCreate
        a = AttendanceCreate(**attendance)
        # p521-005: strict day format + one row per employee+day. Re-recording
        # the same day updates the existing row (idempotent), so double-clicks
        # and concurrent posts can no longer inflate attendance counts.
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", a.date or ""):
            raise HTTPException(status_code=400, detail="صيغة التاريخ غير صالحة (YYYY-MM-DD)")
        # p571-006: the regex alone accepted impossible calendar dates
        # (2026-13-45) and stored them.
        try:
            datetime.strptime(a.date, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="تاريخ غير موجود في التقويم")
        emp = await db.employees.find_one({"id": a.employee_id}, {"_id": 0, "name": 1})
        if not emp:
            raise HTTPException(status_code=404, detail="Employee not found")
        await _ensure_attendance_index()
        filt = {"employee_id": a.employee_id, "date": a.date}
        update = {"$set": {"employee_name": emp["name"], "status": a.status,
                           "notes": a.notes or ""},
                  "$setOnInsert": {"id": str(uuid.uuid4())}}
        try:
            doc = await db.attendance.find_one_and_update(
                filt, update, upsert=True, return_document=ReturnDocument.AFTER)
        except DuplicateKeyError:
            doc = await db.attendance.find_one_and_update(
                filt, update, upsert=True, return_document=ReturnDocument.AFTER)
        doc.pop("_id", None)
        return doc

    @router.get("/{employee_id}/attendance")
    async def get_attendance(employee_id: str, month: Optional[str] = None, admin: dict = Depends(require_permission("employees.edit"))):
        # p578-003: ghost employees got a phantom 200, and the raw month was
        # interpolated into $regex — month="[" is a MongoServerError (500).
        if not await db.employees.find_one({"id": employee_id}, {"_id": 0, "id": 1}):
            raise HTTPException(status_code=404, detail="Employee not found")
        query = {"employee_id": employee_id}
        if month:
            query["date"] = {"$regex": "^" + re.escape(month)}
        return await db.attendance.find(query, {"_id": 0}).sort("date", -1).to_list(100)

    # ── Advances ──
    @router.post("/advances")
    async def create_advance(advance: dict, admin: dict = Depends(require_permission("employees.edit"))):
        from models.schemas import AdvanceCreate
        a = AdvanceCreate(**advance)
        emp = await db.employees.find_one({"id": a.employee_id}, {"_id": 0, "name": 1})
        if not emp:
            raise HTTPException(status_code=404, detail="Employee not found")
        # p521-006: zero/negative/non-finite advances used to be stored and to
        # shrink employee.total_advances — money fields must be positive.
        amount = float(a.amount or 0)
        if not math.isfinite(amount) or amount <= 0:
            raise HTTPException(status_code=400, detail="مبلغ السلفة يجب أن يكون أكبر من صفر")
        # p592-007: ceiling — two 1e308 advances overflowed the total_advances
        # mirror to BSON +inf (stored with 200s) and generation then voided
        # the advances (finite_or_zero(inf)=0) while marking them settled.
        if amount > 1e12:
            raise HTTPException(status_code=400, detail="مبلغ السلفة يتجاوز الحد المسموح")
        amount = round(amount, 2)
        now = datetime.now(timezone.utc).isoformat()
        doc = {"id": str(uuid.uuid4()), "employee_id": a.employee_id, "employee_name": emp["name"], "amount": amount, "notes": a.notes or "", "created_at": now}
        # p625-008: advance row + employee mirror are ONE money unit. The old
        # insert-then-increment left an orphan advance when the mirror update
        # failed (probe-measured). Commit both or neither.
        from config.database import client as _client
        from pymongo.errors import PyMongoError as _PME
        for _attempt in range(5):
            try:
                async with await _client.start_session() as _tx:
                    async with _tx.start_transaction():
                        await db.advances.insert_one(doc, session=_tx)
                        await db.employees.update_one(
                            {"id": a.employee_id}, {"$inc": {"total_advances": amount}}, session=_tx)
                break
            except _PME as _exc:
                if _attempt == 4 or not _exc.has_error_label("TransientTransactionError"):
                    raise
                await asyncio.sleep(0.15 * (_attempt + 1))
        doc.pop("_id", None)
        return doc

    @router.get("/{employee_id}/advances")
    async def get_advances(employee_id: str, admin: dict = Depends(require_permission("employees.edit"))):
        return await db.advances.find({"employee_id": employee_id}, {"_id": 0}).sort("created_at", -1).to_list(100)

    # ── Alert Settings ──
    @router.get("/{employee_id}/alert-settings")
    async def get_alert_settings(employee_id: str, user: dict = Depends(require_permission("employees.view"))):
        # p571-002: ghost employees used to receive synthetic defaults (200).
        if not await db.employees.find_one({"id": employee_id}, {"_id": 0, "id": 1}):
            raise HTTPException(status_code=404, detail="Employee not found")
        settings = await db.employee_alerts.find_one({"employee_id": employee_id}, {"_id": 0})
        return settings or {"employee_id": employee_id, "enable_discount_alert": True, "enable_debt_alert": True, "discount_threshold_percent": 80, "debt_threshold_percent": 80}

    @router.put("/{employee_id}/alert-settings")
    async def update_alert_settings(employee_id: str, settings: dict, admin: dict = Depends(require_permission("employees.edit"))):
        # p571-002: the raw upsert created docs for GHOST employees (including
        # ids from other tenants) and stored NaN/>100 thresholds and
        # non-boolean flags. Verify the employee, whitelist the four keys,
        # wall the values.
        if not await db.employees.find_one({"id": employee_id}, {"_id": 0, "id": 1}):
            raise HTTPException(status_code=404, detail="Employee not found")
        clean = {}
        for key in ("enable_discount_alert", "enable_debt_alert"):
            if key in settings:
                if not isinstance(settings[key], bool):
                    raise HTTPException(status_code=400, detail="قيمة التفعيل غير صالحة")
                clean[key] = settings[key]
        for key in ("discount_threshold_percent", "debt_threshold_percent"):
            if key in settings:
                try:
                    val = float(settings[key])
                except (TypeError, ValueError):
                    raise HTTPException(status_code=400, detail="العتبة غير صالحة")
                if not math.isfinite(val) or not 0 <= val <= 100:
                    raise HTTPException(status_code=400, detail="العتبة يجب أن تكون بين 0 و100")
                clean[key] = val
        clean["updated_at"] = datetime.now(timezone.utc).isoformat()
        await db.employee_alerts.update_one({"employee_id": employee_id}, {"$set": clean}, upsert=True)
        return {"success": True}

    return router
