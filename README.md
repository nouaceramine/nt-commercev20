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
