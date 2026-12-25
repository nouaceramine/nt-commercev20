
## Phase B promotion (2026-12-25, commit pending) — ported from staging
- **F1 (p654)**: central stock_movements ledger — hooks in purchases (_apply_purchase_stock), sales_service (claim/recipe/delete/return), production (waste + staff-meal). New GET /api/stock-movements (filters: product_id/source/days/limit + totals). services/stock_ledger.py + routes/stock_movements_routes.py (new).
- **F2 (p655)**: periodic inventory counts — POST/GET /api/inventory-counts, PUT lines (partial), POST close: atomic open→closing claim, variance vs live qty, $inc + ledger adjust movement + JE (deficit Dr610/Cr380, surplus Dr380/Cr759, already_posted guard). routes/inventory_counts_routes.py (new).
- **F5 (p656)**: recurring expense accrual — services/expense_accrual.py (monthly same-day/weekly/quarterly/yearly, idempotent per accrued_from+period, USD templates skipped, per-template tx with cashbox+transaction+outbox). POST /api/expenses/accrue-due (expenses.edit) + lazy flag settings.general.auto_accrue_expenses (default OFF).
- Tests: tests/test_prod_b_f1.py (7), test_prod_b_f2.py (10), test_prod_b_f5.py (13) — 63/63 with Phase A prod tests.
