# Task 3 red run

Status: DRAFT. Written by the Kiro agent on 2026-11-27 (about 21:02 UTC). KyJahn alone promotes status.

This records one run of the new tests against a repo that holds no product code. It is not evidence that any requirement is met.

## Setup

- Commit base: `d0b63dd` plus the Task 3 files, committed after this run.
- Runtime: Colima profile `pnw` (2 CPUs, 2 GiB), Docker 29.5.2 daemon, image `python:3.12-slim` at `sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b`.
- Model: Qwen3-0.6B Q8_0 GGUF (SHA-256 `9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031`) served by llama-server 0.8.0 for the `real_model` tests.
- pytest 9.0.3, Python 3.12.2. Command: `python3 -m pytest tests/selfcheck tests/acceptance`.
- Every prerequisite was present, so no test was skipped.

## Result

104 tests: 90 failed, 14 passed, 0 skipped.

| Group | Passed | Failed |
| :--- | :--- | :--- |
| Harness self-checks | 12 | 0 |
| Repository guards (R12 secret scan, `.env.example`) | 2 | 0 |
| Acceptance tests | 0 | 90 |

The two guard tests are regression checks and are meant to pass today. The R13 evidence test fails because no timed run has been recorded.

## Why the 90 failed

The first 88 were classified on the run just before the last spec and fixture amendments. The final run has those same 88 failures. Two verifier tests were added after that classification (a pass over a timed-out result and over an out-of-memory result). They fail because the `verify` command does not exist yet, which was read from their output, not re-classified in bulk.
- 77 failed with the product or an evidence file visibly absent (`No module named prnw`, `src/prnw does not exist`, no `RESULTS.md`, no `judge-run.md`).
- 11 failed as a direct consequence: the command exited 1 where the spec says 2 or 4, the model was never called, or no container was launched.
- None failed because of an error in the harness.

## A defect found and fixed during this run

One test (`test_r04_the_container_command_is_exactly_the_policy_argv`) passed vacuously because it looped over container launches and there were none. It now asserts that a launch occurred.

## What this run cannot show

It shows the tests notice a missing product. It does not show the tests would pass for a correct one. That can only be learned by implementing, and by an independent review of the assertions, which has not happened.

## Spec amendments made while auditing the tests

The audit found five behaviors the tests relied on that the spec had not stated. They were added to `docs/spec.md` section 5 instead of being loosened in the tests: the words printed for a repeated trigger, the image digest when no runtime is available, the guardrail source names, the working directory and writable area, and the code names printed by `kill` and `run`.
