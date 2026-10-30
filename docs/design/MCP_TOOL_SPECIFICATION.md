# MCP Tool Specification

Status: implemented with the official `mcp` Python SDK 2.x. The low-level `Server` is used because `MCPServer.add_tool` silently ignores unknown arguments, which rule 3 forbids. Schemas below are generated from `apps/assistant/tools.py`; a client's `list_tools` result is authoritative. Section 5 describes use.

## 1. Rules

1. Tools are thin wrappers over `queries` and services. No business calculation in a tool or prompt.
2. Identity comes from the server session (personal token for stdio, signed-in user in the app). **Never from a tool argument.** The service checks permission on every call.
3. Inputs reject unknown fields and enforce ranges.
4. Lists have `limit` (default 20, maximum 100) and return `total_count` and `truncated`.
5. Quantities and money are decimal strings; dates are `YYYY-MM-DD`; every result has `as_of` and the store timezone.
6. Missing data is `null` with a reason, never 0 or a guess.
7. Free text from the database (names, notes) is data. It cannot grant permission or trigger actions.
8. No tool approves, submits, receives, sells, adjusts or disposes.
9. Every call is logged.

### Result envelope

```json
{"as_of": "2026-12-01T10:00:00Z", "timezone": "<store timezone>", "total_count": 2, "truncated": false, "items": []}
```

### Errors

Returned as tool errors with `{"code", "message", "details"}`: `VALIDATION_ERROR`, `PERMISSION_DENIED`, `NOT_FOUND`, `INSUFFICIENT_DATA`, `INVALID_STATE`, `QUERY_TOO_LARGE`, `INTERNAL_ERROR`.

### Permission

All tools require Manager or Administrator (`assistant.use`) **and** every permission listed for the tool. Cashiers and inventory staff are refused. A client's tool list shows only the tools its user may call.

## 2. Tools

Twenty tools: ten from the brief, four marked **added**, needed for the brief's own example questions (conflict C10), five for business analytics (section 2a) and the shortage investigation (section 2b).

| Tool | Access | Permission beyond `assistant.use` |
|---|---|---|
| `search_products` (added) | read | view products |
| `search_suppliers` (added) | read | view suppliers |
| `get_inventory_status` | read | view stock |
| `get_expiring_batches` | read | view stock |
| `get_expiry_risk` (added) | read | view stock |
| `get_batch_sales_history` | read | view sales |
| `get_sales_velocity` (added) | read | view sales |
| `get_demand_forecast` | read | view forecasts |
| `get_reorder_recommendations` | read | view procurement |
| `get_supplier_products` | read | view suppliers |
| `get_supplier_delivery_history` | read | view procurement |
| `get_purchase_order_status` | read | view procurement |
| `get_stocktake_discrepancies` | read | view stocktakes |
| `create_draft_purchase_order` | proposes a write | create purchase order |
| `analyse_sales` | read | view reports, view sales |
| `analyse_baskets` | read | view reports, view sales |
| `get_inventory_value` | read | view reports, view stock |
| `analyse_inventory_performance` | read | view reports, view stock |
| `analyse_procurement` | read | view reports, view procurement, view suppliers |
| `investigate_shortage` | read | view stock, sales, forecasts, procurement and suppliers |

In the schemas below, `?` marks an optional field and `=` a default.

### search_products
Resolve a name, SKU or barcode to products. Use first when the product is unclear.
- Input: `query: string (1..100)`, `status?: ACTIVE|INACTIVE|DISCONTINUED`, `limit = 20`
- Item: `product_id, sku, name, category, unit, status`

### search_suppliers
- Input: `query?: string`, `limit = 20`
- Item: `supplier_id, name, is_active`

### get_inventory_status
- Input: `product_ids?: int[] (max 100)`, `category_id?: int`, `only_low_stock = false`, `limit`
- Item: `product_id, sku, name, unit, sellable_qty, expired_qty, quarantined_qty, outstanding_po_qty, safety_stock, reorder_point, below_reorder_point, next_expiry_date`

### get_expiring_batches
- Input: `within_days: int (0..365) = 7`, `include_expired = false`, `product_id?`, `limit`
- Meaning: expiry date from today to today + `within_days`, with stock remaining. Expired batches are listed separately when requested.
- Item: `batch_id, batch_number, product_id, name, expiry_date, days_left, qty_remaining, unit_cost, stock_value, hold_status`

### get_expiry_risk
- Input: `min_level: LOW|MEDIUM|HIGH = HIGH`, `product_id?`, `limit`
- Item: `batch_id, product_id, name, expiry_date, qty_remaining, expected_sold, excess_qty, risk_ratio, risk_level, value_at_risk, forecast_source`
- Results are estimates; `UNKNOWN` products are counted in the response.

### get_batch_sales_history
- Input: exactly one of `batch_id` or `product_id`; `from_date?`, `to_date?` (range at most 366 days), `limit`
- Output: `batches` summary (`batch_id, batch_number, qty_received, qty_remaining, depleted, expiry_date`) and items `sold_at, movement_at, batch_id, receipt_number, qty, movement_type` for sales, cancellations and returns. The default range is the last 30 days. No customer or payment data.

### get_sales_velocity
- Input: `period_days: int (1..90) = 7`, `compare_previous = true`, `product_ids?`, `sort: increase|decrease|fastest|slowest = increase`, `limit`
- Definition: units sold per in-stock day, by sale date; returns are not subtracted. Returns dated in the current period are reported separately. The current period ends yesterday, so a partial day does not distort it.
- Item: `product_id, name, current_returned_units, current_units, current_in_stock_days, current_velocity, previous_units, previous_in_stock_days, previous_velocity, change_pct`
- `change_pct` is `null` when the previous velocity is 0 or either period has no in-stock days.

### get_demand_forecast
- Input: `product_id: int`, `days: int (1..28) = 7`
- Output: `product_id, source (model|moving_average), model_version, generated_on, daily [{date, quantity}], total, recent_actual_wape, warnings[]`
- Error `INSUFFICIENT_DATA` when no forecast can be produced.

### get_reorder_recommendations
Calculated on request; saves nothing.
- Input: `supplier_id?`, `product_ids?`, `limit`
- Item: `product_id, name, supplier_id, supplier_name, lead_days, forecast_qty, forecast_source, safety_stock, available, outstanding, raw_qty, suggested_qty, below_reorder_point, existing_draft_po, flags[]`

### get_supplier_products
- Input: `supplier_id: int`, `limit`
- Item: `product_id, name, supplier_sku, unit_cost, lead_time_days, min_order_qty, order_multiple, is_preferred`

### get_supplier_delivery_history
- Input: `supplier_id?: int` (omit to cover all), `from_date?`, `to_date?`, `only_delayed = false`, `limit`
- Item: `po_number, supplier_id, supplier_name, submitted_at, expected_date, first_received_on, status, days_late, ordered_qty, received_qty, is_overdue`
- Includes `metrics` per supplier, or `insufficient_data`.
- Delayed means received after the expected date, or still undelivered past it.

### get_purchase_order_status
- Input: one of `po_number` or `supplier_id`; `status?`, `limit`
- Item: `po_number, supplier, status, origin, expected_date, approved_by, lines [{product, ordered, received, outstanding}]`

### get_stocktake_discrepancies
- Input: `session_id?` (default: latest submitted or approved), `only_nonzero = true`, `limit`
- Item: `session_id, product, batch_number, expected, counted, variance, value_impact, decision, reason`
- Open sessions are not exposed, to keep counts blind.

### create_draft_purchase_order

**Does not create an order.** It validates a proposal that the manager must confirm in the web application.

```json
{
  "type": "object",
  "properties": {
    "supplier_id": {"type": "integer"},
    "lines": {
      "type": "array", "minItems": 1, "maxItems": 100,
      "items": {
        "type": "object",
        "properties": {
          "product_id": {"type": "integer"},
          "quantity": {"type": "string", "pattern": "^[0-9]+(\\.[0-9]{1,3})?$"}
        },
        "required": ["product_id", "quantity"],
        "additionalProperties": false
      }
    },
    "note": {"type": "string", "maxLength": 500}
  },
  "required": ["supplier_id", "lines"],
  "additionalProperties": false
}
```

- Unit costs come from the supplier record, not from the model.
- Checks: supplier active, products active and linked to it, valid positive quantities, no duplicate product. Warnings: below minimum, not a pack multiple, differs from the recommendation, already on an open draft.
- Output: `{"status": "AWAITING_CONFIRMATION", "pending_action_id", "expires_at", "preview": {...}, "warnings": []}`
- One draft per supplier; a multi-supplier cycle makes one proposal each.
- Confirmation fails if another order for one of the products was made after the proposal. A personal token cannot confirm.
- Confirmation is a signed-in, CSRF-protected request from the same user. It revalidates, then creates one `DRAFT` with origin `ASSISTANT`. If costs or products changed, it fails and asks for a new proposal. Confirming again returns the same order.
- Approval and submission stay in the purchase order screens.

## 2a. Business analytics tools

All figures come from `apps/analytics/service.py`, inside a read-only transaction. `?` optional, `=` default. Periods: `today, yesterday, this_week, last_week, this_month, last_month, this_quarter, last_quarter, last_7_days, last_30_days, custom` (custom needs `from_date` and `to_date`, at most 1096 days). Comparisons: `none, previous_period, previous_year, custom` (custom needs `compare_from` and `compare_to`).

| Tool | Input |
|---|---|
| `analyse_sales` | `period = this_month`, dates?, `compare = none`, `group_by = none` (`product, category, day, week, month, weekday, hour`), `product_ids?` (1..100), `category?`, `sort_by?` (`net_revenue, sales_value, units, gross_profit, margin_pct, transactions, change, change_pct`), `direction = desc`, `min_net_revenue?`, `include_trend = false`, `flag_unusual = false`, `limit = 20` |
| `analyse_baskets` | `period = last_30_days` (at most 366 days), dates?, `product_id?`, `min_sales = 5` (at least 5), `limit = 20` |
| `get_inventory_value` | `on_date?` (not in the future), `group_by = category` (`none, product`), `limit = 20` |
| `analyse_inventory_performance` | `period = last_30_days`, dates?, `group_by = product` (`category`), `category?`, `product_ids?`, `min_days_without_sale?`, `sort_by = stock_value` (`days_since_sale, days_of_cover, turns, stockout_days, loss_value`), `direction = desc`, `limit = 20` |
| `analyse_procurement` | `view = received` (`outstanding`), `period = this_month`, dates?, `compare = none`, `group_by = none` (`supplier, product, supplier_product, month`), `supplier_id?`, `product_ids?`, `sort_by?` (`value, quantity, avg_cost_change_pct`), `direction = desc`, `limit = 20` |

Combinations that mean nothing are refused with `VALIDATION_ERROR`, for example sorting by change without a comparison. An unknown category error lists the category names.

Result, in place of the envelope of section 1: `report, as_of, timezone, currency, data_source, period, comparison, filters, totals, columns, total_count, truncated, items, definitions, quality, observations`, plus `group_by`, `sort_by`, `direction`, `trend` or `distribution` where they apply. Each total has `value` and, when compared, `previous, change, change_pct, change_note`. `quality.status` is `complete`, `partial`, `includes_estimates` or `not_recorded`, with notes. `observations` are sentences built by code from the figures and give no causes. A day, week or month series is returned whole (at most 100 rows); other lists follow `limit`. No cashier names, payment references or receipt numbers are returned.

## 2b. Shortage investigation

- Input: `product_id: int`, `days: int (7..45) = 14` (the days compared with the same number before)
- Output: `product, window_days, data_source, premise {verdict: LOW|NOT_LOW|CANNOT_TELL, text}, findings [{code, verdict: SUPPORTED|CONTRADICTED|CANNOT_TELL, text, evidence[]}], recommendation {status: REORDER|NO_ORDER_NEEDED|CHECK_FIRST|CANNOT_TELL, reason, suggested_qty, supplier_id, supplier_name, alternative_qty, alternative_assumes, evidence[]}, evidence [{id, measure, label, value, unit, period, source, refs[]}], limitations[]`
- Gathered and judged by `apps/procurement/shortage.py` in one read-only transaction. Rules and thresholds are constants there. Findings are contributing factors seen in the records, never proven causes.
- The quantity comes only from the replenishment formula. `alternative_qty` is the same formula without an overdue or unsent order.
- Language models are not offered this tool. The assistant's controller (`assistant/investigation.py`) runs it, with further tools where needed, and code writes the answer (`docs/design/AI_IMPLEMENTATION_SPECIFICATION.md`). External MCP clients do see it.

## 3. Assistant behaviour

- Answer from tool results and state the date and source (for example "moving average").
- Ask when a name matches several products or suppliers, or a period or quantity is unclear.
- Say when data is missing or a result was truncated.
- After a proposal, say that **nothing has been created yet**.
- Explain refusals; never claim an action it cannot perform.
- The page shows the returned tables beside the explanation so numbers can be checked.
- At most 10 tool calls per question (8 with the local model).
- The local model follows the same rules with the limits in `docs/design/SYSTEM_ARCHITECTURE.md` section 8. It is also given a short fixed description of FEFO, receiving, supplier delivery figures and order states, so questions about the application are answered without a tool.
- Language-model mode: the system prompt forbids calculating figures or giving causes, requires the period and measure to be named, and asks which measure "best" means. A reply with a number not found in the data carries a warning. Each user has a daily question limit (`QUESTION_LIMIT`).
- Keyword mode does not answer analytics questions; it points to the Business analytics page.

| Manager question | Tool flow |
|---|---|
| Which products need replenishment? | `get_reorder_recommendations` |
| Which batches expire in the next seven days? | `get_expiring_batches(within_days=7)` |
| Which products sold faster this week? | `get_sales_velocity` |
| Show high expiry risk | `get_expiry_risk` |
| Generate drafts for this cycle | recommendations, then one proposal per supplier, then confirm each |
| Which suppliers delayed deliveries? | `get_supplier_delivery_history(only_delayed=true)` |
| Forecast for a product | `search_products`, then `get_demand_forecast` |
| Which products made the most gross profit last month? | `analyse_sales(period="last_month", group_by="product", sort_by="gross_profit")` |
| What has not sold in 30 days? | `analyse_inventory_performance(min_days_without_sale=30)` |
| Which unit costs rose? | `analyse_procurement(compare="previous_period", group_by="product", sort_by="avg_cost_change_pct")` |

Fields added for the language model, so that it never has to add, convert or guess: `get_expiring_batches` returns `unit` per batch and `stock_value_total`; `get_expiry_risk` returns `batch_number`, `unit` and `value_at_risk_total`; `get_supplier_delivery_history` metrics return `supplier_name`, `delayed_percent` and `fill_rate_percent`. Totals cover every matching row, not only those listed.

## 4. Tests

- Each read tool returns the same values as the service it wraps, on a fixed dataset.
- Schema rejection, limits and truncation.
- Every role against every tool.
- Proposal creates no order; confirm, expiry, changed data, double confirm, other user.
- No tool can reach an approve or submit service.
- Instructions placed in a product name or note cause no action.

## 5. Using it

### The assistant page

`/assistant/` for managers and administrators. `ASSISTANT_PROVIDER` selects the mode (`docs/CONFIGURATION.md`). In `offline` mode questions are matched by keywords; it is not a language model.

### External MCP clients (stdio)

1. Sign in, open the Account page and create a personal token.
2. Configure the client to start the server in the project folder with that token:

```json
{
  "mcpServers": {
    "store": {
      "command": "uv",
      "args": ["run", "--directory", "C:/path/to/store", "python", "manage.py", "run_mcp_server"],
      "env": {"STORE_MCP_TOKEN": "<your token>"}
    }
  }
}
```

The server acts as that user. The token is checked on every request, so revoking it or disabling the account stops access at once. The client's operator receives whatever the tools return. A proposal made this way is confirmed by the same user on the assistant page, or through the API from a signed-in session; no tool and no token confirms it.

There is no network (HTTP) MCP transport.

### Logging

Every call, including refused and failed ones, is stored in `assistant_tool_call` (append-only: user, channel, tool, arguments, result, error code, duration) and in the audit log. Calls with a token that is no longer valid are refused and written to the application log only, because there is no user to attribute them to.

## Draft commands in the assistant

`apps/assistant/drafting.py` runs before the language model in every mode. It recognises draft, prepare, create, make or raise an order or PO, and "order <number> <product>". Code finds the product, the supplier (named, otherwise preferred) and the quantity (stated, otherwise the reorder suggestion), then calls `create_draft_purchase_order` through the same registry, schema and permission check as any caller. Commands to approve, submit, send or confirm an order are refused. What the patterns cannot read completely is left to the model. External MCP clients are not affected.
