# Evaluation evidence

Copies of result files that are otherwise kept under the Git-ignored `var/`. No raw data,
database or model weights are included.

## Source revision: not yet pinned

Every result here was produced on a **working tree with uncommitted changes** on top of
commit `1e5f5a7`, so no commit reproduces the exact source. The shortage files record a
`source_hash`; the first run (`bb621949ea52555b`) and the rerun (`d6e309d31bbe858a`)
differ from each other. The forecasting reports record no revision at all. The
forecasting code (`apps/forecasting/`) had no uncommitted change when the public result
was reproduced. To pin them, commit and run again.

## Forecasting experiment

| File | What it is |
|---|---|
| `forecasting-public-freshretailnet.md` | Public data, reproduced 2026-12-04 |
| `forecasting-synthetic-gate-failed.md` | Synthetic data, 2026-12-02: gate **failed** |

**The application does not use the experimental model.** It forecasts with the 28-day
moving average. No model from the public data can be activated.

Data: [FreshRetailNet-50K](https://huggingface.co/datasets/Dingdong-Inc/FreshRetailNet-50K)
by Dingdong-Inc, licensed CC BY 4.0. Revision `c374e85975c82816c495acfa904cc55ab14a47d3`.

| File | SHA-256 |
|---|---|
| `train.parquet` | `6706832db892bbae4969c19d87e07975d2543d2ba7d7d4756360654785de5a3d` |
| `eval.parquet` | `1b118840664280c6b88bffc84c80ee1f54c05d911e354b7599e5da10995e960e` |

```powershell
uv run python manage.py train_forecast --source public --data data/freshretailnet/train.parquet data/freshretailnet/eval.parquet --series 500 --report-dir var/forecasting
```

Result: test lead-time WAPE 0.2767 against 0.3186 for the 28-day moving average, which is
13.2% lower. (The report's gate figure, 16.8%, is against the same-weekday average, the
baseline chosen on validation.)

Limits:

- A fixed sample of 500 series, 97 days, four weekly test origins.
- 21,199 series-days with stockouts are excluded; 8,002 test rows scored, 5,998 excluded.
- The model was worse for 125 of the 500 series and for some categories.
- The inventory simulation is inconclusive.
- The synthetic 365-day gate failed (4.84% against a 5% requirement).
- Not a measurement of any real store of this application.

## Shortage investigation

What it is: the model, where used, only reads the request (intent, product, asked checks).
Code gathers the evidence with fixed tools, applies fixed rules and writes the report. The
model establishes no finding. An investigation marked complete ran its steps; that does not
show its conclusions are right.

Reproduce (method in the document linked below), with `DB_NAME` ending in `_demo` and the
Ollama settings:

```powershell
uv run python manage.py evaluate_investigation --settings=config.settings_owner --repeat 3
```

| File | What it is |
|---|---|
| `shortage-heldout-first-2026-12-03.json` | First held-out run |
| `shortage-heldout-rerun-2026-12-04.json` | Reproduction |
| `shortage-development.json` | Development set |

Model `qwen3.5:4b`, digest `d8b0f5e9760c`, Ollama 0.40.19, context 16384, invented data.
Method and discussion: [AI_INVESTIGATION_EVALUATION.md](AI_INVESTIGATION_EVALUATION.md).

Held-out: patterns alone 15 of 28; patterns plus model 27 of 28 in each of three runs.

Limits:

- 28 held-out cases **written by the author of the code**. Not an independent benchmark.
- 12 development cases were used for tuning.
- Three repeats of 28 cases are not 84 samples.
- It measures recognising the question and product, not whether advice is right.
- The model's choice of extra checks has no demonstrated benefit: patterns find them in
  the cases that have them.
- The general assistant did not meet its targets
  ([AI_EVALUATION_RESULTS.md](AI_EVALUATION_RESULTS.md)).

An independent set has not been collected: see
[evaluation/independent](../../evaluation/independent/HOW_TO_RUN.md).
