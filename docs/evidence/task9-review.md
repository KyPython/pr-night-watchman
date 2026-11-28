# Task 9: independent review and fixes

Status: DRAFT. Written by the Kiro agent on 2026-11-27. KyJahn alone promotes status. This record describes one review and my fixes to its findings. It is not a certification: the fixes have not yet been re-reviewed.

## The review (OBSERVED)

A reviewer with a clean context (`semantic_reviewer`) read `docs/spec.md`, all of `src/prnw/` and the tests at commit `dd6ee4d`, and wrote probes under `/Users/ky/pnw-task1/probes/`. It was read-only on the repo and was told not to touch the Trap Pack, which it did not. Its report is `/Users/ky/pnw-task1/review-semantic.md`.

Verdict: REJECT. One critical finding, seven high, eleven medium and four low. Most were reproduced against the real code, not only argued from reading. The reviewer ran only the tests that need no container runtime or model, so every live-container claim in its report is unverified by it.

A second reviewer (`evidence-auditor`) could not do its job because that agent type has no shell. It reported UNKNOWN for everything and wrote no report. This is a gap, not a pass. That audit has not been done.

## Findings and fixes

All fixes are in the commit that adds this file. Each has a regression test. "Old" means `dd6ee4d`.

| ID | Finding | Status | Regression test |
| :--- | :--- | :--- | :--- |
| C1 | `git diff` ran a `textconv` driver named in the PR repo's own `.git/config`: host command execution | Fixed: `--no-textconv`, no external diff, hooks and fsmonitor off; snapshot built from tree objects | `test_hardening::test_c1_*`, `test_review_findings::test_c1_*` |
| H1 | Quadratic redaction: a 40 KB token stalled the run for 29 s, uninterruptibly | Fixed: patterns anchored; measured 0.01 s for 100 KB | `test_hardening::test_h1_*` (6 shapes) |
| H2 | Rename detection hid the old path, so an applicable check could be skipped | Fixed: `--no-renames`; both sides of a rename in diff-only input | `test_hardening::test_h2_*`, `test_review_findings::test_h2_*` |
| H3 | `git archive` honours `export-ignore`: the tested tree was not the frozen tree | Fixed: tree objects only | `test_hardening::test_h3_*`, `test_review_findings::test_h3_*` |
| H4 | An unhandled exception (for example a non-UTF-8 file name) left a run with no terminal state | Fixed: catch-all gives ABORTED `INTERNAL_ERROR`; lone surrogates survive hashing | `test_hardening::test_h4_*`, `test_review_findings::test_h4_*` |
| H5 | A Docker launch failure (exit 125) was reported as CHECKS-FAILED; a relative `--out` broke the mount | Fixed: launch errors give INCONCLUSIVE `SANDBOX_UNAVAILABLE`; paths resolved | `test_review_findings::test_h5_*` |
| H6 | A kill could be acknowledged yet the run end CHECKS-PASSED; the kill command said ALREADY_TERMINAL for a starting run; a container could start during a kill | Fixed: cancel checked before the outcome; pid written before the trace; kill waits for it and removes containers twice | `test_hardening::test_h6_*` |
| H7 | Two simultaneous triggers after a non-reusable run both executed (300 of 300 trials) | Fixed: one lock around read, decide and write | `test_hardening::test_h7_*` (25 trials) |
| M1 | The verifier accepted a pass with no recorded applicable checks, or one that left a failing result uncited, and raised on malformed cites | Fixed: stricter rules; malformed input is `MALFORMED_LINE` | `test_r11_*` (`test_m1_*`) |
| M2 | Static gate evasion by a decoy `+++` line, minified or multi-line hooks, a `setup.py` network call; a false positive on `setup-env.js` | Fixed: hunk-aware parsing and anchored patterns | `test_hardening::test_m2_*` |
| M2b | The model request honoured proxy settings and redirects | Fixed: no-proxy, no-redirect opener | `test_review_findings::test_m2b_*` |
| M3 | A ref named `head` resolved to `HEAD` on a case-insensitive filesystem | Fixed: `refs/heads/`, `refs/tags/` or a full SHA | `test_hardening::test_m3_*`, `test_review_findings::test_m3_*` |
| M4 | A dangling symlink aborted the snapshot | Fixed: written as a symlink | `test_hardening::test_m4_*` |
| M5 | Redaction leaked the tail of quoted values with spaces and escaped JSON values; the audit-failure text was unredacted | Fixed | `test_hardening::test_m5_*` |
| M6 | A finished run was reused even when its report was gone | Fixed: the report must still exist | `test_hardening::test_m6_*`, `test_review_findings::test_m6_*` |
| M7 | No `--pull=never`; limits not re-checked at the seam | Fixed | `test_hardening::test_m7_*` |
| M8 | `step_timeout_s` and `max_model_calls` had no effect | Fixed | `test_review_findings::test_m8_*` |
| L2, L3 | No `redactor` audit marker; stale spec and README status lines | Fixed | `test_review_findings::test_l2_*` |
| M10 | R03 asserted two of the five locked fixtures | Fixed: an automated test of all five | `test_r03_selection::test_r03_real_model_all_five_*` |

Proof the tests are not vacuous: the 65 in-process tests were run against the old `src/`; 57 failed and 8 passed (the 8 are controls such as "ordinary text is left alone"). The 13 end-to-end tests were run against the old product as a real subprocess (through a test-only `PRNW_TEST_SRC` override): 13 of 13 failed, and 13 of 13 pass on the new one. An earlier attempt to do this passed by mistake, because the override did not reach the subprocess. That attempt is discarded. One run of the old code took six minutes because of the quadratic redaction.

## Not fixed, or only partly

- M6 (part): the idempotency key does not include the prompt version. Fixing it changes the key list KyJahn approved, so I did not. Decision for KyJahn.
- M9: redaction is now linear, but `git` calls in the prelude (up to 60 s) and `docker` calls (15 to 30 s) still cannot be interrupted by a kill. The kill bound of 10 s holds only while none of them stalls.
- H6, third part (a container still being created when a kill lands): the code now removes the container in a loop until the client exits, but I have not reproduced that race against a live Docker daemon. The earlier five kill trials did not exercise it. INFERENCE.
- M11: a crashed run's kill message is still ALREADY_TERMINAL.
- L4: hashes of raw output can confirm a short secret offline. This is required by the spec and is a stated limit for `SAFETY.md`.
- The hash chain has no key. Anyone who rewrites a trace and recomputes every hash produces one that verifies. Only the R14 file hash pins a trace. This is now stated in `src/prnw/verify.py` and must be stated in `SAFETY.md`.

## Spec changes I made to fix findings, awaiting confirmation

The exact diff command now includes `--no-textconv --no-renames`; `INTERNAL_ERROR` is a new ABORTED reason; the verifier rule is stricter; section 5 gained hardening rules. They are recorded as call 8 in `docs/spec.md`. No oracle, threshold or outcome rule changed.

## Test state after the fixes (OBSERVED)

Colima profile `pnw`, Docker 29.5.2, Qwen3-4B-Q4_K_M, prompt `v2b`. 255 tests in the last full run: 253 passed, 2 failed (the R13 timing record and the R14 results file, which need real evidence that does not exist). The R03 all-five test was added afterward and passed in a separate run. No containers were left behind. No Trap Pack file was run or read.
