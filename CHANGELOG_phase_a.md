
## Phase B promotion (2026-12-25, commit pending) — ported from staging
- **F1 (p654)**: central stock_movements ledger — hooks in purchases (_apply_purchase_stock), sales_service (claim/recipe/delete/return), production (waste + staff-meal). New GET /api/stock-movements (filters: product_id/source/days/limit + totals). services/stock_ledger.py + routes/stock_movements_routes.py (new).
- **F2 (p655)**: periodic inventory counts — POST/GET /api/inventory-counts, PUT lines (partial), POST close: atomic open→closing claim, variance vs live qty, $inc + ledger adjust movement + JE (deficit Dr610/Cr380, surplus Dr380/Cr759, already_posted guard). routes/inventory_counts_routes.py (new).
- **F5 (p656)**: recurring expense accrual — services/expense_accrual.py (monthly same-day/weekly/quarterly/yearly, idempotent per accrued_from+period, USD templates skipped, per-template tx with cashbox+transaction+outbox). POST /api/expenses/accrue-due (expenses.edit) + lazy flag settings.general.auto_accrue_expenses (default OFF).
- Tests: tests/test_prod_b_f1.py (7), test_prod_b_f2.py (10), test_prod_b_f5.py (13) — 63/63 with Phase A prod tests.

## Phase C promotion (2026-12-25) — ported from staging
- **F9 (p657)+F15 (p662)**: routes/reports_analytics_routes.py — GET /reports/prime-cost?days=N + GET /reports/month-compare?month=YYYY-MM. قراءة فقط.
- **F10 (p658)**: GET /products/alerts/low-stock-summary — نفاد/انخفاض، يستبعد is_non_stockable. المسار القديم بلا تغيير.
- **F12 (p660)**: utils/kitchen_recipes_indexes.py — 5 فهارس (kitchen_orders: id فريد+status/created_at+created_at/code؛ recipes: product_id فريد+components.product_id) مربوطة في create_all_enhanced_indexes. تحقق من عدم التكرار قبل النشر (0 dup على nt_rs_2327: 590 طلب/104 وصفات) — مبنية فعليًا.
- **F11 (p661)**: purchase_unit/base_unit/conversion_factor في catalog + product_doc؛ التحويل ×factor ÷factor في _apply_purchase_stock قبل المخزون/المتوسط/الدفتر/الدفعات. الغياب/التلوث=1، فيض=409.
- **F14 (p663)**: POST /cash-boxes/deposit-safe — وجهة مقفلة safe، ذرية transfer نفسها، reference_type=safe_deposit.
- **F13**: موجود أصلًا (M3 fixed_assets) — تحقق فقط، 6/6.
- Tests: test_prod_c_f9_f15/f10/f11/f12/f14 (61) — الإجمالي 130/130 مع A+B+F13.
- **F14-UI (p663)**: زر «إيداع في الخزنة» + حوار في CashManagementPage (staging-verified live).
- **F11-UI (p661)**: حقول الوحدات في تبويب المخزون بنموذجَي المنتج (staging-verified live).
- **F1-إتمام (p664)**: تعديل الكمية اليدوي عبر PUT /products يُسجَّل الآن في stock_movements (source=adjust، note «تعديل يدوي عبر شاشة المنتج»، داخل نفس المعاملة، created_by) — أُغلقت الفجوة الموثقة الوحيدة لدفتر F1. 5/5 + تراجع المنتجات 39/39.
- **F10-UI (p665)**: زارّا «نفد/منخفض» في صفحة المنتجات + إغناء إسقاط الملخص بحقول العرض (staging live-verified).
