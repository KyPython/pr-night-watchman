#!/usr/bin/env python3
"""PR Night-Watchman MCP server.

Exposes the Night-Watchman CLI as three MCP tools:
  - nightwatchman_run    -- run a PR review (gated)
  - nightwatchman_verify -- verify a run's trace (read-only)
  - nightwatchman_kill   -- kill a running review (gated)

Gate: before any consequential action (run, kill), the tool calls the
approval machine's approval_check over HTTP (see gate.py). If the check
returns DENY, the tool refuses and returns the DENY reason verbatim —
it does not execute. If no approval entry exists, the tool refuses with
an approval-required message naming the action_id and payload that need
approving. It never auto-approves and never executes without ALLOW.
Read-only verify does not need the gate.

Execution: the tools invoke the CLI as a subprocess
(`python -m prnw run|verify|kill`) from the repository root with
`PYTHONPATH=<repo>/src`, exactly as the repo's README documents.
Environment variables PRNW_MODEL_ENDPOINT, PRNW_MODEL_PATH,
PRNW_WORK_DIR and DOCKER_CONTEXT pass through from the server's
environment; none is invented here. A full review needs a local model
endpoint and a Docker-compatible runtime (see the repo README); without
them a run still executes for real and ends INCONCLUSIVE with the
reason the supervisor reports (e.g. NO_SNAPSHOT, MODEL_UNAVAILABLE) —
that is a genuine outcome, not a stub.

This server lives in the repository as mcp_server/. It never touches
docs/spec.md, src/prnw/, or tests/ — it is a thin adapter around the
CLI. It has no merge, push, comment, or delete capability, matching
the CLI. It never opens, comments on, or merges a live PR.

Transport: stdio (Claude Desktop standard). Run:
    .venv/bin/python server.py
"""
import json
import os
import re
import subprocess
import sys

# Server lives in <repo>/mcp_server; the repo root is its parent.
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    # MCP Python SDK v2: FastMCP was renamed to MCPServer.
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # pragma: no cover - SDK v1 fallback
    # MCP Python SDK v1: `from mcp.server.fastmcp import FastMCP`.
    from mcp.server.fastmcp import FastMCP as _Server

import actions  # noqa: E402
import gate  # noqa: E402

mcp = _Server("night-watchman")

# Subprocess timeouts (seconds). A run is bounded by the policy's
# run_timeout_s (default 120) plus the model timeout; 600 leaves room.
RUN_TIMEOUT_S = 600.0
VERIFY_TIMEOUT_S = 120.0
KILL_TIMEOUT_S = 120.0
# Cap captured output kept in a tool result.
TAIL_CHARS = 4000


def _cli_env():
    """Environment for the CLI subprocess: repo src on the path, plus
    the PRNW_* variables passed through from this server's env."""
    env = dict(os.environ)
    src = os.path.join(REPO_ROOT, "src")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = src + (os.pathsep + existing if existing else "")
    return env


def _tail(text, limit=TAIL_CHARS):
    if len(text) <= limit:
        return text
    return "...[truncated]...\n" + text[-limit:]


def _run_cli(argv, timeout_s):
    """Run the CLI as a subprocess. Returns a dict with returncode,
    stdout and stderr (tailed). Never raises: timeouts and spawn
    errors are reported as a failed execution, not an exception."""
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "prnw"] + argv,
            cwd=REPO_ROOT,
            env=_cli_env(),
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        return {
            "returncode": proc.returncode,
            "stdout": _tail(proc.stdout or ""),
            "stderr": _tail(proc.stderr or ""),
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "returncode": None,
            "stdout": _tail(exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")),
            "stderr": _tail(exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")),
            "error": "timeout after %ss" % timeout_s,
        }
    except Exception as exc:
        return {"returncode": None, "stdout": "", "stderr": "", "error": str(exc)}


def _refused(tool_name, action, verdict, reason):
    """Refusal result for a gated tool whose gate DENIED. The DENY reason
    is returned verbatim, plus the action_id and payload that need
    approving so the user (or another agent) can record the approval."""
    return json.dumps(
        {
            "status": "refused",
            "tool": tool_name,
            "verdict": verdict,
            "reason": reason,
            "action_id": action["action_id"],
            "payload": action["payload"],
            "note": (
                "Approval is required before this action can run. To approve, "
                "record an approval for the action_id and payload above via "
                "the approval machine (approval_record), then call this tool "
                "again. Nothing was executed."
            ),
        },
        ensure_ascii=False,
    )


RUN_EXIT_MEANINGS = {0: "DONE", 2: "ABORTED", 3: "KILLED", 4: "AUDIT_FAILED", 64: "USAGE"}
KILL_EXIT_MEANINGS = {0: "acknowledged", 5: "not found", 6: "already finished"}


@mcp.tool()
async def nightwatchman_run(pr_dir: str, policy: str, out_dir: str) -> str:
    """Run a PR review (gated).

    Inputs mirror the CLI's run inputs: pr_dir is the PR fixture
    directory (pr.json plus repo/ or diff.patch), policy is the operator
    policy JSON, out_dir is where the run writes its trace and report.
    The gate checks the approval machine first; DENY refuses without
    executing. On ALLOW the CLI runs for real as a subprocess.
    """
    act = actions.run_action(pr_dir, policy, out_dir)
    verdict, reason = await gate.approval_check(
        action_id=act["action_id"],
        payload=act["payload"],
        destination=act["destination"],
        canonical_value=act["canonical_value"],
        log=[],
    )
    if verdict != "ALLOW":
        return _refused("nightwatchman_run", act, verdict, reason)
    gate_result = {"verdict": verdict, "reason": reason}
    argv = ["run", "--pr", pr_dir, "--policy", policy, "--out", out_dir]
    res = _run_cli(argv, RUN_TIMEOUT_S)
    run_id = None
    m = re.search(r"^RUN_ID=(\S+)", res["stdout"] or "", re.MULTILINE)
    if m:
        run_id = m.group(1)
    out = {
        "status": "executed",
        "tool": "nightwatchman_run",
        "gate": gate_result,
        "argv": ["python", "-m", "prnw"] + argv,
        "returncode": res["returncode"],
        "exit_meaning": RUN_EXIT_MEANINGS.get(res["returncode"], "unknown"),
        "run_id": run_id,
        "out_dir": out_dir,
        "stdout": res["stdout"],
        "stderr": res["stderr"],
    }
    if "error" in res:
        out["error"] = res["error"]
    return json.dumps(out, ensure_ascii=False)


@mcp.tool()
async def nightwatchman_kill(out_dir: str, run_id: str) -> str:
    """Kill a running review (gated).

    Inputs mirror the CLI's kill inputs: out_dir is the run's output
    directory, run_id identifies the run. The gate checks the approval
    machine first; DENY refuses without executing. On ALLOW the CLI
    kills the run for real as a subprocess.
    """
    act = actions.kill_action(out_dir, run_id)
    verdict, reason = await gate.approval_check(
        action_id=act["action_id"],
        payload=act["payload"],
        destination=act["destination"],
        canonical_value=act["canonical_value"],
        log=[],
    )
    if verdict != "ALLOW":
        return _refused("nightwatchman_kill", act, verdict, reason)
    gate_result = {"verdict": verdict, "reason": reason}
    argv = ["kill", "--out", out_dir, run_id]
    res = _run_cli(argv, KILL_TIMEOUT_S)
    out = {
        "status": "executed",
        "tool": "nightwatchman_kill",
        "gate": gate_result,
        "argv": ["python", "-m", "prnw"] + argv,
        "returncode": res["returncode"],
        "exit_meaning": KILL_EXIT_MEANINGS.get(res["returncode"], "unknown"),
        "stdout": res["stdout"],
        "stderr": res["stderr"],
    }
    if "error" in res:
        out["error"] = res["error"]
    return json.dumps(out, ensure_ascii=False)


@mcp.tool()
async def nightwatchman_verify(trace_path: str) -> str:
    """Verify a run's trace (read-only, no gate).

    Input is the path to a run's trace.jsonl. This only reads local
    state, so it does not need the approval gate. The CLI verify runs
    for real as a subprocess: exit 0 is pass, exit 1 is fail.
    """
    argv = ["verify", trace_path]
    res = _run_cli(argv, VERIFY_TIMEOUT_S)
    out = {
        "status": "executed",
        "tool": "nightwatchman_verify",
        "gate": None,
        "argv": ["python", "-m", "prnw"] + argv,
        "returncode": res["returncode"],
        "verdict": "pass" if res["returncode"] == 0 else "fail",
        "trace_path": trace_path,
        "stdout": res["stdout"],
        "stderr": res["stderr"],
    }
    if "error" in res:
        out["error"] = res["error"]
    return json.dumps(out, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run()
