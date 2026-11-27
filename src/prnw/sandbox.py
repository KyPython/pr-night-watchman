"""Hardened disposable container runner and runner-argv boundary (spec sections 5 & 7, R04)."""
from __future__ import annotations

import re
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .canon import sha256_hex
from .policy import Policy, PolicyInvalid, load_policy_dict
from .redact import redact_text

EXCERPT_LIMIT = 8192
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


class PolicyDenied(Exception):
    """Raised by build_run_argv when check_id, image, snapshot, or run_id violates policy."""


class SandboxUnavailable(Exception):
    """Raised when the container runtime is unreachable or does not hold the pinned image digest."""


@dataclass(frozen=True)
class CheckResult:
    check_id: str
    evidence_kind: str
    argv: tuple[str, ...]
    container_name: str
    exit_code: int | None
    duration_s: float
    timed_out: bool
    oom_killed: bool
    killed: bool
    stdout_excerpt: str
    stderr_excerpt: str
    stdout_sha256: str
    stderr_sha256: str


def _coerce_policy(policy: Policy | dict) -> Policy:
    if isinstance(policy, Policy):
        return policy
    if isinstance(policy, dict):
        try:
            return load_policy_dict(policy)
        except PolicyInvalid as exc:
            raise PolicyDenied(str(exc)) from exc
    raise PolicyDenied("policy must be a Policy or dict")


def build_run_argv(policy, check_id, snapshot, run_id) -> list[str]:
    """Module seam for the runner-argv boundary (spec section 5 & 7).

    Takes only (policy, check_id, snapshot, run_id) — never an argv or environment.
    Builds the isolated `docker run` argument list without starting any process.
    """
    pol = _coerce_policy(policy)

    if not isinstance(check_id, str):
        raise PolicyDenied("check_id must be a string")
    cmap = pol.check_map()
    if check_id not in cmap:
        raise PolicyDenied("check_id not in operator policy: %r" % (check_id,))
    check = cmap[check_id]

    if not isinstance(run_id, str) or not _RUN_ID_RE.match(run_id):
        raise PolicyDenied("invalid run_id: %r" % (run_id,))

    snap_str = str(snapshot) if isinstance(snapshot, (str, Path)) else ""
    if not snap_str or ":" in snap_str or "\x00" in snap_str or "\n" in snap_str:
        raise PolicyDenied("invalid snapshot path: %r" % (snapshot,))

    lim = pol.limits
    argv: list[str] = [
        "docker",
        "run",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user",
        "65534:65534",
        "--memory",
        lim.memory,
        "--cpus",
        str(lim.cpus),
        "--pids-limit",
        str(lim.pids),
        "--tmpfs",
        f"/tmp:rw,noexec,nosuid,size={lim.tmpfs_size}",
        "--volume",
        f"{snap_str}:/work:ro",
        "--workdir",
        "/work",
        "--label",
        f"prnw.run_id={run_id}",
    ]
    for k, v in check.env:
        argv.extend(["-e", f"{k}={v}"])
    argv.append(pol.image)
    argv.extend(check.argv)
    return argv


def runtime_has_image(image_ref: str) -> bool:
    """Return True iff the local Docker runtime is reachable and holds `image_ref` without pulling."""
    try:
        proc = subprocess.run(
            ["docker", "image", "inspect", image_ref],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _inspect_oom_killed(container_name: str) -> bool:
    try:
        proc = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.OOMKilled}}", container_name],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return proc.returncode == 0 and proc.stdout.strip().lower() == "true"
    except (OSError, subprocess.TimeoutExpired):
        return False


def force_remove_container(container_name: str) -> None:
    try:
        subprocess.run(
            ["docker", "rm", "-f", container_name],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def kill_run_containers(run_id: str) -> list[str]:
    """Force-remove all containers carrying label prnw.run_id=<run_id>."""
    try:
        proc = subprocess.run(
            ["docker", "ps", "-aq", "--filter", f"label=prnw.run_id={run_id}"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    ids = [x.strip() for x in proc.stdout.splitlines() if x.strip()]
    if ids:
        subprocess.run(["docker", "rm", "-f", *ids], capture_output=True, text=True, timeout=15, check=False)
    return ids


def run_check_in_sandbox(
    policy: Policy,
    check_id: str,
    *,
    snapshot_dir: str | Path,
    run_id: str,
    cancel_event: threading.Event | None = None,
) -> CheckResult:
    """Execute one policy-allowlisted check inside a disposable isolated container."""
    check = policy.get_check(check_id)
    snap_resolved = str(Path(snapshot_dir).resolve())
    base_argv = build_run_argv(policy, check_id, snap_resolved, run_id)

    cname = f"prnw-{run_id[:16]}-{check.id}-{uuid.uuid4().hex[:8]}".replace("_", "-")
    docker_argv = base_argv[:2] + ["--name", cname] + base_argv[2:]

    t0 = time.monotonic()
    timed_out = False
    killed = False
    oom_killed = False
    raw_out = b""
    raw_err = b""
    exit_code: int | None = None

    try:
        proc = subprocess.Popen(
            docker_argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise SandboxUnavailable("cannot invoke docker: %s" % exc) from exc

    try:
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                killed = True
                force_remove_container(cname)
                break
            if (time.monotonic() - t0) >= check.timeout_s:
                timed_out = True
                force_remove_container(cname)
                break
            time.sleep(0.05)

        if killed or timed_out:
            try:
                raw_out, raw_err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                raw_out, raw_err = proc.communicate()
        else:
            raw_out, raw_err = proc.communicate()
            exit_code = proc.returncode
            err_lower = raw_err.decode("utf-8", errors="replace").lower()
            if exit_code != 0 and (
                "cannot connect to the docker daemon" in err_lower
                or "is the docker daemon running" in err_lower
                or "error during connect" in err_lower
                or "no such image" in err_lower
            ):
                raise SandboxUnavailable(raw_err.decode("utf-8", errors="replace").strip())
            oom_killed = _inspect_oom_killed(cname) or (exit_code == 137 and not killed and not timed_out)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        force_remove_container(cname)

    duration_s = round(time.monotonic() - t0, 3)
    cap = policy.limits.stdout_cap_bytes
    stdout_sha = sha256_hex(raw_out)
    stderr_sha = sha256_hex(raw_err)
    out_text = redact_text(raw_out[:cap].decode("utf-8", errors="replace"))
    err_text = redact_text(raw_err[:cap].decode("utf-8", errors="replace"))

    return CheckResult(
        check_id=check.id,
        evidence_kind=check.kind,
        argv=check.argv,
        container_name=cname,
        exit_code=None if (killed or timed_out) else exit_code,
        duration_s=duration_s,
        timed_out=timed_out,
        oom_killed=oom_killed,
        killed=killed,
        stdout_excerpt=out_text[:EXCERPT_LIMIT],
        stderr_excerpt=err_text[:EXCERPT_LIMIT],
        stdout_sha256=stdout_sha,
        stderr_sha256=stderr_sha,
    )
