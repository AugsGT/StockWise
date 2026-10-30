# Known limitations

## Not done or not verified

| Item | State |
|---|---|
| Forecasting on public data | One run on 500 of 50,000 series: forecast gate passed, stock simulation inconclusive. Other samples and settings were not tried. |
| Forecasting on this store's data | There is none yet. No claim is made about accuracy for any real store. |
| Local language model | Run and **missed most targets** (`docs/evaluation/AI_EVALUATION_RESULTS.md` section 5). It has called gross profit net profit and goods received payments. One model compared; meaning not fully reviewed by a person. |
| Anthropic model | Tested only with a fake client. No live API call, cost measurement or score. |
| Analytics speed | Timed on 150 products and 21,757 sales. The planned load test (500 sales a day for a year, 20,000 products) was not run, nor the generator's `large` size. |
| External MCP client products | The Python SDK client and MCP Inspector (command line) only. |
| Shortage investigation | No questions or review from anyone but the author. Supported supplier and expiry findings are not fully tested. No follow-up questions. |
| HTTPS, reverse proxy, service installation | Described, not set up or tested. |
| Performance | Both targets met with one user on the development machine (`docs/TESTING.md` section 5). Several tills at once and the real store machine were not measured. |
| Browser testing | The main workflows were walked through once in one Chromium-based browser (`docs/TESTING.md` section 5), partly by script. Other browsers and a real barcode scanner or printer were not tried. The page scripts have no automated tests. |
| Backup and restore | Tried once on the temporary cluster only. |
| Accessibility and mobile layout | Not audited. One look at the dashboard at phone width. |
| Independent security review | None. |

## Functional gaps

- One store, one currency, one timezone.
- No tax invoice compliance for any country; one tax rate per product.
- No card terminal, receipt printer driver, cash drawer, label printing or accounting export. Receipts print through the browser. Card payments are recorded, not processed.
- No import of products, stock or sales history from files.
- Purchase orders are not sent to suppliers. A manager sends them and records that they did.
- No approval queue: an action above a limit is done by a manager signed in themselves.
- No stock reservations, transfers between locations or serial numbers.
- Discounts are per sale line; a batch cannot have its own price.
- No offline mode for the till: it needs the server.
- No password reset by email; an administrator sets a new password. No two-factor sign-in.
- Selection lists show every product. With 20,000 products the receiving and new-order pages take about 1.7 s and 1.5 MB, and are awkward to use. The dashboard takes about 1.5 s.
- Tables of figures under assistant answers (other than analytics) use internal column names; wide tables scroll sideways.
- The interactive API documentation page loads its viewer from a public CDN and is exempt from the content security policy.
- Keyword mode of the assistant understands only the question forms it was written for.
- Sign-in locking is per account, so someone who knows a username can lock it temporarily. There is no rate limiting of other requests; use the reverse proxy for that.
- Audit and tool-call tables grow without an archiving policy.

## Local model and synthetic data

- One question at a time; no streaming; answers take about 9 to 13 seconds on average, sometimes over 30.
- Long results are cut before the model sees them.
- Generated data has invented demand patterns and no customers. It cannot show real accuracy.
- A demonstration database is emptied with `demo_database --reset`, which drops all of it.

## Business analytics

- **Purchase tax in costs is by convention only.** The owner confirmed unit costs are entered without purchase tax, and results say so. Nothing in the forms enforces it: a cost typed with tax included would understate gross profit and margin and overstate stock and purchase values.
- No net profit, cash flow, supplier balances, rebates, freight, customer analysis, seasonality or reasons for changes.
- Stock found at a stocktake is priced at the product's default cost, and some batches may cost zero; results say when this affects them.
- A product moved to another category takes its history with it. A category filter does not include subcategories.
- Reversing a delivery changes the purchases of the day it was received.
- Stock value on a past date does not separate quarantined stock.
- Stockout days and days of cover come from daily statistics, which are only as current as the last `build_daily_stats` run.
- A day without sales and a day the shop was closed look the same. The trend test does not remove weekday or holiday effects.
- A statement is limited to 5 seconds, not a whole report. Large periods may be refused or slow.
- The number check misses numbers written as words and real numbers described wrongly.
- Net profit, payments, cash, individual customers and future profit are declined by word patterns before a language model is asked. Other wordings get through to the model. Answers are then checked for those names, and reports of gross profit or purchases always say what the figure is not. A reply that misleads without using those words is not caught. This was not measured on questions written by someone else.
- Draft commands are read by word patterns (`apps/assistant/drafting.py`): one product per command, quantity before the product name. Other forms go to the language model, which often fails because no tool tells it who supplies a product.
- The one external MCP client tried is MCP Inspector, command-line mode; no desktop assistant or editor.
- With the local model, an answer made only of sales, stock value, stock performance and purchasing reports is written by code from the data, and the model's own text is dropped, including any explanation or refusal in it. The model can still choose the wrong report; the heading shows which one and for what period. Answers using other tools, and all answers from the Anthropic model, are still the model's own words.
- The daily question limit counts stored questions; several sent at the same moment could pass it by a few.
- The benchmark's wording checks are rough. A person must read model answers.

## Shortage investigation

- It tests a fixed list of explanations. Promotions, seasons, lost sales and anything outside the records are not examined.
- Thresholds are judgements and have not been checked against a real store.
- "A late delivery" means any one recent order of the product, so it is often reported for products that are not short.
- Without the local model, questions are recognised by a few word patterns. With it, wording is freer but can still be missed; use the button.
- Follow-ups such as "should we reorder it?" are not understood by the investigation.
- Progress is not streamed: the page says it is working, then lists what was read.
- Evaluated only on invented data; phrasings written by others were not tried (`docs/evaluation/AI_INVESTIGATION_EVALUATION.md`).
- A personal token can still make other changes its user may make, such as sales or stock adjustments.

## Decisions waiting for the owner

See `docs/design/ARCHITECTURAL_DECISIONS.md` section 6.
