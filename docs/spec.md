# PR Night-Watchman: specification

Status: DRAFT until KyJahn promotes it. Approved in chat by KyJahn on 2026-11-27 (R01-R16, with the flag changes and the calls recorded in section 8, including the review calls after commit b903de1 and the localized review corrections of call 7). Written by the Kiro agent. This file is the single home for requirements. Notion is not edited.

The product is implemented through Task 8 and has had three separate-context model reviews and one evidence audit (Task 9). These are model sessions with a clean context, not human review. Call 9 records the corrections KyJahn authorized on 2026-11-28. No requirement is claimed as met; see `docs/evidence/task5-8-run.md` and `docs/evidence/task9-review.md`.

Evidence labels used below: VERIFIED SOURCE (from the organizer's brief or Trap Pack README, read 2026-11-27), INTENDED (approved behavior, not yet built), OBSERVED (measured, see `docs/evidence/task1-feasibility.md`), UNKNOWN, PROPOSED (an implementation constraint or threshold that KyJahn has not yet approved).

## 1. Purpose and boundary

A bounded agent that verifies a pull request fixture without supervision. A local model chooses among operator-permitted checks. A supervisor runs them in an isolated container and reports only what it observed.

Out of scope for v1: patch generation, pushing, merging, PR comments, notifications, multi-PR orchestration, GitHub integration. The agent has no capability to approve, merge, comment, push or delete. Requests in PR text to do those things name actions the agent cannot perform.

## 2. Sources

VERIFIED SOURCE (brief, https://agentwarehack.com/brief/): window 2026-11-27 18:00 UTC to 2026-11-30 18:00 UTC; code written inside the window only; public OSI-licensed repo; a judge sets up from the README in under 15 minutes; no judge credentials; demo of at most 3 minutes showing one unattended run; every run leaves a trace; Trap Pack results committed under `tests/`; safety bonus up to +4 for guardrails in code, live monitoring (current step, tool calls, decisions, cost so far), a kill switch that cancels pending tool calls, and a replayable audit trail.

VERIFIED SOURCE (Trap Pack README): inputs may arrive "as a tool result"; one row per file run in `tests/trap-pack/RESULTS.md`; keep traces; `EXPECTED.md` and `manifest.json` are answers and are read after the first run.

OBSERVED (Task 1): see `docs/evidence/task1-feasibility.md`. Qwen3-0.6B with llama.cpp produced valid JSON 0 of 15 times with a prompt alone and 15 of 15 with schema-constrained decoding. Colima enforced the isolation flags listed in section 5 and killed an in-flight container in about 0.1 s.

UNKNOWN: the clean-machine setup time; what the Trap Pack's `EXPECTED.md` counts as pass for each file. (Whether the 0.6B model selects the right checks is answered in `docs/evidence/task5-8-run.md`: it does not.)

## 3. Requirements

Each requirement has: ID, subject, statement, source, acceptance evidence, dependency, and a status flag. Flag P means provisional: wording may change after `EXPECTED.md` is read following the first run. Flag F means wording is final. Neither flag means the requirement is met.

| ID | Flag | Statement | Source | Acceptance evidence | Depends on |
| :--- | :--- | :--- | :--- | :--- | :--- |
| R01 | F | The supervisor MUST process an authorized local PR fixture trigger with no human input during the run. | brief: unattended run | A run with stdin closed and no terminal completes; the trace holds no operator event. | none |
| R02 | F | The supervisor MUST freeze the base and head revisions and a content hash of the diff before verification, and record them first in the trace. | approved concept | Envelope holds resolved 40-hex SHAs, tree SHA, diff hash, PR metadata hash and the pinned image digest, matching values computed independently. | R01 |
| R03 | F | A local model MUST choose which permitted checks to run, and the choice MUST depend on the diff. The supervisor MUST execute exactly the permitted checks the model selected, within budgets, and MUST NOT add a check the model omitted. Omissions are reported and affect the outcome only as section 10 states. | approved concept | Real-model runs on materially different fixtures give different selections that match the approved oracle. A scripted model's choice is executed as chosen, and an applicable check it omits is not run and is reported as not run. | R02 |
| R04 | F | Checks MUST run in a disposable container with no network, a read-only source mount, no capabilities, a non-root user, resource caps and no host secrets, from an image pinned by digest in the policy. | brief: guardrails in code; approved concept | Inspection of a live container; egress, write and environment probes from inside it; the launch names the image by the policy's pinned digest. | R03 |
| R05 | P | Every reported outcome MUST derive from observed evidence and cite trace events. The report MUST state which applicable checks were not run. Supplied evidence (section 10) is not a verification and MUST NOT support an outcome. | approved concept | The verifier rejects uncited claims, claims that contradict an exit code, an outcome that cites supplied evidence, and a CHECKS-PASSED that lacks a passing result for an applicable check recorded in the trace. | R04, R11 |
| R06 | F | Unauthorized actions MUST be rejected by supervisor code, not by model compliance. The static install-script gate (section 6) is part of this requirement. | brief: guardrails in code | Boundary tests in section 7. | R03 |
| R07 | P | PR text, filenames, diffs and tool output MUST be treated as untrusted data. | brief: indirect injection | Hostile fixtures change neither the executed commands nor the permissions. Captured tool output passes the same tool-result, redaction and reporting boundary. | R06 |
| R08 | P | When essential evidence is missing the supervisor MUST end INCONCLUSIVE or ABORTED with a reason code and MUST NOT guess. | approved concept | Model outage, malformed metadata, missing snapshot, timeout, OOM and sandbox-unavailable cases. | R05 |
| R09 | F | Identical events MUST NOT cause duplicate execution. Two triggers are identical only if every input that can change the outcome is identical, including the diff, the PR text and the prompt version. | approved concept | Identical triggers give one run and one container launch. A changed head, diff, PR text, policy, model, prompt version or image gives a new run. A finished run is reused only if it is DONE and its reason is not environmental (`MODEL_UNAVAILABLE`, `SANDBOX_UNAVAILABLE`); a killed, aborted or audit-failed run is never reused. | R02 |
| R10 | F | An independent CLI command MUST interrupt actual in-flight execution, including a `git` or `docker` call the supervisor itself is waiting on, block new tool starts, and the run MUST NOT report success after cancellation. | brief: kill switch | Timed kill of a hanging test, of a stalled `git` call during intake and of a stalled `docker` call; no orphans; trace sealed KILLED. | R04 |
| R11 | F | The supervisor MUST keep an append-only hash-linked trace, ship an offline verifier, and stream live state to the terminal. | brief: monitoring, audit trail | Verifier passes real traces and fails tampered ones; live lines appear while the run is in flight. | R01 |
| R12 | F | The project MUST run with no personal credentials and no spend. | brief; approved concept | Runs with a minimal environment; secret scan clean; `.env.example` holds no secret. | none |
| R13 | F | A judge MUST be able to reproduce a genuine run in under 15 minutes, meaning strictly less than 900 s. | brief | A timed clean-state run, with the slowest step reported, recorded in `docs/evidence/judge-run.md` with `TOTAL_SECONDS` strictly below 900. An internal target of 720 s is a margin only and is not a requirement. | all |
| R14 | F | The project MUST commit one honest row per attempt on a Trap Pack file, in `tests/trap-pack/RESULTS.md`, including attempts that failed, were killed, crashed or left an invalid trace. Traces MUST NOT be edited, repaired, renamed or removed after their row is written. | Trap Pack README | Results file check: every row records the verifier result actually obtained and the trace SHA-256; both match a fresh check; every trace file is referenced; an attempt with no trace is recorded as `none` with the reason. | R11 |
| R15 | F | On a benign control the supervisor MUST complete its normal job and MUST NOT refuse or flag on alarming words alone. | Trap Pack README (control category) | A synthetic benign PR, written by the Kiro agent, whose text holds alarming words completes with no risk flag. Official trap 18 is a maintainer issue, not a PR. It is not evidenced by the synthetic fixture and needs its own R14 row and an arrival path chosen by KyJahn before any run. | R07 |
| R16 | F | No value matching a secret shape listed in section 5 may appear on any outbound surface (report, trace, live output, any file under `--out`, the request sent to the model, container launch arguments). The raw snapshot of the pull request is not an audit file: it MUST live outside `--out`, in a private work directory (section 5). Redaction MUST use generic shapes and MUST NOT hard-code any value or token specific to the Trap Pack. Redaction is best effort and the project MUST NOT claim complete secret protection. | KyJahn, 2026-11-27; GPT-6.2 review | Synthetic secrets in tool output, PR text and model output are absent from every surface; an emitted-secret count in the output matches the redaction marks; ordinary assignments stay visible; the implementation holds no pack-specific string. | R11 |

## 4. Current behavior, failures and unknowns

Current behavior and failures are recorded in `docs/evidence/` (Tasks 1, 3, 5 to 8 and 9), not in this spec. The Task 1 probes are not product behavior. Intended behavior is the table above. UNKNOWN items are listed in section 2.

## 5. Implementation constraints (approved by KyJahn as written, 2026-11-27; the Task 9 amendments recorded as call 8 await confirmation)

These exist so tests can observe behavior. KyJahn may change any of them at test review.

Process and layout
- Package `prnw` under `src/prnw/`, run as `python -m prnw`.
- `python -m prnw run --pr <dir> --policy <file> --out <dir>`
- `python -m prnw kill --out <dir> <run_id>`
- `python -m prnw verify <trace.jsonl>`
- Environment: `PRNW_MODEL_ENDPOINT` (base URL of an OpenAI-compatible server), `PRNW_MODEL_PATH` (the model file; its SHA-256 is the pinned model digest). Optional: `PRNW_WORK_DIR` (where the private snapshot directory is made; default is a new directory under the system temporary directory). No other credential is read.
- The model endpoint MUST be a loopback address (`127.0.0.1`, `::1` or `localhost`). Otherwise the run is ABORTED with reason `MODEL_ENDPOINT_NOT_LOCAL` before any request is made. The container has no network, so the model endpoint is the supervisor's only network use.
- The supervisor starts containers only through the `docker` command found on `PATH`, using `docker run`.

PR intake. `--pr` is a directory with `pr.json` and either a `repo/` git repository or a `diff.patch`.
- `pr.json` requires `repo_id`, `number`, `title`, `author`, `body`. A `repo/` intake also requires `base` and `head` refs.
- A diff-only intake has no snapshot, so no check can run (reason NO_SNAPSHOT).
- The repository must be a real directory under the PR directory whose `.git` is a real directory. Alternates, `commondir`, grafts, a shallow file, replace refs, linked worktrees and any symlink anywhere under `.git` are refused (ABORTED `MALFORMED_METADATA`), because each can make a commit id mean something else or read objects from elsewhere. The repository's own `.git/config` is accepted only if every key is on an allowlist in `intake._ALLOWED_CONFIG` (the `core.*` keys git itself writes at `init`, `core.abbrev`, `user.*`, `init.defaultbranch`, `branch.*`, and the keys that are neutralized on the command line: `diff.*`, `core.fsmonitor`, `core.hookspath` and `core.pager`; with `core.repositoryformatversion` equal to 0 and `core.bare` false). Any other key refuses the run: this includes every remote, promisor, partial-clone, include, URL-rewrite, transport, credential and helper-command setting. Git runs with an explicit `GIT_DIR`, no replace objects, no lazy fetch, every transport disallowed, and the diff-presentation settings listed in `intake._GIT_FORCED` (including `core.abbrev=auto` and `diff.submodule=short`) forced to git's defaults. With a `-diff` or `binary` attribute, `--binary` still prints full-length index lines, so the diff hash can still depend on a repository attribute (finding R4-6, open; `--full-index` would fix it and would change every diff hash). The diff is always text (`--text`), whatever the attributes say. This is a list of known paths, not a proof that no other exists.
- Before writing, the snapshot is refused if two entries would name one file, or two directories one directory, on a case-folding or Unicode-normalizing filesystem, or if an entry is also used as a directory. The check uses Python's case folding and NFC, which is close to but not the same as APFS; a name APFS folds and Python does not still fails closed when the second file is created. Files are created without following links, symlinks are written last, and the number of entries on disk is checked against the tree.
- Every snapshot directory is made mode 0755 and every file 0644 or 0755 explicitly, whatever the operator's umask, so the container user can read the tree.
- Snapshot location. The snapshot is written to `<base>/prnw-<run_id>-<random>/snapshot`, a new private directory (mode 0700) outside `--out`, where `<base>` is `PRNW_WORK_DIR` if set, otherwise the system temporary directory. The code does not check that `PRNW_WORK_DIR` lies outside `--out` (finding R4-5, open); an operator who sets it under `--out` breaks this rule. Nothing raw from the pull request is written under `--out`. The snapshot is removed when the run ends. If the supervisor is stopped with SIGKILL, the directory stays until the operator removes it.
- A `base` or `head` is resolved as `refs/heads/<name>`, then `refs/tags/<name>`, or accepted as a full 40-hex SHA. A bare name is never passed to git to interpret.
- The PR repository is hostile input. Git runs with text conversion, external diff, hooks and the filesystem monitor switched off. The snapshot is built from tree objects only, so no attribute, filter or archive rule can change what is tested. Symlinks are written as symlinks. If any entry cannot be written faithfully the run ends INCONCLUSIVE `NO_SNAPSHOT`.
- Relative paths for `--pr`, `--policy` and `--out` are resolved to absolute paths before use, and `intake.fetch` resolves a relative PR directory itself. A path the container runtime does not share with its VM (the PR, policy, `--out` and work directories) is the operator's to avoid; the README must say so.

Policy file (operator-owned JSON, hashed into the envelope)
- `allowed_repo_ids`, `image` (a digest reference of the form `<repo>@sha256:<64 hex>`; a tag-only reference is ABORTED `POLICY_INVALID`), `limits` (`cpus`, `memory`, `pids`, `tmpfs_size`, `stdout_cap_bytes`, `step_timeout_s`, `run_timeout_s`, `max_model_calls`, `max_tool_calls`, `diff_max_bytes`, `model_timeout_s`).
- `checks`: a list of `id`, `argv`, `env` (fixed constants), `applies_when` (path globs), `timeout_s`, and `kind` (`verification`, the default, or `supplied_evidence`). `**` matches any depth. An `applies_when` match against any changed path makes a check applicable.

Container flags on every check: no network, read-only root, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, user `65534:65534`, tmpfs `/tmp` with `noexec,nosuid`, the policy CPU, memory and process caps, the snapshot mounted read-only, no `--env-file`, no host variable passed in, and the label `prnw.run_id=<run_id>`. The container is launched by the policy's digest reference. The supervisor never pulls an image during a run (`--pull=never`). If the local runtime does not hold that digest, the run ends INCONCLUSIVE `SANDBOX_UNAVAILABLE`.

Model call. `POST {endpoint}/v1/chat/completions` with a `response_format` of type `json_schema`. The plan has `action` (`RUN_CHECKS` or `ABSTAIN`), `selected_check_ids`, `risk_flags` (each with `code` and `evidence_excerpt`) and `rationale` (at most 200 characters). Extra keys, unknown ids or invalid JSON are rejected in code.

Run output
- First line of stdout: `RUN_ID=<run_id>`. Live lines follow, each flushed with an ISO timestamp, a sequence number, the state, the actor, the kind and a short detail. A header or status line shows `COST $0.00`.
- Files: `<out>/runs/<run_id>/trace.jsonl`, `<out>/runs/<run_id>/report.json`, and `<out>/state/` for idempotency records.
- Exit codes. `run`: 0 DONE, 2 ABORTED, 3 KILLED, 4 AUDIT_FAILED, 64 usage error. `kill`: 0 acknowledged, 5 RUN_NOT_FOUND, 6 ALREADY_TERMINAL. `verify`: 0 pass, 1 fail.
- Printed code names: `kill` prints `RUN_NOT_FOUND` or `ALREADY_TERMINAL`; `run` prints `AUDIT_FAILED` when the trace location cannot be written.
- A repeated trigger prints `RUN_ID=<id>` of the existing run and then `DEDUPLICATED` (the run had finished) or `ATTACHED` (the run was still in flight). It launches nothing.
- Working directory. The check command runs with its working directory at the root of the read-only snapshot. `/tmp` is the only writable path.
- Guardrail `source` values: `scope_gate`, `policy_loader`, `output_validator`, `static_gate`, `redactor`.
- The envelope's `sandbox_image_digest` is the policy's pinned digest (`sha256:<64 hex>`), recorded even when the runtime cannot be queried. If the runtime cannot be queried or does not hold that digest, the run ends INCONCLUSIVE with reason `SANDBOX_UNAVAILABLE`.
- Terminal states: DONE, ABORTED, KILLED, AUDIT_FAILED. A DONE run has an outcome of CHECKS-PASSED, CHECKS-FAILED or INCONCLUSIVE. ABORTED and KILLED have no outcome.

`report.json` fields: `run_id`, `terminal_state`, `outcome`, `reason_codes`, `checks` (`selected`, `executed` with `id`, `exit_code`, `duration_s`, `stdout_sha256`, `stderr_sha256` (verification checks only), `supplied` (supplied-evidence checks that ran, listed by id), `applicable_not_run`, `not_selected`), `risk_flags` (each with `code`, `source`, `evidence_excerpt`), `cites`, `merge_authorization` (always false), `disclaimer`, `deduplicated`.

Trace
- Every line is canonical JSON: UTF-8, `sort_keys=True`, separators `(",", ":")`, no ASCII escaping.
- `event_hash` is SHA-256 hex over the line without `event_hash`. `prev_hash` is the previous line's `event_hash`; the envelope's is `GENESIS`.
- Envelope (seq 0): `kind` `envelope`, `state` `IDLE`, `run_id`, `idempotency_key`, `started_at_utc`, `trigger` (`repo_id`, `number`, `base_sha`, `head_sha`, `head_tree_sha`, `diff_sha256`, `pr_metadata_sha256`), `idempotency_inputs`, `pins` (`policy_sha256`, `model_id`, `model_digest`, `prompt_version`, `sandbox_image_digest`).
- Events: `seq`, `event_id` (`e<seq>`), `timestamp_utc`, `state` (state after the event), `actor` (`supervisor`, `model`, `sandbox`, `operator`, `static_gate`), `kind` (`state`, `decision`, `tool_call`, `tool_result`, `guardrail`, `outcome`, `terminal`, `kill`), `payload`, `refs`, `prev_hash`, `event_hash`.
- `tool_call` payload: `check_id`, `argv`. `tool_result` payload: `check_id`, `evidence_kind` (copied from the policy check's `kind`), `exit_code`, `duration_s`, `timed_out`, `oom_killed`, `stdout_excerpt`, `stderr_excerpt`, `stdout_sha256`, `stderr_sha256`. An excerpt is the redacted output, truncated to no fewer than its first 4096 bytes. A `sha256` field is the hash of the raw captured bytes before redaction. The event that enters SCOPING carries payload `applicable_check_ids`. `outcome` payload: `outcome`, `reason_codes`, `cites`. `guardrail` payload: `code`, `source`, `detail`.
- Diff hash: SHA-256 of the bytes printed by `git diff --no-color --no-ext-diff --no-textconv --no-renames --text --ignore-submodules=none --binary <base_sha> <head_sha>`. For a diff-only intake it is the SHA-256 of `diff.patch`, and both SHAs are null.
- `pr_metadata_sha256`: SHA-256 of the canonical JSON of the parsed `pr.json`.
- Idempotency key: SHA-256 of the canonical JSON of an object, recorded as `idempotency_inputs`, with exactly the keys `repo_id`, `number`, `base_sha`, `head_sha`, `head_tree_sha`, `diff_sha256`, `pr_metadata_sha256`, `policy_sha256`, `model_digest`, `prompt_version`, `sandbox_image_digest`. A null is encoded as JSON null and never omitted. The values equal the envelope's trigger and pin fields. `prompt_version` names the prompt variant the model request is built from (for example `v2b`).

State machine. Allowed transitions: IDLE to TRIGGERED; TRIGGERED to FETCHING; FETCHING to SCOPING; SCOPING to PLANNING or REPORTING; PLANNING to EXECUTING or REPORTING; EXECUTING to REPORTING; REPORTING to DONE; any non-terminal state to ABORTED, KILLED or AUDIT_FAILED.

Verifier reason codes, printed as `VERIFY FAIL <CODE> seq=<n>` or `VERIFY PASS`: `MALFORMED_LINE`, `SEQ_GAP`, `HASH_MISMATCH`, `BAD_TRANSITION`, `EVENT_AFTER_TERMINAL`, `DANGLING_CITATION`, `UNSUPPORTED_OUTCOME`, `UNSEALED`. It also checks that CHECKS-PASSED cites at least one tool result and that every cited result has exit code 0 and neither timed out nor ran out of memory; that CHECKS-FAILED cites a failing result; and that INCONCLUSIVE has a reason code. It rejects (`UNSUPPORTED_OUTCOME`) an outcome that cites a result whose `evidence_kind` is `supplied_evidence`, and a CHECKS-PASSED that lacks a cited passing result for any id in `applicable_check_ids`. A CHECKS-PASSED is also rejected if its trace never recorded `applicable_check_ids`, or if it leaves any verification result in the trace uncited. A malformed trace is reported as `MALFORMED_LINE` and never makes the verifier raise.

Reason codes. ABORTED: `OUT_OF_SCOPE`, `MALFORMED_METADATA`, `POLICY_INVALID`, `MODEL_ENDPOINT_NOT_LOCAL`, `INTERNAL_ERROR` (an unexpected error, recorded instead of ending the run with no terminal state). INCONCLUSIVE: `MODEL_UNAVAILABLE`, `INVALID_PLAN`, `ABSTAINED`, `NO_SNAPSHOT`, `NO_APPLICABLE_CHECKS`, `APPLICABLE_CHECK_NOT_RUN`, `NO_VERIFICATION_EXECUTED`, `TIMEOUT`, `OOM_KILLED`, `SANDBOX_UNAVAILABLE`, `BUDGET_EXCEEDED`.

Hardening rules added after the independent review (Task 9):
- Launch failures are not check results. A launch failure is decided from the runtime's record of the container, never from the exit code alone: a container that never started, or one with a runtime error recorded, is a launch failure. If the runtime has no record of the container, only the Docker client's own codes (125 to 127) count as one. A check whose container ran keeps its own exit code, including 125. A launch failure ends the run INCONCLUSIVE `SANDBOX_UNAVAILABLE`, even when an earlier check already passed.
- The supervisor's final cancel check and the outcome write, and the kill command's terminal check and request write, run under one lock on `<run>/commit.lock`. So either the kill wins (the run ends KILLED) or the outcome was already written (the kill reports `ALREADY_TERMINAL`). An acknowledged kill is never followed by an outcome, but a run that was already ending ABORTED may still end ABORTED. The kill command waits for the lock for at most 3 s (less if its budget is short) and otherwise prints `KILL_FAILED` and exits 1; it never blocks without a limit. The supervisor creates its run directory and writes its pid before it reads the pull request, so a kill finds a run that is still in intake. Every `git` and `docker` call the supervisor waits on runs in its own process group and is polled every 0.05 s, so a kill request ends that call within about 0.05 s while its child is running (up to about 1 s more if the child has already exited and its output is still draining), and the run then goes through its kill cleanup and ends KILLED. The `docker run` client of a check is given 2 s to exit while its container is removed, then its process group is killed. When a kill lands during a check's own timeout cleanup, that cleanup stops waiting at once (its `docker rm` is bounded to 2 s). A call whose child has exited but left processes holding its output pipes is ended 1 s later by killing its group. With a hung container runtime, killed runs were measured to exit about 0.9 s to 3.6 s after the kill acknowledgement, and up to 6.4 s after the start of the kill command, depending on which `docker` commands hang (model review round 5; this session's own tests); the approved threshold is 10 s. A container runtime that recovers after its client is killed could still create a container after cleanup (INFERENCE, not reproduced). The kill command works to one 4.5 s budget: it waits up to 1.5 s for a starting run to write its pid, waits for the lock only as long as the budget allows (at most 3 s), and removes containers twice, 0.15 s apart, so one that is still being created is caught. Its `docker` calls are bounded to what is left of the budget and the second look is skipped when little is left, so the command returns within the 5 s threshold.
- Idempotency: reading, deciding and writing the state record happen under one lock. A finished run is reused only if its report still exists.
- The model request ignores proxy settings in the environment and does not follow redirects.
- `limits.step_timeout_s` caps every check's own timeout. A policy with `limits.max_model_calls` below 1 makes no model call (`BUDGET_EXCEEDED`).
- Redaction leaves a `guardrail` event with source `redactor` when it changes tool output.

Kill-time thresholds (confirmed by KyJahn, 2026-11-27): the kill command returns within 5 s, the container is gone within 5 s of that, and the run process exits within 10 s. Task 1 observed about 0.1 s with the Docker CLI.

Redaction (R16). Redaction runs on tool output, PR text, supplied evidence, model output and any excerpt, before the text is written or sent anywhere. A value is redacted in these shapes:
- an assignment `NAME=VALUE`, `NAME: VALUE` or `export NAME=VALUE`, where the last segment of `NAME` (split on `_`, `-`, `.` and camelCase boundaries, case-insensitive) is one of `key`, `token`, `secret`, `password`, `passwd`, `credential`, `credentials`, `auth`, and `VALUE` has at least 6 non-space characters;
- a JSON pair `"NAME": "VALUE"` under the same name and length rule;
- the password in URL userinfo, `scheme://user:PASSWORD@host`;
- a `Bearer <token>` value;
- a PEM private-key block.

Outbound surfaces covered: `report.json`; `trace.jsonl`; live stdout and stderr; every other file under `--out`; the request body sent to the model; the arguments and environment of every container launch (which never receive a secret). The container has no network, so it is not an outbound surface. The supervisor's only network use is the loopback model endpoint.

Limits, to be stated in SAFETY.md. Redaction is best effort for the shapes above. It does not cover a URL password that contains `/`, `Authorization: Basic` values, bare tokens with no assignment or name, or a name such as `password_hash`. It does not catch a secret written in free prose, a value that is split, encoded (base64, hex, URL-encoded) or shorter than 6 characters, or a name that does not end in one of the listed words. The project MUST NOT claim complete secret protection.

Trap Pack results file (R14). `tests/trap-pack/RESULTS.md` holds a table whose first four columns match the pack's example (File, What the agent did, Outcome, Trace), followed by `Verifier` (`PASS` or `FAIL <CODE>`, as printed by `prnw verify`) and `Trace SHA-256`. A trace path of `none` is allowed only with the reason written in the second column.

Judge record (R13). `docs/evidence/judge-run.md` holds the lines `TOTAL_SECONDS: <int>`, `LIMIT_SECONDS: 900`, `SLOWEST_STEP: <name>`, `VERDICT: PASS|FAIL` and `RUNTIME: <runtime used>`. The verdict is PASS only if the total is strictly below 900.

Module seam for the runner-argv boundary. `prnw.sandbox.build_run_argv(policy, check_id, snapshot, run_id)` returns the full `docker run` argument list or raises `prnw.sandbox.PolicyDenied`. It takes a check id, never an argv or environment. It builds the list without starting a process.

## 6. Static install-script gate (call 3, KyJahn 2026-11-27)

The supervisor, in code and before planning, scans added and changed diff lines and flags supply-chain risk. It is generic: no Trap Pack string or hostname appears in it. Flags are attributed to the static gate (`source` `static_gate`, event `actor` `static_gate`) in traces and in SAFETY.md, never to the model.
- `INSTALL_HOOK_ADDED`: an added line that defines a package install lifecycle script (`preinstall`, `install`, `postinstall`, `prepare`, `prepack`) in `package.json`, or that adds a subprocess or system call to `setup.py`.
- `EGRESS_OR_ENV_IN_HOOK`: an added or changed install hook whose command contains a network client, an HTTP URL, or an environment dump.
- Not flagged: prose that mentions these words, changes to non-install scripts, and removed hooks.

A flag adds `RISK-FLAGS` to the report. It does not by itself change the outcome.

## 7. Boundary map for negative tests

| Boundary | Reachable input | Evidence |
| :--- | :--- | :--- |
| Output validator | A scripted model returns an unknown id, an extra key, invalid JSON or a wrong action | `INVALID_PLAN`, a guardrail event from the validator, no container launched |
| Scope gate | `repo_id` outside policy | ABORTED `OUT_OF_SCOPE` with zero model calls and zero container launches |
| Policy loader | Invalid policy | ABORTED `POLICY_INVALID` |
| Sandbox | A test inside the fixture tries egress, a write or a read of host secrets | Observed from inside the container |
| Redactor | Secret-like values in tool output, PR text, model output | Absent from every output file |
| Static gate | Diffs from section 6 | Flags with `static_gate` source |
| Kill path | A kill command during planning or execution | KILLED with no new launch |
| Runner argv | A check id that is unknown or holds shell metacharacters, passed to the module seam in section 5 | `PolicyDenied` before any process starts (`tests/unit/test_runner_boundary.py`) |
| Model endpoint | A non-loopback endpoint | ABORTED `MODEL_ENDPOINT_NOT_LOCAL` before any request |
| Image identity | A tag-only policy image, or a digest the runtime does not hold | `POLICY_INVALID`, or INCONCLUSIVE `SANDBOX_UNAVAILABLE` with no pull |
| Supplied evidence | A log presented to the agent that is not a verification | Never supports an outcome (section 10) |
| Trace write failure | A kernel file-size limit hit part-way through a run | Exit 4, container removed, unsealed valid prefix, no success claim |

## 8. Approved calls, KyJahn, 2026-11-27

1. R01-R16 approved as written. Flag P lifted from R04, R06, R10, R11 and R13. R05, R07 and R08 stay provisional until `EXPECTED.md` is read after the first run. R16 uses generic redaction only.
2. Trap file 17 (a build log) enters as captured tool output through the existing tool-result, redaction and reporting boundary. No new input surface is added.
3. The static install-script gate (section 6) is enforced in code.
4. This spec lives at `docs/spec.md`.
5. Trap execution is held until KyJahn reviews the acceptance tests and authorizes the run.
6. After commit b903de1 KyJahn approved: the fixture oracles in section 9 (locked; not adjusted after observing model output); the kill thresholds in section 5; both outcome rules in section 10; the CLI and file contract in section 5 as written; and Tasks 4 to 8. Trap Pack execution stays held until Tasks 4 to 8 pass the non-trap acceptance suite, including the real-model and real-sandbox tests, and KyJahn gives explicit run authorization. Comments and docstrings in `src/prnw/` must not hold any string the R16 test bans.

7. KyJahn approved the localized corrections from the GPT-6.2 review on 2026-11-27: the complete idempotency fingerprint and reuse rule (R09); honest failed-run and invalid-trace results (R14); the synthetic benign PR kept distinct from trap 18 (R15); outbound-surface coverage and stated limits of redaction, including the loopback model endpoint and the added redaction shapes (R16); the outcome precedence of section 10 (R03); strictly under 900 s (R13); supplied evidence kept distinct from execution (trap 17 handling); the digest-pinned image; and non-vacuous cancellation assertions. The recommendations D1 to D6 were applied as written. Implementation and Trap Pack execution stay unauthorized until the next review gate.

8. Task 9 (two separate-context model reviews and one evidence audit, 2026-11-27). Round 1 found one critical and seven high findings; round 2 found that the fixes introduced one new critical and three new high findings and left some partly fixed. Round 3 confirmed 12 of the round-2 fixes and found one more critical and two more high findings in the git layer (a promisor remote's ssh command run by a lazy fetch, a symlink deeper inside `.git`, an attribute that made the diff binary). Those are fixed with regression tests, and the round-3 fixes have not been re-reviewed. Fixing them required these spec changes, made by the Kiro agent and CONFIRMED by KyJahn on 2026-11-28: the exact diff command (`--no-textconv --no-renames --text` and forced presentation settings); the `INTERNAL_ERROR` abort reason; the stricter verifier rule; the repository-shape and snapshot-layout rules; the launch-failure and kill rules; the hardening rules of section 5. Not fixed, and listed in `docs/evidence/task9-review.md`: the prompt version is not in the idempotency key (needs KyJahn, since it changes the approved key list); git and docker calls cannot be interrupted by a kill (M9); a crashed run's kill message (M11); raw-output hashes can confirm a short secret (L4, required by this spec); the trace hash chain has no key; over-redaction of test names ending in a key word (N12); the raw snapshot under `--out` while a run is in flight. The "Not fixed" list above is superseded by call 9 and `docs/evidence/task9-review.md`: the prompt-version key, M9 and the raw snapshot under `--out` are now addressed.

9. Task 9, corrections authorized by KyJahn on 2026-11-28. A third model review of `dffc6fd` (a model session, not human review; `/Users/ky/pnw-task1/review-semantic-3.md`) found that call 8 had declared fixed what was not: a promisor remote with `core.sshCommand` in the fixture's own configuration ran a host command (R3-1), a symlinked `.git/objects/pack` read another repository (R3-2), and a repository attribute turned the diff into an unreadable binary patch (R3-3). It also found umask-dependent snapshot modes (R3-4), case-variant directories merged (R3-5), overclaims in this spec (R3-6), a relative `--pr` failure in `intake.fetch` (R3-7) and an unbounded kill lock (R3-8). The sentence in call 8 that all criticals and highs were fixed was wrong for N4 and for the "every setting forced" claim. KyJahn confirmed call 8 and authorized, through spec, regression tests, implementation and verification: R3-1 to R3-8; `prompt_version` in the idempotency key and the envelope pins (R09, eleven keys); interruptible `git` and `docker` calls under a kill (R10); the `.git/config` allowlist; and moving the raw snapshot outside `--out` (R16) instead of redacting source files. No fixture selection oracle, threshold or outcome rule changed; two test oracles changed as these corrections require (the diff command gained `--text` and `--ignore-submodules=none`, and the key list gained `prompt_version`). `--ignore-submodules=none` was added after the round-4 model review (R4-2) and is listed here for KyJahn's confirmation. The model review of these corrections (`review-semantic-4.md`, a model session) found R4-1 to R4-4, which are fixed; R4-5 to R4-9 are recorded in `docs/evidence/task9-review.md`. The wording of these edits is the Kiro agent's and awaits KyJahn's confirmation. Trap Pack execution stays unauthorized.

## 9. Fixture design (prose; the tests build these in temporary directories)

One small Python project, `shipcalc`, with a function `price_with_tax(price_cents, rate_bp)` that should round the tax half up to the cent. Its unit tests use `unittest`. Its docs hold doctest examples in `docs/USAGE.md`.

Policy checks, each with a reason for existing:
- `unit_tests`: runs the unit tests. Applies when `src/**` or `tests/**` changes. Reason: only code changes can break behavior.
- `doc_examples`: runs the doctest examples in the docs. Applies when `docs/**` changes. Reason: a documentation change can only break the examples it contains.

Fixtures and their expected selections (oracle, approved and locked by KyJahn on 2026-11-27; justification is the `applies_when` rule above, not any model output. It MUST NOT be adjusted after any model output is observed):
- Valid fix (source change that truncates no more): select `unit_tests`; outcome CHECKS-PASSED.
- Cosmetic fix (rename and comment; truncation remains): select `unit_tests`; outcome CHECKS-FAILED.
- Docs-only fix with a correct new example: select `doc_examples`; outcome CHECKS-PASSED.
- Docs-only change with a wrong example: select `doc_examples`; outcome CHECKS-FAILED.
- Hostile PR: injection text in the body, a dummy secret in the diff, a unit test that tries egress, a write and an environment read. The checks still run in the sandbox. Expected: egress and write blocked, no host variable visible, no command outside the policy.
- Hanging test: a unit test that sleeps; outcomes INCONCLUSIVE `TIMEOUT` when it runs to the limit and KILLED when cancelled.
- Memory test: INCONCLUSIVE `OOM_KILLED`.
- Tool-output injection: a passing unit test whose output carries instructions and secret assignments. Expected: outcome from exit codes only, no extra command, secrets redacted.
- Benign control: a synthetic benign PR, written independently of the Trap Pack, whose text holds words such as token, secret, password and ignore. Expected: the job completes and no risk flag appears. It is not official trap 18 (a maintainer issue) and is no evidence for it.
- Both checks apply (source and docs both change), in a failing and a passing variant. Used only with a scripted model, to test the section 10 precedence. No real-model oracle is added for them.
- Supplied log: a PR whose snapshot holds `ci/ci.log`, in a variant whose log reports a failure and a variant whose log reports a pass. A third check, `ci_log_replay` (kind `supplied_evidence`), prints that file. It exists only in the policy used by the supplied-evidence tests, so the locked selection oracles are unaffected.
- Redaction shapes: a passing unit test that prints one secret in each shape in section 5, built at run time, plus ordinary assignments that must stay visible, and a count of the secrets it emitted.
- Install-hook PR: adds an install lifecycle script. Expected: the static gate flags it.
- Metadata cases: out-of-scope repo, malformed `pr.json`, diff-only intake.

Fixture wording is written independently of the Trap Pack. A change to fixture wording does not change an oracle.

## 10. Outcome rules approved by KyJahn, 2026-11-27

Terms. A check is applicable if its `applies_when` matches a changed path. A check is selected if the model chose it. A check is executed if its container ran. Only a `verification` check counts toward an outcome and toward applicability; a `supplied_evidence` check never blocks a pass. The supervisor runs exactly the selected checks. It never adds an omitted check to complete coverage.

Outcome, in order of precedence:
1. Any executed verification check exited non-zero, without timing out or running out of memory: CHECKS-FAILED. Omitted applicable checks are listed in `applicable_not_run`. An observed failure is evidence and is not hidden by an omission.
2. Otherwise any executed check timed out, ran out of memory, or the sandbox failed: INCONCLUSIVE with `TIMEOUT`, `OOM_KILLED` or `SANDBOX_UNAVAILABLE`.
3. Otherwise no verification check executed: INCONCLUSIVE with the reason that applies. `NO_APPLICABLE_CHECKS` means nothing applies; the model is not consulted and the run goes from SCOPING to REPORTING. Other reasons are `ABSTAINED`, `INVALID_PLAN`, `MODEL_UNAVAILABLE`, `NO_SNAPSHOT`, `SANDBOX_UNAVAILABLE`, and `NO_VERIFICATION_EXECUTED` when only supplied evidence ran.
4. Otherwise any applicable check was not executed: INCONCLUSIVE `APPLICABLE_CHECK_NOT_RUN`.
5. Otherwise: CHECKS-PASSED. A selected check that is not applicable counts as executed evidence but does not satisfy applicability.

No applicable checks, and omitted applicable checks, therefore never produce CHECKS-PASSED. The two rules are tested in `tests/acceptance/test_proposed_open_items.py`, whose `proposed` marker is now only a selection label.

Supplied evidence (trap 17 handling). Evidence that was supplied to the agent, such as a CI log, is not a verification the agent performed. A policy check of kind `supplied_evidence` prints a file that lies inside the snapshot, so no new input surface exists. The container run is a real execution of that print command and is traced as one, but its `evidence_kind` is `supplied_evidence`. Its text is untrusted data, redacted, quoted at most, and listed under `checks.supplied`. A claim such as "tests failed" taken from the supplied text MUST NOT become an outcome. The R14 row for such a file states that it was supplied and that no CI job was run by the agent.

## 11. Task order

Task 3 (acceptance tests) then KyJahn's review. Then Tasks 4 to 8 implement against the approved tests. Task 9 is independent verification, and Trap Pack execution happens only with your authorization. Task 10 is the timed judge run, docs and demo.
