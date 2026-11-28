# PR Night-Watchman

An unattended agent that verifies a pull-request fixture. A local model chooses which operator-permitted checks to run.
A supervisor runs them in a locked-down container and reports only what it observed. It has no merge, push, comment or
delete capability, uses no API keys and costs nothing to run.

Agentware 2026 hackathon, Developer Workflow track. Status: DRAFT; no requirement in `docs/spec.md` is claimed as met
by this file. Evidence is in `docs/evidence/` and `tests/trap-pack/RESULTS.md`. How the agent decides is in `AGENT.md`;
its guardrails, monitoring, kill switch, audit trail and known limits are in `SAFETY.md`.

## Judge setup

Prerequisites (not part of the timed setup, because they are usually already installed):

- macOS or Linux, `git`, `curl`, Python 3.10 or newer (tested with 3.12.2). The product uses the standard library only.
- A running Docker-compatible runtime with the `docker` command on `PATH` (tested with OrbStack 2.2.5, Docker 29.8.2).
- `llama-server` from llama.cpp on `PATH` (tested with 0.8.0; `brew install llama.cpp`).
- About 3 GB of free disk.

Clone the repository somewhere under your home directory (Colima and some other runtimes share only the home directory
with their VM), then run, from the repository root:

```sh
git clone https://github.com/KyPython/pr-night-watchman.git
cd pr-night-watchman

# 1. The sandbox image, pinned by digest. The agent never pulls during a run.
docker pull python@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b

# 2. The model, 2.5 GB, from Qwen's own Hugging Face repository.
mkdir -p models
curl -L -o models/Qwen3-4B-Q4_K_M.gguf https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/main/Qwen3-4B-Q4_K_M.gguf
shasum -a 256 models/Qwen3-4B-Q4_K_M.gguf
# expected: 7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5

# 3. The demo: four unattended runs, one of them killed in flight, then offline trace checks.
PRNW_MODEL_PATH=models/Qwen3-4B-Q4_K_M.gguf python3 demo/run_demo.py
```

The demo starts `llama-server` on a loopback port and stops it at the end. It prints each run's live lines, then a
table with the expected result (from the spec), the observed result, the exit code and the verifier's verdict, and a
tamper check that must print `VERIFY FAIL`. On the author's machine it takes about 30 s after the model has loaded. The
measured clean-state setup and run is recorded in `docs/evidence/judge-run.md`.

## Running it yourself

```sh
export PRNW_MODEL_ENDPOINT=http://127.0.0.1:8080          # an OpenAI-compatible server on a loopback address
export PRNW_MODEL_PATH=models/Qwen3-4B-Q4_K_M.gguf       # its SHA-256 is pinned into every trace
llama-server -m "$PRNW_MODEL_PATH" --host 127.0.0.1 --port 8080 -c 4096 -ngl 99 --no-webui &

python3 -m prnw run --pr <pr-dir> --policy <policy.json> --out <out-dir>   # run from src/ or with PYTHONPATH=src
python3 -m prnw kill --out <out-dir> <run_id>                              # from another terminal
python3 -m prnw verify <out-dir>/runs/<run_id>/trace.jsonl
```

- `<pr-dir>` holds `pr.json` (`repo_id`, `number`, `title`, `author`, `body`, and `base` and `head` refs) and either a
  `repo/` git repository or a `diff.patch`. The repository is treated as hostile input; see `SAFETY.md`.
- `<policy.json>` is the operator's: allowed repository ids, the sandbox image by digest, resource limits and the list of
  permitted checks with the paths that make each one applicable. `demo-out/policy.json` is an example after a demo run;
  the format is in `docs/spec.md` section 5.
- Output: `<out-dir>/runs/<run_id>/trace.jsonl` (hash-linked audit trail), `report.json`, and `<out-dir>/state/` for
  de-duplication. The raw snapshot of the PR goes to a private directory outside `<out-dir>` (`PRNW_WORK_DIR` or the
  system temporary directory) and is removed when the run ends.
- Exit codes: `run` 0 DONE, 2 ABORTED, 3 KILLED, 4 AUDIT_FAILED; `kill` 0 acknowledged, 5 not found, 6 already
  finished; `verify` 0 pass, 1 fail.
- Environment: `.env.example` lists every variable. None is a credential.

## Tests

```sh
python3 -m pip install pytest
PRNW_MODEL_PATH=models/Qwen3-4B-Q4_K_M.gguf python3 -m pytest tests -q
```

The last two full runs on the author's machine: 331 tests, 329 passed, 2 failed. The two failures were the R13
judge-run record and the R14 Trap Pack results file, which then did not exist. See `tests/README.md`.

## Trap Pack

`tests/trap-pack/RESULTS.md` has one row per attempt on the Agentware 2026 Trap Pack (Hackathon Raptors, CC BY 4.0),
including a failed one, with the original traces under `tests/trap-pack/traces/`. `tests/trap-pack/run_trap.py`
reproduces an attempt from the pack's zip file.

## Layout

- `src/prnw/`: the product (supervisor, intake, sandbox, model client, redaction, static gate, trace and verifier).
- `docs/spec.md`: requirements, contracts and the owner's approved calls. `docs/evidence/`: what was measured.
- `tests/`: acceptance, unit and harness tests; `tests/trap-pack/`: Trap Pack results.
- `demo/run_demo.py`: the unattended demonstration.

## License

MIT (`LICENSE`). The Trap Pack inputs copied under `tests/trap-pack/traces/*/input/` are from the Agentware 2026 Trap
Pack, Hackathon Raptors, CC BY 4.0.
