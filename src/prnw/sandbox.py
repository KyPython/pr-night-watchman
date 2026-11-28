"""Container runner (spec sections 5 and 7).

`build_run_argv` is the only place a container command is made. It takes a check id, never a command or an
environment, and it starts no process. Containers start only through the `docker` command found on PATH.
"""
import re
import subprocess
import threading
import time

from .policy import ID_RE, IMAGE_RE, SIZE_RE

RUN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}")
WORKDIR = "/work"


class PolicyDenied(Exception):
    pass


class Cancelled(Exception):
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
        p = subprocess.run(["docker", "image", "inspect", image], capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return p.returncode == 0


def _quiet(*args, timeout=30):
    try:
        return subprocess.run(list(args), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None


def remove_container(name: str):
    _quiet("docker", "rm", "-f", name)


def remove_by_label(run_id: str) -> int:
    """Remove every container carrying the run label. Returns how many were found."""
    p = _quiet("docker", "ps", "-aq", "--filter", "label=prnw.run_id=%s" % run_id)
    ids = p.stdout.split() if p and p.returncode == 0 else []
    if ids:
        _quiet("docker", "rm", "-f", *ids)
    return len(ids)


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
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = bytearray(), bytearray()
    readers = [threading.Thread(target=_read, args=(proc.stdout, out, cap_bytes), daemon=True),
               threading.Thread(target=_read, args=(proc.stderr, err, cap_bytes), daemon=True)]
    for t in readers:
        t.start()
    timed_out = False
    try:
        while proc.poll() is None:
            if cancel.is_set():
                # The container may still be being created, so keep removing until the client has exited.
                give_up = time.monotonic() + 5
                while proc.poll() is None and time.monotonic() < give_up:
                    remove_container(name)
                    time.sleep(0.1)
                if proc.poll() is None:
                    proc.kill()
                raise Cancelled()
            if time.monotonic() - t0 > timeout_s:
                timed_out = True
                remove_container(name)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                break
            time.sleep(0.05)
        for t in readers:
            t.join(5)
        if cancel.is_set():
            raise Cancelled()
        oom, launch_error = False, False
        code = proc.returncode if not timed_out else 124
        if not timed_out:
            p = _quiet("docker", "inspect", "-f", "{{.State.OOMKilled}}|{{.State.Error}}", name)
            if p and p.returncode == 0:
                flag, _, state_error = p.stdout.strip().partition("|")
                oom = flag == "true"
                # 125 is the Docker client's own failure; 126 and 127 only count when the runtime reports an error.
                launch_error = code == 125 or (code in (126, 127) and bool(state_error))
            else:
                launch_error = code != 0  # the container was never created
        return {"exit_code": code, "timed_out": timed_out, "oom_killed": oom, "launch_error": launch_error, "stdout": bytes(out),
                "stderr": bytes(err), "duration_s": round(time.monotonic() - t0, 3)}
    finally:
        remove_container(name)
