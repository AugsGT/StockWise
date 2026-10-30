# HTTP API

Base path `/api/v1`. Interactive documentation (OpenAPI) is at `/api/v1/docs` for signed-in users.

## Authentication

| Method | How | CSRF |
|---|---|---|
| Browser session | Sign in at `/login/` | Send the `csrftoken` cookie value in `X-CSRFToken` on every change |
| Personal token | `Authorization: Bearer <token>` | Not needed |

A token cannot make a person's decision. Confirming an assistant proposal, approving a purchase order and recording it as sent need a browser session (401 with a token). Other actions a token's user may take are still allowed with the token.

Tokens are created on the Account page by users with the `assistant.use` permission (administrators and managers), shown once, and last 90 days.

Every endpoint checks the same role permissions as the pages (`apps/accounts/roles.py`).

## Conventions

- Request bodies are JSON. Unknown fields are rejected.
- Send quantities and money as strings (`"1.250"`, `"9.99"`). Dates are `YYYY-MM-DD`.
- Lists return `{"total_count", "page", "pages", "items"}` with 50 items per page, unless noted.
- Endpoints marked **key** require an `Idempotency-Key` header (at most 100 characters). Repeating the same request with the same key returns the first result. Reusing a key for different content gives `409 IDEMPOTENCY_CONFLICT`.

## Errors

```json
{"error": {"code": "INSUFFICIENT_STOCK", "message": "...", "details": {}, "request_id": "..."}}
```

| Status | Codes |
|---|---|
| 400 | `VALIDATION_ERROR` |
| 401 | `NOT_AUTHENTICATED` |
| 403 | `PERMISSION_DENIED`, `APPROVAL_REQUIRED` (above the caller's limit) |
| 404 | `NOT_FOUND` |
| 409 | `INVALID_STATE`, `DUPLICATE`, `INSUFFICIENT_STOCK`, `PRICE_CHANGED`, `RETURN_EXCEEDS_SOLD`, `DUPLICATE_RECEIPT`, `RECEIPT_ALREADY_CONSUMED`, `STALE_VERSION`, `IDEMPOTENCY_CONFLICT`, `PROPOSAL_CLOSED`, `PROPOSAL_CHANGED` |
| 500 | `INTERNAL_ERROR` (nothing was saved) |
| 429 | `QUESTION_LIMIT` (daily language-model question limit) |
| 503 | `ASSISTANT_OFF` |

## Endpoints

A `?` marks an optional body field.

### Catalogue and suppliers

| Method and path | Query | Body |
|---|---|---|
| `GET /products` | `q`, `status`, `page` | |
| `POST /products` | | product fields: `sku`, `name`, `category_id`, `brand_id?`, `unit_id`, `tax_rate_id`, `sell_price`, `default_cost`, `safety_stock?`, `reorder_point?`, `tracks_expiry?`, `min_shelf_life_days?`, `restock_returns?`, `barcodes?` |
| `GET /products/lookup` | `code` (barcode or SKU) | |
| `GET /products/{id}` | | |
| `PATCH /products/{id}` | | any product field |
| `POST /products/{id}/status` | | `status` |
| `POST /products/{id}/barcodes` | | `barcode` |
| `GET /suppliers` | `q`, `page` | |
| `POST /suppliers` | | `name`, `contact?`, `phone?`, `email?`, `address?`, `tax_id?`, `default_lead_time_days?`, `is_active?` |
| `GET /suppliers/{id}`, `PATCH /suppliers/{id}` | | supplier fields |
| `PUT /suppliers/{id}/products/{product_id}` | | `unit_cost`, `supplier_sku?`, `lead_time_days?`, `min_order_qty?`, `order_multiple?`, `is_preferred?` |

### Inventory and receiving

| Method and path | Query | Body |
|---|---|---|
| `GET /stock` | `q`, `page` | |
| `GET /batches` | `product_id`, `include_empty`, `page` | |
| `GET /batches/{id}` | | |
| `GET /expiring` | `days`, `page` | |
| `GET /wastage` | `page` | |
| `POST /wastage` **key** | | `batch_id`, `qty`, `reason_code`, `notes?` |
| `POST /adjustments` **key** | | `batch_id`, `qty` (signed), `reason` |
| `POST /batches/{id}/hold` | | `status` (`AVAILABLE` or `QUARANTINED`), `reason` |
| `POST /receipts` **key** | | `kind` (`PO`, `DIRECT`, `OPENING`), `supplier_id?`, `purchase_order_id?`, `supplier_ref?`, `note?`, `lines[]`: `product_id?`, `po_line_id?`, `qty`, `unit_cost`, `batch_number`, `expiry_date?`, `mfg_date?` |
| `GET /receipts`, `GET /receipts/{id}` | `page` | |
| `POST /receipts/{id}/reverse` | | `reason` |

### Sales and expiry

| Method and path | Query | Body |
|---|---|---|
| `POST /sales/quote` | | `lines[]`: `product_id`, `qty`, `discount?`, `expected_price?` |
| `POST /sales` **key** | | `lines[]`, `payments[]`: `method` (`CASH`, `CARD`, `DIGITAL`), `amount`, `reference?`. The response includes `change`. |
| `GET /sales` | `q` (receipt number), `start`, `end`, `page` | |
| `GET /sales/{id}` | | |
| `POST /sales/{id}/cancel` | | `reason` |
| `POST /sales/{id}/returns` **key** | | `lines[]`: `sale_line_id`, `qty`, `disposition` (`RESTOCK`, `QUARANTINE`, `DISPOSE`), `allocation_id?`, `intact?`, `note?`; `reason`, `refund_method`, `refund_reference?` |
| `GET /expiry/alerts` | `status`, `page` | |
| `POST /expiry/alerts/{id}/decision` | | `decision`, `note?` |
| `GET /expiry/risk` | `product_id` | |

### Purchasing

| Method and path | Query | Body |
|---|---|---|
| `GET /purchase-orders` | `status`, `supplier_id`, `page` | |
| `GET /purchase-orders/{id}` | | |
| `POST /purchase-orders` **key** | | `supplier_id`, `lines[]`: `product_id`, `qty`, `unit_cost?`; `note?` |
| `PATCH /purchase-orders/{id}` | | `version`, `lines[]`, `note?` (drafts only) |
| `POST /purchase-orders/{id}/approve` | | `version` |
| `POST /purchase-orders/{id}/reopen` | | |
| `POST /purchase-orders/{id}/submit` | | `expected_date`. Records that a person sent the order; nothing is transmitted. |
| `POST /purchase-orders/{id}/confirm` | | `expected_date?` |
| `POST /purchase-orders/{id}/cancel`, `/close` | | `reason` (optional when closing a fully received order) |
| `POST /replenishment/runs` **key** | | |
| `GET /replenishment/runs/{id}` | | |
| `POST /replenishment/runs/{id}/orders` | | `selections[]`: `recommendation_id`, `qty` |

### Stocktake

| Method and path | Body |
|---|---|
| `GET /stocktakes` | |
| `POST /stocktakes` | `name`, `category_id?` |
| `GET /stocktakes/{id}` | Expected quantities appear only to reviewers. |
| `POST /stocktakes/{id}/counts` | `counts[]`: `line_id`, `qty` |
| `POST /stocktakes/{id}/found` | `product_id`, `batch_number`, `qty`, `expiry_date?` |
| `POST /stocktakes/{id}/submit`, `/approve`, `/cancel` | |
| `POST /stocktakes/{id}/decisions` | `decisions[]`: `line_id`, `decision` (`ACCEPT`, `REJECT`, `RECOUNT`), `reason?` |

### Reports, forecasts and account

| Method and path | Query |
|---|---|
| `GET /reports/sales` | `start`, `end`, `period` (`day`, `week`, `month`) |
| `GET /reports/velocity` | `days` |
| `GET /reports/valuation` | |
| `GET /reports/wastage` | `start`, `end` |
| `GET /forecasts` | `product_id` (required), `days` |
| `GET /model-runs` | `page` |
| `GET /me` | |

The stockout, expiry, purchase and forecast-accuracy reports are pages only (`/reports/...`).

### Assistant

| Method and path | Body |
|---|---|
| `GET /assistant/messages`, `DELETE /assistant/messages` | Delete archives the conversation. |
| `POST /assistant/messages` | `question` (at most 2000 characters) |
| `GET /assistant/actions` | Open proposals of the caller |
| `POST /assistant/actions/{id}/confirm`, `/reject` | |
