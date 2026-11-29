"""Test stage, written by a Kiro test-stage session, 2026-11-28, DRAFT.

Helpers for the tests of the call 10 specification changes (docs/spec.md, DRAFT). Observes behavior from the outside.
"""
import hashlib
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from harness.runner import REAL_DOCKER, REPO_ROOT, SRC_DIR, Result

HEADER = "Test stage, written by a Kiro test-stage session, 2026-11-28, DRAFT"
CLEANUP_STATES = {"NONE_LAUNCHED", "NOT_CREATED", "REMOVED_VERIFIED", "ABSENT_VERIFIED", "REMAINING", "NOT_VERIFIED", "NOT_ATTEMPTED"}
CLEANUP_RE = re.compile(r"^CLEANUP containers=(\w+) work_dir=(\w+)\s*$", re.M)


class RawStub:
    """A model stand-in that keeps the exact request body bytes it receives."""

    def __init__(self, content, delay=0.0):
        self.content, self.delay, self.bodies = content, delay, []
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                stub.bodies.append(body)
                if stub.delay:
                    time.sleep(stub.delay)
                data = json.dumps({"choices": [{"message": {"role": "assistant", "content": stub.content}}], "usage": {}}).encode()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def endpoint(self):
        return "http://127.0.0.1:%d" % self.server.server_address[1]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def all_text(root: Path) -> str:
    parts = []
    for p in Path(root).rglob("*"):
        if p.is_file() and not p.is_symlink():
            try:
                parts.append(p.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
    return "\n".join(parts)


def sparse_file(path: Path, size: int):
    with open(path, "wb") as f:
        f.truncate(size)


# ---- shims. They replace the runner's docker shim and add a git shim in the same directory. ----

DOCKER_SHIM = '''#!{python}
import json, os, sys, time
log = os.environ["PRNW_SHIM_LOG"]; real = os.environ["PRNW_REAL_DOCKER"]
with open(log, "a") as f:
    f.write(json.dumps({{"t": time.time(), "argv": sys.argv[1:]}}) + "\\n")
mode = os.environ.get("PRNW_C10_MODE", "")
sub = sys.argv[1] if len(sys.argv) > 1 else ""
if mode == "phantom_run" and sub == "run":      # the client reports success, the runtime never created a container
    sys.exit(0)
if mode == "phantom_second" and sub == "run":
    n = sum(1 for l in open(log) if '"argv": ["run"' in l)
    if n >= 2:
        sys.exit(0)
if mode == "inspect_fails" and sub == "inspect" and "-f" in sys.argv:   # the runtime cannot be queried about the container
    sys.stderr.write("Cannot connect to the Docker daemon (test shim)\\n"); sys.exit(1)
if mode == "hang_run" and sub == "run":          # the supervisor's own step timeout fires; no container exists
    time.sleep(120)
if mode == "hang_run_phase" and sub == "run":
    time.sleep(120)
os.execv(real, [real] + sys.argv[1:])
'''

GIT_SHIM = '''#!/bin/sh
# stalls `git diff`, passes everything else to the real git
for a in "$@"; do
  if [ "$a" = "diff" ] && [ -n "@STALL@" ]; then
    echo stalled > "@STALL@"
    sleep 120
  fi
done
exec "@REALGIT@" "$@"
'''


def install_shims(runner, git_stall=""):
    """The git shim has its values baked in, because the supervisor runs git with a scrubbed environment."""
    d = runner.shim_dir
    (d / "docker").write_text(DOCKER_SHIM.format(python=sys.executable))
    (d / "docker").chmod(0o755)
    (d / "git").write_text(GIT_SHIM.replace("@STALL@", str(git_stall)).replace("@REALGIT@", real_git()))
    (d / "git").chmod(0o755)


def real_git():
    for p in ("/usr/bin/git", "/opt/homebrew/bin/git", "/usr/local/bin/git"):
        if os.path.exists(p):
            return p
    raise RuntimeError("git not found")


def mode_env(mode="", **extra):
    e = {"PRNW_C10_MODE": mode, "PRNW_C10_REAL_GIT": real_git()}
    e.update(extra)
    return e


def kill_cli(runner, run_id, ref, out=None, timeout=60):
    return runner.kill(run_id, ref, out=out, timeout=timeout)


def pid_of(live_or_run_dir, runner=None):
    p = Path(live_or_run_dir) / "supervisor.pid"
    end = time.time() + 10
    while time.time() < end and not p.exists():
        time.sleep(0.05)
    return int(p.read_text().strip())


def wait_file(path, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if Path(path).exists():
            return True
        time.sleep(0.05)
    return False


def cleanup_line(text):
    m = CLEANUP_RE.search(text or "")
    return (m.group(1), m.group(2)) if m else None


def docker_ps_absent(run_id, within=5.0):
    """Verified absence: a successful `docker ps -a` filtered on the label that shows nothing, within `within` s."""
    end = time.time() + within
    while True:
        p = subprocess.run([REAL_DOCKER, "ps", "-aq", "--filter", "label=prnw.run_id=%s" % run_id], capture_output=True, text=True)
        if p.returncode == 0 and not p.stdout.split():
            return True
        if time.time() > end:
            return False
        time.sleep(0.1)


_FILLER = {}   # read-end fd -> number of test-generated filler bytes at the head of that pipe


def start_with_blocked_stdout(runner, pr, policy, ref, extra_env=None):
    """Start `prnw run` with a full stdout pipe, so the supervisor blocks on its first line (RUN_ID=) after the handshake.

    Returns (proc, read_end_fd). Call drain() to let it go on.
    """
    import fcntl
    r, w = os.pipe()
    fl = fcntl.fcntl(w, fcntl.F_GETFL)
    fcntl.fcntl(w, fcntl.F_SETFL, fl | os.O_NONBLOCK)
    # Newline-only filler: every filler byte ends a line, so the product's first line (RUN_ID=) starts on its own line.
    # The exact count is recorded and drain() drops exactly that many leading bytes before the output is parsed.
    filler = 0
    try:
        while True:
            filler += os.write(w, b"\n" * 4096)
    except BlockingIOError:
        pass
    _FILLER[r] = filler
    fcntl.fcntl(w, fcntl.F_SETFL, fl)
    p = subprocess.Popen(runner._cmd(pr, policy, runner.out), cwd=REPO_ROOT, env=runner.env(ref, "passthrough", extra_env),
                         stdin=subprocess.DEVNULL, stdout=w, stderr=subprocess.PIPE, start_new_session=True)
    os.close(w)
    return p, r


def drain(r_fd):
    chunks = []
    skip = [_FILLER.pop(r_fd, 0)]   # filler bytes still to drop from the head of the stream

    def pump():
        try:
            while True:
                b = os.read(r_fd, 65536)
                if not b:
                    return
                if skip[0]:
                    n = min(skip[0], len(b))
                    skip[0] -= n
                    b = b[n:]
                if b:
                    chunks.append(b)
        except OSError:
            return
    t = threading.Thread(target=pump, daemon=True)
    t.start()
    return chunks, t


def wait_run_dir(out, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        runs = Path(out) / "runs"
        if runs.is_dir():
            ds = [d for d in runs.iterdir() if (d / "supervisor.pid").exists()]
            if ds:
                return ds[0]
        time.sleep(0.05)
    raise AssertionError("no run directory with a pid appeared under %s" % out)


def result_of(runner, proc, out_text, err_text, run_dir_out=None):
    return Result(run_dir_out or runner.out, proc.returncode, out_text, err_text, runner.shim_log, time.time(), time.time())


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def reap(pid):
    for sig in (signal.SIGCONT, signal.SIGKILL):
        try:
            os.kill(pid, sig)
        except OSError:
            pass
