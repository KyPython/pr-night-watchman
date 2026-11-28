"""Container runner (spec sections 5 and 7).

`build_run_argv` is the only place a container command is made. It takes a check id, never a command or an
environment, and it starts no process. Containers start only through the `docker` command found on PATH.
"""
import json
import re
import subprocess
import threading
import time

from . import proc
from . import proc as proc_mod
from .policy import ID_RE, IMAGE_RE, SIZE_RE
from .proc import Cancelled

RUN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}")
WORKDIR = "/work"


class PolicyDenied(Exception):
    pass


def build_run_argv(policy, check_id, snapshot, run_id):
    if not isinstance(policy, dict):
        raise PolicyDenied("the policy is not a mapping")
    image = policy.get("image")
    if not isinstance(image, str) or not IMAGE_RE.fullmatch(image):
        raise PolicyDenied("the policy image is not a digest reference")
    if not isinstance(check_id, str) or not ID_RE.fullmatch(check_id):
        raise PolicyDenied("the check id is not a valid identifier")
    check = next((c for c in policy.get("checks", []) if isinstance(c, dict) and c.get("id") == check_id), None)
    if check is None:
        raise PolicyDenied("the check %r is not in the policy" % check_id)
    if not isinstance(run_id, str) or not RUN_RE.fullmatch(run_id):
        raise PolicyDenied("the run id is not valid")
    if not isinstance(snapshot, str) or not snapshot or any(ch in snapshot for ch in ":\n\r\x00"):
        raise PolicyDenied("the snapshot path is not valid")
    lim = policy.get("limits")
    if not isinstance(lim, dict):
        raise PolicyDenied("the policy has no limits")
    for key in ("memory", "tmpfs_size"):
        if not isinstance(lim.get(key), str) or not SIZE_RE.fullmatch(lim[key]):
            raise PolicyDenied("limits.%s is not a plain size" % key)
    cpus, pids = lim.get("cpus"), lim.get("pids")
    if isinstance(cpus, bool) or not isinstance(cpus, (int, float)) or not 0 < cpus <= 64:
        raise PolicyDenied("limits.cpus is not a number between 0 and 64")
    if isinstance(pids, bool) or not isinstance(pids, (int, float)) or int(pids) < 1:
        raise PolicyDenied("limits.pids must be at least 1")
    argv = ["docker", "run", "--pull=never", "--name", "prnw-%s-%s" % (run_id, check_id), "--label", "prnw.run_id=%s" % run_id,
            "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user", "65534:65534",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=%s" % lim["tmpfs_size"], "--cpus=%s" % lim["cpus"],
            "--memory=%s" % lim["memory"], "--pids-limit=%d" % int(lim["pids"]), "-v", "%s:%s:ro" % (snapshot, WORKDIR),
            "-w", WORKDIR]
    for key, value in check.get("env", {}).items():
        argv += ["-e", "%s=%s" % (key, value)]
    return argv + [image] + list(check["argv"])


def container_name(run_id, check_id):
    return "prnw-%s-%s" % (run_id, check_id)


def image_available(image: str) -> bool:
    try:
        p = proc.run(["docker", "image", "inspect", image], timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return p.returncode == 0


def _quiet(*args, timeout=30, cancellable=False):
    """A docker call whose result the caller only reads. Cleanup calls are never cancellable: they run because of a cancel."""
    try:
        p = proc.run(list(args), timeout=timeout, cancellable=cancellable)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return subprocess.CompletedProcess(p.args, p.returncode, p.stdout.decode("utf-8", errors="replace"),
                                       p.stderr.decode("utf-8", errors="replace"))


def remove_container(name: str):
    _quiet("docker", "rm", "-f", name, timeout=5)


LABEL_TIMEOUT_S = 2.0  # per docker call in remove_by_label; the kill command lowers it to fit its own budget


def remove_by_label(run_id: str) -> int:
    """Remove every container carrying the run label. Returns how many were found. Each docker call is bounded."""
    p = _quiet("docker", "ps", "-aq", "--filter", "label=prnw.run_id=%s" % run_id, timeout=LABEL_TIMEOUT_S)
    ids = p.stdout.split() if p and p.returncode == 0 else []
    if ids:
        _quiet("docker", "rm", "-f", *ids, timeout=LABEL_TIMEOUT_S)
    return len(ids)


NEVER_STARTED = "0001-01-01T00:00:00Z"


def inspect_state(name):
    """The container's recorded state, or None if the runtime has no such container. Tried twice."""
    for _ in range(2):
        p = _quiet("docker", "inspect", "-f", "{{json .State}}", name, timeout=15, cancellable=True)
        if p and p.returncode == 0:
            try:
                return json.loads(p.stdout)
            except ValueError:
                return None
        if p and "No such" in (p.stderr or ""):
            return None
        time.sleep(0.2)
    return None


def classify(code, state):
    """Return (launch_error, oom_killed). A check's own exit code is trusted whenever its container actually ran.

    A launch failure is proven only by the runtime: a container that never started, or one with a recorded error.
    With no container at all, only the Docker client's own failure codes (125 to 127) count as a launch failure.
    """
    if state is None:
        return code in (125, 126, 127), False
    started = state.get("StartedAt") not in (None, "", NEVER_STARTED)
    return (not started) or bool(state.get("Error")), bool(state.get("OOMKilled"))


def _read(stream, sink, cap):
    try:
        while True:
            chunk = stream.read(4096)
            if not chunk:
                return
            room = cap - len(sink)
            if room > 0:
                sink.extend(chunk[:room])
    except (OSError, ValueError):
        return


def run_check(argv, name, timeout_s, cap_bytes, cancel):
    """Run one container to completion, a timeout or a cancel. Returns a dict. Raises Cancelled after cleaning up."""
    t0 = time.monotonic()
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    out, err = bytearray(), bytearray()
    readers = [threading.Thread(target=_read, args=(proc.stdout, out, cap_bytes), daemon=True),
               threading.Thread(target=_read, args=(proc.stderr, err, cap_bytes), daemon=True)]
    for t in readers:
        t.start()
    timed_out = False
    try:
        while proc.poll() is None:
            if cancel.is_set():
                # The container may still be being created, so keep removing until the client has exited. Each removal
                # is bounded, and the client is killed after 2 s, so a hung runtime cannot hold the run past its kill bound.
                give_up = time.monotonic() + 2
                while proc.poll() is None and time.monotonic() < give_up:
                    _quiet("docker", "rm", "-f", name, timeout=1)
                    time.sleep(0.1)
                if proc.poll() is None:
                    proc_mod.kill_group(proc)
                raise Cancelled()
            if time.monotonic() - t0 > timeout_s:
                timed_out = True
                # Bounded like the cancel branch, and a kill that lands during this cleanup is acted on at once.
                _quiet("docker", "rm", "-f", name, timeout=2)
                give_up = time.monotonic() + 3
                while proc.poll() is None and time.monotonic() < give_up and not cancel.is_set():
                    time.sleep(0.05)
                if proc.poll() is None:
                    proc_mod.kill_group(proc)
                if cancel.is_set():
                    raise Cancelled()
                break
            time.sleep(0.05)
        for t in readers:
            t.join(5)
        if cancel.is_set():
            raise Cancelled()
        oom, launch_error = False, False
        code = proc.returncode if not timed_out else 124
        if not timed_out:
            launch_error, oom = classify(code, inspect_state(name))
        return {"exit_code": code, "timed_out": timed_out, "oom_killed": oom, "launch_error": launch_error, "stdout": bytes(out),
                "stderr": bytes(err), "duration_s": round(time.monotonic() - t0, 3)}
    finally:
        _quiet("docker", "rm", "-f", name, timeout=1 if cancel.is_set() else 5)
