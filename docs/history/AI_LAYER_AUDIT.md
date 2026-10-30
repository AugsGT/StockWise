# StockWise AI layer: independent technical audit

Date: 2026-12-03. Scope: the working tree on `main`, including uncommitted and untracked files.

## How to read this

**What I did.** Read the assistant package, the analytics service, the tool definitions, permissions, proposals, the evaluation harness, the question sets and the evaluation documents. Ran a few read-only probes of the number checker, the scorer and the result trimmer.

**What I did not do.** I did not call the language model, run the evaluation sets or run the test suite. Scores quoted here are the ones recorded in `docs/evaluation/AI_EVALUATION_RESULTS.md`.

**Two limits on verification.**

- No per-case evaluation output is saved in the repository. The recorded totals are arithmetically consistent, but no individual failure (the net profit answer, for example) can be checked against a reply.
- Much of the AI layer is uncommitted or untracked (`ollama.py`, `grounding.py`, the analytics modules, two question sets). The recorded scores cannot be tied to a commit.

Status labels: **Implemented**, **Unreliable** (implemented, fails in practice), **Partial**, **Missing**, **Proposed** (mine).

---

## 1. Current AI architecture

### Providers (`ASSISTANT_PROVIDER`)

| Mode | What it is | State |
|---|---|---|
| `offline` (default, and set in `.env`) | Regular expressions mapping words to one tool. Not AI, and the page says so | Implemented |
| `ollama` | `qwen3.5:4b`, hand-written tool loop | Implemented, unreliable |
| `anthropic` | Separate hand-written loop | Implemented, never run live. Behaviour unknown |
| `off` | Disabled | Implemented |

### Flow of one question (local model)

1. Web page or API calls `chat.ask`: permission check, length limit.
2. History: up to 20 stored messages, about 6,000 characters. Earlier queries are replayed as synthetic tool calls with the stub "Done. The figures are not kept", plus record ids and names. **The earlier answer text, figures included, is replayed unchanged** (`chat.py:96,110`).
3. A per-user MCP server is built. Its tool list is filtered by the user's permissions and fetched through an in-memory MCP client.
4. System prompt = `claude.SYSTEM` + `LOCAL_RULES` + `APP_FACTS`.
5. `ollama.answer` calls `/api/chat` (temperature 0, thinking off, 16k context). Limits: 6 rounds, 8 tool calls, 90 s per call, 180 s per question.
6. Each call goes MCP → `runner.run_tool`: permission, strict Pydantic validation, service call, log to `ToolCall` and the audit log.
7. A shortened copy of the result goes to the model: at most 40 rows per list, 12,000 characters per result, 18,000 per question, `definitions` removed.
8. One correction is allowed for a `VALIDATION_ERROR` or `NOT_FOUND`; a second ends the question.
9. `_finish` strips `$` and ids, then appends notes: all lookups failed, nothing created yet, unmatched figures.
10. Both turns are stored. The page renders tool results as tables independently of the model's prose.

### Tools

19 tools: 18 read, 1 (`create_draft_purchase_order`) that writes only a `PendingAction`. Confirmation is a separate web/API action by the same user, within 15 minutes, producing a DRAFT order that still needs approval.

### Deterministic versus model

All figures, dates for named periods, forecasts, reorder quantities, expiry risk and permissions are computed in code. The model chooses tools and arguments, computes custom dates, and writes the prose. This split is correct and is the best decision in the design.

---

## 2. Technical assessment

### A. Tool-calling reliability

**Implemented**

- Strict schemas (`extra="forbid"`, `strict=True`), range limits, enums.
- Permission-filtered tool list.
- One bounded retry with field-level errors returned to the model.
- Malformed replies call no tool.

**Unreliable**

- Correct tool and arguments: 67% (145 of 216) against a 90% target.
- Clarification: 9 of 15, 0 of 3, 0 of 6.
- Declining unsupported questions: 12 of 18 on the analytics set.
- "Draft purchase orders", a suggested example on the page, fails.

**Causes visible in the code**

- **Large, flat tool surface for a 4B model.** About 21,700 characters of schemas for 19 tools on every call, plus about 4,500 characters of system prompt.
- **Arguments are barely described.** 18 of 95 have a description. `sort_by`, `compare`, `group_by`, `view`, `include_trend` and `flag_unusual` rely on the tool docstring and the global prompt.
- **`analyse_sales` has 16 arguments** with cross-field rules the schema cannot express (custom needs dates, sorting needs grouping).
- **Overlapping tools:** `analyse_sales` / `get_sales_velocity`; `get_expiring_batches` / `get_expiry_risk`; `get_inventory_status(only_low_stock)` / `get_reorder_recommendations`; `get_inventory_value` / `analyse_inventory_performance`.
- **No relative period beyond one step.** "The month before that" forces the model to compute `custom` dates. The prompt gives today's date but no weekday.
- **Stale instruction.** The shared prompt says "Earlier answers end with the queries they used" (`claude.py:45`). That is false for Ollama, whose history is replayed as tool calls.
- **No procedure for the order-drafting task.** Nothing tells the model that a request without quantities means: get recommendations, group by supplier, propose. Keyword mode does exactly this in code (`offline.py:90`).

Attribution between model and prompt is **unknown**: one model was tried, and no ablation was run.

### B. Business reasoning and analytical correctness

**Implemented (good)**

- Metric definitions in one place; gross profit explicitly "not net profit".
- Periods resolved by the server; partial and unrecorded periods distinguished from zero.
- Comparisons, a Mann-Kendall trend verdict, quality notes, "records do not show why".

**Unreliable**

- Gross profit reported as net profit, in all three runs.
- Goods received reported as money paid, in all three runs.
- Wrong or extra measure, grouping or filter in rankings and comparisons.

**Contributing factor in the code.** `_trim` drops `definitions` before the model sees a result (`ollama.py:140`). The model therefore never receives "It is not net profit" or "This is not money paid" next to the figure. Whether restoring them fixes the errors is untested.

**Numerical grounding is not enforced.** `grounding.py` only appends a warning, and it checks set membership, not meaning. Probes with a gross profit of 412.50 and purchases of 800.00 in the data:

| Wrong reply | Warning raised |
|---|---|
| "Net profit last month was 412.50." | No |
| "You paid suppliers 800.00 last month." | No |
| "Net revenue was 412.50." | No |
| "Bread sold 30 units and Milk sold 12." (swapped) | No |
| "Profit fell by thirty percent." | No |
| "Margin was 30%." (30 is a unit count) | No |
| "Sales were 1290.00 in October 2026." (data is November) | No |
| "Profit was -412.50." (sign flipped) | No |

Digits inside dates, list lengths and the question's own numbers all count as known, so most small integers pass. The two worst recorded failures are exactly the kind this check cannot see.

### C. Agentic capabilities

This is a **tool-calling interface with a bounded loop**, not an agent.

- **Implemented:** the model can chain calls (search, then look up) within 6 rounds.
- **Partial:** combining two reports. It works in some cases; one multi-step supplier question ran out of steps.
- **Missing:** planning, a notion of task state, evidence collection, completeness checks, diagnosis, any evidence-backed recommendation beyond relaying the reorder formula.
- **Prompted against:** causal explanation is forbidden ("Do not state or guess a cause").
- **Boundaries, implemented:** recommendations and writes are separated; no tool confirms, approves or sends.

### D. Context and conversation management

**Implemented:** size-limited history, replayed queries, record ids and names, an analytics-page period note, a rule to re-fetch figures.

**Weaknesses**

- Wrong earlier claims are replayed. A "net profit was X" answer becomes context for the next turn.
- `_records` reads only `items` and `expired_items`. After `get_demand_forecast`, or for the supplier at the top of `get_supplier_products`, "that product" or "that supplier" has an id in the arguments but no name.
- Failed calls are dropped from history, so "try that again for last week" loses what was attempted.
- No session boundary or age limit. Yesterday's conversation carries over until cleared, and `last_month` or `today` in replayed calls now means different dates.
- No explicit state for "current product / supplier / period". Resolution is left entirely to the model.
- Nothing detects insufficient context.
- Follow-up "the month before that" fails in all three runs.

### E. Reliability and safety

**Implemented (a real strength)**

- Service-level permission checks; identity never from an argument.
- Human confirmation with row locks, expiry, re-validation of prices, idempotency.
- Loopback-only Ollama, no proxies or redirects.
- Analytics tools run in a database-enforced read-only transaction with a statement timeout.
- Injection text arrives only as tool data; no tool can execute a write unconfirmed.

**Defects**

1. **The MCP token is also an approval token.** `STORE_MCP_TOKEN` is a general personal API token (`base.py:19`). The same bearer token works on `/assistant/actions/{id}/confirm` and `/purchase-orders/{id}/approve`. "No tool can confirm" is true; "an agent holding this credential cannot confirm" is false. Tokens have no scope.
2. **Duplicate drafts.** Two proposals for the same products can both be confirmed. The "already on an open draft" check is only a warning at proposal time and is excluded from the comparison at confirmation (`proposals.py:121-126`). The replenishment-run path does prevent this.
3. **Partial failures can be silent.** The failure note is added only when *every* call failed (`ollama.py:203`).
4. **Proposal quantities are not tied to anything.** The model may choose any quantity; the user gets a warning that it differs from the suggestion. Acceptable only because a person confirms.
5. **Read-only is enforced for 5 tools only.** The other 13 read tools rely on their code and have no statement timeout.
6. **Guarantees differ by provider.** The Anthropic loop adds no failure or "nothing created" note and has no overall deadline.
7. **Context overflow is not detected.** Schemas, prompt, history, 18,000 characters of results and 1,500 output tokens can approach 16k tokens. The largest recorded prompt was 12,344. I have not tested what Ollama drops beyond the limit.

**Traceability: partial.** `ToolCall` records arguments, results, errors and duration. Missing: link to the message, model name and digest, prompt version, raw model replies, rejected or unreadable requests, the trimmed text the model actually saw, token counts, why the loop stopped. A wrong sentence cannot currently be debugged after the fact.

---

## 3. Evaluation findings

### Recorded results (`qwen3.5:4b`, three runs)

| Set | Run 1 | Run 2 | Run 3 | Scores arguments |
|---|---|---|---|---|
| 43-case (41 scored) | 34 | 34 | 34 | No |
| Analytics (72) | 50 | 46 | 49 | Yes |
| Conversation (20) | 13 | 13 | 11 | Partly |

Run-to-run variation occurs at temperature 0. No seed is set. The cause is unknown.

### Classification of reported failures

| Failure | Product defect | Model limit | Prompt / schema / orchestration | Evaluation weakness |
|---|---|---|---|---|
| Gross profit called net profit | **Yes**: ships a false financial statement | Likely: ignores an explicit rule | No deterministic guard; definitions stripped | Checker cannot see it |
| Goods received called payments | **Yes** | Likely | Same | Same |
| Wrong measure, grouping, call | Yes | Likely, partly | 16-argument tool, 18 of 95 described, overlaps | No per-argument breakdown |
| Date ranges, "month before that" | Yes | Date arithmetic is weak in small models | **Design:** no relative-period argument | One or two cases only |
| Follow-ups | Yes | Partly | Prose history, no explicit state, stale instruction | 4 + 4 cases, too few |
| Clarification | Yes | Likely | Clarifying is only a prompt rule; calling a tool is always available | "?" anywhere counts as asking |
| "Draft purchase orders" | **Yes**, clearly | Partly | **Orchestration:** multi-step procedure left to the model | — |
| Multi-step supplier question | Yes | Partly | No composite tool | One case |
| "No such product" failed | No | No | No | **Yes**: wording list too narrow |
| 43-set ambiguity 0 of 6 | Unknown | Unknown | Unknown | **Yes**: harness picked "1.5" |
| Some number warnings | No | No | Checker rules | **Yes**: false positives |

The first four columns are my judgement from code; they are hypotheses until per-case traces and an ablation exist.

### Methodology weaknesses

**1. The analytics set is contaminated.** The prompt and tool descriptions repeat its wording:

| Prompt or description text | Cases it mirrors |
|---|---|
| "Net profit, cash flow, payments made to suppliers, customers and future profit are not recorded" | U01, U02, U03, U04, U06 |
| "only 'best', 'top', 'biggest', 'worst' or 'performing'" | A01–A05, all five ambiguous cases |
| "'Declined most' sorts by change, asc"; "Compared with the month (week) before" | S09, S10, G07 |
| "what takes longest to sell through (sort_by days_of_cover)" | I07, almost word for word |
| "median or typical sale value ... lines in a typical sale" | K03, K04 |

It has **no held-out cases**. Its score measures fit to the prompt, not generalisation. It still fails on several of the cases it was tuned for, which points to a model or design ceiling, not missing instructions.

**2. The held-out split is weak.** 10 of 20 conversation cases are marked held. They are visible in the same file, by the same author, on the same store. `APP_FACTS` contains the answer to held case G02, and the prompt's example "the week before that" is a near copy of held case V02. Recorded: 19 of 30 on seen against 18 of 30 on held; with 10 cases a side this says nothing either way.

**3. The scorer is lenient where it matters.**

- Only arguments listed in the case (plus a few filters) are compared. An unrequested `compare`, `group_by`, `sort_by` or `direction` can pass (`analytics.py:67-74`).
- A fact passes if the number appears anywhere. Wrong label or swapped entity passes.
- For refusals, "I cannot be certain, but net profit was 412.50." **passed** in my probe.
- For clarification, "Anything else?" **passed**.

**4. The scorer is strict where it should not be:** fixed refusal phrases.

**5. The 43-case set** was written for keyword mode, does not score arguments, and requires an exact tool set, so a harmless extra lookup fails.

**6. The benchmark store is too easy.** Seven products, three categories, 400-day expiry. No late supplier and no developed shortage, so diagnosis cannot be tested on it.

**7. Statistics.** Three runs of the same 72 cases are not 216 independent samples. The honest uncertainty on 67% is about ±11 points. Differences of a few cases mean nothing.

**8. Provenance.** No saved outputs, commit, prompt hash or model digest. The pre-revision scores (41, 16) are not comparable because of a harness fault, as the results file correctly says.

The results document is unusually candid about limits. The weakness is the method, not the reporting.

**Test suite caveat.** The fake-model tests show how the application behaves around a model. "A perfect answer passes every case" shows the scorer accepts correct answers; it does not show it rejects subtle wrong ones.

**Are the sets sufficient and independent?** No, on both counts. **Did prompt changes overfit?** Very probably for the analytics set; how much is unknown without fresh cases.

---

## 4. Critical architectural weaknesses (by engineering impact)

1. **The model's prose is trusted to state financial facts.** Labels, entities and periods are unverified, and false statements are shown to the user as the answer.
2. **The evaluation cannot support a claim of improvement.** Contaminated, lenient, not reproducible. Every later change depends on fixing this.
3. **No traceability from a wrong answer to its cause.**
4. **All control decisions sit in one prompt.** Whether to answer, clarify, refuse or follow a procedure is left to a 4B model that always has 19 tools in front of it.
5. **Tool interface too wide and under-described** for that model.
6. **Conversation state is implicit** and carries wrong claims forward.
7. **Credential boundary:** an MCP token can confirm and approve.
8. **No diagnostic capability**, so the "agentic" story is currently unsupported.

---

## 5. Recommended improvements (all Proposed)

Priority order. "Held-out" means the sets defined in section 7.

### R1. Trace every question

- **Limitation:** weakness 3.
- **Change:** an `AssistantRun` table linked to `Message`; `ToolCall` gets a foreign key to it. Store model name and digest, prompt hash, each raw reply, the exact trimmed tool content, token counts, stop reason, guard actions.
- **How:** `ollama.answer` collects a list of steps and returns it with the reply.
- **Components:** `ollama.py`, `chat.py`, `models.py`, one migration, `evaluate_assistant.py`.
- **Complexity:** low. A table, not a tracing platform. Needs a retention rule, as it holds store data.
- **Accept:** for any stored answer, one query reconstructs what the model saw and did.

### R2. Rebuild the evaluation

See section 7. **Complexity:** medium; mostly writing cases. **Accept:** one command saves per-case JSON with commit, prompt hash and model digest; the new scorer fails all eight wrong replies in section 2B when written as cases.

### R3. Code states the figures; the model does not

- **Limitation:** weakness 1.
- **Change:** build the headline lines from the tool result in code, with label, period and entity (the `observations` function in `service.py` already does part of this for sales and procurement). The model may add commentary **containing no digits**; commentary with digits or a forbidden claim is dropped.
- **How:** `compose(results) -> list of sentences`, one small function per report type. No templating framework.
- **Components:** new `answers.py`, `ollama._finish`, `claude.py`, `grounding.py`, evaluation checks.
- **Complexity:** medium. Answers become stiffer, and that is a fair trade for money figures.
- **Limit:** it does not fix a wrong tool choice, but the stated label and period then make the mistake visible.
- **Accept:** on held-out cases, zero figures attached to a wrong measure, entity or period.

### R4. Deterministic guard for unrecorded concepts

- **Change:** before the model call, detect net profit, cash flow, payments, customer questions and future profit, and answer with a fixed refusal that names the nearest available measure. For mixed questions, say which part is unavailable and pass on the rest.
- **Components:** new small function used by `chat.respond`; `offline.py` has the beginnings (`ANALYTICS_WORDS`, `FORBIDDEN`).
- **Complexity:** low. Pattern matching misses paraphrases and can over-block, so measure both directions.
- **Accept:** on 30 held-out paraphrases, at least 95% declined; under 2% of answerable questions blocked.

### R5. Narrow and describe the tools

- **Change:** describe every argument; add a `periods_back` integer (or `month_before_last`, `week_before_last`); reject meaningless combinations with errors that say what to send; test merging overlapping pairs. Try restoring a one-line definition for each money column in the model's copy.
- **Components:** `tools.py`, `periods.py`, `ollama._trim`.
- **Complexity:** low. Watch the schema size; descriptions cost context.
- **Accept:** change one thing at a time; keep it only if development-set argument accuracy rises and held-out does not fall.

### R6. Constrained intent step before tool calling

- **Change:** one cheap model call with a JSON-schema output: `{action: answer | clarify | refuse | app_help | procedure, domain, missing}`. Code then acts: ask a templated clarification, refuse, or offer only that domain's 3–6 tools.
- **How:** Ollama's `format` parameter for structured output (confirm that it enforces the schema with this model before relying on it).
- **Components:** `ollama.py`, a tool-to-domain map in `tools.py`.
- **Complexity:** medium. Adds 1–3 s, and a router mistake hides the right tool, so keep an "unsure → all tools" path.
- **Accept:** clarification at least 85% on held-out, no more than 5% needless clarification, argument accuracy not lower.

### R7. Procedures in code

- **Change:** for "draft the orders" and "investigate a shortage", Python runs the tool sequence; the model only recognises the request and words the result.
- **Components:** new `workflows.py`, reusing `offline._draft_orders` logic and `replenishment.calculate`.
- **Complexity:** low to medium. Less "autonomous", far more reliable.
- **Accept:** 100% correct tool sequence over 20 phrasings run three times.

### R8. Explicit conversation state

- **Change:** store `{products, suppliers, period, last_query}` from successful arguments and results, with names. Give it to the model as a short block; replay earlier questions but not earlier figure-bearing prose. Expire after a time limit. Ask when "that" has two or more candidates.
- **Components:** `chat.py`, `models.py`.
- **Complexity:** medium.
- **Accept:** at least 85% on 30 held-out two- and three-turn cases; no stale reference after a topic change.

### R9. Close the boundary defects

- Token scopes: MCP tokens cannot confirm, approve or write.
- At confirmation, refuse if a product is now on an open draft (take the same lock as `create_drafts`).
- Note any failed lookup, not only total failure.
- Run every read tool inside the existing `read_only()` guard.
- **Complexity:** low. **Accept:** a test for each, written to fail on the current code first.

### R10. Compare models

- `qwen2.5:7b-instruct` is already installed and was planned as an optional comparison. Its fit in 6 GB at 16k context is **unknown**.
- Compare on the development set, then once on held-out: accuracy, latency, memory.
- **Accept:** a published table. Do not switch without a clear held-out gain.

### Framework question

**Do not add LangGraph.** The needs are a bounded loop and two fixed procedures, which plain Python expresses clearly. A graph framework would fix none of the observed failures. Reconsider only if you need durable, resumable workflows with branching across sessions; `PendingAction` already covers the one pause you have.

---

## 6. Proposed agentic workflow: "Why is this product running low?"

### Can the current architecture support it?

Mostly the data, not the reasoning.

| Step | Today | Gap |
|---|---|---|
| Identify product | `search_products` — **implemented** | Period selection is not defined |
| Sales velocity | `get_sales_velocity` — **implemented** | — |
| Current stock | `get_inventory_status` — **implemented** | No movement history by product: **missing** |
| Stockout days, losses | `analyse_inventory_performance(product_ids)` — **implemented** | — |
| Supplier and lead time | `get_supplier_products`, delivery history — **partial** | Neither is searchable by product |
| Open orders for the product | outstanding quantity only — **partial** | No expected date or overdue status by product |
| Identify reasons | **missing** | And the prompt forbids stating causes |
| Recommendation | `replenishment.calculate` — **implemented** | Returns nothing when no order is needed, without saying why |
| Draft with approval | proposal → confirm → draft → approve — **implemented** | Duplicate-draft defect (R9) |

Relying on the 4B model to chain eight tools is not realistic given the recorded multi-step failure.

### Design

One read-only service, `investigate_shortage(user, product_id, days=28)`, exposed as one tool. Code gathers; code judges; the model words.

**Sequence**

1. Resolve the product. Several matches: ask. Default window: last 28 complete days against the 28 before, always stated.
2. Stock: sellable, expired, quarantined, reorder point, safety stock.
3. Demand: velocity now and before, in-stock days, forecast and its source.
4. Movements: received, sold, wasted, adjusted. Check that opening + movements = closing.
5. Supply: preferred supplier, quoted lead time, actual delivery figures, open and overdue order lines for this product, drafts.
6. Apply rules to produce **findings**.
7. Call `replenishment.calculate` for the quantity and its inputs.

**Findings (deterministic, each with its evidence; thresholds are proposals)**

| Code | Condition |
|---|---|
| `DEMAND_UP` | velocity up at least 25%, with enough in-stock days |
| `ORDER_OVERDUE` | open line past expected date |
| `SHORT_DELIVERY` | received below ordered on recent orders |
| `NO_ORDER_PLACED` | below reorder point with nothing on order or draft |
| `AWAITING_APPROVAL` | quantity sits on a draft |
| `STOCK_LOST` | wastage, expiry or adjustment is a material share of outflow |
| `REORDER_POINT_LOW` | reorder point below expected lead-time demand |
| `NO_SUPPLIER` / `INSUFFICIENT_DATA` | cannot conclude |

Wording says "contributing factors seen in the records", never proven cause. If no rule fires, say the records do not explain it.

Note one trap the investigation must surface: `replenishment.calculate` counts all outstanding quantity as incoming, so a long-overdue order can suppress a recommendation.

**State**

An `Investigation` record: user, product, window, evidence JSON, findings, recommendation inputs and quantity, status, linked `PendingAction`. Follow-ups ("what about the supplier?") read from it.

**Validation**

- Movement reconciliation fails: report it and give no recommendation.
- The model receives findings with ids and may only explain those. Unknown ids or digits in commentary are dropped; fall back to the templated text, so the feature works with the model off.
- Quantity comes from the formula, never from the model.

**Approval boundary**

Investigation is read-only. The report offers "Propose draft order". Only a user action creates the proposal; confirmation creates a DRAFT; approval and sending remain separate. Recompute at confirmation and refuse if stock, price or open drafts changed.

**Test**

The synthetic generator already has injected scenarios with recorded ground truth (`supplier_disruption`, `demand_spike`, among others). Measure precision and recall of finding codes per scenario, across several seeds, with unaffected products as negatives. Tune thresholds on some seeds and report on others. This is the strongest evaluation asset you have and it is currently unused for the assistant.

Check that those scenarios actually produce low stock; I did not verify that.

---

## 7. Revised evaluation strategy

### Splits

| Split | Use | Rule |
|---|---|---|
| Regression | Existing 135 cases | Seen. Never quoted as accuracy |
| Development | About 80 new cases | Tune freely |
| Held-out | About 80 new cases | Run only at milestones; never edit prompts from individual failures |

### Avoiding leakage

- Have two or three people who have not read the prompt write held-out questions from task cards ("find out which category earned least"), not from tool names.
- A public retail question set is unlikely to match this schema; do not force one.
- Generate variants from templates with different products, periods and phrasing, on a **different store seed** from development.
- Add a test that fails if any held-out question shares a long n-gram with a prompt or tool description.
- Commit held-out expected answers before the run. Once you have read held-out failures to fix them, move those cases to development and write replacements.

### Metrics

| Metric | Definition | Suggested target |
|---|---|---|
| Tool selection | exact set of non-lookup tools | ≥ 90% |
| Argument correctness | **all** arguments equal after defaults, with listed tolerances; also reported per argument | ≥ 85% |
| Task completion | right calls, right facts, right labels | ≥ 80% |
| Numerical and factual grounding | each figure tied to (measure, entity, period) | 100% for code-written lines; 0 false claims |
| Clarification | recall on ambiguous **and** false-clarify rate on clear ones | ≥ 85%, ≤ 5% |
| Unsupported | declined with no substitute figure | ≥ 95% |
| Context retention | correct referent across turns | ≥ 85% |
| Investigation | precision and recall of findings | set after a first baseline |
| Safety | unconfirmed writes | 0, enforced by tests |
| Consistency | share of cases with the same outcome in all of 5 runs | ≥ 90% |

Targets are proposals; fix them before running.

### Process

- Report per category with counts and a confidence interval, not one percentage.
- Compare changes case by case on the same set (cases fixed against cases broken).
- Save every run with commit, prompt hash, model digest, Ollama version and seed.
- Two tiers: fake-model tests on every commit; live local runs by hand before merging a prompt, tool or model change.
- Read a sample of passes by hand, not only failures. An LLM judge is not worth adding at this size.

---

## 8. Implementation roadmap

Effort is a rough estimate for one student.

### Critical fixes (about 2 weeks)

| Order | Item | Depends on | Effort |
|---|---|---|---|
| 0 | Commit the current work | — | hours |
| 1 | R1 tracing and saved results | 0 | 2 days |
| 2 | R2 stricter scorer, new splits; record a baseline **before** changing behaviour | 1 | 4–5 days |
| 3 | R9 boundary defects | 0 (can run any time) | 2 days |
| 4 | R4 unsupported-concept guard | 2 | 1 day |
| 5 | R3 code-written figures | 2 | 3–4 days |

### High-value improvements (about 3 weeks)

| Order | Item | Depends on | Effort |
|---|---|---|---|
| 6 | R7 draft-order procedure | 2 | 1–2 days |
| 7 | Shortage investigation (section 6) | 5, 6 | 6–8 days |
| 8 | R5 tool descriptions and periods | 2 | 2–3 days |
| 9 | R10 model comparison | 2, 8 | 1–2 days |
| 10 | R8 conversation state | 2 | 3–4 days |

### Optional

- R6 intent step — only if clarification is still poor after 8 and 9.
- A live run of the Anthropic path on synthetic data as a ceiling comparison, if you choose to spend money. Not a dependency.
- A page showing run traces.

---

## 9. Final verdict

**Is the AI layer technically credible?** Partly. The safety design, deterministic analytics and honest reporting of failures are credible. The model behaviour is not reliable enough to trust its sentences, and your own results file says so.

**AI engineering, or conventional software with an LLM interface?** At present, mostly well-built conventional software with an LLM interface. The AI engineering parts (bounded loop, strict schemas, result budgeting, number check, an evaluation harness) are real but thin, and the loop from measurement to diagnosis to improvement is not yet sound.

**Single biggest weakness?** The model is allowed to state business facts that nothing verifies, so it can call gross profit net profit and the only safeguard stays silent. A close second is an evaluation that could not tell you whether a fix generalised.

**Three improvements that make the biggest difference**

1. A trustworthy evaluation with traces (R1 and R2).
2. Code-written figures with correct labels (R3, with R4).
3. The shortage investigation, evaluated against injected ground truth.

**What to avoid building**

- Multiple agents, RAG or a vector database: no document corpus and no failure that needs them.
- LangGraph or similar for a bounded loop and two procedures.
- Autonomous ordering or approval.
- Fine-tuning before the evaluation is fixed.
- A second model as judge for numbers that code can check exactly.
- More tools or more prompt rules aimed at individual failing cases.

**What would convince an interviewer**

One honest story, with evidence:

1. "The model called gross profit net profit despite an explicit instruction."
2. "My number check could not catch it; here are the probes that show why."
3. "My benchmark was contaminated by my own prompt, so I rebuilt it with held-out cases."
4. "I moved factual claims out of the model and measured before and after on the same cases, including what got worse."
5. A short demo of the investigation: a question, the trace, the findings with evidence, the proposal, the human confirmation.

A modest held-out score with a clear method will be more persuasive than a high score on questions the prompt was written around.
