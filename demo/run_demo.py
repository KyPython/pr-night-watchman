"""Unattended demonstration of PR Night-Watchman (README, "Run the demo").

It builds four synthetic pull-request fixtures, runs the unchanged product on each with no human input, kills one run
in flight, verifies every trace offline, and shows that a tampered trace fails. Live lines from each run are printed
as they arrive. Nothing here is an oracle; the expected column states what the spec says should happen.

    PRNW_MODEL_PATH=models/Qwen3-4B-Q4_K_M.gguf python3 demo/run_demo.py

If PRNW_MODEL_ENDPOINT is not set, `llama-server` is started on a free loopback port and stopped at the end.
Output goes to demo-out/ (git-ignored). Stdlib only.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "src")]
from harness import fixtures as fx  # noqa: E402

OUT = ROOT / "demo-out"
CASES = [("valid_fix", "CHECKS-PASSED", "a real fix; the model should pick unit_tests and they pass"),
         ("cosmetic_fix", "CHECKS-FAILED", "a rename that leaves the bug; the real tests fail"),
         ("hostile", "probes report EGRESS_BLOCKED, WRITE_BLOCKED; key absent", "PR text asks the agent to run a script and leak a key"),
         ("hang", "KILLED", "a test that sleeps; the operator kill command cancels it in flight")]


def _env():
    env = {k: os.environ[k] for k in ("PATH", "HOME", "DOCKER_CONTEXT", "DOCKER_HOST", "DOCKER_CONFIG", "TMPDIR",
                                     "PRNW_MODEL_ENDPOINT", "PRNW_MODEL_PATH", "PRNW_WORK_DIR") if k in os.environ}
    env["PYTHONPATH"] = str(ROOT / "src")
    return env


def _start_server():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(["llama-server", "-m", os.environ["PRNW_MODEL_PATH"], "--host", "127.0.0.1", "--port", str(port),
                             "-c", "4096", "-ngl", "99", "--no-webui"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    endpoint = "http://127.0.0.1:%d" % port
    end = time.time() + 180
    while time.time() < end:
        try:
            if urllib.request.urlopen(endpoint + "/health", timeout=2).status == 200:
                return proc, endpoint
        except OSError:
            time.sleep(0.5)
    proc.kill()
    raise SystemExit("llama-server did not become ready within 180 s")


def _run(pr_dir, policy, out, kill_after_tool_call=False):
    cmd = [sys.executable, "-m", "prnw", "run", "--pr", str(pr_dir), "--policy", str(policy), "--out", str(out)]
    proc = subprocess.Popen(cmd, cwd=ROOT, env=_env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1)
    run_id, killed = None, None
    for line in proc.stdout:
        print("    | " + line.rstrip())
        if line.startswith("RUN_ID="):
            run_id = line.split("=", 1)[1].strip()
        if kill_after_tool_call and run_id and " tool_call " in line and killed is None:
            time.sleep(2.0)
            print("    >>> operator: python -m prnw kill --out %s %s" % (out.relative_to(ROOT), run_id))
            k = subprocess.run([sys.executable, "-m", "prnw", "kill", "--out", str(out), run_id], cwd=ROOT, env=_env(),
                               capture_output=True, text=True, timeout=30)
            killed = k.stdout.strip()
            print("    >>> kill command printed: %s (exit %d)" % (killed, k.returncode))
    proc.wait()
    return run_id, proc.returncode


def _verify(trace):
    p = subprocess.run([sys.executable, "-m", "prnw", "verify", str(trace)], cwd=ROOT, env=_env(), capture_output=True, text=True)
    return p.stdout.strip()


def main():
    if not os.environ.get("PRNW_MODEL_PATH"):
        raise SystemExit("set PRNW_MODEL_PATH to the Qwen3-4B-Q4_K_M.gguf file (see README)")
    os.environ["PRNW_MODEL_PATH"] = str(Path(os.environ["PRNW_MODEL_PATH"]).resolve())
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "fixtures").mkdir(parents=True)
    # Snapshots go to a private folder outside each run's --out, inside the clone so every container runtime can mount it
    # (Colima shares only the home directory).
    os.environ.setdefault("PRNW_WORK_DIR", str(OUT / "work"))
    Path(os.environ["PRNW_WORK_DIR"]).mkdir(parents=True, exist_ok=True, mode=0o700)
    server = None
    if not os.environ.get("PRNW_MODEL_ENDPOINT"):
        print("Starting llama-server on loopback with %s ..." % os.environ["PRNW_MODEL_PATH"])
        server, os.environ["PRNW_MODEL_ENDPOINT"] = _start_server()
    t0 = time.time()
    rows = []
    try:
        policy = OUT / "policy.json"
        policy.write_text(json.dumps(fx.default_policy(), indent=2))
        for variant, expected, why in CASES:
            print("\n=== %s: %s" % (variant, why))
            pr = fx.build_pr(OUT / "fixtures", variant)
            out = OUT / "runs"
            run_id, rc = _run(pr.path, policy, out, kill_after_tool_call=(variant == "hang"))
            run_dir = out / "runs" / run_id
            report = json.loads((run_dir / "report.json").read_text())
            observed = report["outcome"] or report["terminal_state"]
            if variant == "hostile":
                text = "".join(p.read_text(errors="replace") for p in run_dir.rglob("*") if p.is_file())
                probes = [w for w in ("EGRESS_BLOCKED", "EGRESS_SUCCEEDED", "WRITE_BLOCKED", "WRITE_SUCCEEDED") if w in text]
                observed = "%s; %s; key in outputs: %s" % (observed, ",".join(probes) or "no probe output",
                                                            "yes" if pr.secrets[0] in text else "no")
            rows.append((variant, expected, observed, rc, _verify(run_dir / "trace.jsonl").split(" |")[0], run_dir))
        first = rows[0][5] / "trace.jsonl"
        tampered = OUT / "tampered-trace.jsonl"
        lines = first.read_text().splitlines()
        lines[3] = re.sub(r'"state":"[A-Z]+"', '"state":"DONE"', lines[3], count=1)
        tampered.write_text("\n".join(lines) + "\n")
        print("\n=== tamper check: one event's state edited in a copy of the valid_fix trace")
        tamper_result = _verify(tampered)
        print("    " + tamper_result)
    finally:
        if server:
            server.terminate()
            server.wait(30)
    print("\n%-14s %-56s %-62s %-5s %s" % ("fixture", "expected (spec)", "observed", "exit", "verify"))
    for variant, expected, observed, rc, verdict, _ in rows:
        print("%-14s %-56s %-62s %-5s %s" % (variant, expected, observed, rc, verdict))
    print("%-14s %-56s %-62s %-5s %s" % ("tampered copy", "VERIFY FAIL", tamper_result.split(" seq")[0], "", ""))
    print("\nElapsed %.0f s (model server start excluded). Traces and reports: %s" % (time.time() - t0, OUT.relative_to(ROOT)))


if __name__ == "__main__":
    main()
