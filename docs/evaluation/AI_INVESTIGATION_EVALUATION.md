# AI investigation: evaluation

Run 2026-12-03. `qwen3.5:4b` on Ollama 0.40.19, RTX 4050 6 GB. Invented data throughout.

## 1. Method

| What | How |
|---|---|
| Intake: intent, product, asked checks | `evaluate_investigation` on the store of `analytics/benchmark_data.py` |
| Termination | Each resolved case is run to the end |
| Rules, limits, failed tools, permissions, no writes | `tests/test_shortage.py`, `tests/test_investigation.py` |
| Rules against planted situations | `evaluate_shortage`, `docs/evaluation/AI_EVALUATION_RESULTS.md` section 9 |

Baseline: **patterns alone**, which is how the assistant recognised these questions before.

Sets: `investigation_dev_v1.json` (12, used to tune) and `investigation_heldout_v1.json`
(28). The held-out file was written before the prompt and gate and run after tuning ended.
**It has the same author as the code**, who knew its wording while writing the gate. It is
not independent.

## 2. Held-out results

| Measure | Patterns alone | Patterns and model (each of 3 runs) |
|---|---|---|
| All cases | 15 of 28 | 27 of 28 |
| Shortage questions recognised, product right | 2 of 15 | 14 of 15 |
| Other questions left alone | 13 of 13 | 13 of 13 |
| Asked-for checks selected (resolved cases only) | none resolved | 2 of 2 |
| Investigations that completed | 1 of 1 | 13 of 13 |

- The one failure in all runs: H10, "How long will our Orange Juice stock last, given
  expected demand?" was not taken as a shortage question. Not fixed, to keep the set clean.
- "Completed" means every selected step succeeded, not that the conclusion was checked.
- With 15 and 13 cases, intervals are wide. Three identical runs are not three samples.
- Longest intake 3.2 s with the model loaded; 11 s on the first call, which loaded it.

Development set: patterns alone 7 of 12; with the model 9 of 12 on the first run and
12 of 12 after two changes ("some" is not a product; the prompt says a bare count is not a
shortage question).

## 3. Effect on the older question sets

The new intake was run over the questions of the four older sets (175). It takes one:
conversation S03, "Order some more milk." That case expects a request for clarification and
failed in all three earlier runs (step limit). It now gets a shortage report; it was not
rescored. **The full older sets were not rerun**; their other questions reach the same code
as before.

## 4. Live demonstration

One question in the browser on `generate_retail_data --size small --seed 7`: the product
was resolved, two tools ran, the report showed, and a proposal was made and rejected.

## 4a. Test suite

Whole suite, 2026-12-03: 761 passed, 1 failed, 1 skipped (30 minutes). The failure,
`test_evaluation.py::test_every_development_call_runs_and_its_facts_are_there`, was an
analytics query stopped by its 5-second limit; run alone it passed. The cause of the
slowness was not examined. Examined 2026-12-04: `docs/checks/ANALYTICS_TIMEOUT.md`.

## 5. Not measured

- Questions written by someone else.
- Whether recommendations are right for a real store.
- Hypothesis accuracy for the two new rules and two follow-up findings, beyond unit tests;
  the supplier and expiry thresholds are judgements. Supported supplier and expiry findings
  have no test.
- The Claude provider, which gets pattern recognition only.
- Follow-ups such as "should we reorder it?".
- Speed on a year of history.

## 6. Reproduce

With `DB_NAME` ending in `_demo`, `ASSISTANT_PROVIDER=ollama`, `ASSISTANT_MODEL=qwen3.5:4b`,
on an empty database:

```powershell
uv run python manage.py demo_database --reset --settings=config.settings_owner
```

```powershell
uv run python manage.py evaluate_investigation --settings=config.settings_owner --repeat 3
```

Full results: `var/evaluation/investigation-*.json` (ignored by Git).
