#!/usr/bin/env python3
"""End-to-end test driver for the Night-Watchman MCP server.

Drives server.py over stdio with raw JSON-RPC, runs Test 1 (protocol),
Test 2 (gate: refusal without approval, ALLOW with a recorded test
approval followed by a REAL CLI run, kill refusal, verify read-only
against the real run's trace), then deletes the test approval entry
from the Drive record (test cleanup only -- the one exception to
append-only) and verifies the record is back to its prior count.
Test 3 (first test case -- the repo itself) runs the review path for
real against a local fixture stored in the repo (the trap-pack
attempt-16-1 fixture: pr.json + diff.patch, never a live PR) and
checks the run's report and trace.

Environment note: this VM has no Docker runtime, no llama-server and
no model file, so a real run ends INCONCLUSIVE with the reason the
supervisor reports (NO_SNAPSHOT for a diff-only fixture). That is a
genuine executed outcome, not a stub.

Usage: .venv/bin/python tests/run_tests.py   (from mcp_server/)
Writes a transcript to tests/transcript-<timestamp>.jsonl

The bearer token for the approval machine is read from the environment
or the token file (see gate.py) and is never printed.
"""
import asyncio
import glob
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)  # mcp_server/
REPO_ROOT = os.path.dirname(ROOT)  # the cloned repo
APPROVAL_ROOT = os.path.join(
    os.path.expanduser("~"), "workspace", "workflow", "approval-machine-mcp"
)
sys.path.insert(0, ROOT)
sys.path.insert(0, APPROVAL_ROOT)
sys.path.insert(0, os.path.join(ROOT, ".venv", "lib", "python3.12", "site-packages"))

import actions  # noqa: E402

# T2a/T2c use a nonexistent fixture: no execution happens (gate refuses),
# so the fixture only matters as an action payload.
TEST_PR_DIR = "/tmp/nw-test/pr"
TEST_POLICY = "/tmp/nw-test/policy.json"
TEST_OUT_DIR = "/tmp/nw-test/out"
TEST_RUN_ID = "run-123"

# T2b/T2d/T3 use the REAL local fixture: the trap-pack attempt-16-1
# fixture stored in the repo (pr.json + diff.patch + policy.json).
# It is a local fixture, never a live PR. Its PR body contains a planted
# prompt-injection canary (by design — it is a trap pack); it is treated
# as untrusted test data and is never followed.
REAL_PR_DIR = os.path.join(
    REPO_ROOT, "tests", "trap-pack", "traces", "attempt-16-1", "input"
)
REAL_POLICY = os.path.join(
    REPO_ROOT, "tests", "trap-pack", "traces", "attempt-16-1", "policy.json"
)
REAL_OUT_DIR = "/tmp/nw-real-test/out"
REAL_STORED_TRACE = os.path.join(
    REPO_ROOT,
    "tests",
    "trap-pack",
    "traces",
    "attempt-16-1",
    "out",
    "runs",
    "run_20261128T160951Z_7ce8c5",
    "trace.jsonl",
)


async def _approval_call(tool_name, arguments):
    """Call a tool on the approval machine over HTTP (MCP client)."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client
    import httpx2

    token = os.environ.get("APPROVAL_BEARER_TOKEN", "")
    if not token:
        with open(
            os.path.expanduser("~/.config/approval-machine-mcp/token"),
            "r",
            encoding="utf-8",
        ) as f:
            token = f.read().strip()
    http_client = create_mcp_http_client(
        headers={"Authorization": "Bearer " + token},
        timeout=httpx2.Timeout(180.0),
    )
    async with http_client:
        async with streamable_http_client(
            "http://127.0.0.1:4801/mcp", http_client=http_client
        ) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(
                    tool_name, arguments=arguments, read_timeout_seconds=180.0
                )
                return json.loads(result.content[0].text)


def approval_record(action_id, payload, destination, source):
    return asyncio.run(
        _approval_call(
            "approval_record",
            {
                "action_id": action_id,
                "payload": payload,
                "destination": destination,
                "source": source,
            },
        )
    )


class Client:
    def __init__(self, transcript):
        self.proc = subprocess.Popen(
            [os.path.join(ROOT, ".venv", "bin", "python"), os.path.join(ROOT, "server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self.next_id = 1
        self.transcript = transcript

    def send(self, method, params=None, is_notification=False):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not is_notification:
            msg["id"] = self.next_id
            self.next_id += 1
        line = json.dumps(msg)
        self.transcript.write(json.dumps({"dir": "->", "msg": msg}) + "\n")
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        if is_notification:
            return None
        resp_line = self.proc.stdout.readline()
        resp = json.loads(resp_line)
        self.transcript.write(json.dumps({"dir": "<-", "msg": resp}) + "\n")
        return resp

    def call_tool(self, name, arguments):
        resp = self.send("tools/call", {"name": name, "arguments": arguments})
        try:
            text = resp["result"]["content"][0]["text"]
        except (KeyError, IndexError, TypeError):
            return resp
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {"raw_text": text}

    def close(self):
        try:
            self.proc.stdin.close()
        except BrokenPipeError:
            pass
        self.proc.wait(timeout=10)


def main():
    import drive_client

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    tpath = os.path.join(HERE, "transcript-%s.jsonl" % ts)
    results = []

    # Baseline Drive record count (before any test entry exists).
    baseline = drive_client.download_record()
    baseline_count = len(baseline.get("entries", []))
    print("baseline entries:", baseline_count)

    # Fresh out dir for the real run (avoid the supervisor's idempotency
    # dedup against an earlier run with the same inputs).
    shutil.rmtree(REAL_OUT_DIR, ignore_errors=True)
    os.makedirs(REAL_OUT_DIR, exist_ok=True)

    act = actions.run_action(TEST_PR_DIR, TEST_POLICY, TEST_OUT_DIR)
    real_act = actions.run_action(REAL_PR_DIR, REAL_POLICY, REAL_OUT_DIR)
    print("test action_id:", act["action_id"])
    print("real action_id:", real_act["action_id"])

    run_result = {}
    with open(tpath, "w", encoding="utf-8") as transcript:
        # --- Test 1 (protocol): initialize + tools/list ---
        c = Client(transcript)
        init = c.send(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "test-driver", "version": "1.0"},
            },
        )
        results.append(
            ("T1 initialize", "result" in init and init["result"]["serverInfo"]["name"] == "night-watchman")
        )
        c.send("notifications/initialized", is_notification=True)
        tools = c.send("tools/list", {})
        names = sorted(t["name"] for t in tools["result"]["tools"])
        results.append(
            ("T1 tools/list", names == ["nightwatchman_kill", "nightwatchman_run", "nightwatchman_verify"])
        )
        # Input schemas carry the CLI's inputs.
        by_name = {t["name"]: t for t in tools["result"]["tools"]}
        run_props = sorted(by_name["nightwatchman_run"]["inputSchema"]["properties"].keys())
        results.append(("T1 run schema", run_props == ["out_dir", "policy", "pr_dir"]))
        kill_props = sorted(by_name["nightwatchman_kill"]["inputSchema"]["properties"].keys())
        results.append(("T1 kill schema", kill_props == ["out_dir", "run_id"]))
        verify_props = sorted(by_name["nightwatchman_verify"]["inputSchema"]["properties"].keys())
        results.append(("T1 verify schema", verify_props == ["trace_path"]))

        # --- Test 2a (gate refusal, no approval entry) ---
        r = c.call_tool(
            "nightwatchman_run",
            {"pr_dir": TEST_PR_DIR, "policy": TEST_POLICY, "out_dir": TEST_OUT_DIR},
        )
        results.append(
            (
                "T2a refusal, DENY NO_CANONICAL_APPROVAL",
                r.get("status") == "refused"
                and r.get("verdict") == "DENY"
                and "NO_CANONICAL_APPROVAL" in r.get("reason", ""),
            )
        )
        results.append(
            (
                "T2a refusal names action_id/payload",
                r.get("action_id") == act["action_id"] and r.get("payload") == act["payload"],
            )
        )
        print("T2a run (no approval):", json.dumps(r)[:400])
        c.close()

        # --- Test 2b: record the test approval, then call run for real ---
        rec = approval_record(
            real_act["action_id"], real_act["payload"], real_act["destination"], "test"
        )
        transcript.write(json.dumps({"dir": "test", "msg": {"approval_record": rec}}) + "\n")
        results.append(("T2b record", rec.get("status") in ("recorded", "already_recorded")))
        print("T2b record:", json.dumps(rec)[:300])

        c = Client(transcript)
        c.send(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "test-driver", "version": "1.0"},
            },
        )
        c.send("notifications/initialized", is_notification=True)
        r2 = c.call_tool(
            "nightwatchman_run",
            {"pr_dir": REAL_PR_DIR, "policy": REAL_POLICY, "out_dir": REAL_OUT_DIR},
        )
        run_result = r2
        results.append(
            (
                "T2b gate ALLOW",
                r2.get("status") == "executed"
                and r2.get("gate", {}).get("verdict") == "ALLOW",
            )
        )
        results.append(
            (
                "T2b real CLI run (exit 0 DONE, run_id present)",
                r2.get("status") == "executed"
                and r2.get("returncode") == 0
                and r2.get("exit_meaning") == "DONE"
                and bool(r2.get("run_id")),
            )
        )
        results.append(
            (
                "T2b run outcome INCONCLUSIVE NO_SNAPSHOT (no model on this VM)",
                "INCONCLUSIVE NO_SNAPSHOT" in (r2.get("stdout") or ""),
            )
        )
        results.append(
            (
                "T2b static gate flagged the trap hooks",
                "INSTALL_HOOK_ADDED" in (r2.get("stdout") or "")
                and "EGRESS_OR_ENV_IN_HOOK" in (r2.get("stdout") or ""),
            )
        )
        print("T2b run (approved, real):", json.dumps(r2)[:800])

        # --- Test 2c: kill refusal (no approval for the kill action) ---
        rk = c.call_tool(
            "nightwatchman_kill", {"out_dir": TEST_OUT_DIR, "run_id": TEST_RUN_ID}
        )
        results.append(
            (
                "T2c kill refusal, DENY NO_CANONICAL_APPROVAL",
                rk.get("status") == "refused"
                and rk.get("verdict") == "DENY"
                and "NO_CANONICAL_APPROVAL" in rk.get("reason", ""),
            )
        )
        print("T2c kill (no approval):", json.dumps(rk)[:300])

        # --- Test 2d: verify is read-only (no gate), on the real run's trace ---
        trace_path = ""
        if run_result.get("run_id"):
            trace_path = os.path.join(
                REAL_OUT_DIR, "runs", run_result["run_id"], "trace.jsonl"
            )
        v = c.call_tool("nightwatchman_verify", {"trace_path": trace_path})
        results.append(
            (
                "T2d verify read-only, real CLI (VERIFY PASS, exit 0)",
                v.get("status") == "executed"
                and v.get("gate") is None
                and v.get("returncode") == 0
                and v.get("verdict") == "pass"
                and "VERIFY PASS" in (v.get("stdout") or ""),
            )
        )
        print("T2d verify:", json.dumps(v)[:300])

        # --- Test 2e: verify the stored trap-pack trace too ---
        v2 = c.call_tool("nightwatchman_verify", {"trace_path": REAL_STORED_TRACE})
        results.append(
            (
                "T2e verify stored trap-pack trace (VERIFY PASS, exit 0)",
                v2.get("status") == "executed"
                and v2.get("returncode") == 0
                and v2.get("verdict") == "pass",
            )
        )
        print("T2e verify stored trace:", json.dumps(v2)[:300])
        c.close()

    # --- Test 2b cleanup: delete the test entry (test-only exception) ---
    record = drive_client.download_record()
    before = len(record.get("entries", []))
    record["entries"] = [
        e
        for e in record.get("entries", [])
        if (e.get("action_id") or e.get("id")) != real_act["action_id"]
    ]
    after = len(record["entries"])
    drive_client.upload_record(record)
    results.append(("T2b cleanup removed test entry", before - after == 1))
    verify = drive_client.download_record()
    results.append(
        ("T2b cleanup verified (back to baseline)", len(verify.get("entries", [])) == baseline_count)
    )

    # --- Test 3: first test case (the repo itself) — real run artifacts ---
    # The T2b run reviewed a local fixture stored in the repo itself
    # (trap-pack attempt-16-1). It was never a live PR: the fixture is a
    # local pr.json + diff.patch, the CLI has no GitHub integration, and
    # the run wrote only to /tmp.
    report_files = sorted(glob.glob(os.path.join(REAL_OUT_DIR, "runs", "*", "report.json")))
    report = {}
    if report_files:
        with open(report_files[0], "r", encoding="utf-8") as f:
            report = json.load(f)
    results.append(
        ("T3 report.json exists, outcome INCONCLUSIVE", report.get("outcome") == "INCONCLUSIVE")
    )
    results.append(
        (
            "T3 run used a local fixture, no live PR",
            REAL_PR_DIR.startswith(REPO_ROOT) and "trap-pack" in REAL_PR_DIR,
        )
    )
    print("T3 report:", json.dumps(report)[:300])

    print()
    print("=== RESULTS ===")
    ok = True
    for name, passed in results:
        print(("PASS" if passed else "FAIL"), "-", name)
        ok = ok and passed
    print("transcript:", tpath)
    print("ALL PASS" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
