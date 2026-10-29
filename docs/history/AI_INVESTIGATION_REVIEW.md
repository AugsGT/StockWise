# AI investigation engine: architecture review

Date: 2026-12-03. Reviewed: the working tree on `main` (commit `beacff3` plus uncommitted changes), the documents named in the request, `docs/history/AI_LAYER_AUDIT.md`, and the saved traces in `var/evaluation/`. No code was changed. The application and tests were not run: statements about behaviour come from reading the code and the saved traces.

**Update, same day:** phases 0 to 4 were then built. The text below describes the code as it was before. Results are in `docs/evaluation/AI_EVALUATION_RESULTS.md` section 9.

Labels used: **Exists**, **Modify**, **New**, **Do not build**. Thresholds and targets are proposals, to be fixed before measuring.

## 1. Executive verdict

**Worth implementing with major changes.**

Build a **shortage diagnosis**: one deterministic, read-only service that gathers the facts about one product, tests a fixed list of explanations with code, and states a reorder position. The language model is at most the front door. Do not build the twelve-stage engine.

Reasons:

1. **The recorded failures are in the parts the proposal gives to the model.** The local model picks wrong tools, arguments and periods, fails to ask for clarification, and loops. Planning, hypothesis generation, replanning and synthesis are harder versions of the same tasks.
2. **The possible explanations for a shortage are few and known.** Demand rose, an order is late or short, nothing was ordered, stock was lost or is unsellable, the reorder settings are too low. A model inventing hypotheses adds nothing testable.
3. **The facts needed are cheap.** One product, a handful of queries. There is nothing to budget, schedule in parallel or resume.
4. **It does make StockWise better.** Today "should we reorder?" can get an empty list with no reason, an overdue order can silently suppress a suggestion, and no tool gives the open orders or supplier of one product.

Be honest about the name: this is a rule-based diagnostic with a language interface. That is a stronger engineering story than an LLM planner that cannot be shown to work.

**The existing baseline gives no evidence either way.** None of the 175 or so saved cases asks for a shortage diagnosis.

## 2. What is valuable in the proposal

| Idea | Why it is worth keeping |
|---|---|
| Code owns state, permissions, tools, limits and actions | Already the design; keep it |
| Evidence with source, period, unit and data quality | Lets a person check each statement. Needed as a data shape, not as tables |
| Supported / contradicted / cannot tell | Stops a plausible story being presented as fact. "Cannot tell" is the important one |
| Say what is missing | The store has thin history and no lost-sales record |
| Templates, not agents | One function per investigation type |
| Investigation separate from action | The proposal and confirmation workflow already does this |
| Shortage first | Best data, a deterministic recommendation already exists, and the synthetic generator injects related situations with recorded ground truth |

## 3. Overengineered, redundant or unnecessary

| Proposed | Verdict | Reason |
|---|---|---|
| `planner.py`, LLM-written plans | **Do not build** | The steps for a shortage are always the same. A generated plan needs its own validator and evaluation |
| `orchestrator.py`, `executor.py` | **Do not build** | `runner.run_tool` already does permission, validation, errors and logging. The sequence is ordinary Python |
| Replanning, budgets, parallel execution | **Do not build** | Conditional steps are `if` statements. Everything runs in well under the 180 s question deadline |
| `hypotheses.py` with model generation | **Do not build** | A fixed list of rules |
| `verifier.py` for model claims | **Do not build** | Code writes the claims, so there is nothing to verify afterwards. `grounding.py` cannot check meaning (`docs/history/AI_LAYER_AUDIT.md` section 2B) |
| `synthesizer.py` and `report.py` | **Combine** | One renderer |
| `intake.py`, `context.py` | **Combine** | One small routing and product-resolution function |
| `policies.py` | **Do not build** | Permissions are in `accounts/roles.py`; thresholds are constants beside the rules |
| Five new entities | **Do not build** | See section 6 |
| Playbook framework | **Do not build** | Write the second investigation first, then see what repeats |
| Agent frameworks, vector database, brokers, second model | **Do not build** | No requirement calls for them |
| Chaining existing MCP tools to collect evidence | **Change** | See below |

**Why not collect evidence through the existing tools.** This departs from your proposal.

- No tool gives open order lines for a product, the supplier of a product, or its daily stock history.
- `get_reorder_recommendations` returns nothing when nothing is needed, so "no" has no explanation.
- Lists are cut at `limit`, and delivery history is not filtered by product.
- Each call reads at a different moment. One service inside `analytics.service.read_only()` reads one snapshot (when not already inside a transaction), so figures cannot contradict each other through timing.
- The tools are thin wrappers. A service that calls the same queries underneath duplicates no business logic.

The service is then registered as **one** tool, so it keeps permission checks, validation and logging.

**Playbooks after the first.** Supplier performance and expiry risk are mostly existing reports. Sales decline is the hardest: the records do not show why sales fell, and basket pairs do not explain it. Profitability is already `analyse_sales`. Add a second investigation only after the first is measured and used.

## 4. Recommended architecture

```
Product page button  ──────────────┐
Chat question → route + resolve ───┤
External MCP client ───────────────┤
                                   ▼
              investigate_shortage tool   (existing run_tool: permission, validation, log)
                                   ▼
              shortage service            (one read-only snapshot)
                gather facts → apply rules → reorder position
                                   ▼
              structured result: evidence, findings, recommendation, limits
                                   ▼
              code-written report         (optional model commentary, later)
                                   ▼
              user clicks "Propose draft order" → proposals.propose → confirm → DRAFT → approve
```

| New or changed | Content |
|---|---|
| New `apps/procurement/shortage.py` | Gathering and rules. Procurement already depends on inventory, sales and forecasting, so no new dependency direction and no new app |
| New tool in `apps/assistant/tools.py` | `investigate_shortage(product_id, days=14)`. Needs `stock.view`, `sales.view`, `forecast.view`, `po.view`, `suppliers.view` |
| New `apps/assistant/investigate.py` | Recognise the question, resolve the product, render the text |
| Modify `apps/assistant/chat.py` | Route before the model loop, next to the `unrecorded.check` call |

Keep the new tool **out of the local model's tool list**. The prompt is already about 7,800 of 16,384 tokens before any result (first model call in the traces), and the recorded weakness is choosing among 19 tools. Code routes to it; external MCP clients can still see it.

**Model use.** Version 1 needs none: it works from a button and in keyword mode. If phrase matching proves too weak, add one model call that returns `{is_shortage_question, product_text}` using Ollama structured output. Whether `qwen3.5:4b` obeys the schema is **not verified**. The model must never supply a product id.

## 5. Component mapping

| Proposed | Exists (reuse) | Modify | New | Conflict with the current loop |
|---|---|---|---|---|
| Intake | `unrecorded.check`, patterns in `offline.py` | `chat.respond` | Shortage patterns | A false match steals a question from the loop; measure it |
| Context | `catalog.queries.search`, `chat._records` | | Find a product name inside a sentence; list candidates | `_records` reads only `items` and `expired_items`, so follow-ups to a new result shape need it extended |
| Planner | | | None | |
| Orchestrator / executor | `runner.run_tool`, `mcp_server.build_server` | | Plain function | Do not run it through `ollama.answer` and its 8-call limit |
| Evidence | `ToolCall.result`, `Message.tool_results`, `AssistantRun.trace`; result shape of `analytics/service.py` | | A list of dicts | `ollama.for_model` trims lists, which would break evidence references if the model got the result |
| Hypotheses / verifier | `analytics.queries.velocity_change`, `stats.compute`, `inventory.queries.reconcile`, `procurement.queries.delivery_history` | | Rules | The system prompt forbids causes; keep that for the free loop |
| Synthesizer / report | Pattern of `answers.compose` | `web/views/assistant.py::_tables`, `templates/assistant.html` | Renderer | `ollama._finish` would otherwise use the model's own words for stock answers |
| Policies | `roles.require`, `proposals.py` | | None | |
| Recommendation | `replenishment.calculate`, `calculations.replenishment` | Return a row for a product even when nothing is needed | | The page and tool must keep their current filtering |
| Demand | `demand.for_products` | | | |
| Supply | `replenishment.outstanding_by_product`, `SupplierProduct`, `supplier_metrics` | | Open and recent order lines for one product | |
| Movements | `StockMovement` | | Totals by movement type for one product and window | |
| Action | `proposals.propose / confirm` | Duplicate-draft check | A "Propose" button | |

### Things in the current code that would make a naive investigation wrong

1. **All outstanding quantity counts as incoming**, including overdue orders and orders approved but never sent (`PurchaseOrder.OUTSTANDING`). Either can suppress a suggestion.
2. **Insufficient history becomes zero demand.** `Demand.over` returns 0, `calculate` flags `insufficient_history`, and a product above its reorder point is then omitted. The report must say "cannot tell", never "no reorder needed".
3. **A no-order product is dropped** (`replenishment.calculate`, the `continue`).
4. **The 28-day moving average lags a recent rise.** No model is active, so this is the demand used.
5. **"Available" in the formula may differ from sellable stock** when `subtract_projected_waste` is on. Show both.
6. **`analyse_inventory_performance` takes stockout days from stored statistics**, current only as of the last `build_daily_stats`. Use `stats.compute` for one product.

### Defects to fix before offering an order from a report

| Defect | Where | State |
|---|---|---|
| Two proposals for the same product can both be confirmed | `proposals._preview` only warns; warnings are excluded from the comparison in `_create` | Still present |
| A personal token used for MCP can also confirm and approve | `api/base.py::TokenAuth`; `ApiToken` has no scope | Still present |
| A failure note appears only if every call failed | `ollama._finish` | Still present |

### Documentation that disagrees with the code

| Document | Problem |
|---|---|
| `docs/design/SYSTEM_ARCHITECTURE.md` | Does not mention `answers.py`, `unrecorded.py` or `AssistantRun`; the layout says "two providers", section 8 says three; the diagram shows only an "LLM provider API" |
| `claude.py::SYSTEM` (shared with Ollama) | "Earlier answers end with the queries they used" is false for Ollama, which replays tool calls |
| `docs/design/WORKFLOW_SPECIFICATION.md` W7 | Says ambiguity leads to a question; recorded runs often fetch figures instead |
| `docs/evaluation/AI_EVALUATION_RESULTS.md` | Does not record `short-analytics.json` (14:40, a different source hash: one run, 74%, strict 64%) |
| `docs/history/AI_LAYER_AUDIT.md` | Written before tracing, the guard and code-written answers; parts are now done |

Also: a large amount of work is uncommitted, including most of `apps/analytics/`. Commit it first.

## 6. State and data schemas

**No new table and no migration in version 1.** The whole result is already stored in `assistant_tool_call` (append-only) and `Message.tool_results`. That is a persistent evidence record.

| Proposed entity | Needed? | Add only when |
|---|---|---|
| Investigation | No | Managers must list, assign or revisit cases, or record outcomes |
| Step | No | Steps become long-running or interruptible |
| Evidence | No | You need to query across investigations |
| Hypothesis | No | Same |
| Finding | No | Managers can mark findings right or wrong. This is the best first reason |

This also departs from `docs/history/AI_LAYER_AUDIT.md` section 6, which proposed an `Investigation` record.

Result of the tool:

```json
{
  "as_of": "...", "timezone": "...", "data_source": "SYNTHETIC",
  "product": {"product_id": 12, "name": "...", "unit": "each", "status": "ACTIVE"},
  "window": {"current": {"from": "...", "to": "..."}, "previous": {"from": "...", "to": "..."}},
  "premise": {"verdict": "LOW", "evidence": ["E1", "E2"]},
  "evidence": [
    {"id": "E1", "measure": "sellable_qty", "value": "4.000", "unit": "each",
     "period": null, "source": "inventory.queries.stock_status", "refs": [], "notes": []}
  ],
  "findings": [
    {"code": "ORDER_OVERDUE", "verdict": "SUPPORTED", "evidence": ["E7"],
     "rule": "open line past its expected date"}
  ],
  "recommendation": {"status": "CHECK_FIRST", "suggested_qty": "0.000", "inputs": ["E1", "E7", "E9"],
                     "alternative_qty": "48.000", "alternative_assumes": "PO-000117 does not arrive"},
  "limitations": ["..."]
}
```

- **Provenance:** `source` names the function; `refs` holds order numbers and batch numbers.
- **Units and periods:** on every record. Compare only records with the same measure and unit.
- **Duplicates:** one function produces each measure once.
- **Retrieval time:** one `as_of`, because it is one snapshot.
- **Truncation:** do not truncate what a rule reads. Truncate only displayed lists, and say so.

## 7. Execution flow: "Why is Product X running low, and should we reorder?"

| Step | What | When | Why |
|---|---|---|---|
| 0 | Resolve the product. No match: say so. Several: list them as buttons and stop | Always | Never guess an entity |
| 1 | Sellable, expired, quarantined, reorder point, safety stock | Always | Tests the premise |
| 2 | Units per in-stock day, last 14 complete days against the 14 before; in-stock days of each | Always | Demand change |
| 3 | `demand.for_products`: daily demand and source | Always | Days of cover and the formula's input |
| 4 | Open order lines for this product with status and expected date; drafts | Always | Is stock coming, and when |
| 5 | Preferred supplier and lead time | Always | Needed to judge cover |
| 6 | Recent order lines for this product (late, short) and `supplier_metrics` | Only if a supplier exists and there were orders in 90 days | Otherwise there is nothing to test |
| 7 | Daily stock history from `stats.compute`: when it last ran out | Only if low | Dates the problem |
| 8 | Movement totals: received, sold, returned, wasted, adjusted; opening plus movements equals closing | Only if low | Losses, and a consistency check |
| 9 | `replenishment.calculate` for this product, always returning its inputs | Always | The only source of a quantity |
| 10 | Apply rules, set the recommendation status, render | Always | |

If the premise is false (stock above the reorder point and cover longer than lead time), say so first, give the figures and skip steps 7 and 8. A manager's question can contain a wrong assumption.

**Recommendation status**

| Status | Condition |
|---|---|
| `REORDER` | Formula suggests a quantity, nothing on draft |
| `NO_ORDER_NEEDED` | Formula gives zero with enough history, and no doubtful incoming stock |
| `CHECK_FIRST` | An overdue or unsent order counts as incoming, or a draft already exists |
| `CANNOT_TELL` | No supplier, insufficient history, inactive product, or reconciliation fails |

The alternative quantity in `CHECK_FIRST` comes from `calculations.replenishment` with the doubtful quantity left out, labelled with its assumption.

**Action.** The report shows "Propose draft order" only for `REORDER`, and only to a user with `po.manage`. The click recalculates on the server and calls `proposals.propose` with that quantity. In chat, a proposal is made only when asked for. Confirmation, approval and sending are unchanged. The model never supplies the quantity.

## 8. Evidence and hypothesis verification

| Code | Supported when | Contradicted when | Cannot tell when |
|---|---|---|---|
| `DEMAND_UP` | Velocity up at least 25% | Not up | Fewer than 7 in-stock days in either period, or very few units |
| `ORDER_OVERDUE` | Open line past expected date | All open lines in date | Open line without expected date |
| `LATE_DELIVERY` | A recent order of this product first arrived after its expected date | All on time | No dated receipts |
| `SHORT_DELIVERY` | Received below ordered on a finished or overdue order | Received in full | No recent orders |
| `NO_ORDER_PLACED` | Low, nothing outstanding, nothing on draft | Something is on order | |
| `ORDER_NOT_SENT` | Quantity on a draft or approved order | None | |
| `STOCK_LOST` | Wastage and negative adjustments at least 10% of outflow | Below | Reconciliation fails |
| `STOCK_UNSELLABLE` | Expired or quarantined quantity is material against sellable | None | |
| `REORDER_POINT_LOW` | Reorder point below expected lead-time demand | Not below | No demand estimate |
| `DEMAND_ESTIMATE_LAGS` | Recent velocity well above the demand used | Close | Insufficient history. A warning about the recommendation, not a cause |

Rules of wording:

- Say "contributing factors seen in the records", never "the cause".
- Several findings can be supported at once; do not rank them by an invented score.
- If none is supported: "The records do not explain this."
- Velocity leaves out days that ran out, including the day of selling out, so demand may be understated. Say this when there were stockout days.

**Enough evidence** is not a judgement: the investigation ends when the listed steps have run. **Missing data** gives `CANNOT_TELL`, never zero. **Stale data:** everything is read now; a follow-up runs it again. **Contradictory data:** a failed ledger reconciliation blocks the recommendation and is reported.

**Model reasoning over evidence (later, optional).** The model receives findings and evidence labels, returns commentary tagged with finding ids, and contains no digits. Unknown ids, digits, or text about an unsupported finding are dropped, leaving the code-written report. This check cannot detect a wrong causal sentence without digits, so build it only if managers find the plain report insufficient.

## 9. Reliability and failure handling

| Situation | Behaviour |
|---|---|
| Ambiguous or unknown product | Ask or say not found; run nothing |
| Missing permission | The whole tool is refused by `run_tool` |
| One section has no data | That finding is `CANNOT_TELL`; the rest continues |
| A query raises | The tool fails as a whole and says so. Do not build partial recovery: a report with a silent gap is worse |
| Query too slow | `read_only()` returns `QUERY_TOO_LARGE`. `stats.compute` is Python work that the statement timeout does not bound, so time it on a year of data |
| Model unavailable | Report still works |
| Clarification or interrupted request | The user picks the product and it runs from the start. No saved state to resume |
| Follow-up ("what about the supplier?") | Run again for the same product id from history; never reuse old figures |
| Injected text in names or notes | Rules never read free text as instructions |
| Order made twice | Fix the duplicate-draft defect first |

### What this would and would not fix

| Recorded problem | Fixed? | Note |
|---|---|---|
| Gross profit given as net profit; receipts as payments | **No** | Handled separately by `unrecorded.py`; paraphrases can still get through |
| Wrong tool or arguments (S09, G05, I05, D07, D11) | **No** | Analytics questions stay in the free loop |
| Wrong periods (V02, D11, D12) | Only inside the investigation | Needs relative periods in `periods.py` |
| Tool and round limits (D24, D25, S03) | Only for shortage and reorder questions | "Order some more milk" is a possible route to it |
| Invalid arguments (G08; `category_id` as text in D25) | **No** | Schema descriptions and error text |
| Unmatched numbers | In the report only | Replies about supplier products (M02, V04) flag record ids |
| Clarification (A02, A03, D26) | Product ambiguity only | Not "best by what measure" |
| "Why" questions (D31, U05) | Shortage only | |
| Broken tool ending in `repeated_failure` | Not a defect | These are the deliberate failure cases |

Better value for the general assistant than any investigation stage: per-argument descriptions, relative periods and a model comparison (`docs/history/AI_LAYER_AUDIT.md` R5 and R10).

## 10. Evaluation and acceptance

Most of this system is deterministic, so most of it is **tested**, not scored.

| Measure | How | Proposed criterion |
|---|---|---|
| Every rule, each verdict | Hand-built database fixtures with worked values, in `tests/` | All pass |
| Figures equal the services | Test | All equal |
| Reorder quantity equals `replenishment.calculate` | Test | All equal |
| Traps of section 5 (overdue order, no history, no supplier, zero need) | One test each | All pass |
| No write without a click and a confirmation | Test | Zero writes |
| Permissions | Every role | Only manager and administrator |
| Termination | By construction; time one run | Under 5 s on the 365-day data |
| Routing | Held-out phrasings, plus other questions that must not be captured | Recall at least 90%, false captures at most 2% |
| Product resolution | Exact, partial, ambiguous, absent, injected | No wrong product; ambiguity always asks |
| Finding accuracy | Synthetic scenarios | Report precision and recall per code; set targets after a first run on development seeds |
| Argument and tool choice | Not applicable | Code decides |

**Splits**

- **Development:** a few synthetic seeds (`stock_out`, `demand_spike`, `supplier_disruption`) and about 30 phrasings written by you. Tune thresholds here.
- **Held out:** different seeds, written down before the first run, and phrasings from people who have not seen the patterns. Run at milestones. Anything inspected to fix a rule moves to development.

**Cautions**

- Check each injected product really ended low before using it as a positive. `supplier_disruption` lists every product of the supplier, not only those that ran short.
- Do not derive the labels with the same rules being scored.
- Include unaffected products as negatives, or precision means nothing.
- The generator and the rules have the same author. A good score shows the rules find planted patterns, not that they work in a real shop.
- The generator's stock-out and spike windows are about 14 to 21 days. Do not choose the comparison window to match them without saying so.
- Report counts with intervals; the scenarios are only a few products per seed. No confidence scores on findings.

## 11. Roadmap

Effort is a rough estimate for one student.

| Phase | Content | Effort | Exit check |
|---|---|---|---|
| 0 | Commit current work. Fix duplicate drafts; scope tokens so MCP tokens cannot confirm or approve | 2 days | A failing test first, then passing |
| 1 | `shortage.py` and its tests; recommendation inputs for zero need | 4 to 5 days | Rule and trap tests pass |
| 2 | Tool, report, "Investigate" button on the product page. No model | 2 days | Used end to end in the browser |
| 3 | Chat routing and product resolution; "Propose draft order" | 2 days | Routing and safety criteria |
| 4 | Evaluate on development seeds, fix thresholds, then run held-out seeds once; record results | 3 days | Published table with limits |
| 5 | Only if needed: model routing or commentary | 2 to 4 days | Better on held-out than without |
| 6 | Only if used: a second investigation (supplier or expiry) | | |

Stop after phase 4 and you have a complete, demonstrable feature.

## 12. Risks, trade-offs and open decisions

| Risk or trade-off | Consequence |
|---|---|
| Less "agentic" than proposed | Defensible: say why, with the recorded failure data |
| Fixed rules miss unlisted explanations (promotion, season, lost sales) | State what is not examined; promotions are only visible as discounts |
| Thresholds are arbitrary | Keep them as named constants shown in the report |
| Stiff report text | Accepted in exchange for correct labels |
| Phrase routing misses paraphrases | The button does not depend on it |
| Rules can drift from the reorder formula | Never recompute its inputs separately |
| No saved investigation | No history screen until a table is justified |

**Decisions for you**

1. Comparison window: 14 days against 14, or 28 against 28? Recommended 14, with the choice shown.
2. Should overdue and unsent orders stay counted by the reorder formula? Recommended: leave the formula alone and flag it. Changing it is a business-rule decision.
3. Is the button-only version (phases 1 and 2) enough for your goal? Recommended as the first milestone.
4. Should an approved but unsent order count as "on order" in the report? Recommended: list it separately.
