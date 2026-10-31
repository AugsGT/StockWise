# Workflow Specification

Status: implemented; choices made while building are in `docs/design/ARCHITECTURAL_DECISIONS.md`. Formulas and permissions are defined in `docs/design/PRODUCT_REQUIREMENTS.md`; tables and locking in `docs/design/DATABASE_DESIGN.md`.

## Rules shared by all workflows

- Each state-changing step runs in **one database transaction**. Any failure rolls back everything and returns an error code; nothing is partly saved.
- Lock order: idempotency key, then the document (sale, receipt, order, session), then products by ascending ID, then batches. This prevents deadlocks.
- Retryable requests (receipt posting, checkout, return, wastage, manual adjustment, order creation, replenishment run) carry an **idempotency key**. The key is locked and looked up **before any other check**. A repeat returns the first result; the same key with different content or user is rejected with `IDEMPOTENCY_CONFLICT`. A failed request stores nothing and may be retried.
- Every event is dated when it happens (`business_date`). A later event never rewrites an earlier day.
- The audit event is written in the same transaction as the change. Rejected permission checks are logged separately.
- **Sellable batch:** `qty_remaining > 0`, status `AVAILABLE`, and expiry date empty or not before today in the store timezone.

---

## W1. Product setup

```mermaid
flowchart LR
    A[Create product] --> B[Assign SKU and barcodes] --> C[Link suppliers] --> D[Set price, safety stock, reorder point] --> E{Activation checks}
    E -- pass --> F[ACTIVE]
    E -- fail --> D
```

| | |
|---|---|
| Trigger | A new item will be stocked |
| Actors | Manager, Administrator |
| Preconditions | Category, unit and tax rate exist |
| Main steps | 1. Create as `INACTIVE`. 2. Add SKU and barcodes. 3. Link suppliers, mark one preferred. 4. Set price, cost, safety stock, reorder point, expiry tracking. 5. Activate. |
| Database changes | `product`, `product_barcode`, `supplier_product` |
| Validation | Unique SKU and barcode; non-negative prices and thresholds; one preferred supplier; price and unit present to activate. `tracks_expiry` and unit cannot change once batches exist |
| Failure and rollback | Whole save rejected with field errors. Products with history are never deleted, only deactivated or discontinued |
| Audit events | `product.created`, `product.updated`, `product.price_changed`, `product.status_changed`, `supplier_product.changed` |
| Acceptance | Duplicate barcode rejected; inactive product cannot be sold or reordered; discontinued product sells remaining stock and is excluded from reorder; cashier gets 403 on edit |

---

## W2. Receiving inventory

```mermaid
flowchart LR
    A[Open approved order, or direct receipt] --> B[Count goods] --> C[Enter batch, expiry, cost] --> D{Validate}
    D -- fail --> C
    D -- pass --> E[Post: receipt + batches + ledger + order quantities]
```

| | |
|---|---|
| Trigger | Goods arrive |
| Actors | Inventory staff; manager for direct receipts, over-receipt and short-dated acceptance |
| Preconditions | Order is `APPROVED`, `SUBMITTED`, `CONFIRMED` or `PARTIALLY_RECEIVED` (Phase 3), or a manager makes a direct receipt (Phase 1) |
| Main steps | 1. Select order. 2. Enter supplier delivery reference. 3. For each line enter accepted quantity, batch number, expiry, optional manufacture date, unit cost. Split a line when it contains several batches. 4. Review. 5. Post. |
| Database changes | `goods_receipt`, `goods_receipt_line`, one `inventory_batch` per line, `stock_movement` `RECEIPT`, `po_line.received_qty`, order status. Receiving against an `APPROVED` order records submission at the same time |
| Validation | Quantity > 0 and valid for the unit; expiry required for expiry-tracked products; expiry not in the past; manufacture date not after expiry or today; product belongs to the order; supplier matches; unit cost >= 0; delivery reference not blank and compared ignoring case and surrounding spaces; over-receipt above tolerance (default 0) needs manager; shelf life below the product minimum needs manager; unique delivery reference per supplier |
| Failure and rollback | Nothing is posted. Duplicate reference or key returns the existing receipt. Rejected goods are not entered; the order line stays outstanding |
| Audit events | `receipt.posted`, `receipt.override` (over-receipt, short-dated, cost differs), `po.status_changed` |
| Acceptance | Partial delivery leaves correct outstanding quantity; posting twice creates stock once; two simultaneous receipts cannot over-receive; missing expiry rejected; ledger equals batch balances |

### W2a. Receipt reversal

Manager reverses a wrongly entered receipt, as a whole.

| | |
|---|---|
| Preconditions | Receipt `POSTED`. For **every** batch it created, the only stock movement is the original `RECEIPT` or `OPENING`, and no open stocktake covers it |
| Disqualifies | Any later movement: sale, cancellation, return, wastage, disposal or adjustment. **This applies even when the balance is back to the received quantity**, for example a sale then a return, or two adjustments that cancel out. Quarantining a batch moves no stock and does not disqualify |
| Main steps | 1. Lock receipt, products, batches. 2. Check every batch's movements. 3. Write one `RECEIPT_REVERSAL` per line, taking the batch to zero. 4. Mark the receipt `REVERSED`. 5. Recalculate order received quantities and status. |
| Order status | Recalculated from what remains received. A `RECEIVED` or `CLOSED` order can move back to `PARTIALLY_RECEIVED`, `CONFIRMED` or `SUBMITTED`; reversal is the only way backwards through those states |
| Database changes | `stock_movement`, `inventory_batch`, `goods_receipt`, `po_line`, `purchase_order`, audit |
| Failure and rollback | `RECEIPT_ALREADY_CONSUMED` listing the batches and movements; nothing changes. Correct stock with an adjustment instead. A second reversal is rejected |
| Audit events | `receipt.reversed`, `receipt.reversal_rejected` |
| Acceptance | Rejected after sale then return, sale then cancellation, and offsetting adjustments; one ineligible line rejects the whole receipt; concurrent sale and reversal cannot both succeed; the delivery reference can be entered again afterwards |

---

## W3. Customer sale

```mermaid
sequenceDiagram
    participant C as Cashier
    participant POS
    participant S as Sales service
    participant DB
    C->>POS: scan items
    POS->>S: price lookup
    C->>POS: payment, confirm
    POS->>S: checkout(cart, payments, key)
    S->>DB: begin, lock key, return original if already posted
    S->>DB: lock products in ID order
    S->>DB: lock sellable batches in FEFO order
    alt enough stock
        S->>DB: sale, lines, allocations, payments, ledger, balances
        S->>DB: commit
        S-->>POS: receipt
    else short
        S->>DB: rollback
        S-->>POS: INSUFFICIENT_STOCK with product and quantity
    end
```

| | |
|---|---|
| Trigger | Customer at checkout |
| Actors | Cashier; manager for large discounts |
| Preconditions | Cashier signed in; products active or discontinued |
| Main steps | 1. Scan or search. 2. Adjust quantities. 3. Server recalculates totals. 4. Take payment. 5. Confirm. 6. Server allocates FEFO and posts. 7. Print receipt. |
| Allocation order | Expiry ascending (no-expiry last), then received time, then batch ID |
| Database changes | `sale`, `sale_line`, `sale_allocation`, `payment`, `stock_movement` `SALE`, `inventory_batch.qty_remaining`, audit |
| Validation | Cart not empty; quantities > 0 and unit-valid; prices read on the server (if the price changed since scanning, return `PRICE_CHANGED` for review); discount within the role limit; payments cover the total, and only cash may exceed it |
| Failure and rollback | Any short line rolls back the whole sale. Lost connection: the POS retries with the same key and receives the original receipt if it was committed. Refused scans are logged as a possible lost sale or stock error |
| Audit events | `sale.completed`, `sale.discount_authorized`, `sale.rejected_insufficient_stock` |
| Acceptance | Sale spanning batches records each allocation; expired and quarantined batches never allocated; two simultaneous sales cannot oversell; duplicate submit creates one sale; totals equal the sum of lines |

The cashier picks up a physical item, which may not be from the batch the system allocated. Shelf rotation and batch stocktakes are the controls for that gap.

### W3a. Sale cancellation

Manager, same business day, sale `COMPLETED`, no returns. Writes one `SALE_CANCEL` movement per allocation back to the **original batches**, records refund payments, sets `CANCELLED`. Because it happens on the sale's own date, it changes no earlier day's figures. If a batch has expired since, the stock returns to it and stays unsellable. Reason required. A second cancellation is rejected. Audit `sale.cancelled`.

### W3b. Return

| | |
|---|---|
| Trigger | Customer brings goods back |
| Actors | Cashier within limits, else manager |
| Preconditions | Original sale `COMPLETED`; within return window |
| Main steps | 1. Find sale. 2. Choose line and quantity. 3. Choose batch if known from the label; the default is the earliest-expiring allocation, so shelf life is never overstated. 4. Inspect and choose disposition. 5. Post and refund. |
| Dispositions | `RESTOCK`: `RETURN` movement into the original batch. Needs a restockable product, intact condition and unexpired batch. `QUARANTINE`: `RETURN` into a new quarantined child batch of the original, one per return line. `DISPOSE`: `RETURN` then `WASTAGE` on the original batch, net zero, loss recorded |
| Database changes | `sale_return`, `sale_return_line`, `payment` (refund), movements, batches, `wastage_record` |
| Validation | Sale locked first. Allocation belongs to the sale; total returned per allocation cannot exceed sold; `RESTOCK` refused for a batch expired on the return date; refund is the proportional paid amount, with the final unit taking the rounding remainder |
| Dating | The return is recorded on **its own date**. The original sale and its day's sales figures do not change |
| Failure and rollback | Whole return rejected |
| Audit events | `return.completed`, `return.override` |
| Acceptance | Return links to sale line and batch; over-return rejected even when concurrent; expired goods cannot be restocked; retry creates one return; the sale date's units sold are unchanged |

---

## W4. Expiry management

```mermaid
flowchart TD
    A[Daily job] --> B[Batches with stock and expiry] --> C[Days to expiry] --> D[Sell-through risk] --> E[Create alerts] --> F{Manager decision}
    F --> G[Discount product]
    F --> H[Keep selling]
    F --> I[Dispose: ledger entry]
```

| | |
|---|---|
| Trigger | Daily scheduled command, or manual run |
| Actors | System; manager decides; inventory staff dispose |
| Preconditions | Batches have expiry dates |
| Main steps | 1. Select batches with stock expiring within the largest threshold, or expired. 2. Calculate days and risk. 3. Create one alert per batch and threshold, for the tightest threshold crossed. 4. Manager records a decision. 5. For disposal, staff record quantity and reason. |
| Database changes | `expiry_alert`; on disposal `wastage_record`, `stock_movement` `EXPIRY_DISPOSAL`, batch balance |
| Validation | Disposal quantity <= remaining; `EXPIRY_DISPOSAL` only for expired batches (use `WASTAGE` otherwise); a decision alone never changes stock; value above limit needs manager |
| Failure and rollback | The job is safe to rerun (unique alert per batch and threshold). **Expired batches are excluded from sale by date comparison even if the job never runs.** The dashboard shows the last successful run |
| Audit events | `expiry.check_run`, `expiry.alert_decided`, `wastage.recorded` |
| Acceptance | Rerun creates no duplicates; thresholds configurable; loss report equals disposed quantity times batch cost |

Wastage for damage, theft or spoilage uses the same disposal step with its own reason code, from any batch.

---

## W5. Replenishment

```mermaid
stateDiagram-v2
    [*] --> DRAFT
    DRAFT --> APPROVED: manager approves
    APPROVED --> DRAFT: reopen before submission
    APPROVED --> SUBMITTED: recorded as sent
    SUBMITTED --> CONFIRMED: supplier confirms
    SUBMITTED --> PARTIALLY_RECEIVED
    CONFIRMED --> PARTIALLY_RECEIVED
    SUBMITTED --> RECEIVED
    CONFIRMED --> RECEIVED
    PARTIALLY_RECEIVED --> RECEIVED
    PARTIALLY_RECEIVED --> CLOSED: close short
    RECEIVED --> CLOSED
    DRAFT --> CANCELLED
    APPROVED --> CANCELLED
    SUBMITTED --> CANCELLED
    CONFIRMED --> CANCELLED
```

| | |
|---|---|
| Trigger | Manager starts a run (a scheduled run may only prepare recommendations) |
| Actors | Manager |
| Preconditions | Active products with suppliers |
| Main steps | 1. Load demand history and active forecast. 2. Calculate recommendations and store inputs. 3. Group by preferred supplier. 4. Manager selects lines and creates drafts. 5. Edit. 6. Approve. 7. Send outside the system and mark submitted with expected date. 8. Record confirmation. 9. Receive (W2). 10. Close. |
| Database changes | `replenishment_run`, `recommendation`, `purchase_order`, `po_line`, audit |
| Validation | Only drafts editable; approval needs at least one line, quantities > 0 and costs; approval rechecks the order version so an unseen edit cannot be approved; products without a supplier are listed separately; cancellation impossible after any receipt |
| Failure and rollback | A failed run saves nothing. Draft creation is all or nothing. Concurrent edits get `STALE_VERSION` |
| Audit events | `replenishment.run`, `po.created`, `po.updated`, `po.approved`, `po.reopened`, `po.submitted`, `po.confirmed`, `po.cancelled`, `po.closed` |
| Acceptance | Formula tested term by term; open orders reduce suggestions; repeat run creates no duplicate draft lines; cashier and inventory staff cannot approve; no code path sends an order |

---

## W6. Stocktaking

```mermaid
flowchart LR
    A[Start session: snapshot] --> B[Count by batch] --> C[Submit] --> D[Review variances]
    D -- recount --> B
    D -- approve --> E[ADJUSTMENT entries]
```

| | |
|---|---|
| Trigger | Scheduled or spot count |
| Actors | Manager starts and approves; inventory staff count |
| Preconditions | No other open session covers the same product |
| Main steps | 1. Choose scope. 2. Snapshot batches. 3. Staff enter counts without seeing expected values. 4. At each entry the system records the current balance. 5. Submit. 6. Manager accepts, rejects or requests recount per line, with reasons. 7. Approve. |
| Variance | `counted - expected_at_count`, applied at approval as a **change** to the current balance, so later sales are preserved |
| Database changes | `stocktake_session`, `stocktake_line` (frozen after approval); on approval `stock_movement` `ADJUSTMENT`, batch balances |
| Validation | Count >= 0 and unit-valid; uncounted lines are not treated as zero; an unlisted batch found on the shelf needs its label details and becomes a new batch on approval; an adjustment that would go negative sends the line back to recount |
| Failure and rollback | Approval is all or nothing. Cancelling a session changes no stock |
| Audit events | `stocktake.started`, `stocktake.counted`, `stocktake.submitted`, `stocktake.approved`, `stocktake.cancelled` |
| Acceptance | No stock change before approval; every adjustment links to a line; a sale between count and approval remains correct; staff cannot approve |

Count outside trading hours where possible. Lines whose batch moved while the session was open are flagged for review, because a sale between physically counting and typing the number can distort the variance.

### W6a. Manual adjustment

A manager corrects one batch outside a stocktake. A `stock_adjustment` records batch, signed quantity, reason and idempotency key, with one `ADJUSTMENT` movement. The balance cannot go negative. Audit `stock.adjusted`. A retry adjusts once.

---

## W7. AI-assisted operations

```mermaid
sequenceDiagram
    participant M as Manager
    participant A as Assistant
    participant T as MCP tools
    participant S as Services
    M->>A: question
    A->>T: tool call
    T->>S: permission check, query
    S-->>T: structured data
    T-->>A: result
    A-->>M: explanation citing the data
    M->>A: draft an order
    A->>T: create_draft_purchase_order
    T->>S: validate, save pending action
    S-->>M: confirmation card (built from backend data)
    M->>S: Confirm button
    S->>S: recheck, create DRAFT order
```

| | |
|---|---|
| Trigger | Manager asks a question |
| Actors | Manager, assistant, services |
| Preconditions | Signed in with assistant permission; assistant enabled |
| Main steps | As diagrammed. Ambiguous names or periods lead to a clarifying question |
| Database changes | `assistant_tool_call` log; `pending_action`; a draft order only after confirmation |
| Validation | Tool inputs validated against schema; services enforce permissions; pending action expires after 15 minutes and is revalidated at confirmation; **no confirm tool exists**, so the model cannot confirm |
| Failure and rollback | Tool errors are reported as errors, never filled in. Provider outage disables only the assistant; an unavailable local model is shown on the page and is never replaced by keyword matching |
| Audit events | `assistant.tool_called`, `assistant.action_proposed`, `assistant.action_confirmed`, `assistant.action_rejected`, plus the normal service events with channel `assistant` |
| Acceptance | Tool values equal service values; unauthorised user refused; instructions hidden in data change nothing; confirming twice creates one order; assistant cannot approve or submit |

### W7b. Shortage investigation

| | |
|---|---|
| Trigger | "Investigate stock" on a product page, or a question such as "Why is X running low, and should we reorder?" |
| Preconditions | Manager or administrator |
| Main steps | Resolve the product (none or several matches: ask); read the records once; test each explanation; in the assistant, check the supplier, expiry or forecast when asked or when the findings call for it; state reorder, no order needed, check first or cannot tell. On the page a manager may then propose a draft order, which follows W7 |
| Database changes | Tool-call log only; a `pending_action` only after "Propose draft order" |
| Validation | The proposal investigates again and takes the current formula quantity, never one sent by the page |
| Acceptance | `tests/test_shortage.py`, `tests/test_investigation.py` |

### W7a. Business analytics question

| | |
|---|---|
| Trigger | A manager opens Business analytics and picks a ready-made question, or asks the assistant |
| Actors | Manager or administrator, analytics service |
| Preconditions | `reports.view` and the data permissions. The page needs no assistant |
| Main steps | Choose a period and comparison; pick a question; the server resolves dates, checks permission, reads in a read-only transaction and returns figures, definitions and quality notes; the page shows cards, a chart and a table with links to products, sales and receipts |
| Database changes | None from the page. Through the assistant: only the tool-call log, audit event and conversation |
| Validation | Period, comparison, grouping, sorting and limits are checked; unknown values are refused |
| Failure and rollback | A query over 5 seconds is stopped with a message to narrow the period. The analytics transaction is always rolled back |
| Audit events | `assistant.tool_called` for assistant calls; none for page views |
| Acceptance | Figures match hand-worked values and the sales report; other roles are refused; a write inside the analytics transaction fails |
