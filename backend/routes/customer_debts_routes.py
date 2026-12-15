"""
Customer Debts Routes - Extracted from server.py
Debt tracking, payments (oldest-first), summary, Excel export
"""
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, Field
from datetime import datetime, timezone
import uuid

from utils.sale_sanitize import sanitize_sale_numbers  # P577


from services.balances import customer_debt_aggregates, adjust_customer_mirror, adjust_supplier_mirror, allocate_customer_payment, allocate_supplier_payment


def create_customer_debts_routes(db, get_current_user, get_tenant_admin, require_tenant, CURRENCY="دج") -> dict:
    from utils.permissions import create_permission_checker
    # p494c: the debt book (summary/export) is the same data as GET /debts —
    # it must sit behind the same debts.view permission, not bare require_tenant
    _require_debts_view = create_permission_checker(db, get_current_user)("debts.view")
    # P632-003/004: the two settlement endpoints move REAL money in/out of
    # cash boxes — they must enforce the SAME debts.collect permission their
    # twin (/debts/{id}/pay, virtual and manual) already requires. Bare
    # require_tenant let a customers.view-only user collect cash and a
    # suppliers.view-only user pay a supplier (both probe-measured: 200, box
    # moved) — the p492 parity doctrine (P631-007 precedent).
    _require_debts_collect = create_permission_checker(db, get_current_user)("debts.collect")
    router = APIRouter(tags=["customer-debts"])

    class CustomerDebtPayment(BaseModel):
        # P569-002: bare float accepted NaN/Inf — min(nan, x)=nan poisoned
        # sales.remaining, the mirror and the cash box (all COMMITTED, the
        # strict-JSON response 500'd afterwards); Inf settled the whole debt
        # for free and still poisoned the box (actual = inf - inf = nan).
        amount: float = Field(gt=0, allow_inf_nan=False)
        payment_method: str = "cash"
        notes: str = ""

    class SupplierDebtPayment(BaseModel):
        supplier_id: str
        # P569-004: the p493 guards (`float(x or 0) <= 0`, `> outstanding`)
        # are all False for NaN — a NaN payment allocated nan into
        # purchases.remaining, the supplier mirror and the cash box.
        amount: float = Field(gt=0, allow_inf_nan=False)
        payment_method: str = "cash"

    @router.get("/customers/{customer_id}/debt")
    async def get_customer_debt(customer_id: str, user: dict = Depends(require_tenant)):
        customer = await db.customers.find_one({"id": customer_id}, {"_id": 0})
        if not customer:
            raise HTTPException(status_code=404, detail="Customer not found")
        # P609-003/P609-006: align with the summary's P594-004 semantics —
        # the old debt_amount-only $gt query hid LEGACY remaining-only rows
        # (the view said "no debt" while /debts/summary counted 800) and never
        # surfaced TEXT rows ($gt never matches strings); and a RETURNED sale
        # stayed listed — its effects were already reversed, so collecting it
        # was P609-006's phantom collection. Per-row debt = max of the finite
        # readings of both fields (poison -> 0, surface alive).
        from utils.sale_sanitize import finite_or_zero as _fz
        sales = await db.sales.find(
            {"customer_id": customer_id, "status": {"$ne": "returned"},
             "$or": [{"remaining": {"$gt": 0}}, {"debt_amount": {"$gt": 0}},
                     {"remaining": {"$type": "string"}}, {"debt_amount": {"$type": "string"}}]},
            {"_id": 0}).sort("created_at", -1).to_list(100)
        sales = [sanitize_sale_numbers(s) for s in sales]  # P577
        payments = await db.debt_payments.find({"customer_id": customer_id}, {"_id": 0}).sort("created_at", -1).to_list(100)
        total_debt = sum(max(_fz(s.get("remaining")), _fz(s.get("debt_amount"))) for s in sales)
        return {"customer_id": customer_id, "customer_name": customer.get("name", ""), "total_debt": total_debt, "unpaid_sales": sales, "payment_history": payments}

    @router.post("/customers/{customer_id}/debt/pay")
    async def pay_customer_debt(customer_id: str, payment: CustomerDebtPayment, user: dict = Depends(_require_debts_collect)):
        customer = await db.customers.find_one({"id": customer_id})
        if not customer:
            raise HTTPException(status_code=404, detail="Customer not found")
        # p195: atomic settlement — allocation + payment record + box movement + outbox event commit/abort together
        from config.database import client as _client, main_db as _main_db
        from services.outbox import outbox_write

        async def _settle_once():
            async with await _client.start_session() as _tx:
                async with _tx.start_transaction():
                    # p216: the destination must be a real cash box (owner request:
                    # choose among available boxes — no phantom boxes)
                    box = await db.cash_boxes.find_one({"id": payment.payment_method}, session=_tx)
                    if not box:
                        raise HTTPException(status_code=400, detail="صندوق غير موجود — اختر صندوقاً من الصناديق المتوفرة")
                    # p216: attach the payment to the collector's OPEN daily session
                    open_session = await db.daily_sessions.find_one({"user_id": user["id"], "status": "open"}, session=_tx)
                    session_id = open_session["id"] if open_session else None
                    # p64: allocate across open sales via `remaining` (legacy `debt_amount` synced too)
                    actual_payment, sales_updated = await allocate_customer_payment(db, customer_id, payment.amount, method=payment.payment_method, session=_tx)
                    if actual_payment <= 0:
                        raise HTTPException(status_code=400, detail="Customer has no debt")
                    remaining_payment = payment.amount - actual_payment
                    now = datetime.now(timezone.utc).isoformat()
                    payment_record = {"id": str(uuid.uuid4()), "customer_id": customer_id, "customer_name": customer.get("name", ""), "amount": actual_payment, "payment_method": payment.payment_method, "notes": payment.notes, "sales_updated": sales_updated, "session_id": session_id, "created_at": now, "created_by": user.get("name", "")}
                    await db.debt_payments.insert_one(payment_record, session=_tx)
                    await adjust_customer_mirror(db, customer_id, total_debt=-actual_payment, balance=-actual_payment, session=_tx)
                    # p64: money received must enter a cash box (personal money stays outside boxes)
                    if True:  # p68: personal box is a real ledger
                        await db.cash_boxes.update_one({"id": payment.payment_method}, {"$inc": {"balance": actual_payment}, "$set": {"updated_at": now}}, session=_tx)
                        await db.transactions.insert_one({"id": str(uuid.uuid4()), "cash_box_id": payment.payment_method, "type": "income", "amount": actual_payment, "description": f"سداد دين زبون - {customer.get('name', '')}", "reference_type": "debt_payment", "reference_id": payment_record["id"], "session_id": session_id, "created_at": now, "created_by": user.get("name", "")}, session=_tx)
                    # p195: outbox → auto journal entry (Dr box / Cr 411)
                    await outbox_write(
                        _main_db, "customer.payment_received",
                        {
                            "payment_id": payment_record["id"],
                            "customer_id": customer_id,
                            "customer_name": customer.get("name", ""),
                            "amount": actual_payment,
                            "payment_method": payment.payment_method,
                            "sales_updated": len(sales_updated),
                        },
                        tenant_id=user.get("tenant_id") or "platform",
                        source="customer_debts_routes",
                        session=_tx,
                    )
            return actual_payment, remaining_payment, sales_updated, session_id

        # P569-003: retry the unit on transient write conflicts — the same
        # proven race class as the supplier path (P543-001) and the debts
        # paths (P567-002): concurrent settlements from the 4 uvicorn
        # workers write-conflict on the shared cash-box doc and the loser
        # surfaced a bare 500 with its settlement aborted. Guards raise
        # HTTPException, which is not retried and propagates unchanged.
        import asyncio as _asyncio
        import random as _random
        from pymongo.errors import PyMongoError as _PME
        for _attempt in range(10):
            try:
                actual_payment, remaining_payment, sales_updated, session_id = await _settle_once()
                break
            except _PME as _exc:
                if _attempt == 9 or not _exc.has_error_label("TransientTransactionError"):
                    raise
                # jitter breaks the retry lockstep of concurrent losers
                await _asyncio.sleep(min(0.02 * (2 ** _attempt), 0.5)
                                     * (0.5 + _random.random()))
        return {"success": True, "payment_applied": actual_payment, "remaining_from_payment": remaining_payment, "sales_updated": sales_updated, "session_id": session_id, "session_attached": bool(session_id)}  # p216

    @router.post("/supplier-debts/pay")
    async def pay_supplier_debt(payment: SupplierDebtPayment, user: dict = Depends(_require_debts_collect)):
        # p195: atomic settlement — allocation + mirror + box movement + outbox event commit/abort together
        from config.database import client as _client, main_db as _main_db
        from services.outbox import outbox_write
        settlement_id = str(uuid.uuid4())

        async def _settle_once():
            async with await _client.start_session() as _tx:
                async with _tx.start_transaction():
                    # p493: explicit guards the customer counterpart already had —
                    # positive amount, a REAL destination cash box (p216 parity),
                    # and no overpayment beyond the outstanding debt (the surplus
                    # used to leave the box without settling anything)
                    if float(payment.amount or 0) <= 0:
                        raise HTTPException(status_code=400, detail="المبلغ يجب أن يكون أكبر من صفر")
                    box = await db.cash_boxes.find_one({"id": payment.payment_method}, {"_id": 0, "id": 1}, session=_tx)
                    if not box:
                        raise HTTPException(status_code=400, detail="صندوق غير موجود — اختر صندوقاً من الصناديق المتوفرة")
                    open_rows = await db.purchases.find(
                        {"supplier_id": payment.supplier_id, "remaining": {"$gt": 0}},
                        {"_id": 0, "remaining": 1}, session=_tx).to_list(500)
                    outstanding = round(sum(float(p.get("remaining") or 0) for p in open_rows), 2)
                    if payment.amount > outstanding + 0.01:
                        raise HTTPException(status_code=400, detail=f"المبلغ يتجاوز الدين المتبقي ({outstanding})")
                    # p64: shared FIFO allocator (same semantics as before)
                    amount_applied, updated_purchases = await allocate_supplier_payment(db, payment.supplier_id, payment.amount, method=payment.payment_method, session=_tx)
                    if amount_applied <= 0:
                        raise HTTPException(status_code=400, detail="No outstanding debt for this supplier")
                    supplier = await db.suppliers.find_one({"id": payment.supplier_id}, session=_tx)
                    if supplier:
                        # p62 fix: paying debt reduces what we OWE (balance) — lifetime purchases must not shrink
                        await adjust_supplier_mirror(db, payment.supplier_id, balance=-payment.amount, session=_tx)
                    now = datetime.now(timezone.utc).isoformat()
                    # p62: personal money lives outside business cash boxes — no box movement
                    if True:  # p68: personal box is a real ledger
                        # p64: standard transaction shape (cash_box_id) so /cash ledger shows it
                        await db.transactions.insert_one({"id": str(uuid.uuid4()), "cash_box_id": payment.payment_method, "type": "expense", "amount": payment.amount, "description": f"سداد دين مورد - {supplier['name'] if supplier else payment.supplier_id}", "reference_type": "debt_payment", "reference_id": payment.supplier_id, "settlement_id": settlement_id, "created_at": now, "created_by": user.get("name", "")}, session=_tx)
                        await db.cash_boxes.update_one({"id": payment.payment_method}, {"$inc": {"balance": -payment.amount}, "$set": {"updated_at": now}}, session=_tx)
                    # p195: outbox → auto journal entry (Dr 401 / Cr box)
                    await outbox_write(
                        _main_db, "supplier.payment_made",
                        {
                            "payment_id": settlement_id,
                            "supplier_id": payment.supplier_id,
                            "supplier_name": supplier.get("name", "") if supplier else "",
                            "amount": payment.amount,
                            "amount_applied": amount_applied,
                            "payment_method": payment.payment_method,
                            "purchases_updated": len(updated_purchases),
                        },
                        tenant_id=user.get("tenant_id") or "platform",
                        source="customer_debts_routes",
                        session=_tx,
                    )
            return amount_applied, updated_purchases

        # p543: retry on transient write conflict — same proven race class as
        # the supplier advance path (P543-001); concurrent settlements from the
        # 4 uvicorn workers must not 500. Guards raise HTTPException, which is
        # not retried and propagates unchanged.
        import asyncio as _asyncio
        from pymongo.errors import DuplicateKeyError as _DKE, PyMongoError as _PME
        for _attempt in range(5):
            try:
                amount_applied, updated_purchases = await _settle_once()
                break
            except (_DKE, _PME) as _exc:
                if _attempt == 4 or (
                    not isinstance(_exc, _DKE)
                    and not _exc.has_error_label("TransientTransactionError")
                ):
                    raise
                await _asyncio.sleep(0.02 * (2 ** _attempt))
        return {"message": "Payment recorded successfully", "amount_paid": payment.amount, "updated_purchases": updated_purchases}

    @router.get("/debts/summary")
    async def get_debts_summary(user: dict = Depends(_require_debts_view)):
        debts_by_customer = await customer_debt_aggregates(db)
        result = []
        for debt in debts_by_customer:
            customer = await db.customers.find_one({"id": debt["_id"]}, {"_id": 0, "name": 1, "phone": 1})
            if customer:
                result.append({"customer_id": debt["_id"], "customer_name": customer.get("name", "Unknown"), "customer_phone": customer.get("phone", ""), "total_debt": debt["total_debt"], "sales_count": debt["sales_count"]})
        total_outstanding = sum(d["total_debt"] for d in result)
        return {"total_outstanding": total_outstanding, "customers_with_debt": len(result), "debts": sorted(result, key=lambda x: x["total_debt"], reverse=True)}

    @router.get("/debts/export")
    async def export_debts_to_excel(user: dict = Depends(_require_debts_view)):
        from io import BytesIO
        import openpyxl
        from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
        from fastapi.responses import StreamingResponse
        debts_by_customer = await customer_debt_aggregates(db)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Customer Debts"
        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
        border = Border(left=Side(style='thin'), right=Side(style='thin'), top=Side(style='thin'), bottom=Side(style='thin'))
        headers = ["#", "اسم الزبون", "رقم الهاتف", "عدد الفواتير", f"إجمالي الدين ({CURRENCY})"]
        for col, header in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col, value=header)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal='center')
            cell.border = border
        row_num = 2
        total_debt = 0
        for idx, debt in enumerate(debts_by_customer, 1):
            customer = await db.customers.find_one({"id": debt["_id"]}, {"_id": 0})
            if not customer:
                continue
            ws.cell(row=row_num, column=1, value=idx).border = border
            ws.cell(row=row_num, column=2, value=customer.get("name", "")).border = border
            ws.cell(row=row_num, column=3, value=customer.get("phone", "")).border = border
            ws.cell(row=row_num, column=4, value=debt["sales_count"]).border = border
            cell = ws.cell(row=row_num, column=5, value=debt["total_debt"])
            cell.border = border
            cell.number_format = '#,##0.00'
            total_debt += debt["total_debt"]
            row_num += 1
        ws.cell(row=row_num, column=4, value="الإجمالي:").font = Font(bold=True)
        total_cell = ws.cell(row=row_num, column=5, value=total_debt)
        total_cell.font = Font(bold=True, color="FF0000")
        total_cell.number_format = '#,##0.00'
        ws.column_dimensions['A'].width = 5
        ws.column_dimensions['B'].width = 25
        ws.column_dimensions['C'].width = 15
        ws.column_dimensions['D'].width = 12
        ws.column_dimensions['E'].width = 18
        ws.sheet_view.rightToLeft = True
        output = BytesIO()
        wb.save(output)
        output.seek(0)
        return StreamingResponse(output, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": f"attachment; filename=debts_{datetime.now().strftime('%Y%m%d')}.xlsx"})

    return router
