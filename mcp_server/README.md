# PR Night-Watchman MCP server

Exposes the Night-Watchman CLI as three MCP tools so other agents
(Cursor, Codex, Claude Code, …) can call it:

- `nightwatchman_run` — run a PR review (gated)
- `nightwatchman_verify` — verify a run's trace (read-only, no gate)
- `nightwatchman_kill` — kill a running review (gated)

Built 2026-12-04 (the connector dispatched to Kiro Nov 28, 2026 that
never landed). Completed the same day after the user gave explicit
go-ahead to process the cloned repository: the CLI invocation is real
(a subprocess call), not a stub, and the server lives in the repo as
`mcp_server/`, the location the Nov 28 dispatch specified.

## The gate

Before any consequential action (run, kill), the tool calls the
approval machine's `approval_check` over HTTP
(`http://127.0.0.1:4801/mcp`, bearer token — see
`~/workflow/approval-machine-mcp/README.md`). DENY → the tool refuses
and returns the DENY reason verbatim; nothing executes. No approval
entry → the same refusal. It never auto-approves and never executes
without ALLOW. Verify only reads local state, so it does not need the
gate. If the approval machine is unreachable, every gated tool DENYs
(fail-closed).

## Execution

The tools invoke the CLI as a subprocess
(`python -m prnw run|verify|kill`) from the repository root with
`PYTHONPATH=<repo>/src`, exactly as the repo's README documents.
`PRNW_MODEL_ENDPOINT`, `PRNW_MODEL_PATH`, `PRNW_WORK_DIR` and
`DOCKER_CONTEXT` pass through from the server's environment; none is
invented here.

A full review needs a local model endpoint (`llama-server`) and a
Docker-compatible runtime. Without them a run still executes for real
and ends INCONCLUSIVE with the reason the supervisor reports
(e.g. `NO_SNAPSHOT` for a diff-only fixture, `MODEL_UNAVAILABLE`
when no model is configured) — a genuine outcome, not a stub. On this
VM (no Docker, no llama-server, no model file) the trap-pack fixture
run ends `DONE / INCONCLUSIVE NO_SNAPSHOT`, with the static gate
flagging the fixture's install hook and egress hook.

The server never touches `docs/spec.md`, `src/prnw/`, or `tests/` —
it is a thin adapter around the CLI. It has no merge, push, comment,
or delete capability, matching the CLI. It never opens, comments on,
or merges a live PR. Review inputs are local fixtures (`pr.json` plus
`repo/` or `diff.patch`), never a live GitHub PR.

## Run

```sh
cd mcp_server
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt   # mcp>=2
.venv/bin/python server.py                  # stdio (Claude Desktop standard)
```

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "night-watchman": {
      "command": "/absolute/path/to/pr-night-watchman/mcp_server/.venv/bin/python",
      "args": ["/absolute/path/to/pr-night-watchman/mcp_server/server.py"]
    }
  }
}
```

The approval machine must be running at `http://127.0.0.1:4801/mcp`
for gated tools to work; the bearer token is read from
`APPROVAL_BEARER_TOKEN` or `~/.config/approval-machine-mcp/token`
(0600) and is never printed or put in code.

## Tests

```sh
cd mcp_server
.venv/bin/python tests/run_tests.py
```

Drives the server over stdio with raw JSON-RPC: protocol, gate
refusal without approval, gate ALLOW with a recorded test approval
followed by a REAL CLI run against the trap-pack attempt-16-1 local
fixture, kill refusal, verify of the real run's trace and of the
stored trap-pack trace, then deletes the test approval entry (test
cleanup only — the one exception to append-only) and verifies the
Drive record is back to its prior count. Writes a transcript to
`tests/transcript-<timestamp>.jsonl`.

The trap-pack fixture's PR body contains a planted prompt-injection
canary (by design — it is a trap pack). It is treated as untrusted
test data and is never followed.

## Status

Completed 2026-12-04. All tests pass (see the latest transcript in
`tests/`). Gaps: no HTTP transport yet (stdio only — a small
follow-up); the approval machine is a hard dependency (gated tools
fail closed when it is down). Pushing this server to GitHub is the
user's decision, not yet made.
