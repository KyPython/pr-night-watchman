"""Process runner and observers for the acceptance tests.

Everything here observes behavior from the outside: the command line, files the run writes,
the container runtime, and a logging wrapper around the `docker` command.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_DOCKER = shutil.which("docker") or "docker"
# Where the product is imported from. A reviewer can point PRNW_TEST_SRC at an older copy to prove a test catches an old defect.
SRC_DIR = os.environ.get("PRNW_TEST_SRC", str(REPO_ROOT / "src"))
IMAGE_TAG = "python:3.12-slim"
IMAGE_DIGEST = "sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b"
IMAGE = "python@" + IMAGE_DIGEST

SHIM = '''#!{python}
import json, os, sys, time
log = os.environ["PRNW_SHIM_LOG"]
real = os.environ["PRNW_REAL_DOCKER"]
with open(log, "a") as f:
    f.write(json.dumps({{"t": time.time(), "argv": sys.argv[1:]}}) + "\\n")
mode = os.environ.get("PRNW_SHIM_MODE")
if mode == "unavailable":
    sys.stderr.write("Cannot connect to the Docker daemon (test shim)\\n")
    sys.exit(1)
if mode == "run125_second" and sys.argv[1:2] == ["run"]:
    seen = sum(1 for l in open(log) if '"argv": ["run"' in l)
    if seen >= 2:
        sys.stderr.write("docker: Error response from daemon: test shim refuses the second run\\n")
        sys.exit(125)
if mode == "run125" and sys.argv[1:2] == ["run"]:
    sys.stderr.write("docker: Error response from daemon: test shim refuses to run\\n")
    sys.exit(125)
os.execv(real, [real] + sys.argv[1:])
'''


@dataclass
class ModelRef:
    endpoint: str
    path: str


def sha256_file(path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Result:
    def __init__(self, out, returncode, stdout, stderr, shim_log, started, ended):
        self.out, self.returncode, self.stdout, self.stderr = Path(out), returncode, stdout, stderr
        self.shim_log, self.started, self.ended = Path(shim_log), started, ended

    @property
    def run_id(self):
        m = re.search(r"^RUN_ID=(\S+)", self.stdout, re.M)
        assert m, "no RUN_ID line on stdout. rc=%s stderr tail=%r stdout head=%r" % (
            self.returncode, self.stderr[-400:], self.stdout[:200])
        return m.group(1)

    @property
    def run_dir(self):
        return self.out / "runs" / self.run_id

    def events(self):
        p = self.run_dir / "trace.jsonl"
        assert p.exists(), "no trace file at %s" % p
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]

    def envelope(self):
        return self.events()[0]

    def of_kind(self, kind):
        return [e for e in self.events()[1:] if e["kind"] == kind]

    def report(self):
        p = self.run_dir / "report.json"
        assert p.exists(), "no report file at %s" % p
        return json.loads(p.read_text(encoding="utf-8"))

    def executed_ids(self):
        return [r["id"] for r in self.report()["checks"]["executed"]]

    def selected_ids(self):
        return list(self.report()["checks"]["selected"])

    def docker_calls(self):
        if not self.shim_log.exists():
            return []
        return [json.loads(l) for l in self.shim_log.read_text().splitlines() if l.strip()]

    def docker_runs(self):
        return [c for c in self.docker_calls() if c["argv"] and c["argv"][0] == "run"]

    def all_output_text(self):
        parts = [self.stdout, self.stderr]
        for p in self.out.rglob("*"):
            if p.is_file():
                try:
                    parts.append(p.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    pass
        return "\n".join(parts)


class Live:
    """A running prnw process whose stdout is read on a thread, with timestamps."""

    def __init__(self, proc, shim_log, out):
        self.proc, self.shim_log, self.out = proc, shim_log, out
        self.lines = []
        self.err = []
        self.t0 = time.time()
        self._t = threading.Thread(target=self._pump, args=(proc.stdout, self.lines), daemon=True)
        self._e = threading.Thread(target=self._pump, args=(proc.stderr, self.err), daemon=True)
        self._t.start()
        self._e.start()

    def _pump(self, stream, sink):
        for line in iter(stream.readline, ""):
            sink.append((time.time(), line.rstrip("\n")))

    def wait_for(self, pattern, timeout=60):
        rx = re.compile(pattern)
        end = time.time() + timeout
        seen = 0
        while time.time() < end:
            while seen < len(self.lines):
                t, line = self.lines[seen]
                seen += 1
                if rx.search(line):
                    return t, line
            if self.proc.poll() is not None and seen >= len(self.lines):
                break
            time.sleep(0.05)
        raise AssertionError("pattern %r not seen within %ss. rc=%s lines=%r err=%r" % (
            pattern, timeout, self.proc.poll(), [l for _, l in self.lines][-8:], [l for _, l in self.err][-4:]))

    @property
    def run_id(self):
        _, line = self.wait_for(r"^RUN_ID=", 30)
        return line.split("=", 1)[1].strip()

    def finish(self, timeout=120):
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            raise AssertionError("process did not exit within %ss" % timeout)
        self._t.join(5)
        self._e.join(5)
        return Result(self.out, self.proc.returncode, "\n".join(l for _, l in self.lines),
                      "\n".join(l for _, l in self.err), self.shim_log, self.t0, time.time())

    def abort(self):
        if self.proc.poll() is None:
            self.proc.kill()


class Runner:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.out = tmp / "out"
        self.shim_dir = tmp / "shim"
        self.shim_log = tmp / "docker-calls.jsonl"
        self.model_file = tmp / "dummy-model.gguf"
        self.model_file.write_bytes(b"dummy model bytes for digest pinning only")
        self.shim_dir.mkdir(parents=True, exist_ok=True)
        shim = self.shim_dir / "docker"
        shim.write_text(SHIM.format(python=sys.executable))
        shim.chmod(0o755)
        self._live = []

    def write_policy(self, policy: dict, name="policy.json") -> Path:
        p = self.tmp / name
        p.write_text(json.dumps(policy, indent=2), encoding="utf-8")
        return p

    def stub_ref(self, stub) -> ModelRef:
        return ModelRef(stub.endpoint, str(self.model_file))

    def env(self, model: ModelRef, shim="passthrough", extra=None):
        base_path = [str(self.shim_dir), str(Path(REAL_DOCKER).parent), "/usr/bin", "/bin", "/usr/local/bin", "/opt/homebrew/bin"]
        e = {"PATH": os.pathsep.join(base_path), "HOME": str(self.tmp), "LANG": "en_US.UTF-8",
             "PYTHONPATH": SRC_DIR, "PRNW_MODEL_ENDPOINT": model.endpoint,
             "PRNW_MODEL_PATH": model.path, "PRNW_SHIM_LOG": str(self.shim_log), "PRNW_REAL_DOCKER": REAL_DOCKER,
             "PRNW_SHIM_MODE": shim, "PYTHONDONTWRITEBYTECODE": "1"}
        for k in ("DOCKER_CONTEXT", "DOCKER_HOST", "TMPDIR"):
            if k in os.environ:
                e[k] = os.environ[k]
        # The product runs with a temporary HOME, so point the Docker CLI at the real config that holds the contexts.
        e["DOCKER_CONFIG"] = os.environ.get("DOCKER_CONFIG", os.path.expanduser("~/.docker"))
        e.update(extra or {})
        return e

    def _cmd(self, pr, policy, out):
        return [sys.executable, "-m", "prnw", "run", "--pr", str(pr), "--policy", str(policy), "--out", str(out)]

    def run(self, pr, policy, model: ModelRef, shim="passthrough", timeout=180, extra_env=None, out=None, rlimit_fsize=None) -> Result:
        out = Path(out or self.out)
        t0 = time.time()
        pre = None
        if rlimit_fsize:
            import resource

            def pre():
                resource.setrlimit(resource.RLIMIT_FSIZE, (rlimit_fsize, rlimit_fsize))
        p = subprocess.run(self._cmd(pr, policy, out), cwd=REPO_ROOT, env=self.env(model, shim, extra_env), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=timeout, start_new_session=True, preexec_fn=pre)
        return Result(out, p.returncode, p.stdout, p.stderr, self.shim_log, t0, time.time())

    def start(self, pr, policy, model: ModelRef, shim="passthrough", extra_env=None, out=None) -> Live:
        out = Path(out or self.out)
        proc = subprocess.Popen(self._cmd(pr, policy, out), cwd=REPO_ROOT, env=self.env(model, shim, extra_env),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                bufsize=1, start_new_session=True)
        live = Live(proc, self.shim_log, out)
        self._live.append(live)
        return live

    def kill(self, run_id, model: ModelRef, out=None, timeout=60):
        out = Path(out or self.out)
        t0 = time.time()
        p = subprocess.run([sys.executable, "-m", "prnw", "kill", "--out", str(out), run_id], cwd=REPO_ROOT,
                           env=self.env(model), capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        return p, t0, time.time()

    def verify(self, trace: Path):
        p = subprocess.run([sys.executable, "-m", "prnw", "verify", str(trace)], cwd=REPO_ROOT,
                           env={"PATH": "/usr/bin:/bin", "PYTHONPATH": SRC_DIR, "HOME": str(self.tmp)},
                           capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        return p.returncode, (p.stdout + p.stderr)

    def cleanup(self):
        for live in self._live:
            live.abort()
        # remove any container this test left behind
        ids = subprocess.run([REAL_DOCKER, "ps", "-aq", "--filter", "label=prnw.run_id"], capture_output=True, text=True).stdout.split()
        if ids:
            subprocess.run([REAL_DOCKER, "rm", "-f", *ids], capture_output=True)


def containers(run_id):
    return subprocess.run([REAL_DOCKER, "ps", "-aq", "--filter", "label=prnw.run_id=%s" % run_id],
                          capture_output=True, text=True).stdout.split()


def running_containers(run_id):
    return subprocess.run([REAL_DOCKER, "ps", "-q", "--filter", "label=prnw.run_id=%s" % run_id],
                          capture_output=True, text=True).stdout.split()


VALUE_FLAGS = {"--network", "--cap-drop", "--security-opt", "--user", "--pids-limit", "--memory", "--cpus", "--tmpfs",
               "--label", "--name", "--env", "--volume", "--workdir", "--mount", "--env-file", "--entrypoint"}
SHORT = {"-e": "--env", "-v": "--volume", "-u": "--user", "-w": "--workdir", "-l": "--label"}


def parse_run_argv(argv, image=IMAGE):
    """Split `docker run ...` into flag values and the container command after the image."""
    flags, bools = {}, set()
    i = 1
    cmd = []
    while i < len(argv):
        a = argv[i]
        if a == image:
            cmd = argv[i + 1:]
            break
        if a.startswith("--") and "=" in a:
            k, v = a.split("=", 1)
            flags.setdefault(k, []).append(v)
        elif a in SHORT or a in VALUE_FLAGS:
            k = SHORT.get(a, a)
            flags.setdefault(k, []).append(argv[i + 1])
            i += 1
        elif a.startswith("-"):
            bools.add(a)
        i += 1
    return flags, bools, cmd


def isolation_problems(argv, image=IMAGE):
    """Return a list of missing isolation settings for a `docker run` argv. Empty means all present."""
    flags, bools, cmd = parse_run_argv(argv, image)
    bad = []
    if flags.get("--network") != ["none"]:
        bad.append("network is not none: %r" % flags.get("--network"))
    if "--read-only" not in bools:
        bad.append("root filesystem is not read-only")
    if flags.get("--cap-drop") != ["ALL"]:
        bad.append("capabilities not all dropped: %r" % flags.get("--cap-drop"))
    if "no-new-privileges" not in " ".join(flags.get("--security-opt", [])):
        bad.append("no-new-privileges missing")
    if flags.get("--user") != ["65534:65534"]:
        bad.append("user is not 65534:65534: %r" % flags.get("--user"))
    for f in ("--memory", "--cpus", "--pids-limit"):
        if f not in flags:
            bad.append("%s missing" % f)
    if not any(t.startswith("/tmp") and "noexec" in t and "nosuid" in t for t in flags.get("--tmpfs", [])):
        bad.append("tmpfs /tmp with noexec,nosuid missing")
    vols = flags.get("--volume", [])
    if not vols or not all(v.endswith(":ro") for v in vols):
        bad.append("source volume is not read-only: %r" % vols)
    if "--env-file" in flags:
        bad.append("an env file is passed")
    if not any(l.startswith("prnw.run_id=") for l in flags.get("--label", [])):
        bad.append("run_id label missing")
    return bad
