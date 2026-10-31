# Testing

How to run the tests, what they cover, and what was actually run. Anything not listed
as run in section 5 has not been verified; see also `docs/KNOWN_LIMITATIONS.md`.

## 1. Automated tests

```powershell
uv run pytest
```

Needs PostgreSQL and the setup in `README.md` steps 1 to 5. Tests run as `store_owner`
in a temporary database that is created and removed automatically. The tests in
`tests/test_database.py` and `tests/test_database_rules.py` also connect to the
application database as both roles and roll everything back.

The whole suite takes 25 to 35 minutes. One file at a time is quicker:

```powershell
uv run pytest tests/test_sales.py
```

| File | Tests | What it covers |
|---|---|---|
| `test_database.py` | 6 | Connection, the two roles and their privileges |
| `test_database_rules.py` | 33 | The database rejects broken stock, edited history and bad documents even when the services are bypassed |
| `test_accounts.py` | 8 | Roles, users, sign-in locking, audit |
| `test_stock.py` | 31 | Catalogue, receiving, reversal, FEFO, wastage, adjustments, expiry |
| `test_sales.py` | 27 | Checkout, tax, payments, idempotency, cancellation, returns and their limits |
| `test_procurement.py` | 13 | Reordering formula, order states, approval, partial delivery |
| `test_concurrency.py` | 9 | Simultaneous sales, retries, returns, receipts and reversals in separate threads |
| `test_forecasting.py` | 16 | Leakage, baselines, backtest, gates, activation, fallback, public-data mapping |
| `test_assistant.py` | 52 | Tools, permissions, MCP, proposals, injected text, question set, model loop with a fake client |
| `test_api.py` | 9 | API authentication, permissions, errors, idempotency |
| `test_web.py` | 16 | Every page per role, forms, CSRF, security headers |
| `test_investigation.py` | 22 | Intake with a fake model, conditional checks, limits, failed tools, report page, proposal |
| `test_smoke.py` | 1 | The application starts |
| `test_shortage.py` | 34 | Shortage rules and reorder traps, question patterns, chat, product page and proposal |
| `test_analytics_periods.py` | 52 | Period names, comparisons, coverage and formulas |
| `test_analytics_sales.py` | 52 | Sales and profit against hand-worked values, tax, returns, losses, reconciliation with the sales report |
| `test_analytics_stock.py` | 22 | Stock value, turns, cover, stockouts, unsold stock |
| `test_analytics_buying.py` | 21 | Purchases, cost changes, outstanding orders, baskets |
| `test_analytics_guard.py` | 17 | Read-only transaction on PostgreSQL: own and nested, rejected writes, time limit |
| `test_analytics_tools.py` | 40 | Five tools: values equal the service, roles, arguments, errors, injected text |
| `test_analytics_page.py` | 134 | Every ready-made question, roles, charts, evidence, drill-down |
| `test_analytics_assistant.py` | 22 | Prompt rules, follow-ups, number check, question limit and benchmark, with a fake client |
| `test_evaluation.py` | 26 | Answer traces, the strict score, confidence intervals, development questions and the copied-wording check, with a fake model |
| `test_drafting.py` | 28 | Draft commands read by code, refusals, misnamed figures |
| `test_ollama.py` | 31 | Local model provider with a fake model and server |
| `test_synthetic.py` | 10 | The made-up history generator |
| `test_ui_consistency.py` | 41 | Consistency of the pages |
| `test_unrecorded_and_answers.py` | 19 | Declining unrecorded figures, answers written by code |

Counts are collected test cases, including parameterised ones.

## 2. End-to-end check

`scripts/e2e_check.py` drives a running installation over HTTP and starts the MCP server
over stdio: sign-in, users, catalogue, ordering, delivery, checkout, cancellation,
return, wastage, stocktake, reports, assistant proposal, page loads and MCP calls.

**It creates data.** Use an empty, disposable database; it stops if any product exists.
Create an administrator there, start the application with `waitress-serve`
(`docs/DEPLOYMENT.md` section 2), then in a second window in the project folder:

```powershell
$env:E2E_URL = "http://127.0.0.1:8000"
```

```powershell
$env:E2E_ADMIN = "YOUR_ADMIN_USERNAME"
```

```powershell
$env:E2E_PASSWORD = Read-Host "Password of that test administrator" -MaskInput
```

```powershell
uv run python scripts/e2e_check.py
```

The script gives the same password to the test users it creates, so use one made for
this purpose.

## 3. Speed check

`scripts/perf_check.py` creates 20,000 products in an empty, disposable database, then
times barcode lookups and 30-line checkouts against a running server, and a few pages.
Its settings (`PERF_URL`, `PERF_ADMIN`, `PERF_PASSWORD`) work like those of the
end-to-end check.

```powershell
uv run python scripts/perf_check.py
```

## 4. Assistant question set

```powershell
uv run python manage.py evaluate_assistant --user YOUR_MANAGER_USERNAME
```

It reads store data, creates no order, and rejects any proposal its own questions make.
Results are in `docs/evaluation/AI_EVALUATION_RESULTS.md`.

The analytics set (72 cases) builds its own invented data, needs an empty database and
rolls everything back:

```powershell
uv run python manage.py evaluate_assistant --analytics
```

`--conversation` runs 20 follow-up, multi-step, injection and tool-failure cases the same way. `--repeat 3 --output results.json` repeats a set and keeps every answer and timing. With `ASSISTANT_PROVIDER=ollama` these run the real local model.

`--questions FILE` runs another set in the same format on the same data, such as the development set:

```powershell
uv run python manage.py evaluate_assistant --questions apps/assistant/evaluation/questions_dev_v1.json --repeat 3 --output var/evaluation/development.json
```

For these sets two scores are given. **Score** is the original one, kept so that earlier results can be compared. **Strict score** also compares every argument, refuses a stated net profit or payment figure, refuses figures in an answer that should decline or ask, and requires a row's figure beside its name. Both are text rules, so passing answers still need reading. The interval counts cases, not repeats. A saved file records the commit, a hash of the assistant and analytics source, the question file, the model and its digest, and for every answer what the model was sent and replied.

### Answer traces

Each stored assistant answer has an `assistant_run` row: model, prompt hash, messages sent, each model reply, each tool result as the model saw it, why the loop stopped and the time taken. Only the local model records the steps; other providers record the time and any crash. Rows are only added, and are kept as long as the messages are. Run the migration before using the assistant:

```powershell
uv run python manage.py migrate --settings=config.settings_owner
```

```powershell
uv run python manage.py shell -c "from apps.assistant.models import AssistantRun; import json; print(json.dumps(AssistantRun.objects.first().trace, indent=1))"
```

`tests/test_ollama.py` and `tests/test_synthetic.py` cover the local provider and the generator. The provider tests use a fake model and a fake server: they show how the application behaves around a model, never how well a model answers.

## 5. Verification record, 2026-12-01

All runs used a temporary PostgreSQL 17.5 cluster on Windows 11, **not** the installed
PostgreSQL service.

| Check | Result |
|---|---|
| Full test suite, final code | 220 passed in 12 minutes |
| Fresh clone: locked install, migrations on an empty database, `check`, `collectstatic`, `test_smoke.py`, `test_database.py`, `test_web.py` | All succeeded, 23 tests passed, no file changed by setup |
| End-to-end check on a fresh database, final code, Waitress, runtime role with no owner variables | 43 checks passed |
| Migrations on an empty database; `check`; `makemigrations --check` | Applied; no issues; no missing migrations |
| `check --deploy` with `DJANGO_HTTPS=true` | Two warnings, W005 and W021: HSTS is not applied to subdomains or preloaded |
| `collectstatic`, `check_expiry`, `reconcile_stock`, `build_daily_stats`, `generate_forecasts`, `train_forecast` | All succeeded. With no history, training reports that it needs 182 days and no model is active |
| `pg_dump`, then `pg_restore` into an empty database as `store_owner` | Same row and trigger counts; the runtime role still cannot update movements |
| Server log of the end-to-end run | No errors |
| Synthetic data, training and question set | See `docs/evaluation/AI_EVALUATION_RESULTS.md` |
| Public-data evaluation on the real files | Completed; see `docs/evaluation/AI_EVALUATION_RESULTS.md` section 3 |
| In the desktop app's Chromium-based browser, development server, synthetic data | Sign-in; assistant question, proposal rejected and confirmed; till sales by name and by code, with discount, split payment and change; opening-stock receipt with two lines; stocktake from counting to approval; reorder run to draft order; approval, sending and partial delivery with two batches; a return; report, user, settings, audit and forecasting pages. Form fields were mostly filled and buttons pressed by script |
| Speed, 20,000 products, Waitress, one user | Barcode lookup: 95th percentile 23 ms of 500 (target 200 ms). 30-line checkout: 95th percentile 320 ms of 100 (target 1 s). Reconciliation clean afterwards |
| Role checks | A scan of service functions and API read views found no user-facing one without a permission check |

After the interface redesign later the same day, the full test suite (220 passed) and the
end-to-end check (43 passed) were run again. Home, till with one completed sale, receipt,
products, goods receiving, reordering, sale, report, account and administration screens
were looked at in the same browser at desktop width, and the menu and a few pages at phone
width. The speed check was not repeated.

The speed check first measured barcode lookup at 220 ms. Opening a database connection
for each request was the cause; connections are now reused when debug is off. The same
check led to shorter dashboard lists and a paged forecasting page.

### Business analytics, 2026-12-01

| Check | Where | Result |
|---|---|---|
| Full test suite, final code | Installed PostgreSQL, temporary test database | 577 passed, none skipped or failed, in 25 minutes (the end-to-end check ran alongside for part of it) |
| Read-only guard, runtime role: own, nested and twice-nested transaction, write refused, settings restored, all five reports | Installed PostgreSQL, application database `store` (port 5432) | 21 checks passed. Only writes matching no row were attempted; the database holds no sales, so every report said "not recorded" |
| `check`; `makemigrations --check` | Temporary cluster, empty database | No issues; no missing migrations |
| `evaluate_assistant --analytics`, keyword mode | Temporary cluster, runtime role | 6 of 72 passed (`docs/evaluation/AI_EVALUATION_RESULTS.md`); no rows left behind |
| End-to-end check, Waitress, runtime role | Temporary cluster, fresh database | First run stopped at an outdated expectation of 14 tools; after changing it to 19, 43 checks passed. Server log without errors; backup restored |
| Analytics page, development server, synthetic data, desktop and phone width | Temporary cluster, desktop app browser | All 32 questions returned a page; sampled drill-down links opened; no console messages; no sideways page scroll at 375 px. Found and fixed: "Amounts in ." without a currency, record numbers shown as filters, an unknown product reported as zero |

Not run: any live language model, the large-data timing of the plan (milestone 7), and checkout
while analytics queries run.

### Local model and synthetic data, 2026-12-02

| Check | Where | Result |
|---|---|---|
| Full test suite | Temporary cluster | 660 passed and 1 failed in 34 minutes. The failure was a test expecting the old heading of `evaluate_assistant`; after correcting it, its file was rerun and passed. The whole suite was not run again after that |
| Generator, same seed twice (`small`) | Temporary cluster | Same fingerprint |
| Generator, `demo` size | Installed PostgreSQL, `store_demo` | Integrity and 8 scenario checks passed, about 12 minutes |
| Generator and reset refuse `store` and unmarked data | Temporary cluster and `store` name | Refused |
| Question sets on `qwen3.5:4b`, three runs each | This computer | See `docs/evaluation/AI_EVALUATION_RESULTS.md` section 5 |
| 150 one-line checkouts alone, then 150 with 3 processes running analytics | Installed PostgreSQL, throwaway copy of `store_demo` | Median 16 ms both; 95th percentile 31 and 32 ms; no errors; 87 analytics requests, none failed, longest 2.2 s |
| End-to-end check including MCP over stdio, development server, keyword mode | Temporary cluster, empty database | 43 checks passed |
| Assistant page with the local model, two questions over HTTP | Temporary cluster | Ready state shown; both answered (20 s and 7 s). Not looked at in a browser |

The checkout timing is of the service call, not of the web page, with one till.

## 6. Not covered

- The page scripts (`static/`) have no automated tests.
- No timing with several users at once or on the store's own machine.
- No live Anthropic call. One external MCP client (MCP Inspector, `docs/checks/MCP_STDIO_RESULTS.md`).
- No run on Linux, behind a reverse proxy or over HTTPS.

## 7. Release checks, 2026-12-04

| What | Where | Result |
|---|---|---|
| Full test suite | Clean copy of tracked and new files, fresh virtual environment, installed PostgreSQL | 791 passed, 1 skipped (a held-out set not written yet), 36 minutes |
| End-to-end check | Waitress, new disposable database, keyword mode | 68 checks passed |
| Drafting on the assistant page | `qwen3.5:4b` configured, generated data, over HTTP | Three commands proposed, confirmed to `DRAFT`; approval refused |
| MCP Inspector 2.17.0 over stdio | WSL client, Windows server | See `docs/checks/MCP_STDIO_RESULTS.md` |
| CI workflow | GitHub | **Not run** |
