# AI investigation: specification

One investigation exists: why a product is running low, and whether to reorder it.
`docs/history/AI_INVESTIGATION_REVIEW.md` is the earlier design review; where they differ, this
file describes the code.

## 1. State before this work

| Component | State |
|---|---|
| Domain services, MCP tools, permissions, tool log | Existing and working |
| Draft-order proposal, confirmation, approval | Existing and working |
| Shortage rules (`procurement/shortage.py`) | Existing and working; thresholds unchecked on a real store |
| Shortage question recognition (`assistant/investigate.py`) | Existing but incomplete: four word patterns |
| Local model tool loop (`assistant/ollama.py`) | Existing but unreliable (`docs/evaluation/AI_EVALUATION_RESULTS.md`) |
| Claude provider | Existing, never run live |
| Conditional evidence, report view in chat, held-out cases | Missing |

## 2. Components

| Component | Decision | Where |
|---|---|---|
| Intake | Patterns first. Only if they miss, and the words suggest stock running low, one model call (local model only) | `assistant/planner.py` |
| Planner | The same call names optional checks: `supplier`, `expiry`, `forecast`. Code adds checks from words and from findings. The model cannot remove a check | `assistant/planner.py` |
| Controller | State, step list, limits, termination | `assistant/investigation.py` |
| Evidence | The shortage result plus follow-up tool results, each with source and time | same |
| Hypotheses | Fixed rules; supported, contradicted or cannot tell | `procurement/shortage.py`, `investigation.py` |
| Synthesis | Written by code | `assistant/investigate.py` |
| Action | The existing proposal from the product page | `web/views/shortage.py` |

Not built: investigation tables, agent framework, model-generated hypotheses, model-written
findings or summary, replanning loop, live progress streaming.

The model writes no sentence of the report. Its recorded errors include naming one figure
as another, and no check here can verify the meaning of free text.

## 3. Execution

1. Recognise the question. Not a shortage question: the assistant continues as before.
2. Resolve the product. None or several: ask, and run nothing.
3. Core step: `investigate_shortage`, one read-only snapshot.
4. Select follow-ups:

| Check | Tool | Run when |
|---|---|---|
| supplier | `get_supplier_delivery_history` | Asked about, or an order is overdue, late or short; a supplier is set |
| expiry | `get_expiry_risk` | Asked about, or unsellable stock was found |
| forecast | `get_demand_forecast` | Asked about, or demand rose or the estimate lags |

5. Run each once. A failure marks the investigation incomplete and that explanation
   "cannot tell". Nothing is retried.
6. Write the report.

| Limit | Value |
|---|---|
| Model calls | 1, plus 1 retry for an unreadable reply |
| Tool calls | 4 (core and three checks), no repeats |
| Time | `ASSISTANT_TIMEOUT` per model call; no follow-up starts after `ASSISTANT_DEADLINE` |

| Status | Meaning |
|---|---|
| `COMPLETE` | Core step and every selected check succeeded |
| `INCOMPLETE` | A selected check failed or was not started |
| `NEEDS_CLARIFICATION` | The product is unknown or ambiguous |
| `FAILED` | The core step failed; no findings are given |

## 4. Data

No table or migration. The report is kept in `assistant_run.trace["investigation"]`; each
tool result is also in `assistant_tool_call`.

```
{status, question, window_days, intake {by: patterns|model, checks[]},
 product {product_id, name, sku, unit}, steps [{tool, why, state, ms}],
 main_finding, premise, findings [{code, verdict, text, evidence[]}],
 evidence [{id, measure, label, value, unit, period, source, refs[], definition}],
 recommendation, missing[], limitations[], action_proposed: false, as_of}
```

## 5. Security boundaries

- The model sees the question and fixed instructions only: no store data.
- The product phrase it returns must consist of words from the question. It never gives an id.
- Check names outside the three are dropped.
- Every tool call goes through `runner.run_tool`: permission, validation, log.
- The investigation writes nothing but logs and the conversation. A proposal needs a click,
  recalculates the quantity, and still needs confirmation and approval.

## 6. Configuration for the local model

```
ASSISTANT_PROVIDER=ollama
ASSISTANT_MODEL=qwen3.5:4b
```

`qwen3.5:4b` is installed here and used about 3.6 GB on the 6 GB GPU in earlier runs.
