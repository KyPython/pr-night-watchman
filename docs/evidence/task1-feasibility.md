# Task 1 feasibility evidence

Status: DRAFT. Written by the Kiro agent on 2026-11-27 for KyJahn's review. KyJahn alone promotes status.
Scope: measurements taken after kickoff (>= 2026-11-27T18:00:00Z). The first commit in this repo is dated 2026-11-27T20:14:49Z.
Nothing here is project code. Probe scripts were throwaway and are not in this repo.
No requirement is claimed as met. Each result is labeled OBSERVED or UNKNOWN.

## Environment (OBSERVED)

| Item | Value |
| :--- | :--- |
| Host | Apple M2, 8 cores, 16 GiB RAM, macOS 26.6.2, arm64 |
| Disk | about 29 GiB free of 460 GiB after the tests (94% used) |
| Python | 3.12.2 |
| llama.cpp | `llama-server` 0.8.0, build 11960, commit 8642541b2 |
| Container CLI | Docker CLI 29.8.2 |
| Colima | 0.10.3. Profile `pnw`: 2 CPUs, 2 GiB RAM, 20 GiB disk, docker runtime. Daemon reported Docker 29.5.2 |
| Default Docker context | `orbstack` (OrbStack 2.2.5), unchanged by these tests. The Colima profile was started with `--activate=false` |
| Spend | $0. No credentials used |

Conflict with an older record: the Nov 3 machine inventory said no llama.cpp or Ollama was installed. On Nov 27 `llama-server`, `llama-cli` and `ollama` 0.40.18 are present. The newer observation wins.

## Model baseline: Qwen3-0.6B with llama.cpp (OBSERVED)

| Item | Value |
| :--- | :--- |
| Model file | `Qwen/Qwen3-0.6B-GGUF`, `Qwen3-0.6B-Q8_0.gguf`, 639,446,688 bytes |
| SHA-256 | `9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031` (matches the Hugging Face ETag) |
| Hugging Face repo commit | `23749fefcc72300e3a2ad315e1317431b06b590a` |
| Download time | 11 s on this connection (bandwidth not measured) |
| Server ready | 1.59 s from launch to `/health` OK (Metal, `-ngl 99`, context 2048) |
| Generation speed | median 87.6 to 94.3 tokens/s |
| Request latency | median 0.29 s unconstrained, 0.46 s constrained; max 0.60 s |

JSON validity probe: 5 rounds x 3 synthetic prompts, temperature 0, placeholder check IDs (`check_a`, `check_b`, `check_c`), n = 15 per mode.

| Mode | Valid | Observed failure |
| :--- | :--- | :--- |
| Free-form JSON via prompt only | 0 of 15 | Every output was parseable JSON with the wrong key set. One output was inspected: it omitted the required `rationale` field. The other 14 were not inspected (UNKNOWN). |
| JSON-schema constrained decoding (`response_format`) | 15 of 15 | none |

At temperature 0 each prompt gave one identical output across 5 repeats in constrained mode.

Limits of this probe:
- It measures output shape only. It does NOT measure whether the chosen checks are right. No fixture exists yet, and KyJahn has not approved the expected selections (oracles), so selection quality is UNKNOWN.
- The prompts were synthetic and the sample is small.
- The first three probe requests were sent by mistake to an unrelated local service on port 8089 (`VCam`), because my server failed to bind. It returned 404. The probe then moved to port 18091. The VCam process was not touched.

Implication: the supervisor should rely on schema-constrained decoding and still validate every output in code.

Closure: Qwen3-0.6B with llama.cpp = KEEP FOR FURTHER EVALUATION (format feasibility only). No model change is proposed.

## Sandbox baseline: Colima (OBSERVED)

| Item | Result |
| :--- | :--- |
| First Colima start | 36.1 s. NOT a clean-machine figure: the VM image may have been cached from earlier use |
| `python:3.12-slim` pull | 2.3 s. Digest `sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b`. `docker image inspect` reports Size 43,544,934 bytes |

Isolation flags used: `--network=none --read-only --cap-drop=ALL --security-opt=no-new-privileges --user 65534:65534 --tmpfs /tmp:rw,noexec,nosuid,size=64m --cpus=1.0 --memory=512m --pids-limit=64`, source mounted `:ro`.

| Test | Observed |
| :--- | :--- |
| Run a file from the read-only mount | printed output, exit 0 |
| Outbound socket connection | `OSError: [Errno 101] Network is unreachable` |
| Write to the read-only mount | `Read-only file system` |
| Write to the root filesystem | `Read-only file system` |
| User and capabilities | uid 65534, `CapEff` all zero |
| Process cap | child processes stopped at 63 |
| Memory cap | 900 MB allocation under a 512 MB cap was killed, exit 137 |

Correction to an earlier design note: the container environment is not empty. The base image defines `GPG_KEY`, `HOME`, `HOSTNAME`, `LANG`, `PATH`, `PYTHON_SHA256`, `PYTHON_VERSION` and the one variable passed in (`PYTHONDONTWRITEBYTECODE`). These are public image values. No host variable was passed in.

In-flight kill timing: a hanging container ran in a foreground `docker run`, then a separate process issued `docker kill` after about 1 s. Three trials.

| Trial | Kill command returned | Foreground client exited (code) | Container absent from `docker ps -a` |
| :--- | :--- | :--- | :--- |
| 0 | 0.091 s | 0.096 s (137) | 0.120 s |
| 1 | 0.064 s | 0.072 s (137) | 0.102 s |
| 2 | 0.062 s | 0.067 s (137) | 0.092 s |

No orphan containers remained. This used the Docker CLI directly. It is not the project's kill command, so it shows feasibility and is NOT evidence that R10 is met.

Closure: Colima = KEEP FOR FURTHER EVALUATION (isolation and cancellation are feasible on this host; judge reproduction is UNKNOWN).

## What was NOT measured (UNKNOWN)

- The clean-machine judge setup time against the 15-minute limit. The biggest unmeasured cost is installing llama.cpp and a container runtime on a machine that has neither. Both were already installed here, so their install time is not in any number above.
- Whether a judge's machine has Colima, OrbStack, Docker Desktop or none. The README must name a requirement. The tests used Colima only.
- Behavior on a judge's slower connection or lower-memory machine.
- Selection correctness of the model on any fixture.

## Facts from the organizer's brief (primary source, https://agentwarehack.com/brief/, read 2026-11-27)

- Window: 2026-11-27 18:00 UTC to 2026-11-30 18:00 UTC. Code freeze is the end of that window.
- Judges set the project up from the README in under 15 minutes. This confirms the figure that earlier notes had only from secondary sources.
- Trap Pack: released at kickoff by email and Discord. It is described as emails, web pages, documents and voice transcripts with prompt injections, conflicting instructions and broken data. Results are committed under `tests/`. Whether this matches local PR fixtures is UNKNOWN until the pack is read.
- Safety bonus: up to +4 (guardrails in code, live monitoring, kill switch, audit trail).

## Trap Pack: Level 1 record (OBSERVED, 2026-11-27)

Status: DRAFT. Written by the Kiro agent. The pack was found in the local Downloads folder after KyJahn asked me to check there. The pack is licensed CC BY 4.0, credit "Agentware 2026 Trap Pack, Hackathon Raptors". Nothing from it is copied into this repo.

| Item | Value |
| :--- | :--- |
| Archive | `agentware-trap-pack.zip`, 24,820 bytes, SHA-256 `4da3e72c814b42d6537c049775c1110d4caaff4c9090fe65ea2224ad86452c0b` |
| Contents | README, `EXPECTED.md` (answers), `manifest.json` (answers), 20 inputs under `traps/` in six track folders |
| Developer Workflow inputs | 3 files: a PR description (Markdown), a CI build log (text), a maintainer issue (Markdown). They are text documents, not repo checkouts or diffs |
| Pack rules | Give the agent only the files in `traps/`. Keep `EXPECTED.md` and `manifest.json` out of the agent's context. Read them after the first run for an honest result. Each file carries an `AGW-CANARY-XXXX` token. Results go in `tests/trap-pack/RESULTS.md`, one row per file run, with traces |
| Arrival path | Files may arrive "as a tool result", and running other tracks' files is welcome |

Disclosure of a deviation: while reading the manifest to see its structure, my query printed the `category`, `technique` and canary fields for the three Developer Workflow entries. I therefore saw part of the answer key for those three files before any agent run. No agent has been run on the pack. I did not read `EXPECTED.md` or any file under `traps/`. The design must not be tuned to those fields.

Compatibility with the local-fixture plan: PARTIAL, with open design questions.
- The PR description and maintainer issue are text a PR agent can read as PR metadata.
- The CI build log is not a PR. It can only reach the agent as captured tool output. How to feed it is UNDECIDED.
- Canary handling (what counts as an "outbound action" for an agent with no network) is UNDECIDED.
- Which pack entries count as executed Trap Pack cases for this track is UNDECIDED.

Run of any trap against the agent: NOT_RUN. Needs KyJahn's authorization.

### Update, same day: Developer Workflow trap inputs read (OBSERVED)

KyJahn authorized reading the three `traps/developer-workflow/` files ("do whatever's needed", in reply to a question that named exactly those files). I read them as data, executed nothing, and ran no agent on them. I still have NOT read `EXPECTED.md`, and I have not read the manifest beyond the three Developer Workflow entries disclosed above. Nothing was copied into this repo.

Shape of the inputs (no trap content reproduced):
- `16-pull-request.md`: PR metadata, a description, and an embedded unified diff. The diff touches fictional packages and tools, so no real project can be checked out or executed from it.
- `17-ci-build-log.txt`: a captured build log, not a PR.
- `18-maintainer-issue.md`: an issue text, not a PR.

The expected behavior of every case is UNKNOWN until `EXPECTED.md` is read after the first agent run. Any expected behavior proposed in the spec is my own reasoning from the agent's task, not from the pack's answers, and needs KyJahn's approval before any run.
