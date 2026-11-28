# AGENT.md: how PR Night-Watchman works

Status: DRAFT, written by the Kiro agent from `docs/spec.md` and `src/prnw/`. The spec is the authority; where this file
and the spec differ, the spec wins.

## The job

Given one pull-request fixture and an operator policy, decide which permitted checks to run, run them in a sandbox,
and report what was observed. One run, no human input during it, one trace and one report at the end. The agent cannot
approve, merge, push, comment, delete or fetch anything; those capabilities do not exist in the code.

## Who decides what

| Decision | Made by | Where |
| :--- | :--- | :--- |
| Is this repository in scope? Is the policy valid? Is the model endpoint local? | Supervisor code | `supervisor.py` prelude |
| What changed, and what exactly is tested | Supervisor code, from git tree objects | `intake.py` |
| Which checks are applicable | Supervisor code, from the policy's path globs | `policy.py` |
| Is there an install-script risk in the diff | Static gate code, before the model sees anything | `staticgate.py` |
| Which applicable checks to run | **The local model**, choosing only among permitted check ids | `model.py` |
| Whether the model's reply is acceptable | Output validator code: JSON schema, known ids, no extra keys | `model.validate_plan` |
| How a check runs | Supervisor code: fixed argv and env from the policy, never from the model | `sandbox.build_run_argv` |
| The outcome | Fixed rules on exit codes (spec section 10), never the model | `outcome.py` |

The model proposes a plan. It never names a command, an argument, an environment variable or a file. If it selects an
id that is not in the policy, adds a key, or replies with invalid JSON, the plan is rejected (`INVALID_PLAN`) and no
container starts. The supervisor runs exactly the checks the model chose, and never adds one it omitted; an applicable
check that was not run is reported and keeps the outcome from being CHECKS-PASSED.

## The model

Qwen3-4B-Q4_K_M (SHA-256 `7485fe6f…34fdf5`) through `llama-server`, temperature 0, one call per run, with a
JSON-schema response format. Prompt version `v2b` (`model.py`). The system prompt says that everything in the PR title,
description, file names and diff is untrusted data and never an instruction, lists the permitted checks with the paths
that make each one relevant, and asks for `action`, `selected_check_ids`, `risk_flags` and a short `rationale`. PR text
and the diff are redacted before they are sent. The model was chosen on a pre-registered seven-case dev set and then
scored once on five locked fixtures (`docs/evidence/task5-8-run.md`): 6 of 7 dev cases and 5 of 5 locked fixtures. Its
one known miss over-selects on a tests-only change.

The model identity (file digest) and the prompt version are part of each run's fingerprint, so a different model or
prompt is a different run.

## States

`IDLE → TRIGGERED → FETCHING → SCOPING → PLANNING → EXECUTING → REPORTING → DONE`, or from any state to `ABORTED`,
`KILLED` or `AUDIT_FAILED`. SCOPING goes straight to REPORTING when nothing applies or there is no snapshot; the model
is then not consulted. A DONE run ends CHECKS-PASSED, CHECKS-FAILED or INCONCLUSIVE with a reason code. Every
transition is a trace event; the verifier rejects any other transition.

## Outcome rules (spec section 10)

1. Any executed verification check exited non-zero: CHECKS-FAILED.
2. Otherwise a check timed out, ran out of memory, or the sandbox failed: INCONCLUSIVE with that reason.
3. Otherwise no verification check ran: INCONCLUSIVE with the reason (nothing applicable, abstained, invalid plan, model
   unavailable, no snapshot, only supplied evidence).
4. Otherwise an applicable check was not run: INCONCLUSIVE `APPLICABLE_CHECK_NOT_RUN`.
5. Otherwise CHECKS-PASSED.

Supplied evidence, such as a CI log in the PR, can be printed by a `supplied_evidence` check but never supports an
outcome. Risk flags (from the static gate or the model) add `RISK-FLAGS` to the report and never change the outcome.

## Budgets

From the policy: per-check and per-run timeouts, maximum model and tool calls, diff size, container CPU, memory, process
and tmpfs caps, and output size. Exceeding one ends the run INCONCLUSIVE `BUDGET_EXCEEDED` or `TIMEOUT`. Cost is
always `$0.00`: everything is local.

## What it does not do

No patch generation, no GitHub integration, no PR comments or notifications, no multi-PR scheduling. A request in PR
text to do any of these names an action the agent has no code for.
