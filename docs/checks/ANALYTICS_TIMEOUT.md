# Intermittent analytics timeout: investigation

2026-12-04.

## Symptom

`tests/test_evaluation.py::test_every_development_call_runs_and_its_facts_are_there`
failed once in a full run (2026-12-03) with an analytics query stopped by the 5-second
limit. It passed alone.

## Query

The history query of `_returns` in `apps/analytics/sales.py`: `sale_return_line` joined to
`sale_allocation`, `sale_line`, `product` and `sale_return`, with an `IN` subquery on the
same tables. Case D01, February 2026.

## Cause

Outdated planner statistics, not data volume or a missing index.

- The test builds its store inside a transaction that is rolled back (388 sales, 541
  allocations, 3 return lines at capture). Autovacuum cannot analyse uncommitted rows.
- When `pg_class` says a table has pages but **zero rows**, the planner expects one row
  from every step and chooses nested loops, including a full index scan with a join filter
  inside another loop.
- The indexes needed for a good plan exist.

## Reproduction

Run `ANALYZE` after the catalogue is created but before the first sale, then run the cases.

| Statistics | Result |
|---|---|
| Rows 0, pages above 0 | Stopped at the 5 s limit on D01 (every such run: 3 of 3 in the last series, plus earlier ones) |
| Rows 0, pages 0 | Passed, 0.7 s |
| Never analysed (rows -1) | Passed, 0.6 s (3 runs) |
| `ANALYZE` after the build | All 40 cases, 0.6 to 0.7 s |

Without the limit, `EXPLAIN (ANALYZE)` of the bad plan was still running after 11 minutes
and was cancelled. So its execution plan was inspected with plain `EXPLAIN`.

**Inference, not observed:** in the full suite these statistics come from earlier tests,
because the row and page counts in `pg_class` are updated in place and are not undone by a
rollback. The state at the moment of the original failure was not recorded.

## Protections

The read-only transaction and the 5-second statement timeout worked: the query was
stopped and reported as `QUERY_TOO_LARGE`. The limit is unchanged.

## Fix

The test, and the benchmark fixture in `tests/test_analytics_assistant.py`, run `ANALYZE`
after building their store, as `evaluate_assistant --analytics` already did. No
application code changed and no assertion was weakened.

Checks after the change: the failing test passed 10 of 10 runs. Repeated passes alone would
not show a fix for an intermittent fault; the evidence is the reproduction and the test below.

## Regression test

`tests/test_evaluation.py::test_the_cases_run_after_statistics_said_the_tables_were_empty`
creates the state (build, roll back, `ANALYZE`; it asserts zero rows with pages above zero),
builds again, analyses and runs all cases. A copy without that second `ANALYZE` failed with
the time-limit error in 3 of 3 runs; the test itself passed 3 of 3.

## Timings

| | Result |
|---|---|
| Before: bad statistics | Stopped at 5 s; without the limit still running after 11 min |
| After `ANALYZE`: all 40 cases, test store (388 sales) | 0.6 to 0.9 s |
| One year of synthetic history (21,757 sales, 45,974 lines, 212 return lines), analysed statistics | `analyse_sales` 0.34 to 0.62 s in total; returns query at most 52 ms |

The bad state was **not** reproduced on the year-sized database.

## Does the fix depend on running ANALYZE?

Yes, and only in tests. An installation relies on autovacuum, as PostgreSQL normally does.
The state needs tables whose pages hold no live rows. Sales history is never deleted by
the application, so there it needs a large rolled-back load followed by autovacuum. That is
an inference. Looking up the sale-line ids first, instead of the `IN` subquery, was tried:
it avoided the time-limit error in one run in the bad state but that run took 12.5 s in all,
so the query was left unchanged.
