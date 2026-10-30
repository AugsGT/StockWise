# Database Design

PostgreSQL 17. Status: implemented in Django migrations. Stock rules are in `apps/inventory/sql/stock_integrity.sql`; `tests/test_database_rules.py` and `tests/test_concurrency.py` exercise them. `showmigrations` lists the current migrations.

## 1. Conventions

- `id` bigint identity primary key. Foreign keys use `ON DELETE RESTRICT` unless noted; business records are never deleted.
- `created_at timestamptz`, and `created_by` on documents.
- Quantity `numeric(12,3)`. Money `numeric(12,2)`. Unit cost `numeric(12,4)`. No floats.
- Statuses are text with check constraints.
- Rounding is half-up, per line.
- `business_date` is the date of the event in the store timezone, set by the server when the event is posted. It is never backdated to an earlier event.

## 2. Relationships

```mermaid
erDiagram
    PRODUCT ||--o{ PRODUCT_BARCODE : has
    PRODUCT ||--o{ SUPPLIER_PRODUCT : supplied_as
    SUPPLIER ||--o{ SUPPLIER_PRODUCT : offers
    SUPPLIER ||--o{ PURCHASE_ORDER : receives
    PURCHASE_ORDER ||--|{ PO_LINE : contains
    PURCHASE_ORDER |o--o{ GOODS_RECEIPT : fulfilled_by
    GOODS_RECEIPT ||--|{ GOODS_RECEIPT_LINE : contains
    PO_LINE |o--o{ GOODS_RECEIPT_LINE : matched
    GOODS_RECEIPT_LINE |o--o| BATCH : creates
    BATCH |o--o{ BATCH : quarantine_child
    PRODUCT ||--o{ BATCH : stocked_as
    BATCH ||--|{ STOCK_MOVEMENT : history
    SALE ||--|{ SALE_LINE : contains
    SALE_LINE ||--|{ SALE_ALLOCATION : drawn_from
    BATCH ||--o{ SALE_ALLOCATION : supplies
    SALE ||--o{ PAYMENT : paid_by
    SALE ||--o{ SALE_RETURN : returned_in
    SALE_RETURN ||--|{ SALE_RETURN_LINE : contains
    SALE_ALLOCATION ||--o{ SALE_RETURN_LINE : reverses
    BATCH ||--o{ WASTAGE_RECORD : wasted
    SALE_RETURN_LINE |o--o| WASTAGE_RECORD : disposed_by
    BATCH ||--o{ STOCK_ADJUSTMENT : adjusted
    BATCH ||--o{ EXPIRY_ALERT : flagged
    STOCKTAKE_SESSION ||--|{ STOCKTAKE_LINE : counts
    BATCH ||--o{ STOCKTAKE_LINE : counted
    PRODUCT ||--o{ FORECAST : predicted
    MODEL_RUN ||--o{ FORECAST : produced
```

## 3. Tables

Columns listed are those that matter; keys and timestamps follow the conventions.

### Accounts and audit

| Table | Columns | Constraints |
|---|---|---|
| `user` | Django custom user with `role`, `failed_logins`, `locked_until` | unique username; role check |
| `api_token` | user, name, token_hash, expires_at, revoked_at | unique hash |
| `setting` | key, value jsonb, updated_by | unique key |
| `audit_event` | occurred_at, actor, channel (`ui`,`api`,`mcp`,`assistant`,`job`), action, entity_type, entity_id, before jsonb, after jsonb, reason, request_id | append-only; index (entity_type, entity_id), (occurred_at) |
| `job_run` | name, started_at, finished_at, outcome, message | |

### Catalogue and suppliers

| Table | Columns | Constraints |
|---|---|---|
| `category` | name, parent | unique (parent, name), including top level |
| `brand`, `unit`, `tax_rate` | name; unit has decimal_places (0 to 3); tax_rate has percent | unique name; percent >= 0 |
| `product` | sku, name, category, brand, unit, tax_rate, sell_price, default_cost, safety_stock, reorder_point, tracks_expiry, min_shelf_life_days, restock_returns, status | unique sku; amounts >= 0; status in `ACTIVE`,`INACTIVE`,`DISCONTINUED` |
| `product_barcode` | product, barcode | unique barcode |
| `supplier` | name, contact, phone, email, address, tax_id, default_lead_time_days, is_active | unique name |
| `supplier_product` | supplier, product, supplier_sku, unit_cost, lead_time_days, min_order_qty, order_multiple, is_preferred | unique (supplier, product); unique (product) where is_preferred; order_multiple > 0 |

Cost history comes from receipt lines. Selling price history comes from audit events.

### Inventory

| Table | Columns | Constraints |
|---|---|---|
| `goods_receipt` | number, supplier, purchase_order null, supplier_ref, kind (`PO`,`DIRECT`,`OPENING`), status (`POSTED`,`REVERSED`), received_at, business_date, received_by, reversed_by, reversed_at, reverse_reason, idempotency_key, request_hash | unique number and key; unique (supplier, lower(trim(supplier_ref))) where status = `POSTED`; supplier and non-blank reference required unless `OPENING` |
| `goods_receipt_line` | receipt, po_line null, product, qty, unit_cost, batch_number, mfg_date, expiry_date | qty > 0; unit_cost >= 0; mfg <= expiry; append-only |
| `inventory_batch` | product, supplier null, receipt_line null, parent_batch null, batch_number, mfg_date, expiry_date null, received_at, unit_cost, qty_received, qty_remaining, hold_status (`AVAILABLE`,`QUARANTINED`) | unique receipt_line; unique (id, product); qty_received > 0; qty_remaining >= 0; not both receipt_line and parent; identity columns immutable |
| `stock_adjustment` | batch, qty (signed), reason, recorded_by, business_date, idempotency_key, request_hash | qty <> 0; reason not blank; unique key; append-only |
| `stock_movement` | batch, product, movement_type, quantity (signed), balance_after, occurred_at, business_date, actor, six source columns | section 4; append-only |

- `stock_adjustment` is the document behind a manager's manual adjustment. It exists so that every movement has exactly one source and a retry cannot adjust twice.
- `qty_received` is the quantity that first created the batch. `qty_remaining` may exceed it after an adjustment, so there is no upper check.
- A quarantined return creates one child batch (`parent_batch`) copying batch number, expiry and cost.
- Only `qty_remaining` and `hold_status` change after a batch is created.
- **Depleted** means `qty_remaining = 0`. **Expired** means expiry date before today. Both are derived, not stored.

### Sales

| Table | Columns | Constraints |
|---|---|---|
| `sale` | receipt_number, status (`COMPLETED`,`CANCELLED`), cashier, sold_at, business_date, subtotal, discount_total, tax_total, grand_total, idempotency_key, request_hash, cancelled_by, cancelled_at, cancel_reason | unique number and key; totals >= 0; only status and cancellation fields change |
| `sale_line` | sale, line_no, product, qty, unit_price, discount, tax_percent, tax_amount, line_total, discount_by | unique (sale, line_no); qty > 0; discount between 0 and gross; append-only |
| `sale_allocation` | sale_line, batch, qty, unit_cost | unique (sale_line, batch); qty > 0; append-only |
| `payment` | sale, return null, direction (`IN`,`REFUND`), method (`CASH`,`CARD`,`DIGITAL`), amount, tendered, reference | amount > 0; append-only |
| `sale_return` | sale, number, processed_by, approved_by, reason, business_date, idempotency_key, request_hash | unique number and key; append-only |
| `sale_return_line` | return, allocation, target_batch, qty, disposition (`RESTOCK`,`QUARANTINE`,`DISPOSE`), refund_amount, condition_note | qty > 0; unique target_batch for quarantine lines; append-only |

Price, tax rate and cost are copied onto the sale so later changes do not alter history. Never store card numbers.

### Expiry

| Table | Columns | Constraints |
|---|---|---|
| `wastage_record` | batch, qty, kind (`WASTAGE`,`EXPIRY`), reason_code, notes, unit_cost, recorded_by, approved_by, business_date, return_line null, idempotency_key, request_hash | qty > 0; unique key; unique return_line; append-only. A wastage created by a return derives its key from the return line |
| `expiry_alert` | batch, threshold_days (0 = expired), days_left, risk_level, excess_qty, status, decision, decided_by, decided_at, note | unique (batch, threshold_days) |

### Procurement and stocktake

| Table | Columns | Constraints |
|---|---|---|
| `purchase_order` | number, supplier, status, origin (`MANUAL`,`RECOMMENDATION`,`ASSISTANT`), version, expected_date, approved_by/at, submitted_at, confirmed_at, closed_at, close_reason, idempotency_key, request_hash | unique number and key; status check; approval fields required once approved |
| `po_line` | purchase_order, product, ordered_qty, unit_cost, received_qty | unique (order, product); unique (id, product); ordered_qty > 0; received_qty >= 0 |
| `replenishment_run` | parameters jsonb, run_by, idempotency_key, request_hash | unique key |
| `recommendation` | run, product, supplier null, lead_days, forecast_qty, forecast_source, safety_stock, available, outstanding, raw_qty, suggested_qty, flags, po_line null | quantities >= 0; unique po_line |
| `stocktake_session` | name, category null (scope), status (`OPEN`,`SUBMITTED`,`APPROVED`,`CANCELLED`), started_by/at, submitted_at, approved_by/at | status check |
| `stocktake_line` | session, batch null, product, expected_at_start, expected_at_count, counted_qty, counted_by, counted_at, decision (`PENDING`,`ACCEPT`,`REJECT`,`RECOUNT`), reason, found batch details | unique (session, batch); counted >= 0; frozen once its session is approved |

Receipt lines matched to an order use a composite key (po_line, product). `po_line.received_qty` must equal the quantity on posted receipt lines; it is checked at commit (Phase 3). Over-receipt needs an override, so there is no upper check. Variance is derived.

### Forecasting, analytics, assistant

| Table | Columns | Constraints |
|---|---|---|
| `daily_product_stat` | date, product, units_sold, units_returned, revenue, refunds, discounted_units, avg_price, opening_stock, closing_stock, was_out_of_stock, data_source | unique (product, date) |
| `model_run` | model_name, version, trained_at, data_from, data_to, data_source, parameters, metrics jsonb, artifact (model as text), status (`CANDIDATE`,`ACTIVE`,`REJECTED`,`RETIRED`) | at most one `ACTIVE`; only `data_source = STORE` may be `ACTIVE` |
| `forecast` | model_run, product, target_date, quantity, generated_on | unique (model_run, product, target_date, generated_on); quantity >= 0 |
| `assistant_message` | user, role, content, tool_results, provider, archived | one conversation per user |
| `assistant_tool_call` | user, channel, tool, arguments, result, error_code, duration_ms | append-only by privilege |
| `pending_action` | user, tool, arguments, preview, status (`PENDING`,`CONFIRMED`,`REJECTED`,`EXPIRED`), expires_at, result_po | unique result_po |

**Event dates in `daily_product_stat`.** A row for date `d` uses only events whose `business_date` is `d`:

- `units_sold`: quantities on sales of date `d` that are not cancelled. Cancellation is allowed only on the same business date, so it never changes an earlier day.
- `units_returned`, `refunds`: returns **dated `d`**, whatever the original sale date. They are never subtracted from `units_sold`, on that day or any other.

The table can be rebuilt from source records. The row for today is provisional and is not used for training. Forecasts are kept so forecast and actual can be compared.

## 4. Stock movements

| Type | Sign | Source column | One movement per |
|---|:--:|---|---|
| `OPENING`, `RECEIPT` | + | `receipt_line` | receipt line |
| `RECEIPT_REVERSAL` | - | `receipt_line` | receipt line |
| `SALE` | - | `sale_allocation` | allocation |
| `SALE_CANCEL` | + | `sale_allocation` | allocation |
| `RETURN` | + | `return_line` | return line |
| `WASTAGE`, `EXPIRY_DISPOSAL` | - | `wastage_record` | wastage record |
| `ADJUSTMENT` | +/- | `adjustment` or `stocktake_line` | adjustment, or stocktake line |

Enforcement:

1. **Exactly one source:** check `num_nonnulls(six columns) = 1`, plus a check that it is the column for the type.
2. **Used once:** a unique index per row of the table above (partial on type where a column serves two types).
3. **Matches the source** (insert trigger): same batch, same quantity with the right sign, and a valid source state. A sale needs a completed sale and an available, unexpired batch; a cancellation needs a cancelled sale; a stocktake adjustment needs an accepted line with `quantity = counted - expected_at_count`.
4. **Composite key** (batch, product) matches the batch.
5. **Source has its movement** (commit trigger): a receipt line, allocation, return line, wastage record or adjustment cannot be saved without one.
6. **Whole documents** (commit trigger): a sale line equals the sum of its allocations; a cancelled sale returned every allocation; a receipt is `REVERSED` exactly when all its lines have reversal movements.

## 5. Other invariants

### Balance reconciliation

The service writes both the movement and the balance. The database verifies:

| When | Rule |
|---|---|
| Movement insert | Locks the batch; `balance_after` = sum of earlier movements + quantity; no movement on a reversed batch |
| Commit | `qty_remaining` = sum of the batch's movements; the first movement equals `qty_received` |
| Nightly | The query below returns no rows |

```sql
SELECT b.id, b.qty_remaining, coalesce(sum(m.quantity), 0) AS ledger
FROM inventory_batch b
LEFT JOIN stock_movement m ON m.batch_id = b.id
GROUP BY b.id
HAVING b.qty_remaining <> coalesce(sum(m.quantity), 0);
```

A mismatch is reported, never silently repaired.

### Receipt reversal

A receipt can be reversed only if, for **every** batch it created:

- its only movement is the original `RECEIPT` or `OPENING`. Any sale, cancellation, return, wastage or adjustment disqualifies it, even if the balance is back to the received quantity;
- no open stocktake covers it (service check, Phase 3).

The insert trigger enforces the first rule under the batch lock, so a concurrent sale cannot slip in. A quarantine status change moves no stock and does not disqualify. After reversal the batch accepts no further movement.

### Returns

Under a lock on the sale row, the insert trigger on `sale_return_line` checks: the sale is `COMPLETED`; the allocation belongs to that sale; returned quantity over all returns of the allocation does not exceed the allocated quantity; `RESTOCK` and `DISPOSE` target the original batch; `QUARANTINE` targets a quarantined child of it; `RESTOCK` is not into a batch expired on the return date. A `DISPOSE` line needs a matching wastage record at commit. A sale with returns cannot be cancelled.

### Idempotency

Tables created by a retryable request carry `idempotency_key` (unique, not null) and `request_hash` (not null): `goods_receipt`, `sale`, `sale_return`, `wastage_record`, `stock_adjustment`, `purchase_order`, `replenishment_run`. Actions on an existing document are protected by its status and the unique movement indexes (cancel, reverse, stocktake approval), by `version` (order transitions) or by `pending_action.status` (assistant confirmation).

Service sequence, first statements of the transaction:

```
pg_advisory_xact_lock(hash of "<operation>:<key>")
row = find by key
if row exists:
    same request_hash and same user -> return the original result
    otherwise                       -> IDEMPOTENCY_CONFLICT
else continue with the operation
```

The lock matters: without it a concurrent duplicate gets past the lookup and fails with an error (for example insufficient stock) instead of receiving the original receipt. The unique constraint remains the final guarantee. A failed request stores nothing, so the same key can be retried.

### Documents start in their first status

A sale is inserted as `COMPLETED` and a receipt as `POSTED`; status never moves back from `CANCELLED` or `REVERSED`.

## 6. Transaction model

Isolation: PostgreSQL `READ COMMITTED`, which these triggers assume, with explicit row locks.

1. Take the idempotency key lock and look the key up.
2. Lock the document row, if one exists (sale, receipt, order, session).
3. Lock product rows `FOR NO KEY UPDATE`, ascending ID.
4. Lock the needed batch rows in FEFO order.
5. Recheck rules using the locked values.
6. Insert documents and movements, update balances.
7. Write the audit event. Commit; deferred checks run here.

```python
with transaction.atomic():
    products = list(
        Product.objects.select_for_update(no_key=True)
        .filter(id__in=product_ids)
        .order_by("id")
    )
    batches = (
        Batch.objects.select_for_update()
        .filter(product_id=product_id, qty_remaining__gt=0, hold_status="AVAILABLE")
        .filter(Q(expiry_date__isnull=True) | Q(expiry_date__gte=today))
        .order_by(F("expiry_date").asc(nulls_last=True), "received_at", "id")
    )
```

Only `apps/inventory/ledger.py` changes balances. `post_movement` inserts the movement and updates the batch together.

**Document numbers** come from database sequences, so they are unique but may have gaps (open question Q5).

## 7. Enforcement summary

| Rule | Database | Service |
|---|---|:--:|
| No negative stock | check | yes |
| Balance equals ledger | commit trigger + nightly query | yes |
| Every batch has an origin movement | commit trigger | yes |
| One source per movement, used once, matching | check, unique indexes, insert trigger, composite key | yes |
| Every source has its movement | commit trigger | yes |
| Ledger and document lines append-only | privileges + trigger | no update code |
| Batch identity immutable | trigger | yes |
| Expired or quarantined batch not sold | insert trigger | query filter |
| Sale line fully allocated | commit trigger | yes |
| Allocation product matches line | insert trigger | yes |
| Complete cancellation; no reopen | triggers | yes |
| Returns <= sold, correct target | insert trigger under sale lock | yes |
| Reversal only without downstream movements | insert trigger | yes |
| Complete reversal | commit trigger | yes |
| No duplicate receipt | unique key, normalised reference | yes |
| Idempotent retries | unique key | key lock and hash |
| Initial document status | trigger | yes |
| Order received total; stocktake line freeze | triggers | yes |
| FEFO order | | locked query |
| Money: line totals, tax, payments, refunds | non-negative checks only | **service only** |
| Same-day cancellation, permissions, return window | | **service only** |

Triggers only reject; they never write data, so the Python services remain the one place where behaviour is defined. They are added with raw SQL migrations and need their own tests.

**Database roles.** Migrations run as the owner role. The application runs as a runtime role that does not own the tables: no `DELETE` or `TRUNCATE` on stock, sale, receipt or audit tables, and no `UPDATE` on append-only tables. This blocks truncation and disabling triggers. Because it has no `UPDATE` on append-only tables, those rows are never locked `FOR UPDATE`; lock the parent sale or batch instead. A database superuser can bypass all of this.

**Testing note.** Commit-time checks only fire at commit, so tests of them use `pytest.mark.django_db(transaction=True)`. Those tests clean up with `TRUNCATE`, which is why truncation is blocked by privileges and not by a trigger.

## 8. Prototype record (before implementation)

A throwaway SQL prototype on a temporary PostgreSQL 17.5 cluster, run as a non-owner role, passed 57 of 57 checks, covering receipt reversal (including sale then return, offsetting adjustments, sale then cancel), movement sources, commit-time reconciliation, returns, stocktake sources, keys, privileges and five concurrency cases (one of them a control showing the error without the key lock). The first run reported two failures caused by the check script counting output lines instead of sessions; the database output was correct, and all passed after fixing the script.

The prototype preceded the Django code; the implemented rules are covered by the test suite.

## 9. Indexes

| Index | Purpose |
|---|---|
| `inventory_batch (product, expiry_date, received_at, id) WHERE qty_remaining > 0` | FEFO |
| `inventory_batch (expiry_date) WHERE qty_remaining > 0` | Expiry job |
| `stock_movement (batch, id)`, `(product, business_date)` | History, checks, daily stats |
| `sale (business_date)`, `sale_return (business_date)`, `sale_line (product, sale)` | Reports |
| `sale_return_line (allocation)` | Return limit check |
| `purchase_order (supplier, status)`, `po_line (product)` | Outstanding quantity |
| Barcode and SKU uniques; trigram index on product name if search is slow | POS lookup |

## 10. Migrations and data

Django migrations only, committed with the code. The movement table was created with all types and sources; the SQL rules are one migration (`inventory/0003_stock_integrity`). Change them with a new migration, never by editing an applied one.

Seed data is a separate, explicit command, marked as demonstration data, that creates stock and sales **through the services**. (`load_demo_data`). It refuses to run on an installation that already holds data.
