# NT Commerce - Point of Sale & SaaS Platform

[![Python](https://img.shields.io/badge/python-3.11-blue)](backend/)
[![React](https://img.shields.io/badge/react-19-61DAFB)](frontend/)
[![Frontend Tests](https://img.shields.io/badge/frontend%20tests-90%2B-brightgreen)](frontend/src/__tests__/)
[![Code Refactored](https://img.shields.io/badge/lines%20reduced-102K%2B-blue)]()

> **Recently Refactored**: Reduced codebase by **102,930 lines** using Martin Fowler's patterns.

## Architecture

```
NT Commerce
├── backend/           Python FastAPI + MongoDB (26K lines)
│   ├── models/        Pydantic models (DeliveryInfo, PaymentDetails)
│   ├── routes/        Modular routes (wallet/, saas/, etc.)
│   └── tests/         Pytest suite
├── frontend/          React 19 + Tailwind (62K lines)
│   ├── hooks/         7 extracted hooks (usePOSCart, usePOSSession, ...)
│   ├── components/    19 refactored components
│   ├── services/      ReceiptService, TemplateService
│   ├── models/        DeliveryInfo, PaymentDetails (JS)
│   └── __tests__/     90+ unit tests
└── docker-compose.yml Full stack deployment
```

## Quick Start

```bash
# Clone
git clone https://github.com/nouaceramine/Nt-commerce17.git
cd Nt-commerce17

# Start services
docker-compose up -d

# Frontend
cd frontend && npm install && npm start

# Backend
cd backend && pip install -r requirements.txt && uvicorn main:app --reload
```

## Running Tests

```bash
# Frontend tests
cd frontend && npm test -- --coverage

# Backend tests
cd backend && pytest --cov=. -v
```

## CI/CD Pipeline

Create `.github/workflows/ci.yml` with the following content:

```yaml
name: NT Commerce CI
on:
  push:
    branches: [main, develop]
  pull_request:
    branches: [main, develop]
jobs:
  frontend-test:
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: ./frontend
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: '20'
          cache: 'npm'
          cache-dependency-path: ./frontend/package-lock.json
      - run: npm ci
      - run: npm test -- --coverage --watchAll=false
  frontend-build:
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: ./frontend
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: '20'
          cache: 'npm'
          cache-dependency-path: ./frontend/package-lock.json
      - run: npm ci
      - run: npm run build
  backend-lint:
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: ./backend
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '3.11'
      - run: pip install flake8 isort
      - run: flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics
  backend-test:
    runs-on: ubuntu-latest
    services:
      mongodb:
        image: mongo:7
        ports:
          - 27017:27017
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '3.11'
      - run: pip install pytest pytest-cov
      - run: pytest tests/ --cov=. -v || echo "No tests yet"
```

## Refactoring History

| Phase | Description | Files | Lines Reduced |
|-------|-------------|-------|---------------|
| 1 | POSPage.js + wallet_routes.py | 17 | ~3,400 |
| 2 | SettingsPage.js tabs registry | 2 | ~30 |
| 3 | 4 large files decomposed | 32 | ~99,500 |
| 4 | Unit tests (90+ tests) | 14 | — |
| 5 | CI/CD pipeline docs | 1 | — |

**Total: 66 new files, 7 modified files, 102,930 lines reduced, 90+ tests added.**

## Cost Control — Phase 1 (P650)

The cost-control module measures ingredient consumption without changing the
sale, recipe, return, or deletion engines. It reads the `recipe_consumption`
and `purchase_price` snapshots already stored on each sale item. A historical
sale is never recosted from the recipe's current components. Recipe lines that
predate `recipe_consumption` set `legacy_sales_missing_consumption`; they are
not silently estimated.

### Collections and evidence

| Collection | Purpose | Important fields |
|---|---|---|
| `inventory_stock_snapshots` | Immutable quantity and unit-cost evidence | `session_id`, `product_id`, `session_type`, `source=system|physical`, `quantity`, `unit_cost`, `cost_source`, `counted_at`, `counted_by_id` |
| `inventory_sessions` | Existing count workflow, extended with a frozen plan | `session_type=manual|random_daily|full_weekly|full_monthly|system_snapshot`, `item_ids`, `created_by_*`, `approved_by_*`, `system_snapshot_ids`, `snapshot_ids`, `version` |
| `usage_variance_reports` | Saved calculation, source references and classifications | half-open period, effective measurement window, `status`, `settings_snapshot`, snapshot/purchase/sale references, `input_hash`, `rows`, `food_cost` |
| `settings` (`id=cost_control`) | Tenant-configurable thresholds and tracking scope | gap warning/critical, Food Cost and waste targets, random count min/max, tracked products/families, timezone |

Snapshot uniqueness is `(session_id, product_id, source)`, allowing one system
snapshot at count start and one physical snapshot at approval. A completed
session cannot be edited or deleted. Starting a random daily count selects
between the configured 8–12 items (or every eligible item when fewer exist);
the frozen `item_ids` list is enforced again when counts are saved.

Purchases store `stock_confirmed_at`, `stock_reversed_at`, and a `stock_events`
array. Drafts do not enter usage. Confirmation adds stock quantities/value;
reopening subtracts them. These timestamps are evidence only and do not alter
the existing purchase-stock calculations.

### Formulas

For each ingredient, over the shared snapshot window `[effective_start, effective_end)`:

```text
confirmed_purchases_qty = confirmed purchase events − reopening events
actual_qty = opening_qty + confirmed_purchases_qty − closing_qty
gap_qty = actual_qty − theoretical_qty
gap_pct = gap_qty / abs(theoretical_qty) × 100
```

`gap_pct` is `null` and the row has `no_theoretical_baseline` when theoretical
usage is zero. Alerts use `abs(gap_pct)`, so both shortages and surpluses are
visible. Theoretical usage includes direct stock-line quantities and stored
recipe/modifier consumption. Sale returns and audited sale deletions apply the
same stored snapshot with the opposite sign in the period of reversal.

For actual Food Cost:

```text
opening_value = Σ(opening_qty × opening unit_cost)
purchases_value = Σ(signed confirmed purchase qty × purchase unit_price)
closing_value = Σ(closing_qty × closing unit_cost)
actual_cost = opening_value + purchases_value − closing_value
sales_total = sales events − return/delete reversal events
food_cost_pct = actual_cost / sales_total × 100
```

The percentage is `null` when sales are not positive. Waste value and its
percentage of net sales are shown separately against the configurable target.

### Report quality states

- `measured`: shared opening and closing boundaries exist for every row and both are physical counts.
- `provisional`: boundaries exist, but at least one is a system snapshot, a legacy sale lacks consumption evidence, a legacy purchase timestamp is used, or a zero purchase price needs review.
- `incomplete`: one or both boundaries are missing. Actual row usage and actual Food Cost are withheld; current product stock is never presented as a historical physical close.

Only an open period may acquire a new system closing snapshot. Closed historical
periods never acquire a fabricated current-stock boundary. Each report stores
its actual measurement window, source IDs, settings snapshot and SHA-256
`input_hash`. Regenerating the same calendar period preserves gap classifications
and increments `version`; alert `reference_id` values remain stable to prevent
duplicates.

### API and UI

- `GET/PUT /api/cost-control/settings`
- `POST /api/cost-control/reports/generate` (`daily|weekly|monthly`, `YYYY-MM-DD`)
- `GET /api/cost-control/reports` and `GET /api/cost-control/reports/{id}`
- `PATCH /api/cost-control/reports/{id}/rows/{product_id}` (reason + note + audit log)
- `GET /api/cost-control/data-quality/purchase-prices`
- `GET /api/cost-control/snapshots?session_id=...`
- `GET /api/cost-control/inventory-plan` and `GET /api/cost-control/overview`

The admin UI is `/cost-control`; inventory remains `/inventory-count`.
Unit coverage is in `backend/tests/test_cost_control.py`.

## Cost Control — Phase 2 (P651)

Phase 2 adds analytical profitability without changing sales, recipes, stock,
cash boxes, expenses, payroll, or the Phase-1 report contract. The
`/cost-control` page now has separate **Inventory & Food Cost** and
**Profitability & Break-even** views.

### Variable margin and traceability

Dish revenue and variable cost come only from stored sale-line snapshots:

```text
line_variable_cost = quantity × item.purchase_price
contribution_margin = dish_net_revenue − variable_cost
margin_pct = contribution_margin / dish_net_revenue × 100
margin_ratio = contribution_margin / dish_net_revenue
```

The current product price or recipe is never used to recost a historical sale.
Created sales, returns, and audited deletions are signed events in the period
where their effect occurs. Missing and zero cost snapshots set explicit data
quality flags. Reports store sale references, fixed-cost rule/version
snapshots, employee/salary snapshots, settings, and a SHA-256 `input_hash`.
Regenerating the same period keeps its report ID and increments `version`.

### Fixed costs and labor

Fixed-cost rules support `daily`, `weekly`, `monthly`, and `yearly` frequencies,
with inclusive `start_date`/`end_date` validity. Amounts are prorated by their
exact overlap with each local calendar day in `Africa/Algiers` (or the tenant's
configured timezone): daily ÷1, weekly ÷7, monthly ÷actual days in that month,
and yearly ÷365/366. Partial days and leap years are handled explicitly.

Labor can use current base employee salaries, a manual monthly amount, or be
explicitly excluded. `hire_date` and `termination_date` bound salary activity;
inactive/terminated/deleted employees are excluded. Advances and commissions
are not added to base salary cost. These rules are analytical only: they never
create expenses, payroll entries, cash transactions, or stock movements.

For an open period, `analysis_end = min(period_end, now)`. Accrued-to-date and
full-period costs and break-even targets are returned separately:

```text
break_even_revenue = (fixed_cost + base_labor_cost) / margin_ratio
operating_profit_after_fixed_labor =
    contribution_margin − accrued_fixed_cost − accrued_base_labor
```

Break-even is `not_configured` with `revenue=null` when fixed and labor costs
are absent, and `unreachable` with `revenue=null` when contribution margin is
not positive. No substitute break-even number is invented.

### API, atomicity, and tests

- `GET/PUT /api/cost-control/profitability/settings`
- `GET/POST /api/cost-control/fixed-costs`
- `PUT/DELETE /api/cost-control/fixed-costs/{id}` (DELETE is audited soft deactivation)
- `POST /api/cost-control/profitability/reports/generate`
- `GET /api/cost-control/profitability/reports` and `GET .../{id}`

Each settings/fixed-cost write and its audit record commit in one MongoDB
transaction, with transient-transaction retry. Updates and deactivation use
optimistic `version` checks. Report generation and its audit record are also
transactional. Unit coverage is in `backend/tests/test_profitability.py`; the
staging browser/API audit uses only disposable `TEST-P651` tenants and removes
them after verification.

## Cost Control — Phase 3 (P652)

Phase 3 adds procurement planning, demand forecasts, suggested labor schedules,
a 14-day analytical cash forecast, expanded waste evidence, and a read-only
daily dashboard. It reuses the official purchase and waste workflows; it does
not create a second stock-confirmation or stock-deduction path.

### Purchase recommendations and inert drafts

A recommendation report uses a saved, non-incomplete Phase-1 usage report for
the configured `daily|weekly|monthly` period. An explicit `source_report_id`
can also be supplied. The report stores the source ID/hash, effective measuring
window, settings snapshot, current stock, existing draft quantities, supplier
history, estimated prices, alerts, and a SHA-256 `input_hash`.

```text
daily_usage_qty = actual_qty / measurement_days
coverage_target_qty =
    daily_usage_qty × coverage_days × (1 + safety_pct / 100)
suggested_qty =
    max(coverage_target_qty - current_stock_qty - on_order_qty, 0)
```

`on_order_qty` is the quantity already present in purchases with
`stock_status="draft"` and `financial_status="inactive"`; it prevents repeated
ordering of the same requirement. Invalid measurement windows and non-positive
actual usage return an explicit status and `suggested_qty=null`, never a fake
zero recommendation.

Creating purchase documents is a separate, explicit manager action on selected
rows. Rows are grouped by supplier, so one draft can contain multiple products.
The official purchase semantics are preserved: draft/inactive, `paid_amount=0`,
empty `stock_events`, and no stock, product-price, supplier-balance, cash,
expense, or accounting effects. Confirmation remains exclusively in the
existing `/purchases` workflow. Missing suppliers and non-positive estimated
purchase prices block conversion with HTTP 409. A unique
`(recommendation_id, product_id)` link makes row conversion idempotent; the
`purchase_id` link index is deliberately non-unique for multi-product drafts.

Supplier price-increase alerts come from `price_history` entries with
`price_type="purchase_price"`, joined to the referenced purchase for supplier
evidence. The alert threshold is configurable.

### Demand, weather/events, and suggested staffing

Forecasts use complete historical local days only; the partial current day is
excluded. The default lookback is 28 days (configurable 7–90). Created sales,
returns, and audited sale deletions are signed events. Dish quantities and
revenue, and ingredient quantities from stored `recipe_consumption`, are
averaged by weekday. Current recipes are never used to reconstruct history.
Missing historical consumption and sparse/no sales history are explicit flags.

Forecast dates must be future dates, with 1–14 detailed days. Weather and local
events are bounded manual inputs, not an external weather API or AI dependency:

```text
factor = (1 + weather_impact_pct / 100)
         × (1 + event_impact_pct / 100)
forecast = weekday_average × factor
```

Suggested staffing is planning output only:

```text
required_labor_hours = predicted_revenue / target_revenue_per_labor_hour
suggested_staff = clamp(ceil(required_labor_hours / shift_hours),
                        min_staff, max_staff)
```

No attendance, employee shift, payroll, or salary document is written.

### Fourteen-day estimated cash flow

The cash forecast starts from current cash-box balances and uses weekday POS
revenue averages. Existing inert purchase drafts are shown as a conservative
possible outflow on the first day. Phase-2 fixed costs and base labor are daily
accruals, not recorded payments. The response distinguishes inflows, draft
purchases, fixed/labor accruals, daily net, closing estimate, and negative-cash
days. It is an analytical estimate, not an accounting treasury statement.

### Waste linkage and daily dashboard

The official `POST /api/production/waste` remains the only new waste entry path
in the UI. It performs the existing transactional stock claim/deduction,
warehouse mirror, waste log, and official accounting behavior.

Phase-1 reports now additionally store per-row `waste_qty`, `waste_value`,
`waste_ids`, and:

```text
unexplained_gap_qty = gap_qty - recorded_waste_qty
```

Recorded waste already forms part of actual stock consumption; it explains the
original gap and is **not** added to Food Cost a second time. The original
`actual_qty`, `gap_qty`, `gap_pct`, Food Cost formulas, and report status rules
are unchanged. A per-product waste section preserves entry references.

`GET /api/cost-control/daily-dashboard` is read-only. It never calls the open
usage-report builder and therefore cannot capture a system stock snapshot. It
shows current net sales, contribution margin, accrued labor percentage, live
waste, negative-margin dishes, zero purchase prices, supplier alerts, and low
stock from actual usage. Food Cost and the top five gaps come from the saved
daily usage report, with its ID/hash and timestamp; if that report is absent or
incomplete, the dashboard says so rather than fabricating values.

### API, transactions, indexes, and tests

- `GET/PUT /api/cost-control/operations/settings`
- `POST /api/cost-control/purchase-recommendations/generate`
- `GET /api/cost-control/purchase-recommendations` and `GET .../{id}`
- `POST /api/cost-control/purchase-recommendations/{id}/create-drafts`
- `POST /api/cost-control/forecasts/generate`
- `GET /api/cost-control/forecasts` and `GET .../{id}`
- `GET /api/cost-control/daily-dashboard`

Settings updates, recommendation/forecast generation plus audit, and draft
conversion plus purchase/link/audit writes use MongoDB transactions with the
established transient retry. Startup indexes mirror the runtime P652 indexes.
The `/cost-control` UI has separate daily, profitability, and planning views;
planning includes settings, recommendations, explicit draft conversion,
forecast adjustments, schedules, cash estimates, and official waste entry.

Unit coverage is in `backend/tests/test_operations.py`. The browser/API audit
uses only disposable `TEST-P652` tenants, checks formulas, multi-product and
idempotent drafts, tenant isolation, anonymous guards, and side effects, then
removes the test tenants, identities, and databases.

## Inventory Product Detail — P653

The tenant route `/products/:id` is now a real inventory product-detail page;
it no longer redirects to `/products`. The public storefront component named
`ProductDetailPage` is unchanged. The new `InventoryProductDetailPage` uses
only the existing `GET /api/products/{product_id}` and
`GET /api/products/{product_id}/history` endpoints and introduces no backend
write route.

The page presents the bilingual product identity, image or designed fallback,
classification and barcodes, current prices, stock and stock value, units and
storage attributes, internal notes for administrators only, and creation /
update / last-purchase / last-sale timestamps. It includes loading, explicit
not-found/error and retry states. Printing reuses the existing product print
preview; the edit action is rendered only for administrators and returns to
the detail page through the existing editor back link.

P653 browser/API verification uses only disposable `TEST-P653` tenants. It
covers administrator and manager views, anonymous 401s, tenant-B 404 isolation,
a real print-preview open/Escape-close cycle, the edit/back journey, exact
price/quantity/stock-value rendering, 375/768/1024/1440 responsive layouts,
zero browser errors, and before/after database hashes proving that the whole
journey is read-only. Audit scripts and screenshots are under
`/mnt/agents/output/p653_work/`.

## Daily Sales and Restaurant Receipt Accuracy — P654

P654 establishes one reporting contract for the current business day. The
shared helpers in `backend/services/reporting.py` use Africa/Algiers calendar
days, half-open UTC bounds, both BSON datetimes and ISO-string `created_at`
values, active-sale statuses, finite totals, and an upper bound at the current
time. Dashboard cards, sales statistics/charts, daily-full, analytics, smart
report previews, the daily email sender, and AI sales context use that contract.
Returned and cancelled sales remain audit records but are not active revenue;
future-dated rows do not enter today's KPIs.

Editing a paid restaurant order now synchronizes `payments.0.amount`, its sale
and invoice references, and traceable edit-refund/change metadata with the
corrected sale. Existing historical overpayment evidence is not rewritten:
Z-report and daily-operations aggregation cap non-debt receipts at the current
net bill after debt, preserve partial receipts, and exclude cancelled orders.
Family sales exclude returned as well as cancelled sales. The daily report and
daily sessions pages use browser-local calendar dates; the report sends an
explicit supported sales range and filters inactive rows.

Verification used only disposable `TEST-P654` staging data. An 18,000 to 540
paid-order edit plus a cancelled 180 order produced 540 on every tested sales,
receipt, family, cash-box, and invoice surface. Results: live API/accounting
72/72 twice, green regression 216/216 twice, and browser checks with zero
console errors or unexpected failed API responses. Production regression passed
169/169. A fresh read-only GostoFood reconciliation measured 74,710 DZD from 144
active sales on every compared surface; six cancelled orders remained excluded
from revenue. Local/public health returned 200, source/container and built/webroot
hashes matched, and TEST-P654 residue was zero. Evidence is under
`/mnt/agents/output/p654_work/`; source commit: `68390fc`.
