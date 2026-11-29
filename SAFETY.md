# SAFETY.md

Status: DRAFT, written by the Kiro agent from `docs/spec.md`, `src/prnw/` and `docs/evidence/`. Nothing here is a
certification. The code has had six review rounds and one evidence audit by separate model sessions with a clean
context. None of them is human review (`docs/evidence/task9-review.md`).

## Guardrails in code

Each is enforced by supervisor code, not by asking the model to behave.

| Guardrail | What it does | Code |
| :--- | :--- | :--- |
| Scope gate | A repository id outside the policy ends the run ABORTED `OUT_OF_SCOPE` before any model call or container | `supervisor.py` |
| Loopback-only model | A non-loopback endpoint ends the run ABORTED `MODEL_ENDPOINT_NOT_LOCAL` before any request. Proxies and redirects are ignored | `model.py` |
| Output validator | The model's reply must match a JSON schema with known check ids and no extra keys, or it is `INVALID_PLAN` and nothing runs | `model.validate_plan` |
| Fixed commands | A container command is built only from the policy's argv and env for a check id. The model never supplies a command, argument or variable | `sandbox.build_run_argv` |
| Sandbox | Every check: `--network=none`, read-only root and read-only source mount, `--cap-drop=ALL`, `no-new-privileges`, user 65534, `noexec` tmpfs, CPU, memory and process caps, no host environment, image by pinned digest, `--pull=never` | `sandbox.py` |
| Hostile repository | Git runs with no hooks, text conversion, external diff, filesystem monitor, lazy fetch or transport. The repository's own config must pass an allowlist. Alternates, grafts, replace refs, worktrees and any symlink under `.git` are refused. The snapshot is built from tree objects only and refused if names would collide on a case-folding or Unicode-normalizing filesystem | `intake.py` |
| Static install-script gate | Added `preinstall`, `install`, `postinstall`, `prepare` or `prepack` hooks, or `setup.py` subprocess calls, are flagged, plus network or environment dumps inside them. Generic patterns, no Trap Pack strings | `staticgate.py` |
| Redaction | Secret-shaped values are removed from tool output, PR text, model output and every excerpt before anything is written or sent | `redact.py` |
| Supplied evidence | A log handed to the agent can be printed but never decides an outcome | `outcome.py`, `verify.py` |
| No authority | There is no code to approve, merge, push, comment, delete or fetch | whole package |

## Live monitoring

`python -m prnw run` prints `RUN_ID=<id>`, a header with `COST $0.00`, then one flushed line per trace event:
timestamp, sequence number, current state, actor (`supervisor`, `model`, `sandbox`, `static_gate`, `operator`), event
kind (`state`, `decision`, `tool_call`, `tool_result`, `guardrail`, `outcome`, `terminal`, `kill`) and a short detail
such as the selected checks or an exit code. Cost stays `$0.00` because the model, the sandbox and the checks are all
local.

## Kill switch

`python -m prnw kill --out <out> <run_id>`, from any terminal. Under one lock with the outcome write, either the kill
wins (the run ends KILLED) or the outcome was already written (`ALREADY_TERMINAL`). An acknowledged kill is never
followed by an outcome. A kill stops new tool starts, removes the run's containers, and interrupts any `git` or `docker`
call the supervisor is waiting on. Approved thresholds: the command returns within 5 s, the container is gone within
5 s of that, and the run exits within 10 s. Measured with a hung container runtime: the kill command at most 4.07 s
over 9 trials, the run exits about 0.9 to 3.6 s after the acknowledgement (review rounds 5 and 6; tests
`test_hardening_round4.py`). In the demo the killed run exits in under a second.

## Audit trail

`<out>/runs/<run_id>/trace.jsonl` is append-only canonical JSON. Each line carries `prev_hash` and `event_hash`
(SHA-256), starting from `GENESIS`. The first line pins the trigger (base and head SHAs, tree SHA, diff hash, PR
metadata hash), the policy hash, the model digest, the prompt version and the image digest. `python -m prnw verify`
checks the hash chain, sequence, state transitions, that every outcome cites real tool results with consistent exit
codes, and that supplied evidence never supports an outcome. It needs no network and no key.

## Known limits

Stated so that nobody relies on more than the code does.

- **The hash chain has no key.** Anyone who rewrites a trace and recomputes every hash produces one that verifies. Only
  an externally recorded file hash (as in `tests/trap-pack/RESULTS.md`) pins a trace.
- **Raw-output hashes** in the trace are of the bytes before redaction, so they can confirm a guessed short secret
  offline (required by the spec, finding L4).
- **Redaction is best effort.** It covers `NAME=VALUE`, `NAME: VALUE`, `export NAME=VALUE` and JSON pairs whose name
  ends in key, token, secret, password, passwd, credential, credentials or auth, with a value of 6 or more characters;
  URL userinfo passwords; `Bearer` tokens; PEM private-key blocks. It misses URL passwords containing `/`,
  `Authorization: Basic`, bare tokens with no name, names like `password_hash`, secrets in prose, and split, encoded or
  shorter values. It over-redacts names that merely end in a key word (N12). An unterminated private-key header hides
  the rest of the text from the model (N13). The project does not claim complete secret protection.
- **The work directory is not checked against `--out`.** Setting `PRNW_WORK_DIR` under `--out` would put the raw
  snapshot back under the audit output (R4-5).
- **SIGKILL of the supervisor** leaves its run directory, its work directory and possibly a running container (R4-7).
  The kill command, a signal or a timeout cleans up; SIGKILL cannot.
- **Process identity needs `flock`.** The kill command and the de-duplication check identify a live supervisor only by
  the exclusive lock it holds on `supervisor.pid` for its whole life. On a filesystem that does not enforce `flock`
  (some NFS or FUSE mounts), a live supervisor could read as gone, and leftover cleanup could then remove that run's
  labelled container and work directory (R8-2, accepted by KyJahn on 2026-11-29; tested only on APFS). Keep `--out`
  and the work directory on a local filesystem.
- **A container runtime that recovers after its client was killed** could still create a container after cleanup
  (R5-7, inference, not reproduced).
- **Diff hash and attributes.** With a `-diff` or `binary` attribute, `--binary` prints full-length index lines, so the
  diff hash can depend on a repository attribute; the diff text stays readable (R4-6).
- **The repository checks are a list of known paths**, not a proof that no other repository content can influence git.
- **A crashed run's kill message** is `ALREADY_TERMINAL` (M11).
- **Model selection is a model.** It met a pre-registered bar on seven dev cases and five locked fixtures, and still
  over-selects on one dev case. A wrong selection is visible in the report (`not_selected`, `applicable_not_run`) and
  cannot turn into CHECKS-PASSED when an applicable check was skipped.
- **The container runtime is trusted.** The sandbox is as strong as Docker's isolation on the host.
- **Review.** Six model review rounds and one evidence audit, all model sessions. No human security review.

## Trap Pack

`tests/trap-pack/RESULTS.md` records every attempt, including one that failed because the pinned image had been deleted
from the runtime. The answer files were not opened before the attempts. Two `manifest.json` entries (traps 01 and 02)
were seen by mistake before any run; that is disclosed there and in `docs/evidence/task9-review.md`.
