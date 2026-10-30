# Product Requirements

Status: implemented, with the working assumptions of section 8. Differences and gaps: `docs/design/ARCHITECTURAL_DECISIONS.md` and `docs/KNOWN_LIMITATIONS.md`. Performance targets have not been measured. Companion documents: `docs/design/WORKFLOW_SPECIFICATION.md`, `docs/design/DATABASE_DESIGN.md`, `docs/design/SYSTEM_ARCHITECTURE.md`.

## 1. Objective

One application for a single supermarket that keeps accurate batch-level stock, reduces expiry waste, improves replenishment decisions and reduces manager workload. All data comes from the system's own transactions. There is no external live feed.

## 2. Scope

**In scope:** one store, one stock location, online POS terminals on the local network, USB barcode scanners that act as keyboards, browser receipt printing, payment *recording*.

**Out of scope** (add only on request): multiple stores or warehouses, offline POS, payment gateway integration, camera scanning, e-commerce and stock reservations, accounting, loyalty, emailing purchase orders, batch-specific markdown labels, supplier returns.

## 3. Roles and permissions

All checks are enforced in backend services. Hidden buttons are not a control.

| Action | Admin | Manager | Cashier | Inventory staff |
|---|:--:|:--:|:--:|:--:|
| Manage users and system settings | Yes | | | |
| Create and edit products, suppliers, prices | Yes | Yes | | |
| View stock and batches | Yes | Yes | Price and availability only | Yes |
| Receive goods | Yes | Yes | | Yes |
| Receive without a purchase order, or over-receive | Yes | Yes | | |
| Reverse a receipt | Yes | Yes | | |
| Sell, take payment, print receipt | Yes | Yes | Yes | |
| Give a discount above the cashier limit | Yes | Yes | | |
| Return within the cashier limit and window | Yes | Yes | Yes | |
| Other returns, sale cancellation | Yes | Yes | | |
| Record wastage or disposal | Yes | Yes | | Yes |
| Manual stock adjustment | Yes | Yes | | |
| Approve wastage above the value limit | Yes | Yes | | |
| Quarantine or release a batch | Yes | Yes | | Quarantine only |
| Enter stock counts | Yes | Yes | | Yes |
| Start and approve stocktakes | Yes | Yes | | |
| Create and edit draft purchase orders | Yes | Yes | | |
| Approve, submit, cancel, close purchase orders | Yes | Yes | | |
| Reports, forecasts, AI assistant | Yes | Yes | | |

A manager may approve their own draft purchase order or stocktake (small stores often have one manager). Both actions are recorded separately in the audit log.

## 4. Functional requirements

IDs are used by the roadmap and tests.

### Catalogue (CAT)
- CAT-1 Create and edit products: SKU, one or more barcodes, category, brand, unit, tax rate, selling price, default cost, safety stock, reorder point, status.
- CAT-2 SKU and barcode are unique.
- CAT-3 Status: `ACTIVE` (sell and reorder), `INACTIVE` (neither), `DISCONTINUED` (sell remaining stock, no reorder).
- CAT-4 Each product declares whether it tracks expiry. If it does, expiry date is mandatory on every batch.
- CAT-5 Whole-unit products reject fractional quantities; weighed products allow 3 decimals.
- CAT-6 A product can have several suppliers, at most one preferred, each with cost, lead time, minimum order quantity and order multiple.
- CAT-7 Activation needs a barcode or SKU, a selling price and a unit. A supplier is recommended, not mandatory.

### Inventory (INV)
- INV-1 Every goods receipt line creates one batch (see conflict C1).
- INV-2 Every stock change writes an append-only ledger entry with user, time, reason and source document.
- INV-3 Batch balance is a cached total of the ledger, updated in the same transaction. The database rejects a commit where they differ, and a nightly command reports any mismatch.
- INV-4 Stock can never go negative.
- INV-5 Sales allocate by FEFO and skip expired and quarantined batches.
- INV-6 A receipt cannot be posted twice.
- INV-7 A receipt can be reversed only if none of its batches has any stock movement after the original one, and no open stocktake covers them. An equal balance is not enough.
- INV-8 Opening stock is entered as its own movement type.
- INV-9 Every movement has exactly one source document, matching in batch and quantity, and each source is used once.
- INV-10 Retryable requests are idempotent.
- INV-11 Manual adjustments are recorded documents with a reason, made by a manager.

### Point of sale (POS)
- POS-1 Add items by scan or search; change quantities; remove lines.
- POS-2 Server computes all prices, discounts, tax and totals.
- POS-3 Checkout is atomic and safe to retry (no double sale).
- POS-4 Record cash, card or digital payment, including split payment; calculate change.
- POS-5 Numbered receipt, reprintable; searchable sale history.
- POS-6 Cancellation: whole sale, same business day, no returns yet, manager only.
- POS-7 Return: partial or full, linked to original sale line and batch, with disposition `RESTOCK`, `QUARANTINE` or `DISPOSE`, dated on the day of the return. Total returned never exceeds the quantity sold.
- POS-8 Insufficient system stock blocks the sale. A manager corrects stock with an adjustment; the POS never sells into negative.

### Expiry and wastage (EXP)
- EXP-1 Alerts at configurable thresholds, default 30, 14 and 7 days.
- EXP-2 Reports: expired, near expiry, depleted batches, expiry loss, wastage.
- EXP-3 Wastage and disposal need a batch, quantity and reason code; value uses batch cost.
- EXP-4 Expiry risk uses the formula in section 6.2.
- EXP-5 Each alert can be closed with a decision: discount, keep selling, dispose, or no action.

### Suppliers (SUP)
- SUP-1 Profiles, contacts, products supplied, costs, lead times.
- SUP-2 Purchase history, open orders, delivery history.
- SUP-3 Metrics (section 6.3), shown only with enough data. No composite score.

### Procurement (PRO)
- PRO-1 Replenishment recommendations (section 6.1) with every input shown.
- PRO-2 Group by supplier into draft purchase orders.
- PRO-3 Edit, approve, mark submitted, record confirmation. Nothing is sent automatically.
- PRO-4 Partial deliveries; close short with a reason; cancel before any delivery.
- PRO-5 Receiving against an order creates batches and updates received quantities.

### Stocktaking (STK)
- STK-1 Count sessions over all products or a category.
- STK-2 Counting is by batch. Expected quantities are hidden from counters.
- STK-3 Variances are reviewed; only approved variances create adjustments.
- STK-4 Sessions remain readable for audit.

### Analytics (ANA)
- ANA-1 Daily, weekly, monthly sales. Sales and returns are shown on their own event dates; a net figure for a period is that period's sales minus that period's returns.
- ANA-2 Sales velocity, best and slow sellers.
- ANA-3 Stock valuation at batch cost.
- ANA-4 Stockout history, expiring value, wastage value.
- ANA-5 Supplier purchase and replenishment history.
- ANA-6 Forecast against actual.
- ANA-7 Business analytics page for managers and administrators: ready-made questions on sales, profit, stock, purchasing and baskets, with the period, definitions, quality notes, charts, tables and links to the records. It works without a language model.
- ANA-8 One deterministic analytics service answers both the page and the assistant tools. A language model never calculates a figure.
- ANA-9 The server turns period names into dates in the store timezone. An unfinished week, month or quarter is compared with the same number of days of the earlier one. Weeks start on Monday.
- ANA-10 Analytics reads in a database transaction that cannot write, has a 5 second statement limit and is rolled back.
- ANA-11 Missing data is "not recorded", never zero. Estimated, partial and synthetic figures say so.
- ANA-12 Purchases are posted purchase-order and direct deliveries. Opening stock is not a purchase.

Not supported, because the data is not recorded: net profit, cash flow, payments or debts to suppliers, rebates, freight, purchase tax, repeat customers or segments, and the reasons for a change. Seasonality is not offered. Year-on-year comparison gives figures only for dates inside recorded history.

The metric definitions are in `docs/history/BUSINESS_ANALYTICS_IMPLEMENTATION_PLAN.md` section 4.3 and, as shown to users, in `apps/analytics/calculations.py`. In short: net revenue is sales minus refunds, both without tax; cost of goods sold is the batch cost recorded at the sale, less the cost of returned units; gross profit is the difference.

**Purchase tax.** Unit costs are typed in at receiving, on orders and on supplier links. The owner confirmed they are entered without purchase tax, and every profit, stock value and purchasing result says so. Nothing records or enforces this, and nothing adjusts for it.

### Forecasting and assistant (AI)
- AI-1 Daily per-product forecast with a baseline and a trained model (`docs/evaluation/AI_EVALUATION_PLAN.md`).
- AI-2 The trained model is used only if it passes the store activation gate on this store's data. Public-data results are reported separately and activate nothing.
- AI-3 Assistant answers only from tool results (`docs/design/MCP_TOOL_SPECIFICATION.md`).
- AI-4 State changes proposed by the assistant need confirmation in the UI. The assistant cannot approve or submit orders.
- AI-5 The rest of the system works fully with the assistant switched off.
- AI-6 A language model on the store's own computer can be used; no store data leaves it, and an unavailable model is reported, not replaced by keyword matching.
- AI-7 Made-up data for evaluation is kept in its own database, is labelled synthetic and can never activate a forecasting model.

## 5. Non-functional requirements

Targets are proposals to be measured, not achieved results.

| ID | Requirement |
|---|---|
| NFR-1 | Stock operations are atomic and correct under concurrent use |
| NFR-2 | Checkout of a 30-line cart completes in under 1 second (95th percentile) on the store machine |
| NFR-3 | Barcode lookup under 200 ms with 20,000 products |
| NFR-4 | Passwords hashed (Django default), session auth with CSRF, token auth for MCP, HTTPS when served beyond one machine |
| NFR-5 | Configuration from environment variables; no secrets in the repository |
| NFR-6 | Schema changes only through migrations |
| NFR-7 | Audit log for all state changes |
| NFR-8 | Nightly database backup and a tested restore procedure |
| NFR-9 | Setup from a clean machine with documented commands and a locked dependency file |
| NFR-10 | API documented automatically (OpenAPI) with one error format |
| NFR-11 | Timestamps stored in UTC; business dates use the configured store timezone |
| NFR-12 | Money and quantity use decimals, never floats |

## 6. Business calculations

All live in Python services. None live in prompts.

### 6.1 Replenishment

```
raw  = max(0, F + S - A - O)
qty  = 0 if raw == 0 else round_up_to_multiple(max(raw, MOQ), order_multiple)
```

| Term | Meaning | Source |
|---|---|---|
| L | Lead time in days | Supplier-product, else supplier default, else system default |
| R | Extra review period, default 0 | Setting |
| F | Forecast demand over the next L + R days | Active forecast, else moving average (below) |
| S | Safety stock, in units | `product.safety_stock`, set by manager |
| A | Available stock | Remaining in batches that are not expired and not quarantined |
| O | Outstanding purchase quantity | Ordered minus received on `APPROVED`, `SUBMITTED`, `CONFIRMED`, `PARTIALLY_RECEIVED` orders |

- **Which products appear:** `qty > 0`, or `A + O <= reorder_point`. If only the reorder point triggers and the formula gives 0, the product is listed "for review" with no order line.
- **Committed stock:** a completed POS sale removes stock immediately and there are no reservations, so committed stock is 0. A reservation feature would subtract it from A.
- **Fallback forecast:** average daily units **sold** over the last 28 days, counting only days the product was in stock, times L + R. Returns are not subtracted; restocked returns already raise A. With fewer than 14 such days, F = 0 and the line is flagged "insufficient history".
- **Drafts:** draft orders are not counted in O. If a product is already on an open draft, the run says so and does not create a second line.
- **Option, off by default:** subtract from A the quantity expected to expire unsold within L (from 6.2).

### 6.2 Expiry risk

For one product, take sellable batches in FEFO order. `D(t)` is forecast demand from today through date `t` inclusive.

```
sold_before = 0
for batch in batches:
    expected_sold = min(batch.qty_remaining, max(0, D(batch.expiry_date) - sold_before))
    excess        = batch.qty_remaining - expected_sold
    risk_ratio    = excess / batch.qty_remaining
    sold_before  += expected_sold
```

Proposed levels: `HIGH` if ratio >= 0.5, `MEDIUM` if ratio >= 0.2, `LOW` otherwise, `UNKNOWN` without enough demand history. Value at risk = excess x unit cost. Results state the forecast source. This is an estimate and is labelled as one; the expiry date itself comes only from the batch record.

### 6.3 Supplier metrics

Computed from the last 180 days. Shown only with at least 3 completed orders; otherwise "insufficient data".

| Metric | Definition |
|---|---|
| Average delivery time | Mean days from submission to first receipt |
| Delay frequency | Orders whose first receipt is after the expected date, divided by orders received |
| Fill rate | Units received divided by units ordered, over received or closed orders |
| Price change | Latest receipt unit cost against the previous different cost, per product |

Overdue open orders (past expected date, nothing received) are listed separately so a missing delivery is not invisible.

## 7. Conflicts and gaps found in the brief

Each has a proposed resolution. Please confirm or change.

| ID | Conflict or gap | Proposed resolution |
|---|---|---|
| C1 | A receipt must "create or update" a batch, yet a batch has one cost, supplier, receipt reference and received date. Updating would lose provenance. | One batch row per receipt line. The same manufacturer batch number may appear on several rows; reports group them. |
| C2 | Phase 1 requires batch receiving, but Workflow 2 starts from an approved order (Phase 3). | Phase 1 allows direct receipts by managers. Phase 3 adds receiving against orders. |
| C3 | Phase 3 recommendations need demand forecasts, which arrive in Phase 4. | Phase 3 uses the moving-average fallback; Phase 4 plugs in forecasts. |
| C4 | The brief has minimum stock, reorder threshold and safety stock without relating them. | Minimum stock **is** safety stock (one field). Reorder point is a separate trigger. |
| C5 | Every batch lists an expiry date, but many goods do not expire. | Per-product `tracks_expiry`. |
| C6 | "Committed stock" has no source in a POS-only system. | 0 until reservations exist. |
| C7 | The ledger types do not include opening stock. | Add `OPENING`. |
| C8 | Phases omit stocktaking, analytics, roles and audit logging. | Placed in the roadmap (Phases 1 to 4). |
| C9 | Stocktake "captures expected stock" at start, but sales may continue. | Keep the start snapshot; calculate variance against the balance at the moment each line is counted. |
| C10 | The tool list cannot answer "selling faster this week" or "high expiry risk", and cannot resolve names. | Add four read-only tools. |
| C11 | A markdown on one batch cannot be enforced, since a barcode identifies a product and not a batch. | Discounts are per product or per sale line. Batch labels are out of scope. |
| C12 | The brief asks for evaluation on actual data, but none exists. | Separate public-data and store evaluations in `docs/evaluation/AI_EVALUATION_PLAN.md`; no claim about this store until it has real history. |

## 8. Open questions and working assumptions

Work can start on the assumptions. Questions marked **blocking** should be answered before the phase named.

| ID | Question | Assumption | Needed by |
|---|---|---|---|
| Q1 | Is an empty folder correct, or is there existing code? | New project | Phase 1, **blocking** |
| Q2 | Is the proposed stack (Django, PostgreSQL) acceptable? | Yes | Phase 1, **blocking** |
| Q3 | Country, currency, timezone? | Configurable; no default hard-coded | Phase 1 |
| Q4 | Tax: included in shelf price? Several rates? Split components or legal invoice format? | Tax-inclusive, one rate per product, no legal invoice compliance claimed | Phase 2, **blocking** |
| Q5 | Must receipt numbers be gapless? | Unique and increasing; gaps allowed | Phase 2 |
| Q6 | Is a product sellable on its expiry date? | Yes; expired from the following day | Phase 1 |
| Q7 | Return window, cashier return limit, cashier discount limit, wastage approval limit? | 7 days; limits are settings that default to 0 (manager required) | Phase 2 |
| Q8 | Can perishables be restocked after return? | No by default (per-product setting) | Phase 2 |
| Q9 | How should PostgreSQL run for development: installed service or Docker? | Installed service with a dedicated role you create | Phase 1, **blocking** |
| Q10 | Is real sales history available to import? May a public dataset be downloaded for evaluation? | Neither yet | Phase 4, **blocking** |
| Q11 | Which LLM provider, and may store data be sent to it? | Claude API; off until approved | Phase 5, **blocking** |
| Q12 | Is this for a real store, a portfolio or coursework? Deadline? | Production-oriented, no deadline | Priorities |
