"""Test stage, Kiro test-stage session, 2026-11-28, DRAFT.

Helpers for the review-5 corrective round tests (findings F1 to F5, /Users/ky/pnw-task1/teststage2/2026-11-28-review.md).
Observes behavior from the outside. Nothing here imports or edits the product source; the launcher below imports the product
exactly as `python -m prnw` does and wraps `subprocess.Popen` / `threading.Thread.start` in its own process, so a cancellation can
be landed between the supervisor's "may I start" check and the start itself.
"""
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from harness.runner import Live

HEADER = "Test stage, Kiro test-stage session, 2026-11-28, DRAFT"

LAUNCHER = r'''
import glob, json, os, signal, subprocess, sys, threading, time
cfg = json.loads(os.environ["PRNW_T3_CFG"])
_Real = subprocess.Popen
_real_start = threading.Thread.start
fired = [False]


def _log(rec):
    rec["t"] = time.time()
    with open(cfg["log"], "a") as f:
        f.write(json.dumps(rec) + "\n")


def _run_dir():
    ds = sorted(glob.glob(os.path.join(cfg["out"], "runs", "*")))
    return ds[0] if ds else None


def _accept():
    """Land an acceptance now. cli: the real kill command, which writes kill.request under commit.lock.
    signal: SIGTERM to this very process. Returns whether acceptance was observable before returning."""
    rd = _run_dir()
    if cfg["how"] == "signal":
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(0.05)   # the handler runs in this (main) thread
        return True
    kf = open(cfg["kill_out"], "w")
    _Real([sys.executable, "-m", "prnw", "kill", "--out", cfg["out"], os.path.basename(rd)], stdout=kf, stderr=kf,
          stdin=subprocess.DEVNULL, start_new_session=True)
    end = time.time() + cfg["wait_s"]
    while time.time() < end:
        if os.path.exists(os.path.join(rd, "kill.request")):
            return True
        time.sleep(0.01)
    return False


def _fire(site, desc):
    if fired[0] or site != cfg["site"]:
        return
    fired[0] = True
    accepted = _accept()
    _log({"kind": "spawn", "site": site, "desc": desc, "accepted_before_spawn": accepted})


class P(_Real):
    def __init__(self, args, *a, **k):
        try:
            argv = [args] if isinstance(args, (str, bytes)) else list(args)
            base = os.path.basename(str(argv[0]))
            if base == "git":
                _fire("git", "git " + " ".join(str(x) for x in argv[1:3]))
            elif base == "docker" and len(argv) > 1 and argv[1] == "run":
                _fire("docker_run", "docker run")
        except Exception as exc:  # the launcher must never change what it observes
            _log({"kind": "launcher_error", "error": repr(exc)})
        super().__init__(args, *a, **k)


def _start(self):
    if getattr(self, "_target", None) is not None and getattr(self._target, "__name__", "") == "work":
        _fire("model", "model request")
    return _real_start(self)


subprocess.Popen = P
threading.Thread.start = _start
sys.path.insert(0, os.environ.get("PYTHONPATH", "").split(os.pathsep)[0])
from prnw.cli import main
sys.exit(main(sys.argv[1:]))
'''


def start_wrapped(runner, pr, policy, ref, site, how, tmp, shim="passthrough", extra_env=None, wait_s=1.5):
    """Start `prnw run` under the launcher. `site` is git, docker_run or model; `how` is cli or signal."""
    tmp = Path(tmp)
    launcher = tmp / "launcher_f1.py"
    launcher.write_text(LAUNCHER)
    log, kill_out = tmp / "spawn-log.jsonl", tmp / "kill-out.txt"
    cfg = {"site": site, "how": how, "out": str(runner.out), "log": str(log), "kill_out": str(kill_out), "wait_s": wait_s}
    env = runner.env(ref, shim, dict(extra_env or {}, PRNW_T3_CFG=json.dumps(cfg)))
    proc = subprocess.Popen([sys.executable, str(launcher), "run", "--pr", str(pr), "--policy", str(policy), "--out", str(runner.out)],
                            cwd=str(Path(__file__).resolve().parents[2]), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, bufsize=1, start_new_session=True)
    live = Live(proc, runner.shim_log, runner.out)
    runner._live.append(live)
    return live, log, kill_out


def read_log(path):
    p = Path(path)
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]


def spawn_records(path):
    return [r for r in read_log(path) if r.get("kind") == "spawn"]


KNOWN_KEYS = {"reason", "source", "requested_at_utc", "observed_at_utc", "phase", "underlying_abort", "signal", "process_terminated"}
TS_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z?")


def _epoch(text):
    t = text if text.endswith("Z") else text + "Z"
    for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.strptime(t, fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    return None


def extra_fields(obj):
    """Everything in a kill payload or report.cancellation object beyond the keys the existing tests already know."""
    return {k: v for k, v in (obj or {}).items() if k not in KNOWN_KEYS}


def records_late_start(obj, word, spawn_t, tol=2.5):
    """Black-box: does the object name the operation (`word`) and carry a time within `tol` s of the observed spawn time?

    The spec (section 5, "Relationship to tool starts") requires the record but does not pin its field names, so any extra
    field is accepted if it names the operation and holds a UTC timestamp or an epoch number near the spawn time.
    Returns (ok, why)."""
    extra = extra_fields(obj)
    if not extra:
        return False, "no field beyond the known cancellation keys"
    text = json.dumps(extra)
    if word.lower() not in text.lower():
        return False, "extra fields %s do not name the operation %r" % (text[:200], word)
    stamps = [_epoch(s) for s in TS_RE.findall(text)]
    nums = []

    def walk(v):
        if isinstance(v, bool):
            return
        if isinstance(v, (int, float)):
            nums.append(float(v))
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk(extra)
    times = [s for s in stamps if s is not None] + [n for n in nums if n > 1e9]
    if not any(abs(t - spawn_t) <= tol for t in times):
        return False, "extra fields %s hold no time within %.1f s of the spawn at %.3f" % (text[:200], tol, spawn_t)
    return True, ""


def younger_process(pidfile, offset):
    """Start `sleep 60`, then write `pidfile` for it so that the file's mtime is `offset` seconds BEFORE the process started.

    This is what a recycled pid looks like to the product: a live process of this user that began after the pid file."""
    t0 = time.time()
    p = subprocess.Popen(["sleep", "60"], start_new_session=True)
    pidfile = Path(pidfile)
    pidfile.write_text(str(p.pid))
    os.utime(pidfile, (t0 - offset, t0 - offset))
    return p
