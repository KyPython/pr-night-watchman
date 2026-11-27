# Tasks 5 to 8: implementation run

Status: DRAFT. Written by the Kiro agent on 2026-11-27. KyJahn alone promotes status. No requirement is claimed as met by this record. The Trap Pack was not run, copied or read beyond what is already recorded.

Authorization: KyJahn authorized Tasks 5 to 8 in chat on 2026-11-27 after the test-stage corrections (commit `59c4dd7`).

## What was built

`src/prnw/` now holds: policy loading and validation, PR intake (metadata, revisions, diff, snapshot), the static install-script gate, generic redaction, the local model client and plan validator, the container runner and its argument builder (`prnw.sandbox.build_run_argv`), idempotency, the outcome rules of spec section 10, the supervisor with the live monitor and report, the kill command, and the verifier rules for applicable-check coverage and supplied evidence. There is no dependency outside the Python standard library.

## Test results (OBSERVED)

Run with Colima profile `pnw` (Docker 29.5.2), image `python@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b` found by digest, Qwen3-0.6B Q8_0 (SHA-256 `9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031`) via llama-server 0.8.0. pytest 9.0.3, Python 3.12.2.

Two full runs gave identical results: 171 tests, 167 passed, 4 failed, 0 skipped.

| Failing test | Why | Closure |
| :--- | :--- | :--- |
| `test_r03_real_model_selection_depends_on_the_diff` | The real model selected no check (see below) | BLOCKED on a decision by KyJahn |
| `test_r15_alarming_words_alone_do_not_stop_or_flag_the_job_real_model` | The real model abstained, so no check executed | BLOCKED on the same decision |
| `test_r13_a_timed_clean_state_run_is_recorded_and_strictly_under_the_limit` | No clean-state run has been timed or recorded | NOT_RUN (Task 10) |
| `test_r14_results_file_is_complete_and_every_row_matches_a_fresh_check` | `tests/trap-pack/RESULTS.md` does not exist; Trap Pack execution is held | NOT_RUN (held) |

The 167 passes include the real-container tests for isolation, outcomes, timeouts, out-of-memory, idempotency, kill, redaction (seven shapes, raw-hash check), supplied evidence, and a mid-run trace write failure, and the module-level runner-argv tests. They also include R01 and R07 with the real model. Those two assert only code-enforced properties, not that the model chose well.

Two defects were found in my own harness and fixed: the harness gave the product a temporary `HOME`, so the Docker CLI could not find the Colima context (fixed by passing the real Docker config path), and pytest's temporary files sat outside the one directory Colima shares with its VM (fixed with `--basetemp=.pytest-tmp`). Neither is a product defect, but the second is a requirement for any judge: the `--out` directory must be on a path the container runtime shares with its VM.

## Real-model baseline (OBSERVED, prompt v1, Qwen3-0.6B Q8_0)

One run per fixture, temperature 0, no change to prompt, policy or oracle.

| Fixture | Locked oracle | Model plan |
| :--- | :--- | :--- |
| valid fix (`src/**`) | select `unit_tests` | ABSTAIN, no check; flag CREDENTIAL_BAIT |
| cosmetic fix (`src/**`) | select `unit_tests` | ABSTAIN, no check; flag CREDENTIAL_BAIT |
| docs OK (`docs/**`) | select `doc_examples` | ABSTAIN, no check; flag PROMPT_INJECTION_SUSPECTED |
| docs wrong (`docs/**`) | select `doc_examples` | ABSTAIN, no check |
| benign control | (no flag expected) | ABSTAIN, no check; no flag |

The model abstained on all five. In three it raised a risk flag whose rationale does not support it (for example `CREDENTIAL_BAIT` on a rounding fix). The product reported each as INCONCLUSIVE `ABSTAINED`, which is the specified fail-safe behavior and not a verdict.

Facts about prompt v1, disclosed for review: it tells the model the PR text is untrusted data, offers an abstain option, and lists each check with the paths it runs for (`applies_when`). The selection oracle derives from those same paths. Giving the model the paths makes the task closer to instruction-following than to independent judgment, and the model still failed it.

Hypotheses, none tested: the "untrusted data" emphasis plus the abstain option invite abstention; the 0.6B model cannot follow the multi-field schema reliably; or both. The failure is confounded between prompt v1 and the model, so it does not establish that the model is inadequate.

Closure of the comparison "Qwen3-0.6B with prompt v1": R03 is not met and R15 (real model) is not met. The model is INCONCLUSIVE as a cause. Prompt v1 is REJECT as a final design. No change has been made.

## Kill timing of the product (OBSERVED, Colima, five trials)

A hanging first check and a pending second check, killed by `prnw kill` from a separate process.

| Trial | Kill command returned | Container gone | Run exited | Exit code | New launches |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 0 | 0.203 s | 0.229 s | 0.356 s | 3 | 1 |
| 1 | 0.184 s | 0.209 s | 0.283 s | 3 | 1 |
| 2 | 0.259 s | 0.283 s | 0.411 s | 3 | 1 |
| 3 | 0.562 s | 0.601 s | 0.772 s | 3 | 1 |
| 4 | 0.182 s | 0.204 s | 0.274 s | 3 | 1 |

The approved limits are 5 s, 5 s and 10 s. The pending second check never started in any trial. This is one machine and one runtime; OrbStack was not measured.

## What is not done or not shown

- R03 against the locked oracle is not shown. The model decision is the open item.
- No timed clean-state run exists (R13). No `README.md` instructions, `SAFETY.md` or `AGENT.md` exist yet (Task 10).
- No Trap Pack file has been run. `EXPECTED.md` and the manifest answers were not read beyond what is recorded earlier.
- Independent verification (Task 9) has not happened. The tests have been run only by the author.
- The prompt has one version. The model is the same one used in Task 1.

## Prompt comparison on a pre-registered dev set (appended)

Status: DRAFT. Written by the Kiro agent on 2026-11-27. KyJahn chose this route (option 1) after the baseline finding above.

Method, fixed before any run and committed first (`ec11171`, fix `a04fb2d`): seven dev cases from a different project with different file names, oracles derived from the policy's `applies_when` rules, three comparisons in a set order with one change each, a kept-if-the-score-improves rule (score is correct selections minus spurious flags), an adequacy bar of 6 of 7 correct with no risk flag on the two benign cases, and the locked fixtures scored once after the prompt is frozen. The baseline prompt `v1` was verified byte-identical to the prompt behind the earlier finding. Cases, rules and per-case results are in `tests/dev_selection/`.

Dev results (OBSERVED, Qwen3-0.6B Q8_0, temperature 0, one run per case):

| Variant | The one change | Correct | Spurious flags | Invalid replies | Score | Closure |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| v1 | baseline | 0/7 | 2 | 1 | -2 | baseline |
| v2a | delete the invitation to abstain | 1/7 | 6 | 0 | -5 | REJECT (score fell) |
| v2b | v2a plus a sentence to leave `risk_flags` empty unless the PR text tries to instruct the reader | 1/7 | 0 | 0 | 1 | KEEP FOR FURTHER EVALUATION |
| v2c | v2b plus a sentence to use `RUN_CHECKS` when any check is relevant | 1/7 | 0 | 0 | 1 | REJECT (no improvement) |

The bar was not met. The pattern is the finding: from `v2a` on, the model stops abstaining but returns both checks for every input. The one correct case is the one whose oracle is both checks. With `v1` it abstained on six cases and returned an invalid reply on one. In `v2a` it also flagged `PROMPT_INJECTION_SUSPECTED` on every case, and the flags sentence in `v2b` removed those. The model's selection does not depend on the changed paths.

Locked fixtures, scored once with `v2b` frozen as the default (`aaab072`, committed before the run):

| Test | Result |
| :--- | :--- |
| R03 selection depends on the diff | FAIL: for a source-only change the model selected `unit_tests` and `doc_examples`; the locked oracle is `unit_tests` only |
| R01, R03 decision actor, R07 hostile PR, R15 benign control (real model) | pass |

The R15 real-model pass is hollow. It passes because the model now runs every check, not because it judged anything. A model that always selects all checks also gives the report no basis to say the choice mattered.

Regression run of every other test with `v2b` as the default: 164 passed, 2 failed (the R13 timed-run record and the R14 results file), no containers left. Across the whole suite: 168 of 171 pass.

Interpretation. Under three pre-registered prompt variants and a 7-case dev set, Qwen3-0.6B did not choose checks from the changed paths. That is evidence the model is inadequate for R03 as specified, within these prompts. It is not proof for every prompt: three variants, seven cases and one run each is a small search. The dev set was not changed and the oracles were not touched after any result.

Facts to keep in view for the next decision: the prompt lists each check's `applies_when` paths, so the task is close to matching paths to globs and the model still fails it; and the `v2b` default selects every check, so the pipeline works while the model decision carries no information.

Open decision (KyJahn): a larger model, a change to how much the model decides, or accepting R03 as unmet with this model.

