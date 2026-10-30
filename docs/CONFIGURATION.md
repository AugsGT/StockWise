# Configuration

## Environment variables

Read from the environment or from `.env` in the project folder. Environment variables win. Never commit `.env`.

### Required

| Variable | Meaning |
|---|---|
| `DJANGO_SECRET_KEY` | Long random string |
| `STORE_TIMEZONE` | IANA name, for example `Europe/London`. Defines the business date. |
| `DB_NAME`, `DB_HOST`, `DB_PORT` | PostgreSQL database |
| `DB_USER`, `DB_PASSWORD` | Restricted runtime role (`store_app`) |

### Owner role: migrations and tests only

| Variable | Meaning |
|---|---|
| `DB_OWNER_USER`, `DB_OWNER_PASSWORD` | `store_owner`. Used only by `config.settings_owner`. Leave them off a machine, or out of the service environment, that only runs the application. |

### Web server

| Variable | Default | Meaning |
|---|---|---|
| `DJANGO_ALLOWED_HOSTS` | empty | Comma-separated host names. Needed when `DJANGO_DEBUG` is false. |
| `DJANGO_DEBUG` | `false` | `true` only for development on your own machine |
| `DJANGO_HTTPS` | `false` | `true` when served over HTTPS: secure cookies, redirect, HSTS |
| `DJANGO_BEHIND_PROXY` | `false` | `true` only behind a TLS proxy that sets `X-Forwarded-Proto` and strips any value sent by clients |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | empty | Comma-separated origins such as `https://store.example` |

### Store details, printed on receipts

| Variable | Default |
|---|---|
| `STORE_NAME` | `Store` |
| `STORE_ADDRESS`, `STORE_TAX_ID` | empty |
| `STORE_CURRENCY` | empty (no currency shown) |

### Assistant

| Variable | Default | Meaning |
|---|---|---|
| `ASSISTANT_PROVIDER` | `offline` | `offline` (keyword matching, not AI, sends nothing out), `ollama` (a language model on this computer), `anthropic`, or `off` |
| `ANTHROPIC_API_KEY` | empty | Needed for `anthropic`. Calls cost money and send questions and store figures to Anthropic. |
| `ASSISTANT_MODEL` | `claude-opus-5-5`, or `qwen3.5:4b` with `ollama` | Model identifier. For `ollama` it must appear in `ollama list`. Change it when you change the provider |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Must be an `http` address on this computer; anything else is refused |
| `ASSISTANT_TIMEOUT` | `90` | Seconds allowed for one local model call |
| `ASSISTANT_DEADLINE` | `180` | Seconds allowed for one whole question |
| `ASSISTANT_CONTEXT` | `16384` | Context size asked of the local model. The tool descriptions alone need about 7,500 tokens |
| `STORE_MCP_TOKEN` | empty | Read by `run_mcp_server` only: a personal API token. Set it in the MCP client's configuration, not in `.env`. |

### Using the local model

1. Install [Ollama](https://ollama.com) and have it running on this computer.
2. Check which models are installed with `ollama list`. Downloading another is your choice; the application never downloads one.
3. In `.env` set `ASSISTANT_PROVIDER=ollama` and `ASSISTANT_MODEL=qwen3.5:4b`, then restart the application.

The assistant page says whether the model is ready. If it is not, questions are not answered; the application does not fall back to keyword mode. Read `docs/evaluation/AI_EVALUATION_RESULTS.md` section 5 before relying on its answers.

## Business settings

Changed by an administrator on the Settings page; every change is audited. The limits start at 0, so a manager is needed until the owner raises them.

| Key | Default | Meaning |
|---|---|---|
| `prices_include_tax` | true | Shelf prices already include tax |
| `expiry_alert_days` | 30, 14, 7 | Days before expiry at which alerts are raised |
| `expiry_risk_high` | 0.5 | Share of a batch unlikely to sell that counts as high risk |
| `expiry_risk_medium` | 0.2 | The same for medium risk |
| `cashier_discount_limit_percent` | 0 | Largest discount a cashier may give |
| `cashier_return_limit` | 0 | Largest refund a cashier may give |
| `return_window_days` | 7 | Days during which a cashier may accept a return |
| `wastage_approval_limit` | 0 | Largest wastage cost inventory staff may record alone |
| `over_receipt_tolerance_percent` | 0 | Over-delivery accepted without a manager |
| `default_lead_time_days` | 7 | Used when a supplier has none |
| `review_period_days` | 0 | Extra days of demand added when reordering |
| `subtract_projected_waste` | false | Reorder as if stock expected to expire unsold were absent |
| `forecast_stale_days` | 2 | Older model forecasts are not used |
| `supplier_metrics_min_orders` | 3 | Completed orders needed before supplier metrics show |
| `assistant_daily_question_limit` | 50 | Questions each user may send to the language model per day. Not applied in keyword mode |
