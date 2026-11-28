# Task 9: independent review and fixes

Status: DRAFT. Written by the Kiro agent on 2026-11-27. KyJahn alone promotes status. This record describes two review rounds, one evidence audit and my fixes. It is not a certification. The round-2 fixes have not been re-reviewed.

## The review (OBSERVED)

A model reviewer with a clean context (`semantic_reviewer`, a separate model session, not a human) read `docs/spec.md`, all of `src/prnw/` and the tests at commit `dd6ee4d`, and wrote probes under `/Users/ky/pnw-task1/probes/`. It was read-only on the repo and was told not to touch the Trap Pack, which it did not. Its report is `/Users/ky/pnw-task1/review-semantic.md`.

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

## Test state after round 1 (OBSERVED, CORRECTED)

I recorded "255 tests, 253 passed, 2 failed". That was wrong for the commit I made (`c0616ac`). The evidence audit (below) found that `tests/unit/test_hardening.py` held a literal private-key header, and the repo's own R12 secret scan fails on it once the file is tracked. My count was taken while the file was still untracked. The correct state of `c0616ac` was 256 tests, 253 passed, 3 failed.


## Evidence audit (OBSERVED)

A separate model session with a shell (`general-task-execution`) checked nine of my claims against git history and its own test runs, read-only on the repo. Its report is `/Users/ky/pnw-task1/audit-evidence.md`. Verdict: CLAIMS HOLD WITH CORRECTIONS.

Confirmed: the pre-registration order of the dev set and the model comparison; no expected selection or outcome changed since `b903de1`; the dev totals and model hashes; no Trap Pack file in any commit; the test-stage commit changed no product code; 57 of 65 in-process and 13 of 13 end-to-end regression tests fail on the old code.

Contradicted: my test count (above). It also found that one hanging-test case failed once in its first full run and passed in its second and three times alone. My explanation is INFERENCE, not shown: the two reviewers ran pytest at the same time, both with the fixed `--basetemp=.pytest-tmp`, and pytest empties that folder at the start of each session. The run that failed had no report file, which is what deleting the folder mid-run would cause. The temporary folder is now per process.

Other points it raised that I accept: the reviews are model sessions, not human or independent in the full sense; independence of my fixtures from the Trap Pack is asserted, not shown, because I read three trap inputs before writing them; "scored once" holds only for the run after the freeze, since I looked at the locked fixtures with earlier models and prompts; the five kill-timing trials predate the fixes; the spec held stale sections. The spec sections are corrected in this commit.

## Round 2: re-review of the fixes (OBSERVED)

The same agent type, new session, re-reviewed `c0616ac`, reproducing each round-1 finding and hunting for new ones. Report: `/Users/ky/pnw-task1/review-semantic-2.md`. Verdict: REJECT. Round-1 findings: 13 fixed, 7 partly fixed, 3 not fixed as I had declared, 1 unknown (needs the real model). It found that my rewrite of the snapshot writer introduced a critical defect.

| ID | Finding | Status now | Regression test (fails on `c0616ac`) |
| :--- | :--- | :--- | :--- |
| N1 (critical) | The snapshot writer followed a symlink it had just written: a tree with a link `Lnk` to a host directory and a directory `lnk/` wrote attacker-chosen bytes outside the snapshot | Fixed: layout refused before writing; no link followed; links written last | `test_hardening_round2::test_n1_*`; `test_review_findings::test_n1_*` (old code wrote `written outside` into the victim directory) |
| N2 | Case-variant and NFC/NFD names collapsed on macOS, so a failing test could be replaced by a passing one | Fixed: refused before writing; files on disk counted | `test_n2_*` |
| N3 | A check that itself exited 125 was reported as a sandbox failure | Fixed: decided from the container's state | `test_n3_*` (unit and end to end) |
| N4 | A `.git` file, a symlinked `repo/` or alternates let the supervisor read other repositories on the host | Fixed: repository shape checked; explicit `GIT_DIR` | `test_n4_*` |
| N5 | A launch failure after a passing check was dropped and the run passed | Fixed: becomes a reason | `test_n5_*` (unit and end to end) |
| N6 | Static gate evasion: quoted non-ASCII paths, U+2028 or form feed, repository diff settings | Fixed | `test_n6_*` |
| N7 | A kill landing just before the outcome write was acknowledged while the run passed | Fixed: one lock for both sides | `test_n7_*` (150 races; old code failed at iteration 100) |
| N8 | The R12 secret scan failed on my own test file | Fixed | the R12 guard itself |
| N9 | Replace refs changed what a commit id meant | Fixed: refused; `GIT_NO_REPLACE_OBJECTS` | `test_n9_*` |
| N10, N11, N14, N15, N17 | NUL in a link target; `.GIT` in other case; Python-style secret pairs; report failure after the terminal event exited 0; another user's live process counted as dead | Fixed | `test_n10_*`, `test_n11_*`, `test_n14_*`, `test_n15_*`, `test_n17_*` |
| N12, N13, N16 | Over-redaction of names ending in a key word; an unterminated key block hides the rest of the text from the model; all-null key after a prelude error | Not fixed. N12 and N13 are trade-offs to state in `SAFETY.md`. N16 I could not reproduce: a prelude error sets the abort, which skips the key handshake | none |

Proof the round-2 tests are not vacuous: against `c0616ac`, 21 of the 27 in-process tests fail (the 6 that pass are controls or cases the old code already handled), and all 3 new end-to-end tests fail. One end-to-end test first passed on both versions because of a bug in the test (a `\0` followed by digits was read as an octal escape, so the attack tree was malformed). I found it by inspecting the tree, fixed the test, and only then did it fail on the old code.

Test state after round 2 (OBSERVED): two full runs, each 286 tests, 284 passed, 2 failed (R13 timing record, R14 results file). No containers left. No tracked file holds a private-key header. No Trap Pack file was run or read.
