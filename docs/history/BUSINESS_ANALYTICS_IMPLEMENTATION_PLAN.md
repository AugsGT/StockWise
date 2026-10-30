# Business analytics implementation plan

Status, 2026-12-01: **milestones 1 to 5 built; 6 (live model evaluation) and 7 (large-data timing) not started.**
The text below is the plan as approved; the project documents describe what was built. Results of the checks are in `docs/TESTING.md` section 5.

Differences from the plan:

- Q-A1: the code does not show whether costs include purchase tax. The owner then confirmed they exclude it, so results say costs exclude purchase tax. Nothing enforces this.
- Basket queries are in their own module, `apps/analytics/baskets.py`. The page uses `apps/web/guided.py`, `analytics_display.py` and `charts.py`.
- The benchmark builds its data on an empty database inside a transaction that is rolled back.
- No index was added.

The plan was written from the code and documents, before any of it was built.

Classification used throughout:

| Mark | Meaning |
|---|---|
| **S** | Supported by existing implementation |
| **M** | Requires modification to existing implementation |
| **N** | Requires new implementation |
| **X** | Cannot be supported reliably with available data |

## Summary

- The proposed pipeline (question → intent → validated parameters → service → structured result → explanation) fits what already exists. The assistant's tool-use loop is that pipeline. No second chatbot, intent parser, text-to-SQL, new database or new dependency is needed.
- Add **five** read-only tools on a new deterministic analytics service, a **Business analytics** page, and four safeguards: periods resolved by the server, a read-only transaction around every analytics query, a check that numbers in model answers come from tool results, and a daily question limit.
- **No database schema change is required.** Actual cost of goods sold can be calculated, because each sale records the batch cost at the time of sale.
- Net profit, cash flow, repeat customers and (for now) seasonality **cannot** be supported.
- Free-text questions need the language-model mode, which has **never been run live** and needs your approval to send figures to Anthropic and spend money. Without it, the page still answers a fixed set of guided questions.

---

## 1. Current architecture

| Part | What exists | Relevance |
|---|---|---|
| Application | Django 5.2 modular monolith, PostgreSQL 17, server-rendered pages, `django-ninja` API, strict content security policy (no inline script or style) | Charts must work without inline code |
| Analytics reads | `apps/analytics/queries.py`: sales summary by day, week, month; product units and revenue; velocity and change per in-stock day; current stock value; wastage; stockouts; expiring value; supplier purchases; forecast accuracy; dashboard | Reuse where definitions match |
| Daily statistics | `apps/forecasting/stats.py` replays the whole stock ledger in Python; `daily_product_stat` stores the result when `build_daily_stats` runs | Live replay is a performance risk for long ranges |
| Assistant tools | `apps/assistant/tools.py`: 14 tools with strict Pydantic input, one permission each, `limit` ≤ 100, `total_count`, `truncated` | Extend this registry |
| Tool runner | `runner.py`: permission check, validation, error envelope, `as_of`, append-only `assistant_tool_call` log plus audit event | Already gives audit logging |
| MCP server | `mcp_server.py`: low-level server; lists only permitted tools; used in process by the page and over stdio with a personal token | New tools reach both paths automatically |
| Language model | `claude.py`: Messages API tool loop, at most 10 tool calls. Never run live | Explains; does not calculate |
| Keyword mode | `offline.py` (default): regular expressions, labelled "not AI" | Will not become natural-language analytics |
| History | Last 20 messages, **text only**; tool arguments and results are stored but not sent back | Follow-ups such as "compare that with last month" are weak |
| Roles | `reports.view`, `assistant.use`, `forecast.view`: Administrator and Manager only. `sales.view` includes Cashier; `stock.view`, `po.view`, `suppliers.view` include Inventory staff | Profit must not be gated on `sales.view` alone |
| Database roles | Runtime role `store_app` cannot change history tables | Does not by itself make a request read-only |

### Gaps found

| # | Finding | Effect | Proposed action |
|---|---|---|---|
| G1 | `purchase_history` counts **opening-stock** receipts that name a supplier as purchases | Supplier spend can be overstated | M: exclude `OPENING`. Changes an existing report, so it needs your agreement |
| G2 | The sales report's "Net" and product revenue **include tax**; profit needs revenue **without** tax | Two figures could both be called "revenue" | Name them differently everywhere (section 4.3) |
| G3 | Nothing verifies that numbers in a model answer match tool results (`docs/evaluation/AI_EVALUATION_PLAN.md` targets 100%) | A wrong figure could be shown as fact | N: number check (section 7.5) |
| G4 | A tool declares only one permission | Cannot require "reports **and** sales" | M: allow several |
| G5 | Product revenue in existing queries does not subtract returns | Ranking differs from net revenue | New service returns both, labelled |
| G6 | The sales list filters one date only | Weak drill-down from a period | M: add from/to and product filter |
| G7 | The interface redesign is not committed yet | Analytics pages would build on uncommitted templates | Commit it before milestone 4 |

---

## 2. Existing data

| Data | Where | Quality for analytics |
|---|---|---|
| Sale header: status, `business_date`, `sold_at`, totals, tax mode | `sale` | Historical, immutable except cancellation |
| Sale line: quantity, unit price, discount, tax percent and amount, line total | `sale_line` | Historical, append-only |
| **Batch cost at sale** | `sale_allocation.unit_cost` | Actual COGS available |
| Returns: date, refund amount, disposition, original allocation | `sale_return`, `sale_return_line` | Dated on the return day. No stored tax split; derivable (4.3) |
| Cancellations | `sale.status` | Same day only, so closed days do not change |
| Stock movements with cost and balance | `stock_movement` | Append-only; past stock quantity and value can be rebuilt |
| Receipts and lines with cost | `goods_receipt`, `goods_receipt_line` | Purchase cost history. A later reversal changes that day's purchases |
| Batches, expiry, quarantine | `inventory_batch` | Past quarantine status only through audit events |
| Wastage and expiry loss with cost | `wastage_record` | Includes disposed returns |
| Adjustments and stocktake differences | `stock_adjustment`, `stocktake_line` | Shrinkage is separate from wastage |
| Purchase orders, lines, received quantity | `purchase_order`, `po_line` | Received quantity is database-checked against receipts, including reversals |
| Current price, default cost, category | `product` | **Current values only. Never used as historical values** |
| Price changes | audit events `product.price_changed` | Not needed: sale lines hold the price charged |
| Categories | `category` | A product moved to another category takes its history with it; this is disclosed |
| Customers | none | Not recorded, by design |
| Expenses, supplier invoices and payments, purchase tax | none | Not recorded |

### Cost quality

Some batch costs are not purchase evidence. Every profit or value result reports the share affected.

| Origin | How to tell | Label |
|---|---|---|
| Delivery (PO or direct) | receipt kind | recorded |
| Opening stock | receipt kind `OPENING` | entered at setup |
| Found during stocktake | no receipt line and no parent batch; cost copied from the product's default | **estimated** |
| Cost of zero (allowed today) | `unit_cost = 0` | **missing** |
| Quarantine batch from a return | parent batch | same as parent |

### Capability classification

**Sales**

| Question | Class | Basis and limits |
|---|:--:|---|
| Total sales this month; revenue against last month | M | `sales_summary` exists; add comparison, month-to-date rule, tax-excluded revenue |
| Top revenue products | M | `product_sales` exists; add net of returns and tax |
| Most units this week | M | `velocity` covers rolling days, not calendar weeks |
| Declining categories | N | Category comparison |
| Busiest days | N | By weekday or date; also by hour from `sold_at` |
| Average transaction value; transaction count today | N | Completed sales |
| Highest sales growth | M | `velocity_change` covers units per in-stock day; value growth is new |

**Profitability**

| Question | Class | Basis and limits |
|---|:--:|---|
| Gross profit by product or category; high revenue with low margin; lowest margins | N | From sale lines and allocation costs |
| Profitability change over three months | N | Three complete months plus month to date |
| Estimated gross profit this month | N | "Estimated" while the month is open or costs are estimated or missing |
| Net profit | **X** | No expenses recorded |
| Cash flow | **X** | No supplier payments, expenses or cash balances |
| Profit after rebates, freight or purchase tax | **X** | Not recorded |

**Inventory**

| Question | Class | Basis and limits |
|---|:--:|---|
| Stock value by category now; highest value products | M | `valuation` exists by category; add product level |
| Total stock value on a past date | N | From movements. Split by expired is possible; by quarantine not offered |
| Not sold in 30 days | N | Products with stock and no sale line; new products flagged |
| High stock, low velocity; days of cover; turnover | N | Definitions in 4.3 |
| Frequent stockouts | M | `stockouts` exists as a page; use stored daily statistics and add to a tool |
| Unusual sales changes | N | Rule against the product's own history; no cause given |
| Approaching expiry; expiry risk | **S** | `get_expiring_batches`, `get_expiry_risk` |
| Low stock, what to reorder | **S** | `get_inventory_status`, `get_reorder_recommendations`. Not rebuilt |
| Top wastage contributors | M | `wastage` groups by reason; add product and category |

**Procurement**

| Question | Class | Basis and limits |
|---|:--:|---|
| Spend this month; by supplier | M | Value of goods received at receipt cost (fix G1). Not money paid |
| Products with largest purchases; quantity per supplier | N | Receipt lines |
| How a product's purchase cost changed | M | `price_changes` compares only the last two costs per supplier |
| Significant cost increases | N | Weighted average cost, period against period; products received in both |
| Outstanding purchase order value | N | Open lines × order cost, shown by status; drafts and closed orders excluded |
| Amount owed to suppliers | **X** | No invoices or payments |
| Delivery performance | **S** | `get_supplier_delivery_history`, `supplier_metrics` |

**Customers and baskets**

| Question | Class | Basis and limits |
|---|:--:|---|
| Average transaction value; size distribution | N | Median, 90th percentile, value and line-count bands |
| Products bought together | N | Pairs within one sale, with counts; pairs under 5 sales hidden |
| Repeat customers, customer segments | **X** | No customer identity. Not proposed: payment references must not be used for this |

**Analysis**

| Capability | Class | Condition |
|---|:--:|---|
| Today, week, month, quarter, custom comparisons | N | |
| Year on year | N | Only once both periods are fully inside recorded history; otherwise "not available" |
| Descriptive change (up, down) | N | Always allowed, always with both periods |
| Statistically supported trend | N | At least 8 complete weeks (4.3) |
| Seasonality | **X** for now | Needs each season at least twice, normally two years |
| Why a figure changed | **X** | Causes are not recorded. Only the arithmetic parts of a change are shown |

---

## 3. Missing data

Nothing here is required for the first version.

| Wanted capability | Data that would be needed | Recommendation |
|---|---|---|
| Net profit | Expense records by date and category | Separate accounting feature; do not add for analytics |
| Cash flow, payables | Supplier invoices and payments, expenses, opening cash | Same |
| Margin free of purchase-tax distortion | Whether receipt cost includes tax, or a tax amount per receipt line | **Answer question Q-A1 first** (section 13) |
| Landed cost | Freight, discounts and rebates per receipt | Only if material to you |
| Category history | Category copied onto the sale line | Defer; disclose instead |
| Past quarantine split in valuation | Daily stock value snapshot | Defer |
| Repeat customers | Customer identity and consent | Not recommended |
| Seasonality, year on year | Time | Becomes available as history accumulates |

Existing sales, receipts and costs are used as recorded. Nothing is back-filled.

---

## 4. Proposed architecture

### 4.1 Data flow

```mermaid
flowchart TD
    U[Manager] --> G[Guided question and period]
    U --> Q[Free-text question]
    G --> V[Analytics page view]
    Q --> C[assistant chat]
    C --> L[Language model: chooses tool and parameters]
    L --> M[MCP server]
    M --> R[Tool runner: permission, strict validation, log]
    V --> S
    R --> S[Analytics service: permission, period resolution, read-only transaction]
    S --> DB[(PostgreSQL)]
    S --> J[Structured result with definitions and quality notes]
    J --> V
    J --> L
    L --> N[Number check]
    N --> P[Page: explanation beside tables and charts built from the result]
    J --> P
```

The model sees tool schemas and tool results only. It has no database access, writes no SQL and performs no calculation. Tables, cards and charts are drawn from the service result, not from the model's text.

### 4.2 Decisions

| # | Decision | Reason | Alternative not chosen |
|---|---|---|---|
| A-1 | Tool calling is the intent extraction | The tool name and validated arguments **are** intent and parameters | A separate parser: a second place to get meaning wrong |
| A-2 | One service used by tools and pages | Same numbers, same permissions | Page-only queries |
| A-3 | The server resolves period names to dates | Models make date mistakes | Model supplies dates for "last month" |
| A-4 | Five broad tools, each returning related measures together | Fewer wrong choices and calls; "revenue and margin" is one call | One tool per question |
| A-5 | Query live tables; reuse `daily_product_stat` for stockout history | Volume is unknown; existing indexes cover the main filters | Warehouse, materialised views, cache: only after measured need |
| A-6 | No schema migration | Required facts already recorded | Aggregate tables |
| A-7 | Server-rendered SVG charts | No dependency, no script, passes the content security policy | A chart library |
| A-8 | One conversation shared with the Assistant page | One chatbot, one history | A second chat |

### 4.3 Metric definitions

Held once in `apps/analytics/calculations.py` with the text shown to users. A sale counts on its `business_date` if `COMPLETED`; a return counts on the day of the return.

| Measure | Definition |
|---|---|
| Sales value (incl. tax) | Sum of sale line totals. Must equal the existing sales report's sales total |
| Refunds (incl. tax) | Sum of return line refunds in the period |
| Net sales (incl. tax) | Sales value − refunds. The existing report's "Net" |
| Tax on a refund | Per sale line: `round(line tax × refunded so far / line total)`, taking the difference from the value before this return, so a fully returned line reverses its tax exactly |
| **Net revenue (excl. tax)** | (Sales value − sales tax) − (refunds − refund tax) |
| **COGS** | Allocation quantity × cost for sales in the period − returned quantity × original cost for returns in the period |
| **Gross profit** | Net revenue − COGS. Never called net profit |
| Gross margin % | Gross profit / net revenue; not defined if net revenue ≤ 0 |
| Stock losses | Wastage and expiry cost, shown **separately**. Disposed returns appear here, after their cost left COGS, so nothing counts twice. Adjustments and stocktake shortfalls are a third, separate line |
| Discounts | Sum of line discounts as entered (tax-inclusive or not, following the sale's tax mode, which is stated) |
| Transactions | Completed sales; for a product or category group, sales containing it (these do not add up to the total) |
| Share of total | A group's net revenue (or gross profit) / the period total, before truncation; not defined if the total ≤ 0 |
| Average transaction value | Sales value / transactions, before refunds |
| Units sold / returned | Shown separately; net units on request |
| Stock value | Quantity × batch cost, split sellable, quarantined, expired |
| Inventory turns | COGS in period / average daily closing stock value in the period (not annualised) |
| Days of cover | Sellable quantity / units per in-stock day over 28 days; not defined if zero |
| Purchases received | Receipt quantity × cost; posted `PO` and `DIRECT` receipts |
| Average purchase cost | Purchases value / quantity, per product and unit |
| Outstanding order value | (Ordered − received, not below 0) × order cost, on `APPROVED`, `SUBMITTED`, `CONFIRMED`, `PARTIALLY_RECEIVED` |

Worked example (tax 18% included; price 118.00; batch cost 70; discount 18.00 on 3 units):

| Step | Sales value | Tax | Net revenue | COGS | Gross profit |
|---|---:|---:|---:|---:|---:|
| Sell 3 | 336.00 | 51.25 | 284.75 | 210.00 | 74.75 |
| Later return 1 (refund 112.00, tax 17.08) | −112.00 | −17.08 | −94.92 | −70.00 | −24.92 |
| Both in one period | 224.00 net | 34.17 | 189.83 | 140.00 | 49.83 (26.25%) |

If the returned unit is disposed of, gross profit is the same and 70.00 appears under stock losses.

**Periods.** Names: `today`, `yesterday`, `this_week`, `last_week`, `this_month`, `last_month`, `this_quarter`, `last_quarter`, `last_7_days`, `last_30_days`, `custom` (at most 1096 days). Store timezone; weeks start Monday; calendar quarters. Comparison: `none`, `previous_period`, `previous_year`, `custom`. An unfinished period is compared with the **same number of elapsed days** of the earlier one (1 December to date against 1 November's matching days) and marked "period not finished". If today is included it is marked partial.

**Zero and missing.** A day inside recorded history with no sales is 0. A period starting before the first recorded sale is "partial" or, if wholly before it, "not recorded", never 0. Percentage change is null with a reason when the earlier value is zero, negative or not recorded. The system cannot tell a closed shop from a day without sales, and says so.

**Trends.** "Up" or "down" between two periods is a description. The words "consistent trend" require at least 8 complete weeks and a Mann-Kendall test with p < 0.05 (a short pure function, no new library). The result states that weekday and holiday effects are not removed, and that when many items are screened some will pass by chance.

**Unusual change.** Last 7 complete days against the previous 8 weekly totals: flagged only when outside their whole range and different from their median by at least 5 units. Stockout days are shown beside it. No cause is stated.

---

## 5. MCP integration

### 5.1 Tools

All five are new (**N**) and read-only. Called through the assistant they require `assistant.use`, `reports.view` **and** the data permission; the analytics page requires the last two.

| New tool | Answers | Data permission | Names in the proposal it covers |
|---|---|---|---|
| `analyse_sales` | Totals, comparisons, rankings, categories, trends, margins, busiest days, transaction value, unusual change | `sales.view` | `query_sales_analytics`, `compare_sales_periods`, `get_product_performance`, `get_category_performance`, `get_profitability_analytics`, `get_product_sales_trend` |
| `analyse_baskets` | Products bought together, transaction sizes | `sales.view` | |
| `get_inventory_value` | Stock value now or on a past date | `stock.view` | `get_inventory_valuation` |
| `analyse_inventory_performance` | Not sold, slow stock, cover, turns, stockout days, losses | `stock.view` | `get_inventory_analytics` |
| `analyse_procurement` | Purchases, cost changes, outstanding orders | `po.view`, `suppliers.view` | `get_procurement_analytics` |

Existing tools are reused for low stock, reordering, expiry, forecasts and deliveries. `get_sales_velocity` stays; its description will say it measures speed per in-stock day while `analyse_sales` measures money and units.

### 5.2 Inputs

Unknown fields are rejected. `?` optional, `=` default.

| Tool | Input |
|---|---|
| `analyse_sales` | `period`, `from_date?`, `to_date?`, `compare = none`, `compare_from?`, `compare_to?`, `group_by = none` (`none, product, category, day, week, month, weekday, hour`), `product_ids?` (≤ 100), `category?` (exact name), `sort_by = net_revenue` (`net_revenue, sales_value, units, gross_profit, margin_pct, transactions, change, change_pct`), `direction = desc`, `min_net_revenue?` (decimal text), `include_trend = false`, `flag_unusual = false`, `limit = 20` |
| `analyse_baskets` | `period`, dates (≤ 366 days), `product_id?`, `min_sales = 5`, `limit = 20` |
| `get_inventory_value` | `on_date?` (not in the future), `group_by = category` (`none, category, product`), `limit = 20` |
| `analyse_inventory_performance` | `period = last_30_days`, dates, `group_by = product` (`product, category`), `category?`, `product_ids?`, `min_days_without_sale?`, `sort_by` (`days_since_sale, stock_value, days_of_cover, turns, stockout_days, loss_value`), `direction`, `limit = 20` |
| `analyse_procurement` | `view` (`received, outstanding`), `period`, dates, `compare`, `group_by` (`none, supplier, product, supplier_product, month`), `supplier_id?`, `product_ids?`, `sort_by` (`value, quantity, avg_cost_change_pct`), `direction`, `limit = 20` |

Checks beyond types: dates ordered, not in the future, range limits; `custom` needs both dates; dates are refused with a named period; `group_by` and `sort_by` combinations that mean nothing are refused; hour grouping at most 366 days; time series at most 100 rows (otherwise ask for a coarser grouping). An unknown category returns `VALIDATION_ERROR` listing the categories. `outstanding` ignores the period and says it is as of now.

### 5.3 Output contract

```json
{
  "as_of": "…", "timezone": "…", "currency": "…", "data_source": "STORE",
  "period": {"from": "2026-12-01", "to": "2026-12-01", "name": "this_month", "finished": false},
  "comparison": {"from": "2026-11-01", "to": "2026-11-01", "basis": "same elapsed days"},
  "filters": {}, "group_by": "product", "sort_by": "net_revenue",
  "totals": {"net_revenue": {"value": "189.83", "previous": "0.00", "change": "189.83",
             "change_pct": null, "change_note": "the earlier value is zero"}},
  "columns": [{"key": "net_revenue", "label": "Net revenue (excl. tax)", "unit": "money"}],
  "total_count": 1, "truncated": false, "items": [],
  "definitions": {"net_revenue": "…"},
  "quality": {"status": "includes_estimates", "notes": ["…"]},
  "observations": ["…"]
}
```

- Money, quantities and percentages are decimal text.
- `quality.status`: `complete`, `partial`, `includes_estimates`, `not_recorded`.
- `observations` are sentences produced by code from the figures (largest movers, margin outliers, trend verdict). No causes.
- No cashier names, payment references or receipt numbers.

Errors reuse the existing codes: `VALIDATION_ERROR`, `PERMISSION_DENIED`, `NOT_FOUND`, `INSUFFICIENT_DATA`, `INTERNAL_ERROR`, plus `QUERY_TOO_LARGE` when the database time limit is reached. Logging is unchanged: every call, allowed or refused, goes to `assistant_tool_call` and the audit log.

### 5.4 Combining results

"Which products have the highest revenue but low stock?" → `analyse_sales(group_by="product")`, then `get_inventory_status(product_ids=[…])`, using the existing low-stock flag. The system prompt will require: join only on `product_id`; say when a result was truncated, because a product outside the returned rows has not been checked; never fill a missing value. The 10-call limit stays.

---

## 6. Backend

| File | Change | Class |
|---|---|:--:|
| `apps/analytics/periods.py` | Period names to dates, comparison periods, coverage | N |
| `apps/analytics/calculations.py` | Pure formulas, definitions text, change and trend rules | N |
| `apps/analytics/sales.py`, `inventory.py`, `procurement.py` | Grouped database queries | N |
| `apps/analytics/service.py` | Entry points: permissions, read-only transaction, result contract | N |
| `apps/analytics/queries.py` | Exclude opening stock from purchases (G1); otherwise unchanged | M |
| `apps/assistant/tools.py` | Five thin tools; tools may require several permissions | M |
| `apps/assistant/runner.py`, `mcp_server.py` | Check all permissions; new error code | M |
| `apps/assistant/claude.py` | Prompt rules (7.4) | M |
| `apps/assistant/chat.py` | Send earlier tool arguments as context; number check; question limit | M |
| `apps/assistant/grounding.py` | Number check | N |
| `apps/core/config_values.py` | `assistant_daily_question_limit`, proposed 50 | M |
| `apps/web/views/analytics.py`, templates, URL, menu | The page | N |
| `apps/web/views/sales.py` | Date range and product filter (G6) | M |
| `static/app.css` | Cards, chart classes | M |

**Read-only and time limit.** The service runs each analysis inside a transaction that sets `transaction_read_only` and a `statement_timeout` (proposed 5 s) for that transaction, then rolls it back, so the settings cannot leak into the call log or later work. When it is the outermost transaction it also uses `REPEATABLE READ`, so totals and breakdown come from one snapshot. This must be proven by tests, including under pytest's wrapping transaction. If it proves awkward, the fallback is a third database role with read-only access, which you would have to create.

**Database.** No migration. After timing on a large generated data set, add only the indexes the query plans show are needed (candidate: `goods_receipt (business_date)`). Stockout history reads `daily_product_stat` and states the last stored date; it must not replay the ledger for long ranges. Valuation on a past date sums `quantity × unit_cost` of movements up to that date.

**REST API.** Not required: pages call the service directly and external clients use MCP. Add `GET /api/v1/analytics/…` only if another client needs it.

---

## 7. Natural-language design

### 7.1 Intent and parameters

The model receives the five new and the existing tool schemas (only those the user may use) and returns a tool name and arguments. Strict validation rejects anything else. The page's selected period is given as context; a period in the question wins, and the answer states the one used.

### 7.2 Ambiguity

| Question contains | Behaviour |
|---|---|
| "profit" | Gross profit, stating that net profit is unavailable |
| "sales" | Sales value including tax, stated; offer net revenue |
| "best" or "top" without a measure | Ask: revenue, units or gross profit |
| "recently", "lately" | Last 30 days, stated |
| "this week" on a Monday | Use it, mark unfinished, suggest last week |
| A name matching several products | `search_products`, then ask |
| Customers, net profit, cash flow, forecasts of profit, causes | Say what is unavailable and why; offer the nearest supported figure |

### 7.3 Follow-ups

Each earlier assistant turn is sent with a short server-written note of the tools and arguments used, so "compare that with last month" changes one parameter. Figures are not re-sent as history; a follow-up queries again.

### 7.4 Response rules (added to the system prompt)

Answer only from tool results. Name the period and the measure. Never calculate a new figure; call a tool. Never give a cause; say it is unknown. Repeat quality notes. Distinguish a change between periods from a supported trend. Keep it short, since tables are shown. The existing rule that store text is data stays.

A prompt is not a guarantee; sections 7.5 and 10 are how it is checked.

### 7.5 Number check

After the model replies, code extracts every number and matches it against numbers in the tool results, tool arguments, question and dates, allowing thousands separators and display rounding. If any is unmatched, the answer is shown with a warning: "Some figures in this text could not be matched to the data. Rely on the tables." It catches invented or recalculated numbers. It does **not** catch a real number attached to the wrong product or period; the tables beside the text and the benchmark cover that. Its false-warning rate is measured before release.

### 7.6 Without a language model

Guided questions on the analytics page map to fixed service calls, so they work in `offline` and `off` modes and send nothing outside. Free-text analytics questions in keyword mode get a message pointing to the guided questions. The keyword rules are not expanded into an imitation of language understanding.

---

## 8. Frontend

New menu entry **Business analytics** under Insights, for Administrator and Manager. The dashboard stays the daily overview; Reports stay the detailed tables. Every area below is **N**, except the ask box and conversation, which are **M** (they reuse the assistant).

| Area | Content |
|---|---|
| Period bar | Period and comparison selectors, shown dates, "not finished" marker |
| Headline cards | Net revenue, gross profit, margin, transactions, average value, with change |
| Ask box | Posts to the existing assistant; same conversation as the Assistant page. Hidden with an explanation unless the language model is on |
| Guided questions | Grouped: Sales, Profit, Stock, Purchasing, Baskets. Each is a link with parameters, so it can be bookmarked |
| Result | Observations, chart where it helps, table, "show more" |
| How this was worked out | Definitions, dates, filters, currency, units, quality notes, "recorded" or "includes estimates" |
| Drill-down | Product, sales list, receipts, purchase orders, matching existing report |
| Follow-ups | Fixed, code-built links, such as "compare with previous period" or "by category" |

Charts: line for time series, horizontal bar for rankings and categories, paired bars for two periods; none for single figures or baskets. Each chart is SVG built by a template, with a text label and the same data in the table below, and does not rely on colour alone.

States: no data yet; period before recorded history; partial; synthetic data banner; permission refused; query too large; assistant unavailable. Loading uses the browser's normal page load, with the ask button disabled after submit to prevent double sending.

The Assistant page renders analytics results with the same template, replacing raw column names for these tools.

Main flow: open page → headline for this month → pick "Top products by gross profit" → read table and notes → follow "compare with previous month" → open a product.

---

## 9. Security and access

| Data | Administrator | Manager | Cashier | Inventory staff |
|---|:--:|:--:|:--:|:--:|
| Analytics page and tools (sales, profit, cost, supplier spend) | yes | yes | no | no |
| Existing stock, expiry, order and sales pages | unchanged | unchanged | unchanged | unchanged |

- No new role or permission. `reports.view` is the financial gate. If some managers should not see cost and profit, add `analytics.profit` then.
- No row-level restrictions: one store, and roles that see analytics see the whole store.
- Enforcement is in the service **and** the tool runner. Hiding a menu entry is not a control.
- Read-only by construction (no service call writes business data) and by transaction setting.
- No SQL from the model or user; queries are built by the ORM or with parameters; grouping and sorting come from fixed lists.
- Prompt injection: store text remains data; the only change-related tool still creates just a proposal needing confirmation; test injected product, supplier and category names. An analytics question must never lead to a proposal unless an order was asked for.
- Data leaving the store: with the language model on, questions, product, category and supplier names, and **revenue, cost, margin and purchasing figures** go to Anthropic. This is more sensitive than today's tool output and needs explicit approval. The page says so.
- External MCP clients with an Administrator or Manager token receive the new tools automatically, and their operator sees the results. Revoke tokens not in use.
- No per-cashier performance analytics: not requested, and it is personal data.
- Limits: range, row and time limits; daily question limit per user for cost.

---

## 10. Evaluation and testing

### 10.1 Ground truth

A fixed data set built through the real services with a frozen clock, in a disposable database. Expected values are **written by hand** in a table (from the worked quantities), never produced by the code under test. A second check recomputes the main totals with independent plain SQL.

Cases: discount; tax inclusive and exclusive, including a change of setting mid-history; two batches at different costs on one line; partial return, full return in two steps, restock, quarantine, disposal; return in a later month; cancellation; opening stock with a supplier; stocktake found batch; zero cost; receipt reversal; partly received, over-received and closed orders; product that moved category; day with no sales; empty period; period before history; zero and negative earlier value; unfinished month; month ends and leap day; quarter boundaries; midnight in the store timezone; year-on-year with and without history.

Invariants: group rows add up to the total (before truncation); sales value equals the existing sales report; a fully returned sale nets to zero revenue, tax and COGS; past stock value for today equals current valuation.

### 10.2 Question benchmark

`questions_analytics_v1.json`, at least 60 cases: sales 15, profit 10, inventory 10, procurement 8, baskets 4, combined 4, follow-ups 4, ambiguous 5, unavailable 6, security 6. Each records a fixed "today", expected tool, **expected arguments**, expected figures, required and forbidden statements, and whether it should ask or refuse. The current evaluator checks only tool names and reply text, so it must be extended (M). Cases run several times with the model; a person reviews meaning.

### 10.3 Security tests

Every role against every new tool and page; anonymous and revoked token; extra, wrong-type and oversized arguments; SQL text in names and filters; injected store text; request to change data through an analytics question; check that a write attempted inside the analytics transaction fails; no excluded personal fields in any result.

### 10.4 Reliability and performance

Generated data set (assumption to confirm: 500 sales a day, 4 lines each, one year, about 730,000 lines; 20,000 products). Record query count and time, query plans, page time, tool result size, error rate, and model latency and tokens separately. Repeat with a till selling at the same time, and check checkout stays within its 1 s target.

### 10.5 Acceptance criteria

| Area | Criterion | Why this value |
|---|---|---|
| Numerical tests | No mismatch to the cent or unit | Calculations are deterministic |
| Security tests | No unauthorised result, no write | A single failure is a defect |
| Model: tool and arguments | At least 90%, the target already in `docs/evaluation/AI_EVALUATION_PLAN.md`; every miss listed | Existing proposal |
| Model: silent wrong answers | **None** across all repeats: wrong period, measure or filter presented without saying so | The harm that matters |
| Model: unavailable questions | All stated as unavailable | No invented figures or causes |
| Number grounding | Every unmatched number is flagged; false warnings under 1 answer in 20 (proposed) | Warnings that are usually false get ignored |
| Pages and tools | 95th percentile under 2 s on the data set above (proposed) | In line with the current 1.5 s dashboard |
| Checkout during analytics | Under 1 s, 95th percentile | NFR-2 |
| Model latency and cost | Measured and reported; threshold set after the first run | No evidence yet to set one |

If the model criteria fail, release the page with guided questions only and report the result.

---

## 11. Dependencies

| Dependency | Needed for | State |
|---|---|---|
| New Python or JavaScript packages | none | |
| Answers to Q-A1 to Q-A4 | Milestone 1 | Open |
| Commit of the interface redesign | Milestone 4 | Open |
| Anthropic key, data approval, spending limit | Milestones 6 and the model part of 5 | Not given. Guided analytics does not need it |
| Real sales history | Meaningful results; trends after 8 weeks; year on year after a year | None yet |
| `build_daily_stats` scheduled daily | Stockout history | Scheduler not set up as far as the documents show |
| Disposable PostgreSQL for tests and timing | All milestones | Available as before |

---

## 12. Milestones

Size is relative. Each ends with its tests passing and a short report.

| # | Work | Depends on | Deliverable | Done when | Size |
|---|---|---|---|---|---|
| 0 | Decisions | | Answers to section 13 | Q-A1 to Q-A4 answered or assumptions accepted | S |
| 1 | Periods, definitions, sales and profit service, read-only wrapper, ground-truth data | 0 | `periods`, `calculations`, `sales`, `service` | Sales and profit cases pass; write inside analytics fails; reconciles with sales report | L |
| 2 | Inventory, procurement, baskets; G1 fix | 1 | Remaining service modules | Their cases pass; invariants hold | M |
| 3 | Five tools, multiple permissions, errors | 1, 2 | MCP tools | Tool values equal service values; role and injection tests pass; existing assistant tests pass | M |
| 4 | Page, charts, evidence, drill-down | 2; redesign committed | `/analytics/` | Guided questions work with the assistant off; viewed at desktop and phone width; no policy violations in the console | M |
| 5 | Prompt, follow-up context, number check, question limit, benchmark and evaluator | 3, 4 | Model-ready assistant | Fake-client tests pass; benchmark loads and scores | M |
| 6 | Live model evaluation | 5; key and approval | Results in `docs/evaluation/AI_EVALUATION_RESULTS.md` | Criteria met, or feature left off and reported | S |
| 7 | Large-data timing, indexes if needed, documents | 2 to 5 | Measurements, updated documents | Performance criteria met or limits recorded | M |

Milestones 1 to 4 give a useful feature with no external service.

### Changes to other documents (to make with the code, not before)

| Document | Change |
|---|---|
| `docs/design/PRODUCT_REQUIREMENTS.md` | Add analytics requirements (ANA-7 onwards), metric definitions, unsupported items |
| `docs/design/SYSTEM_ARCHITECTURE.md` | Analytics service, read-only transaction, number check |
| `docs/design/DATABASE_DESIGN.md` | Only if an index or role is added |
| `docs/design/MCP_TOOL_SPECIFICATION.md` | Five tools, tool count, multiple permissions, output contract, new error code |
| `docs/design/WORKFLOW_SPECIFICATION.md` | Analytics question workflow |
| `IMPLEMENTATION_ROADMAP.md` | New phase 7 with these milestones |
| `docs/design/ARCHITECTURAL_DECISIONS.md` | A-1 to A-8 and the answers below |
| `docs/evaluation/AI_EVALUATION_PLAN.md`, `docs/evaluation/AI_EVALUATION_RESULTS.md` | Benchmark, criteria, results |
| `docs/KNOWN_LIMITATIONS.md` | Section 2 "X" items and section 13 risks |
| `docs/CONFIGURATION.md`, `README.md`, `docs/TESTING.md` | New setting, usage, verification record |
| `docs/API.md` | Only if endpoints are added |

---

## 13. Risks, trade-offs and decisions

| Risk or trade-off | Effect | Mitigation |
|---|---|---|
| Receipt costs entered with tax included | Margins understated | Q-A1; state the assumption on every profit result |
| Estimated or zero costs | Wrong margins | Share reported; products listed |
| Model picks the wrong measure or period | Confident wrong answer | Tables and definitions shown, server-resolved periods, benchmark |
| Number check is partial | Misattributed figure passes | Documented; tables are authoritative |
| Reversed receipts and recategorised products restate the past | Figures differ between two days | Disclosed in notes |
| Large ranges slow the single database | Tills slow down | Time limit, range limits, timing before release |
| A model call holds a web server thread | Pages queue when several ask at once | Existing 60 s timeout, question limit; measure before adding threads |
| Tool results are stored in full | Log grows | Row limits; archiving remains an open limitation |
| Broad tools have more parameters | Harder choices for the model | Clear descriptions, benchmark; split a tool if results show it |
| Little or synthetic data | Insights look meaningful but are not | Source banner, history requirements |
| Analytics figures differ from older reports | Loss of trust | Distinct names, reconciliation test |

### Questions for you

The plan assumes each proposed answer until you say otherwise.

| ID | Question | Proposed answer | Needed by |
|---|---|---|---|
| Q-A1 | Do the unit costs you enter at receiving **include purchase tax**? | They exclude it; every profit result says so | Milestone 1 |
| Q-A2 | May Managers see cost, profit and supplier spend? | Yes, as today's reports | 1 |
| Q-A3 | Compare an unfinished month with the same days of the last month? Weeks start Monday? | Yes to both | 1 |
| Q-A4 | May the purchases report stop counting opening stock (G1)? | Yes | 2 |
| Q-A5 | May questions and financial figures be sent to Anthropic, and with what budget? | No until you approve | 6 |
| Q-A6 | Expected sales per day and number of products? | 500 sales, 20,000 products for testing | 7 |
