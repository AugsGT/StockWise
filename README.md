# StockWise

Supermarket inventory and procurement management for a single store: catalogue and suppliers, batch inventory with first-expired-first-out sales, receiving, point of sale, returns, expiry and wastage, stocktaking, purchasing and reordering, reports, business analytics, demand forecasting, and an assistant with an MCP server.

Django 5.2, PostgreSQL 17, server-rendered pages with plain JavaScript, JSON API.

Read `docs/KNOWN_LIMITATIONS.md` before relying on it. It is a portfolio project that has not run a real shop; all data used with it is invented or public.

## Architecture

One Django application (a modular monolith) on one PostgreSQL database. Pages, JSON API, assistant and MCP server all call the same services, so permissions and rules are enforced in one place.

```mermaid
flowchart LR
    Pages[Web pages] --> Services
    API[JSON API] --> Services
    Chat[Assistant page] --> Tools[MCP tools]
    Client[External MCP client, stdio] --> Tools
    Chat -.-> Model[Local model via Ollama]
    Tools --> Services[Domain services and rules]
    Services --> DB[(PostgreSQL)]
```

The language model never calculates stock figures, writes to the database or approves anything.

## Workflows

- **Inventory:** goods are received as batches with expiry dates; every change is an append-only stock movement. Expiry alerts, wastage and stocktakes with manager approval.
- **Sales:** the till sells first-expired-first-out, never from expired or quarantined batches; returns and cancellations reverse through the same records.
- **Procurement:** reorder suggestions, draft order, manager approval within limits, sent outside the system, then recorded and received. Nothing is sent automatically.

Details: `docs/design/WORKFLOW_SPECIFICATION.md`.

## Assistant and MCP

Twenty tools defined once in `apps/assistant/tools.py`. The application's assistant calls them through an in-memory MCP client; `manage.py run_mcp_server` offers the same tools over stdio.

| Kind | Tools |
|---|---|
| Search and stock | `search_products`, `search_suppliers`, `get_inventory_status`, `get_inventory_value`, `get_stocktake_discrepancies` |
| Expiry | `get_expiring_batches`, `get_expiry_risk`, `get_batch_sales_history` |
| Demand and reordering | `get_sales_velocity`, `get_demand_forecast`, `get_reorder_recommendations`, `investigate_shortage` |
| Suppliers and orders | `get_supplier_products`, `get_supplier_delivery_history`, `get_purchase_order_status` |
| Analytics | `analyse_sales`, `analyse_baskets`, `analyse_inventory_performance`, `analyse_procurement` |
| Proposes a write | `create_draft_purchase_order` (a person must confirm it) |

Identity comes from the signed-in user or a personal token, never from a tool argument, and each call is checked against the user's role and logged. See `docs/design/MCP_TOOL_SPECIFICATION.md` and the [stdio test results](docs/checks/MCP_STDIO_RESULTS.md). MCP Inspector has been tested as an external client; desktop assistants and editors have not.

### Local model

The default, `ASSISTANT_PROVIDER=offline`, is keyword matching and not AI. To use a model on your computer, install [Ollama](https://ollama.com), then:

```powershell
ollama pull qwen3.5:4b
```

Set these in `.env` and restart:

```
ASSISTANT_PROVIDER=ollama
ASSISTANT_MODEL=qwen3.5:4b
```

Developed with a 6 GB NVIDIA RTX 4050. The application itself never downloads a model. The general assistant did not reach its accuracy targets (`docs/evaluation/AI_EVALUATION_RESULTS.md`): check anything it writes against the tables.

### Drafting purchase orders

Clear commands such as "Draft purchase orders" or "Order 24 Fresh Milk from Fresh Co" are read by code, not by the model. They go through `create_draft_purchase_order`, which only proposes; you confirm it, and the draft still needs approval. Approving or sending is refused.

### Shortage investigation

Ask, for example, "Why is Orange Juice running low, and should we reorder?" Patterns, or one structured model call, identify the product and requested checks. Code then decides which tools run, applies fixed rules to the results and writes the report. A model cannot add a figure or a conclusion.

On 28 held-out questions written by the author, patterns alone handled 15 and patterns with the model 27. This is not an independent benchmark. See `docs/evaluation/AI_INVESTIGATION_EVALUATION.md` and the [evidence and limits](docs/evaluation/README.md).

### Demonstration

There are no screenshots yet. To try it: set up as below, create a disposable `_demo` database with made-up history (see *A large made-up history for evaluation*), create an administrator in it, start the server and open **Assistant**.

## Forecasting

The application forecasts with a 28-day moving average. A LightGBM experiment on public data gave 13.2% lower lead-time WAPE than that average on a 500-series sample over four weekly test origins; the model is **not** activated, and the same pipeline failed its gate on synthetic data. See [evidence and limits](docs/evaluation/README.md).

Public data: [FreshRetailNet-50K](https://huggingface.co/datasets/Dingdong-Inc/FreshRetailNet-50K) by Dingdong-Inc, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The data is not included in this repository.

## Requirements

- Windows with PowerShell (the Python code is portable; only these commands assume Windows)
- Python 3.12
- [uv](https://docs.astral.sh/uv/)
- PostgreSQL 17, running locally

## Setup

Run these from the project folder.

### 1. Install dependencies

```powershell
uv sync --locked
```

### 2. Create the database roles

This asks for the password of the PostgreSQL superuser `postgres`.

```powershell
& 'C:\Program Files\PostgreSQL\17\bin\psql.exe' -h localhost -p 5432 -U postgres -d postgres -f db/setup_roles.sql
```

The script stops without changes if a database named `store` already exists with a different owner.

### 3. Set the two passwords

Each command asks for the `postgres` password, then the new password twice. Use two different passwords.

```powershell
& 'C:\Program Files\PostgreSQL\17\bin\psql.exe' -h localhost -p 5432 -U postgres -d postgres -c '\password store_owner'
```

```powershell
& 'C:\Program Files\PostgreSQL\17\bin\psql.exe' -h localhost -p 5432 -U postgres -d postgres -c '\password store_app'
```

### 4. Create the local configuration

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Generate a secret key:

```powershell
uv run python -c "import secrets; print(secrets.token_urlsafe(50))"
```

Open `.env` and fill in `DJANGO_SECRET_KEY`, `STORE_TIMEZONE`, `DB_PASSWORD` and `DB_OWNER_PASSWORD`. Git ignores this file. All variables are in `docs/CONFIGURATION.md`.

### 5. Create the tables

```powershell
uv run python manage.py migrate --settings=config.settings_owner
```

### 6. Create the first administrator

```powershell
uv run python manage.py createsuperuser
```

### 7. Run it on your own machine

Set `DJANGO_DEBUG=true` in `.env`, then:

```powershell
uv run python manage.py runserver 127.0.0.1:8000
```

Open <http://127.0.0.1:8000/>. This server is for development only; see `docs/DEPLOYMENT.md` for production.

## First use

The home page lists the first-time setup steps until the store has stock.

1. **Administration, Settings:** check tax inclusion and the approval limits (they start at 0).
2. **Administration, Staff accounts:** create managers, cashiers and inventory staff.
3. **Products, Categories, units and tax:** add at least one of each.
4. **Buying, Suppliers** and **Products:** add them, activate products, link each to its supplier with a cost.
5. **Receive goods:** enter existing stock as *Opening stock*.
6. Sell at **New sale (till)**. A barcode scanner that types like a keyboard works.

### Trying it with made-up data

On an **empty, disposable** database only:

```powershell
uv run python manage.py load_demo_data --admin YOUR_ADMIN_USERNAME
```

The data is synthetic and the application labels it as such.

### A large made-up history for evaluation

`generate_retail_data` builds suppliers, products, a year of sales, receipts, orders, returns, wastage and stocktakes through the normal services, with eight known situations put into it. It writes only into a database whose name ends in `_demo`, never your store.

```powershell
$env:DB_NAME = 'store_demo'
```

```powershell
uv run python manage.py demo_database --settings=config.settings_owner
```

```powershell
uv run python manage.py generate_retail_data --size demo --seed 42
```

Sizes are `small` (60 days, about 2,000 sales, about a minute), `demo` (365 days, about 22,000 sales, about 13 minutes on the development machine) and `large` (730 days; not tried). The report and the list of injected situations are written to `var/synthetic/`. `demo_database --reset` empties the demonstration database; it refuses any other name and any database holding records the generator did not create. Generated users have no password; to sign in, create your own with `createsuperuser` while `DB_NAME` is still set. Close that PowerShell window, or remove `DB_NAME`, to return to your store.

### Business analytics

Managers and administrators: **Business analytics** in the menu. Choose a period and pick a question. It needs no language model and sends nothing outside. Read the notes under a result; in particular, results assume the unit costs you enter exclude purchase tax, so always enter costs without it.

## Everyday commands

| Command | Purpose |
|---|---|
| `manage.py check_expiry` | Raise expiry alerts |
| `manage.py reconcile_stock` | Check balances against movements |
| `manage.py build_daily_stats` | Rebuild daily sales figures |
| `manage.py train_forecast` | Train and evaluate forecasting models |
| `manage.py generate_forecasts` | Forecast from the active model |
| `manage.py run_mcp_server` | MCP server over stdio |
| `manage.py demo_database` | Create, or with `--reset` empty, a `_demo` database (owner settings) |
| `manage.py generate_retail_data` | Fill a `_demo` database with made-up history |
| `manage.py evaluate_assistant --user NAME` | Score the assistant on its question set |
| `manage.py evaluate_assistant --analytics` | Score the analytics question set (empty database only) |
| `manage.py evaluate_assistant --conversation` | Score follow-up, multi-step and failure cases (empty database only) |

Prefix each with `uv run python`. Scheduling is described in `docs/DEPLOYMENT.md`.

## Tests

```powershell
uv run pytest
```

Tests use the owner role and a temporary database. One group also connects to the application database, so setup steps 2, 3 and 5 must be done. No model server or API key is needed: model tests use fake clients. The full suite takes about 30 minutes on the development machine. See `docs/TESTING.md`.

### Continuous integration

`.github/workflows/ci.yml` runs on pushes to `main` and on pull requests: PostgreSQL 17, the two roles, a missing-migration check, migrations and the whole suite, with throwaway credentials and cached dependencies. **It has not yet run on GitHub.**

To reproduce it locally, after setup:

```powershell
uv sync --locked
```

```powershell
uv run python manage.py makemigrations --check --dry-run
```

```powershell
uv run pytest -q -rs
```

Not part of CI, because they need a running application, a model or a GPU: `scripts/e2e_check.py`, `scripts/perf_check.py`, `evaluate_assistant`, `evaluate_investigation` and `train_forecast` on public data.

## PostgreSQL roles

| | `store_owner` | `store_app` |
|---|---|---|
| Used by | Migrations and tests | The running application |
| Settings module | `config.settings_owner` | `config.settings` (default) |
| Superuser, create roles, bypass row security | No | No |
| Create databases | Yes, for the test database | No |
| Owns the database and tables | Yes | No |
| Change the schema | Yes | No |
| `DELETE` | Yes | Only on the tables listed in `apps/core/db_roles.py` |
| Change or delete history (movements, sales, payments, audit) | Blocked by triggers | Blocked by privileges and triggers |

A machine that only runs the application should not have the owner password.

## Layout

| Path | Contents |
|---|---|
| `config/` | Settings and URL configuration |
| `apps/` | One application per domain; `services.py` holds writes, `queries.py` reads |
| `apps/web/`, `templates/`, `static/` | Pages |
| `apps/api/` | JSON API |
| `apps/assistant/` | Tools, MCP server, assistant |
| `db/` | Database role setup |
| `tests/` | Tests |
| `docs/` | Design, operation, evaluation evidence and history |
| `scripts/e2e_check.py`, `scripts/perf_check.py` | End-to-end and speed checks against a disposable installation |

## Documents

| Document | Contents |
|---|---|
| `docs/design/PRODUCT_REQUIREMENTS.md` | Requirements, roles, calculations |
| `docs/design/SYSTEM_ARCHITECTURE.md` | Architecture |
| `docs/design/DATABASE_DESIGN.md` | Tables, invariants, transactions |
| `docs/design/WORKFLOW_SPECIFICATION.md` | Business workflows |
| `docs/design/ARCHITECTURAL_DECISIONS.md` | Decisions made while building; open questions |
| `docs/API.md` | HTTP API |
| `docs/CONFIGURATION.md` | Environment variables and settings |
| `docs/design/MCP_TOOL_SPECIFICATION.md` | Assistant tools and MCP |
| `docs/history/BUSINESS_ANALYTICS_IMPLEMENTATION_PLAN.md` | Analytics plan and metric definitions |
| `docs/evaluation/AI_EVALUATION_PLAN.md`, `docs/evaluation/AI_EVALUATION_RESULTS.md` | Forecasting and assistant evaluation |
| `docs/TESTING.md` | Tests and verification record |
| `docs/DEPLOYMENT.md` | Production, jobs, backups |
| `docs/KNOWN_LIMITATIONS.md` | What is missing, untested or blocked |
| `docs/evaluation/AI_INVESTIGATION_EVALUATION.md`, `docs/evaluation/` | Shortage investigation and forecasting evidence |
| `docs/checks/` | MCP test results, analytics timeout investigation |
| `evaluation/independent/` | Brief for an independent evaluator (not yet done) |
| `docs/design/AI_IMPLEMENTATION_SPECIFICATION.md` | Shortage investigation design |
| `docs/history/` | Earlier AI reviews and the analytics plan, kept as written at the time |
