# System Architecture

Status: implemented. Where the build differs from the original proposal, this document describes the build; reasons are in `docs/design/ARCHITECTURAL_DECISIONS.md`.

## 1. Shape

A **modular monolith**: one Django project, one PostgreSQL database, a few scheduled commands and a small MCP server process that reuses the same code. No microservices, queues, event streaming or multiple agents.

```mermaid
flowchart TD
    subgraph Browser
        POS[POS screen]
        BO[Back office pages]
        CHAT[Assistant page]
    end
    subgraph Django
        V[Views and API]
        SV[Domain services]
        AS[Assistant loop]
    end
    MCP[MCP server and tools]
    JOBS[Scheduled commands]
    DB[(PostgreSQL)]
    LLM[LLM provider API]

    POS --> V
    BO --> V
    CHAT --> V
    V --> SV
    V --> AS
    AS --> LLM
    AS --> MCP
    EXT[External MCP client] --> MCP
    MCP --> SV
    JOBS --> SV
    SV --> DB
```

**One rule holds the design together:** every change goes through a service function. Views, the API, MCP tools and scheduled jobs are thin callers. Permissions, validation, transactions and audit are in the service, so no caller can skip them.

## 2. Technology choices

| Concern | Choice | Reason | Main alternative and trade-off |
|---|---|---|---|
| Language | Python 3.12 | Installed; one language for web, ML and MCP | |
| Web framework | Django 5.2 LTS | Built-in auth, migrations, ORM transactions and row locks, test tools. Security fixes until April 2028 | FastAPI + SQLAlchemy + Alembic: lighter, but auth, admin and permissions must be assembled by hand. Django 6.x is newer but not long-term support; 6.2 LTS is announced for April 2027 and is the natural upgrade |
| JSON API | django-ninja | Typed schemas and automatic OpenAPI docs | Django REST framework: more common, more boilerplate |
| UI | Django templates, small plain JavaScript for the POS (HTMX was not needed) | No separate build or duplicated validation | React SPA: richer POS interaction, but a second app, API-first work and a build chain. Revisit only if the POS becomes hard to maintain |
| Database | PostgreSQL 17 | Row locks, constraints, partial indexes; verified in Phase 0 | SQLite cannot lock rows, so concurrency tests would be meaningless |
| ML | numpy, LightGBM; metrics written out | Standard, small, runs on CPU | XGBoost is equivalent here |
| Scheduling | Django management commands run by Task Scheduler or cron | No broker to operate | Celery: only if jobs outgrow this |
| MCP | Official `mcp` Python SDK 2.x | See section 7 | |
| Tests | pytest, pytest-django | Real PostgreSQL for all tests | |
| Dependencies | uv with a lock file | Reproducible setup | |

Library versions are locked in `uv.lock`. Waitress serves the application and WhiteNoise its static files.

## 3. Layout

```
config/            settings (runtime and owner), URLs, WSGI
apps/core/         errors, settings table, idempotency, clock, database grants, commands
apps/accounts/     users, roles and permissions, tokens, sign-in lock
apps/audit/        audit events
apps/catalog/ suppliers/ inventory/ sales/ expiry/ procurement/ stocktake/
apps/forecasting/ analytics/
apps/assistant/    tools, tool runner, proposals, MCP server, three providers, number check, answers written by code, shortage questions, question sets
apps/web/          page views
apps/api/          JSON API
templates/ static/ pages, one stylesheet, two scripts
db/ scripts/ tests/
```

In a domain app, `services.py` holds writes, `queries.py` reads, `calculations.py` pure formulas.

## 4. Dependencies between domains

```mermaid
flowchart LR
    catalog --> suppliers
    suppliers --> inventory
    inventory --> sales
    inventory --> expiry
    inventory --> stocktake
    inventory --> procurement
    sales --> forecasting
    forecasting --> expiry
    forecasting --> procurement
    procurement --> assistant
    expiry --> assistant
```

An arrow means "is used by". Only `inventory/ledger.py` writes balances and ledger entries; sales, returns, receiving, wastage and stocktake call it. Receiving lives in `procurement/receiving.py` because it updates orders, so inventory does not import procurement services.

## 5. Deterministic and probabilistic parts

| Deterministic (authoritative) | Probabilistic (advisory) |
|---|---|
| Balances, FEFO, expiry status, tax, totals | Demand forecast |
| Reorder and risk formulas | Assistant language and tool selection |
| Permissions, approvals, validation | |
| Analytics figures, periods, comparisons and observations | |

A forecast is stored data with a model name, version and date. A formula consumes it. If forecasts are missing or stale (older than 2 days), services fall back to the moving average and say so. The assistant never computes balances or quantities.

## 6. Cross-cutting concerns

**Authentication.** Django session auth for browsers. Personal API tokens (stored hashed, revocable) for MCP clients. Four roles, one per user, mapped to named permissions such as `po.approve` in `accounts/roles.py`.

**Errors.** One format:

```json
{"error": {"code": "INSUFFICIENT_STOCK", "message": "Only 3 units are sellable.", "details": {"product_id": 12, "available": "3.000"}}}
```

| HTTP | Codes |
|---|---|
| 400 | `VALIDATION_ERROR` |
| 401 / 403 | `NOT_AUTHENTICATED`, `PERMISSION_DENIED` |
| 404 | `NOT_FOUND` |
| 409 | `INSUFFICIENT_STOCK`, `PRICE_CHANGED`, `DUPLICATE_RECEIPT`, `IDEMPOTENCY_CONFLICT`, `STALE_VERSION`, `INVALID_STATE`, `RECEIPT_ALREADY_CONSUMED` and others listed in `docs/API.md` |
| 500 | `INTERNAL_ERROR` (details logged, not returned) |

**API** version 1 under `/api/v1`: see `docs/API.md`.

**Configuration** from environment variables: database connection, secret key, debug flag, allowed hosts, timezone, store details, assistant mode, key and model (`docs/CONFIGURATION.md`). `.env.example` is committed; `.env` is not. Business settings that managers change (thresholds, limits) live in a database table with an audit trail.

**Logging.** To standard output, for the service manager to capture; errors carry a request ID. The audit table records business events and is separate from logs.

**Scheduled commands.** `check_expiry`, `build_daily_stats`, `reconcile_stock` (daily); `train_forecast` (weekly); `generate_forecasts` (daily). Each records start, finish and outcome; the dashboard shows the last run of each.

**Backup.** `pg_dump`, described in `docs/DEPLOYMENT.md`; scheduling and retention are the operator's.

**Deployment.** One machine in the store running the app behind a production WSGI server, with PostgreSQL local. Development server is not used in production. See `docs/DEPLOYMENT.md`.

## 7. Forecasting component

`train_forecast` builds daily data from sales and the ledger, evaluates baselines and models, and records a `model_run` with the saved model. `generate_forecasts` writes rows into `forecast`. Reordering, expiry risk, the pages and the assistant read demand through `forecasting.demand.for_products`, which falls back to the moving average; the API exposes it at `/api/v1/forecasts`. No separate model server.

## 8. Assistant and MCP

- `assistant/tools.py` holds the tool functions and their input schemas. Each takes a user and validated arguments and calls queries or services. `assistant/runner.py` applies permissions, validation, errors and logging.
- `assistant/mcp_server.py` exposes them with the SDK's low-level `Server` (`MCPServer` ignores unknown arguments). The signed-in user is bound when the server object is created, never passed as an argument. External clients use stdio with a personal token.
- The assistant page calls the same server through the SDK's in-memory client, so both paths exercise identical tools.
- Three providers, chosen by configuration: keyword matching (`offline.py`, default), a model on this computer through Ollama (`ollama.py`), and a Messages API tool-use loop (`claude.py`, never run against the live API). The language-model providers have the same interface, `answer(question, history, tools, call)`.

### Local model

`ollama.py` calls `/api/chat` with the Python standard library; there is no agent framework and no new dependency. Only a local `http` address is accepted, and proxies and redirects are not followed.

| Limit or safeguard | Value or behaviour |
|---|---|
| Tool calls and rounds per question | 8 and 6 |
| Time | 90 s per model call, 180 s per question |
| Refused arguments or unknown tool | One correction allowed per tool |
| A request that failed | Not run again with the same arguments |
| Sent to the model | At most 40 rows per list, 12,000 characters per result, 18,000 per question; definitions left out; cut results are marked. The page shows the full result |
| Earlier turns | At most 6,000 characters. Earlier queries are given as tool calls, with up to 20 record ids and names and no figures |
| Added by code to the answer | The number warning; that nothing was retrieved after a failure; that a proposal has created nothing |
| Removed by code from the answer | A currency sign (the data names none) and record ids |

It is one model call at a time on a small GPU; other questions wait. There is no streaming.

**Answers decided by code.** `unrecorded.py` declines questions about things the store does not record before a model is asked. `answers.py` writes money reports from the tool results. A question about one product running low goes to `investigation.py`, in every mode: `planner.py` recognises it (word patterns, then one local-model call), code runs the tools and `investigate.py` writes the report (`docs/design/AI_IMPLEMENTATION_SPECIFICATION.md`). Each answer's `AssistantRun` row records how it was reached.

**Shortage investigation.** `procurement/shortage.py` gathers stock, demand, open and past orders and losses in one read-only transaction, tests fixed rules and states a reorder position. It stores nothing of its own: the result is kept in the tool-call log. The product page shows it and can make an ordinary proposal.

**Hosting trade-off (Q11).** Anthropic's Managed Agents would run the agent loop for us. The self-hosted loop is recommended because role checks, confirmation and tools live inside this application and conversation history stays in our database. The cost is that we write and maintain the loop. Either way, tool results sent to the model leave the store, so approval is needed before enabling it.

### Business analytics

```mermaid
flowchart LR
    P[Analytics page: ready-made questions] --> S
    Q[Assistant or MCP client] --> T[Tool runner: permission, validation, log] --> S
    S[apps/analytics/service.py: permission, periods, read-only transaction] --> DB[(PostgreSQL)]
    S --> R[Structured result: figures, definitions, quality notes]
    R --> P
    R --> Q
```

| Module in `apps/analytics/` | Content |
|---|---|
| `periods.py` | Period names to dates, comparison periods, coverage of recorded history |
| `calculations.py` | Definitions shown to users; shares, changes, trend test, unusual-week rule |
| `sales.py`, `baskets.py`, `inventory.py`, `procurement.py` | Database queries. The basket queries are parameterised SQL; grouping and sorting come from fixed lists |
| `service.py` | The five reports: permissions, limits, the read-only guard, the result shape |
| `benchmark_data.py` | Invented data for scoring the assistant |

The page's questions are in `apps/web/guided.py`, its presentation in `apps/web/analytics_display.py`, and `apps/web/charts.py` builds SVG charts without scripts or inline styles. There is no migration, new table, cache or new dependency.

**Read-only guard.** On its own, the service starts a `REPEATABLE READ, READ ONLY` transaction, so totals and rows come from one snapshot. Inside an existing transaction (a savepoint) it sets `transaction_read_only` for that part; the outer isolation level then applies. Both set a 5 second `statement_timeout` per statement and always roll back, which restores the settings. PostgreSQL, not Python, rejects a write. A stopped statement returns `QUERY_TOO_LARGE`. The guard covers the analytics service only; the tool runner writes its log afterwards.

**Language-model modes** (off by default). The model chooses a tool and words the answer. `assistant/grounding.py` compares the numbers in the reply with the tool results, arguments, question and date, and adds a warning if one is unmatched. It cannot tell whether a real number is attached to the right thing and ignores numbers written as words, so the tables are authoritative. Earlier answers are sent with a note of the queries used, not their figures. A per-user daily question limit applies.

### Synthetic data

`apps/core/synthetic/` generates a history for evaluation (`generate_retail_data`). It calls the ordinary services with the clock set to past days, so every rule and constraint applies; nothing is bulk inserted into business tables. It runs only on a database ending `_demo`, records the run in one `setting` row, and writes the injected situations to a Git-ignored file that no tool can read. `validation.py` checks the result with its own queries. No model or migration was added.

## 9. Not building, and what would change that

| Not building | Reconsider when |
|---|---|
| Microservices, message broker | Separate teams or multiple stores need independent scaling |
| Redis cache | Measured slow queries that indexes cannot fix |
| React SPA | POS interaction becomes unmanageable |
| Offline POS | The store's network is shown to be unreliable (note: this is a large design change) |
| Vector database, RAG | The assistant must answer from documents |
