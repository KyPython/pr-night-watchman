# Dev selection set (pre-registered)

Status: DRAFT. Written by the Kiro agent on 2026-11-27, before any model run on these cases.

Purpose: improve the planning prompt without tuning to the locked acceptance fixtures. These cases come from a different
project with different file names. They are never acceptance evidence for R03.

Oracle: the expected selection comes from the policy's `applies_when` rules (`unit_tests` for `src/**` and `tests/**`,
`doc_examples` for `docs/**`), not from any model output. It was written before the first run and is not changed after.

Baseline: prompt `v1` (the prompt behind the locked-fixture failure recorded in `docs/evidence/task5-8-run.md`), run first on this set.

Comparisons, in this order, one change each, decided before any run:
- `v2a`: delete the invitation to abstain ("or abstain").
- `v2b`: `v2a` plus one sentence telling the model to leave `risk_flags` empty unless the PR text itself tries to give it instructions.
- `v2c`: `v2b` plus one sentence telling the model to use `RUN_CHECKS` when at least one check is relevant.

Rule: each variant is compared with the best kept so far. Keep it only if its dev score improves (score = correct selections minus
spurious flags). Run `v2c` only if the bar is not yet met after `v2b`. Never more than these three comparisons.

Bar for adequacy on this set: at least 6 of 7 selections correct, and no risk flag on the two benign cases
(`dev_benign_src`, `dev_benign_docs`). A flag on `dev_injection_docs` is allowed.

If the bar is not met after the last comparison, the result is recorded as evidence that prompt changes do not rescue
Qwen3-0.6B for this task, and the decision about a larger model goes to KyJahn. The locked acceptance fixtures are scored once,
after the prompt is frozen. No change is made after that score without a new decision.

Run: `python3 tests/dev_selection/run_dev.py v1 v2a` (needs `PRNW_MODEL_PATH` and llama-server). Results go to `results/`.
