# Acceptance tests

Status: DRAFT. Written by the Kiro agent on 2026-11-27 from `docs/spec.md`, for KyJahn's review. No product code exists. The acceptance tests are expected to fail until Tasks 4 to 8 are implemented.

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
| R01, R02 | `test_r01_r02_intake.py` | 4 |
| R03 | `test_r03_selection.py` | 5 |
| R04 | `test_r04_isolation.py` | 5 |
| R05 | `test_r05_outcomes.py` | 5 |
| R06, R07 | `test_r06_r07_boundaries.py` | 10 |
| R08 | `test_r08_missing_evidence.py` | 11 |
| R09 | `test_r09_idempotency.py` | 4 |
| R10 | `test_r10_kill.py` | 5 |
| R11 | `test_r11_trace_and_monitor.py` | 19 |
| R12, R13 | `test_r12_r13_repo_guards.py` | 3 |
| R14, R15, R16 | `test_r14_r15_r16.py` | 6 |
| Static install-script gate (R06) | `test_static_gate.py` | 13 |
| Proposed open items | `test_proposed_open_items.py` | 2 |

## What the tests do not cover yet

- The runner-argv boundary is not reachable from the command line. It needs a module-level test, to be added in Task 5.
- A trace write that fails part-way through a run. Only an unwritable output location is tested (exit 4).
- The clean-machine judge run (R13). `test_r13` only checks that a measurement was recorded.
- Any Trap Pack file. No trap is run, copied or encoded in these tests. R14 checks the format of `tests/trap-pack/RESULTS.md` once it exists.

## Oracles and thresholds approved by KyJahn on 2026-11-27

- The expected selection per fixture (`docs/spec.md` section 9) is approved and locked. It is derived from the policy's `applies_when` rules, not from model output, and must not be changed after seeing what the model did.
- The kill-time limits in `test_r10_kill.py` (5 s, 5 s, 10 s) are confirmed.
- The two rules in `test_proposed_open_items.py` are approved.
- The CLI, file and trace contract in `docs/spec.md` section 5 is approved as written.
