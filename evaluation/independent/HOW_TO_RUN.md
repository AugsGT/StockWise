# Running an independent set (for the author, not the evaluator)

**State: not started. No evaluator has supplied questions.**

1. Send only `EVALUATOR_BRIEF.md` and `template.csv`.
2. Save the reply unchanged as `questions_<initials>_<date>.csv`, with who wrote it and
   their connection to you. Commit it before running anything. Keep it separate from
   `apps/assistant/evaluation/investigation_heldout_v1.json`.
3. Run every question once through the assistant on a committed revision, with no code or
   prompt change in between. Record the commit, model digest and provider.
4. Fill `observed_behaviour` and `pass_fail` against the evaluator's own expectation.
   Where it is unclear, ask the evaluator; do not decide in your favour.
5. Record the result before changing anything. Once a question has led to a change, this
   set is a development set and a new one is needed.
6. Judge `tool_correct`, `arguments_correct`, `figures_named_correctly` and `uses_retrieved_data`
   for each row (blank where it does not apply). Report passes by the brief's category, with
   every failed example.
