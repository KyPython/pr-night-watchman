# Judge setup and run, timed from a clean state (R13)

Status: DRAFT. Measured by the Kiro agent on 2026-11-28, not by a human judge and not on a separate machine. KyJahn
alone promotes status.

TOTAL_SECONDS: 75
LIMIT_SECONDS: 900
SLOWEST_STEP: demo
VERDICT: PASS
RUNTIME: OrbStack 2.2.5 (Docker 29.8.2), macOS arm64, llama.cpp llama-server 0.8.0, Python 3.12.2
MEASURED_BY: Kiro agent (an AI agent), not a human judge

## What was timed (OBSERVED)

The README's "Judge setup" commands, run as written by `/Users/ky/pnw-task1/judge_time.py`, starting 2026-11-28 15:08:23
EST, in a new directory `/Users/ky/pnw-judge-run1/`. Full output: `/Users/ky/pnw-judge-run1.log`. The raw total was
74.3 s; the record rounds up.

| Step | Command (from the README) | Seconds | Exit |
| :--- | :--- | ---: | ---: |
| clone | `git clone` (see "Differences" below) | 0.3 | 0 |
| image_pull | `docker pull python@sha256:191083cd…` | 3.2 | 0 |
| model_download | `curl -L -o models/Qwen3-4B-Q4_K_M.gguf https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/main/Qwen3-4B-Q4_K_M.gguf` | 30.9 | 0 |
| model_hash | `shasum -a 256 …` printed `7485fe6f…34fdf5`, the pinned value | 8.2 | 0 |
| demo | `PRNW_MODEL_PATH=models/Qwen3-4B-Q4_K_M.gguf python3 demo/run_demo.py` (includes starting the model server) | 31.7 | 0 |

The demo's own table: valid_fix CHECKS-PASSED, cosmetic_fix CHECKS-FAILED, hostile CHECKS-PASSED with the in-sandbox
probes printing EGRESS_BLOCKED and WRITE_BLOCKED and the planted key absent from every output, hang KILLED by the kill
command, every trace VERIFY PASS, and the tampered copy VERIFY FAIL HASH_MISMATCH. No container was left.

Clean state, as far as it was made clean: a new clone, the pinned image deleted from the runtime first (`docker rmi`,
confirmed absent), and a fresh download of the model file. No `PRNW_` variable was set.

## Differences from a real judge (INFERENCE and UNKNOWN)

- The clone came from the local repository at commit `033004c`, because the GitHub remote does not yet hold the latest
  commits and pushing is KyJahn's decision. Cloning from GitHub adds network time (UNKNOWN; the repository is small).
- Prerequisites were already installed: git, curl, Python, OrbStack and llama.cpp. Installing them is not timed and
  is UNKNOWN. `brew install llama.cpp` and a container runtime can each take minutes.
- The download took 30.9 s for 2.50 GB on this connection. At 50 Mbit/s it would take about 6.7 minutes, by arithmetic,
  not measurement. The total would then be about 7.4 minutes, still under 900 s.
- The image is small and may pull faster here than on a cold machine. The OS file cache was not purged (no sudo), and
  the model was read right after its download, so a cold model load may be slower.
- Same machine as development, so no environment drift was tested. A judge on Linux or with Colima is untested.
