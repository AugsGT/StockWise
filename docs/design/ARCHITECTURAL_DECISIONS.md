# Architectural decisions, assumptions and open questions

Decisions made while building, on top of the planning documents. Each records what was
chosen and what follows from it. Section 3 lists what only the store owner can decide.

## 1. Structure and technology

| # | Decision | Consequence |
|---|---|---|
| D1 | Django templates and small plain JavaScript, as `docs/design/SYSTEM_ARCHITECTURE.md` specifies. The build directive allowed another choice only if the documents said so, and they do. HTMX was not needed. | No Node toolchain or build step. Only the till (`static/pos.js`) is script-driven. |
| D2 | A modular monolith: one app per domain in `apps/`. A small `core` app holds errors, settings, idempotency and the clock. | Views and API endpoints are thin and call the same service functions. |
| D3 | A custom user model with one role per user. The Django admin site is not installed. | Nothing can edit stock or history around the services. |
| D4 | Receiving is in `procurement/receiving.py`; the only code that changes balances is `inventory/ledger.py`. | One place to review for stock correctness. |
| D5 | Database grants are applied by a `post_migrate` handler (`core/db_roles.py`). | Test and application databases always match. A new table is read-insert-update for the runtime role unless listed as append-only, deletable or read-only. |
| D6 | Constraints and triggers live in `apps/inventory/sql/stock_integrity.sql`. Triggers only reject; they never write. | The rules hold even for code that bypasses the services. They assume the default `READ COMMITTED` isolation. |
| D7 | Waitress serves the application; WhiteNoise serves static files. | Works on Windows and Linux without another server. TLS needs a reverse proxy. |
| D8 | No background worker or task queue. Scheduled work is management commands run by the operating system's scheduler. | If the scheduler is not set up, expiry alerts and forecasts go stale. The dashboard shows when each job last ran. |
| D9 | Database connections are reused for 10 minutes, with a health check, when debug is off. | Barcode lookup fell from about 220 ms to 23 ms. Each server thread keeps one connection. |

## 2. Business rules chosen during implementation

| # | Rule | Consequence |
|---|---|---|
| B1 | Inventory staff may view purchase orders; cashiers see all sales. | Needed to receive deliveries and to process returns of another cashier's sale. |
| B2 | Opening stock and receipts without a purchase order need a manager. | |
| B3 | Cashier discount, cashier refund, staff wastage and over-delivery limits default to 0. | A manager is needed until the owner raises them in Settings. |
| B4 | An action above a user's limit is refused with `APPROVAL_REQUIRED`; there is no approval queue. | The manager performs the action under their own sign-in. |
| B5 | Delivery references are compared in upper case without surrounding spaces. | `dn-7` and ` DN-7 ` are the same delivery. |
| B6 | A receipt can be reversed only while each of its batches has no later movement, even if later movements cancel out. | Otherwise use a stock adjustment with a reason. |
| B7 | Supplier fill rate is averaged over order lines, not over units. | Units of different products are not added together. |
| B8 | Whether a product was on sale on a past day comes from its activation history in the audit log. | Days before activation are not counted as zero demand. |
| B9 | Inventory staff do not see sales totals or stock value on the dashboard. | |
| B10 | Reviewing stocktake differences writes its own audit event (`stocktake.reviewed`). | |

## 3. Forecasting

| # | Decision | Consequence |
|---|---|---|
| F1 | The price feature is the last selling price seen up to the forecast day. The plan proposed catalogue price history from the audit log. | The same feature works for public data, which has no catalogue. A price change with no sale yet is not seen. |
| F2 | The lead-time comparison uses 3 days, today onwards, and leaves invalid days out of both forecast and actual. | |
| F3 | Rows are scored only where the moving average exists; the same-weekday baseline falls back to it. | All methods are scored on the same rows. |
| F4 | Training needs 182 days of history. | A new store uses the moving average for about six months. |
| F5 | Forecasts made on the target day itself count in the accuracy report. | Today's forecast is made before today's sales, from data up to yesterday. |
| F6 | Only a model trained on store data that passes its gates becomes active. Public and synthetic runs stay candidates. Switching a model off needs `po.approve`. | |
| F7 | Models are stored as text in `model_run.artifact`. | Backups include them. No model files to manage. |
| F8 | A censoring check compares errors with stockout days excluded. | Reports show how sensitive the result is to lost sales. |
| F9 | Demonstration data sets `data_source` to `SYNTHETIC`. | Reports and the assistant say the figures are synthetic. |

## 4. Assistant and MCP

| # | Decision | Consequence |
|---|---|---|
| A1 | One MCP server (the SDK's low-level server) serves both the assistant page, in process, and external clients over stdio. | One set of schemas, permissions and logs. |
| A2 | Three modes: `offline` (default, keyword matching, labelled "not AI"), `anthropic`, `off`. | The application is fully usable and testable without a key. |
| A3 | `anthropic` mode is a manual tool loop on the Messages API with model `claude-opus-5-5`, at most 10 tool calls per question, and the provider's default refusal fallback. | It has only been tested against a fake client. No live call has been made. |
| A4 | The only tool that proposes a change creates a 15-minute proposal. Confirmation is a separate, CSRF-protected action by the same user and is not a tool. | A model, or text injected into store data, cannot create, approve or send an order. |
| A5 | Cleared conversations are archived, not deleted. Tool calls are append-only. | History remains reviewable. |
| A6 | A proposal is refused on confirmation if products, costs or the supplier changed since it was shown. | The user confirms exactly what they saw. |

| A7 | A shortage is investigated by fixed rules (`docs/history/AI_INVESTIGATION_REVIEW.md`). Amended by A13 | Repeatable and testable; explanations not in the rules are not found |
| A8 | No investigation tables | The tool-call log holds each result. Nothing to list or assign |
| A9 | The 14 days before yesterday are compared with the 14 before them | A change older than four weeks looks normal |
| A10 | Overdue and unsent orders stay counted by the reorder formula; the investigation flags them | The formula and the reorder page are unchanged |
| A11 | Personal tokens cannot confirm a proposal, approve an order or record it sent | Scripts that did this now need a session |
| A12 | A proposal is refused if another order for its products appeared after it | Ask for a new proposal |
| A13 | The local model may recognise a shortage question and name optional checks; code decides every finding and writes the report (`docs/design/AI_IMPLEMENTATION_SPECIFICATION.md`) | Free wording works; the model cannot state a figure or conclusion |

### Business analytics

| # | Decision | Consequence |
|---|---|---|
| N1 | The model's tool choice and validated arguments are the intent and parameters | No separate parser and no generated SQL |
| N2 | One service for tools and pages | Same figures and permissions everywhere |
| N3 | The server resolves period names | The model does no date arithmetic |
| N4 | Five broad tools | "Revenue and margin" is one call; each tool has more parameters |
| N5 | Live tables, plus stored daily statistics for stockouts | Stockouts need `build_daily_stats` to be current. Speed on large data is not measured |
| N6 | No migration | Nothing back-filled |
| N7 | SVG charts built on the server | No chart library; passes the content security policy |
| N8 | One conversation shared with the Assistant page | One chatbot |
| N9 | Guided questions first | The page works with no language model and sends nothing out |
| N10 | Every profit and cost result says costs exclude purchase tax, as the owner confirmed | See Q-A1 below |

| Question of the plan | Answer applied |
|---|---|
| Q-A1: do unit costs include purchase tax? | **Excluded, confirmed by the owner.** The receiving, order and supplier forms take a free unit cost; no field, label or calculation concerns purchase tax, so the code alone could not settle it. The owner confirmed costs are entered without purchase tax. Every profit, stock value and purchasing result states this, and no adjustment is made. The system still does not enforce it: a cost entered with tax would not be detected |
| Q-A2: may managers see cost, profit and supplier spend? | Yes, as in the existing reports (`reports.view`) |
| Q-A3: unfinished periods and week start | Same elapsed days; weeks start Monday |
| Q-A4: stop counting opening stock as purchases | Done, also in the existing purchases report |
| Q-A5: send questions and figures to Anthropic | Not approved. Provider stays `offline`; no external call was made |
| Q-A6: expected volume | Used only as a synthetic load-test assumption; the test has not been run |

## 5. Security choices

- Sign-in locks an account for 15 minutes after 5 failures.
- Sessions end after 8 idle hours. API tokens last 90 days, are stored hashed and are only for roles that may use the assistant.
- Content Security Policy `default-src 'self'` with no inline script or style. The signed-in API documentation page is exempt because it loads its viewer from a public CDN.

## 6. Open questions for the owner

None blocks use; each has a working assumption.

| Question | Working assumption |
|---|---|
| Country, currency and timezone? | Set by `STORE_CURRENCY` and `STORE_TIMEZONE`; no default currency. |
| Is the shelf price tax inclusive, and is a legal invoice format required? | Inclusive (a setting), one rate per product. **No legal invoice compliance is claimed.** |
| Must receipt numbers be gapless? | No: unique and increasing, gaps possible. |
| Return window and approval limits? | 7 days; limits 0. |
| May returned perishables be put back on sale? | No, unless enabled per product. |
| Is real sales history available to import? | No importer exists. Forecasting starts from sales recorded here. |
| May store data be sent to a language-model provider, and with what budget? | No. The assistant runs in keyword mode. |
| Card terminal, receipt printer, accounting export? | None integrated. Card payments are recorded by reference only. |
