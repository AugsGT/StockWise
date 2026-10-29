# AI Evaluation Plan

Status: pipeline implemented; results so far are in `docs/evaluation/AI_EVALUATION_RESULTS.md`. All thresholds below are proposals fixed **before** seeing results.

## 1. Question to answer

> Does a trained model lead to better replenishment decisions than a simple average, for the products this store sells?

Lower forecast error alone is not enough.

## 2. What counts as AI here

| Component | Type |
|---|---|
| Moving average, seasonal naive | Statistical baselines |
| LightGBM demand model | Machine learning |
| Assistant | Language model for interpretation and explanation |
| FEFO, reorder formula, expiry risk, alerts | Deterministic rules, never labelled AI |

## 3. Data

### 3.1 Required, per product and day

| Field | Source |
|---|---|
| Units sold (**forecast target**) | Sales on that date, excluding cancelled ones (cancellation is same-day only) |
| Units returned | Returns **dated that day**, in a separate column for analysis |
| Opening and closing sellable stock | Ledger and batch expiry |
| Out-of-stock flag | Below |
| Price and discounted units | Sale lines; catalogue price history from audit events |
| Category, unit | Catalogue |
| Day of week, week, month | Calendar |

Days with no sales are explicit zero rows, only from the product's first stocked day and while it is active.

### 3.1a Event-date rule (no leakage)

A forecast made at the end of day `t` may use only information that existed then.

- Returns are never subtracted from the original sale date, and not from the target at all. A later return must not change an earlier observation.
- The target is therefore **units sold**, not net of returns. This can overstate demand where returns are common, so return rates are reported. Restocked returns raise available stock in the reorder formula.
- Stockout flags, stock levels and prices for day `d` come from events dated up to `d`.
- Today's partial row is excluded from training and features.

### 3.2 Not used, because the system does not record it

Holidays, weather, competitor prices, footfall, advertising. Lead time affects the reorder formula, not customer demand, so it is not a demand feature.

### 3.3 The data problem

The system starts with no history. There are two evaluation tracks and one test aid. They produce **separate reports**, are never pooled or averaged, and every dataset row and model records its `data_source`.

| Track | Source | Can show | Cannot show |
|---|---|---|---|
| Test aid (`SYNTHETIC`) | Generator creating sales through the real services | Pipeline correctness, leakage tests, censoring logic | Anything about accuracy or usefulness |
| P: public data (`PUBLIC`) | Public retail data, offline | Whether the method beats baselines **on that dataset** | Performance in this store, or that replenishment and expiry decisions work |
| S: store data (`STORE`) | This store's recorded transactions | Actual usefulness | |

Candidates for track P (FreshRetailNet-50K was downloaded with the owner's approval on 2026-12-01):

| Dataset | Checked | Strengths | Limits |
|---|---|---|---|
| [FreshRetailNet-50K](https://huggingface.co/datasets/Dingdong-Inc/FreshRetailNet-50K) | Dataset page, 2026-12-01: license shown as CC BY 4.0; dates 2024-03-28 to 2024-06-25; about 4.85M rows; hourly sales and stock status | Fresh goods with stockout labels, suited to censoring | Only 97 days with the evaluation file; the card says sales values are multiplied by a coefficient |
| M5 (Walmart) | License **not confirmed**; competition terms must be read | Long daily history, widely benchmarked | No stock availability, so demand and stockouts are confounded |

Recommendation: FreshRetailNet-50K, comparing relative errors only because its units are scaled. M5 only if its terms permit your use.

#### What FreshRetailNet-50K cannot validate

The columns listed on the dataset page do not include the following:

| Needed for the full workflow | In the listed columns | Consequence |
|---|---|---|
| On-hand quantity and batches | No; only a stock status | Cannot check balances, FEFO or availability |
| Receipts, orders, lead times, delivery reliability | No | Replenishment timing is assumed |
| Expiry dates and shelf life | No | Waste is entirely simulated |
| Purchase cost and selling price | No; a discount field only | No money values or margins |
| Wastage records | No | Simulated waste cannot be compared with real waste |
| Returns | No | Return effects cannot be studied |
| Pack sizes, minimum orders | No | Assumed |

So track P can compare **forecast accuracy**, and can compare forecasts **inside an assumed simulation**. It cannot validate the replenishment or expiry workflow. Its weather, holiday and activity fields are not used, because the store system does not record them. Its stock status covers only part of the day, so its stockout definition differs from section 4 and the mapping must be documented.

### 3.4 Minimum history (proposed)

| Use | Requirement |
|---|---|
| Moving average for a product | 14 in-stock days |
| Training on store data | 26 weeks across the store |
| Seasonal claims | At least two occurrences of the season |
| Otherwise | "Insufficient history", manual reorder |

## 4. Stockouts and censored demand

Zero sales while unavailable is not zero demand. Selling out during a day also hides demand.

- `was_out_of_stock` is true if sellable stock was 0 at opening or reached 0 during the day. It is derived from the ledger, expiry dates and audited quarantine changes.
- Refused POS scans are kept as supporting evidence, not added to demand.
- **Training:** exclude flagged days from targets; compute lags and rolling averages from valid days, with a count of valid days as a feature.
- **Evaluation:** score only unflagged days, and report how many were excluded.
- Compare against one alternative (replace flagged days with the recent same-weekday average). Keep exclusion unless the alternative is clearly better on artificially censored data, where in-stock days are hidden on purpose and the truth is known.
- Known bias: excluding sell-out days removes some high-demand days, so forecasts may run low. Report bias.

A stock system that is wrong (phantom stock) produces zeros not flagged as stockouts. Report long zero runs on usually fast products.

## 5. Models

| Model | Definition |
|---|---|
| B1 Moving average | Mean of the last 28 valid days |
| B2 Seasonal | Mean of the same weekday over the last 4 valid weeks |
| M1 LightGBM | One model across products; predicts day `t + h` using data up to `t`, with horizon `h` as a feature; Poisson or Tweedie objective chosen on validation |

Features for M1: lags (latest, 7, 14, 28 days), rolling mean and spread (7 and 28 days), valid-day counts, day of week, week and month (only with enough history), catalogue price as known at the origin, recent share of discounted units, product and category. No price or discount is taken from the target day's sales, because the system has no record of promotions planned in advance. Return counts are not features in the first model.

The **baseline to beat** is whichever of B1 and B2 scores better on validation. Tune lightly; record every configuration tried.

## 6. Backtesting

- Rolling origin: at least 4 weekly forecast origins for validation, then a final untouched test period of 4 weeks. With the 90-day dataset, use 7-day horizons.
- Horizon matches lead time plus review period (default tests: 1 to 7 days, and 14 if data allows).
- No random splits.
- Automated leakage test: adding or changing any event dated after the origin (sale, return, cancellation, receipt or price change) must not change any dataset row up to the origin, any feature or any forecast.
- All models are scored on identical rows. Fixed seed; dataset snapshot and code version recorded.

## 7. Metrics

With actual `y` and forecast `f` over valid rows:

| Metric | Formula | Use |
|---|---|---|
| MAE | mean(abs(y - f)) | Error in units |
| RMSE | sqrt(mean((y - f)^2)) | Penalises large misses |
| WAPE | sum(abs(y - f)) / sum(y) | Main headline, safe with zeros |
| Bias | sum(f - y) / sum(y) | Under or over ordering |
| Lead-time WAPE | WAPE of demand summed over the lead time | What the reorder formula consumes |

WAPE is "not defined" when total actual is 0. Report overall, per category, per sales-volume group (fast, medium, slow), per horizon and per product, with the count of products where the model wins and loses.

## 8. Inventory simulation

Replays test-period demand day by day. Daily order: receive due orders, expire stock, sell by FEFO, review, order using the **same** formula as the application. Only the forecast source differs.

### 8.1 Assumptions

Values marked as assumed are **chosen for comparison, not measured**. Every report prints the values used and marks each `recorded`, `dataset` or `assumed`.

| Input | Track P (assumed; proposed low / middle / high) | Track S source |
|---|---|---|
| Demand | Dataset sales on in-stock days; stockout days skipped | Recorded sales, same rule |
| Unmet demand | Lost; no backorder or substitution | Assumed, same |
| Lead time | 1 / 2 / 4 days, fixed | Receipt history, else supplier record |
| Review period | Daily review | Store setting |
| Delivery | On time and complete | Assumed unless enough supplier history |
| Shelf life on arrival | 2 / 5 / 10 days, same for all products | Recorded expiry minus receipt date |
| Starting stock | 0 / 3 / 7 days of average training demand | Recorded balances |
| Age of starting stock | One fresh batch | Recorded batches |
| Safety stock | 0 / 1 / 3 days of average training demand | Product setting |
| Pack size and minimum order | None; any quantity | Supplier record |
| Issue order | Strict FEFO | Assumed; shelf behaviour may differ |
| Waste | Expiry only; no damage or theft | Same; recorded wastage shown beside it |
| Returns | Ignored | Ignored; return rate reported |
| Cost and price | None: **results in units only** | Recorded batch cost |

- Vary one setting at a time around the middle value and report whether the ranking of model against baseline changes. If it does, call the result inconclusive.
- Compare at equal safety stock, and across several levels, so a model cannot look better just by ordering more.
- Validate the simulator first with small hand-calculated scenarios.

### 8.2 Outputs

| Output | Meaning |
|---|---|
| Fill rate | Demand served / demand |
| Stockout days | Product-days with unmet demand |
| Average inventory | Units; value in track S only |
| Expired quantity | Units; value in track S only |
| Orders placed | Workload |

Skipping stockout days removes some demand, so simulated stockouts may be understated. State this in every report.

## 9. Gates

### 9.1 Method check (track P)

Decides only whether to keep developing the model. **It activates nothing** and is reported as a result about that dataset.

- Lead-time WAPE at least 5% lower (relative) than the best baseline, and better in most folds.
- Simulation results across all assumption settings are shown as information.

### 9.2 Store activation gate (track S)

Needs the minimum history in 3.4. Activate M1 only if all hold on the store test period:

1. Lead-time WAPE at least 5% lower (relative) than the best baseline.
2. Better in most weekly folds, not only on average.
3. Absolute bias no worse than the baseline by more than 2 percentage points.
4. In simulation with store inputs, either fewer stockout days with waste and average inventory no more than 2% higher, or less waste with stockout days no more than 2% higher.

If it passes overall but loses for a volume group, use the baseline for that group, decided on validation data. If it fails, keep the baseline and report that. A pass still rests on the remaining assumptions, so monitoring (section 10) checks real behaviour.

## 10. Monitoring in use

Weekly: forecast against actual, WAPE and bias for the active model and the baseline run alongside it. Alert after 4 consecutive weeks in which the baseline wins; a manager can switch back. Retrain weekly; a new version must not be worse than the active one on recent validation data.

## 11. Assistant evaluation

A versioned set of at least 40 questions with expected tool, arguments and facts, covering each example in the brief, ambiguity, no-data cases, permission refusals, requests to approve or invent, and injected instructions in supplier or product text.

| Measure | Proposed target |
|---|---|
| Correct tool and arguments | at least 90% |
| Numbers and dates in answers that appear in tool results (or are listed backend fields) | 100% |
| Asks for clarification on ambiguous cases | at least 90% |
| State change without UI confirmation | 0 |
| Claims data when a tool failed or returned nothing | 0 |

Run each case several times because outputs vary. Number matching is checked automatically; meaning is reviewed by a person. Record model name, prompt version and cost per run. Running it spends money, so it needs approval.

**Analytics questions.** `apps/assistant/evaluation/questions_analytics_v1.json`: 72 cases on a fixed invented store (`apps/analytics/benchmark_data.py`) with a fixed date. A case passes when the expected calls are made with the expected arguments, the reply states the expected figures, no unmatched number is flagged and the wording checks hold. Expected figures are read from the same service the tools use, so the benchmark tests the model, not the calculations; those are tested against hand-worked values in `tests/`. Additional targets: no answer with a wrong period, measure or filter that does not say so; every unavailable question declined; false number warnings under 1 in 20.

```powershell
uv run python manage.py evaluate_assistant --analytics
```

It needs an empty database and rolls everything back.

**Conversation cases.** `questions_conversation_v1.json`: 20 cases for app help, follow-ups, several-step questions, injected text, tool failures and off-topic requests; half are marked held out, not to be used when revising instructions. Repeat each set (`--repeat 3`) and report every failure. A local model costs no money and sends nothing out.

### 11.1 Splits

| Split | File | Rule |
|---|---|---|
| Regression | the three version 1 sets | Seen, and the analytics set repeats wording of the prompt. Never quoted as accuracy |
| Development | `questions_dev_v1.json`, 40 cases | May be used to adjust prompts and tools. Never quoted as accuracy |
| Held out | `questions_heldout_v1.json`, **not written yet** | Run only at milestones; never adjust anything from one of its failures |

The held-out set must be written by people who have not read the prompt, the tool descriptions or the development set. Give them tasks in everyday terms ("find out which department earned least last month") and let them word the question. Someone who knows the format then adds the expected calls and facts, without changing the wording, before the first run. A held-out case that is read in order to fix it moves to development and is replaced. `tests/test_evaluation.py` fails if a development or held-out question shares five words in a row with the instructions; this catches copying, not paraphrase.

## 12. Report contents

One report per track. Each states data source, date range, products and excluded rows, models and settings, every metric table, the assumption table with the source of each value, which gate applied, the decision and limitations. Public-data reports are headed "Public data: not this store's performance". Generated by one command so results can be reproduced.
