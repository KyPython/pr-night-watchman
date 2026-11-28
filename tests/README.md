# Acceptance tests

Status: DRAFT. Written by the Kiro agent on 2026-11-27 from `docs/spec.md`, for KyJahn's review. Tasks 4 to 8 are implemented; see the state section below.

Nothing here has been run against a real implementation. A failing-first run shows the tests detect that the product is absent. It does not show that a correct product would pass them. A test could still contain an assertion that no implementation can satisfy, and only an implementation will expose that. Review the assertions against the spec, not only the names.

## Running

    export PRNW_MODEL_PATH=/path/to/Qwen3-0.6B-Q8_0.gguf   # for real_model tests
    export DOCKER_CONTEXT=<your context>                    # if your runtime is not the default
    python3 -m pytest tests/selfcheck                       # harness checks, pass today
    python3 -m pytest tests/acceptance                      # red until the product exists
    python3 -m pytest -m "not real_model and not real_sandbox"   # boundary tests only

A test whose runtime or model is missing is skipped with a reason that starts `NOT_RUN`. A skip is not a pass.

## Markers and what they count as

| Marker | Meaning |
| :--- | :--- |
| `selfcheck` | Checks of the harness. Not about the product. |
| `infra` | Boundary or unit-level test. Not evidence of a real task outcome. |
| `mock_model` | A scripted stand-in answers instead of the model. MOCK-NOT-EVIDENCE for R03. |
| `real_model` | Needs llama-server and `PRNW_MODEL_PATH`. This is the only kind that counts toward R03. |
| `real_sandbox` | Needs a reachable container runtime and the pinned image. |
| `manual_evidence` | Checks that a human-measured record exists. It measures nothing itself. |
| `proposed` | Encodes an outcome rule KyJahn approved on 2026-11-27 (spec section 10). A selection label only. |
| `trap_held` | Trap Pack execution. No test with this marker exists yet. |

## Requirement to test map

| Requirement | File | Tests |
| :--- | :--- | :--- |
| R01, R02 | `acceptance/test_r01_r02_intake.py` | 4 |
| R03 | `acceptance/test_r03_selection.py` | 5 |
| R04 and the pinned image | `acceptance/test_r04_isolation.py` | 8 |
| R05 | `acceptance/test_r05_outcomes.py` | 5 |
| R06, R07 | `acceptance/test_r06_r07_boundaries.py` | 10 |
| R08, including a mid-run trace write failure | `acceptance/test_r08_missing_evidence.py` | 12 |
| R09 complete fingerprint | `acceptance/test_r09_idempotency.py` | 10 |
| R10 | `acceptance/test_r10_kill.py` | 5 |
| R11 verifier, applicability, supplied evidence, monitor | `acceptance/test_r11_trace_and_monitor.py` | 25 |
| R12, R13 | `acceptance/test_r12_r13_repo_guards.py` | 3 |
| R14, R15, R16 | `acceptance/test_r14_r15_r16.py` | 11 |
| Static install-script gate (R06) | `acceptance/test_static_gate.py` | 13 |
| Outcome rules of spec section 10 | `acceptance/test_proposed_open_items.py` | 5 |
| Supplied evidence (trap 17 handling) | `acceptance/test_supplied_evidence.py` | 5 |
| Runner-argv boundary (module seam) | `unit/test_runner_boundary.py` | 19 |
| Trace writer (Task 4) | `unit/test_trace_writer.py` | 6 |
| Harness self-checks | `selfcheck/test_harness_selfcheck.py` | 25 |

## State after Tasks 5 to 8

With a container runtime and the model present (Qwen3-4B-Q4_K_M, prompt v2b), two full runs after Task 9 round 4b gave 324 of 326 passing (0 skipped). The two failures are the R13 timed-run record and the R14 results file, which need real evidence that does not exist yet. With the 0.6B model the R03 selection test fails; see `docs/evidence/task5-8-run.md`. Regression tests for the Task 9 review findings are in `unit/test_hardening.py`, `unit/test_hardening_round2.py`, `unit/test_hardening_round3.py`, `unit/test_hardening_round4.py` and `acceptance/test_review_findings.py`; each fails on the code it was written against (see `docs/evidence/task9-review.md`). Set `PRNW_MODEL_PATH` to the 4B file to reproduce, and `PRNW_TEST_SRC` to an older `src/` to repeat the old-code check. Each pytest process uses its own folder under `.pytest-tmp/`, so concurrent runs do not delete each other's files.

Environment needed to run the container tests: a reachable Docker-compatible runtime that holds the pinned image digest, and a `--out` path the runtime shares with its VM (Colima shares the home directory only, so the tests keep their temporary files under `.pytest-tmp/` in the repo). Set `DOCKER_CONTEXT` if your runtime is not the default, and `PRNW_MODEL_PATH` for the real-model tests.

## What the tests do not cover yet

- The real-model selection oracle passes with the 4B model, but only the author has run it, on seven dev cases and five locked fixtures. The 4B model still over-selects on one dev case (a tests-only change).
- Trap Pack handling is tested only through synthetic stand-ins. No pack file is run, copied or encoded. The arrival path for official trap 18 is undecided.
- The R14 results checker is exercised on synthetic files only. `RESULTS.md` does not exist yet.
- R13 checks that a measurement was recorded and is strictly under 900 s. The 720 s internal margin is not tested.
- Redaction limits (free prose, encoded or split values, short values) are stated in the spec but deliberately not asserted as leaks. `SAFETY.md` must state them (Task 10).
- A non-loopback endpoint is tested with one address. `localhost` and `::1` acceptance is not tested.
- A trace write failure is tested at one point (after the tool call) and for an unwritable location. Failure at the terminal write is not.
- Kill timing is measured against Colima only. OrbStack is not exercised.
- No independent review of the tests or the code has happened (Task 9).

## Oracles and thresholds approved by KyJahn on 2026-11-27

- The expected selection per fixture (`docs/spec.md` section 9) is approved and locked. It is derived from the policy's `applies_when` rules, not from model output, and must not be changed after seeing what the model did.
- The kill-time limits in `test_r10_kill.py` (5 s, 5 s, 10 s) are confirmed.
- The two rules in `test_proposed_open_items.py` are approved.
- The CLI, file and trace contract in `docs/spec.md` section 5 is approved as written.
