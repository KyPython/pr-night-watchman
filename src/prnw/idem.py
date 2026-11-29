"""Idempotency (spec section 5, requirement R09).

R09/R10: a run with an accepted cancellation carries a `cancelling` marker in its state record. A trigger that meets it is
refused ("cancelling"), and never attaches to the run, restarts it or overlaps it.
"""
import fcntl
import hashlib
import json
import os
import time
from pathlib import Path

from . import proc
from .canon import canonical

KEYS = ("repo_id", "number", "base_sha", "head_sha", "head_tree_sha", "diff_sha256", "pr_metadata_sha256", "policy_sha256",
        "model_digest", "prompt_version", "prompt_sha256", "sandbox_image_digest")
ENVIRONMENTAL = {"MODEL_UNAVAILABLE", "SANDBOX_UNAVAILABLE"}


def key_of(inputs: dict) -> str:
    return hashlib.sha256(canonical({k: inputs.get(k) for k in KEYS})).hexdigest()


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True
    except (OSError, TypeError, ValueError):
        return False
    return True


def _supervisor_not_gone(rec, runs_dir) -> bool:
    """R10: is the recorded supervisor still the supervisor? `_alive` only says some process has that pid, which a recycled
    pid satisfies. The identity check rests on the lock the supervisor holds on its pid file. "unknown" fails closed (not gone)."""
    run_dir = Path(runs_dir) / str(rec.get("run_id"))
    return proc.identify(rec.get("pid"), run_dir / "supervisor.pid") != "gone"


def _read(path):
    for _ in range(40):
        try:
            return json.loads(Path(path).read_text())
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            time.sleep(0.025)
    return None


def reusable(rec, runs_dir) -> bool:
    """A finished DONE run whose reason is not environmental, and whose recorded report still exists."""
    if not rec or rec.get("status") != "finished" or rec.get("terminal_state") != "DONE":
        return False
    if set(rec.get("reason_codes") or []) & ENVIRONMENTAL:
        return False
    return (Path(runs_dir) / str(rec.get("run_id")) / "report.json").is_file()


def _cancelling(rec, runs_dir) -> bool:
    """True if the recorded run has an accepted cancellation and its supervisor is not confirmed gone (fail closed)."""
    run_dir = Path(runs_dir) / str(rec.get("run_id"))
    if not (rec.get("cancelling") or (run_dir / "kill.request").exists()):
        return False
    return proc.identify(rec.get("pid"), run_dir / "supervisor.pid") != "gone"


def mark_cancelling(state_dir: Path, key: str, run_id: str) -> bool:
    """R10: publish the cancelling marker in the run's state record, under the same lock the handshake uses."""
    state_dir = Path(state_dir)
    try:
        with open(state_dir / (key + ".lock"), "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                rec = _read(state_dir / (key + ".json"))
                if not rec or rec.get("run_id") != run_id or rec.get("status") != "running":
                    return False
                rec["cancelling"] = True
                write(state_dir, key, rec)
                return True
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
    except OSError:
        return False


def acquire(state_dir: Path, key: str, run_id: str, runs_dir: Path):
    """Return ("new", None), ("attach", record), ("dedup", record) or ("cancelling", record).

    The caller owns the run only on "new".

    Reading, deciding and writing happen under one exclusive lock, so two triggers can never both become the owner.
    """
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    with open(state_dir / (key + ".lock"), "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            existing = _read(state_dir / (key + ".json"))
            if existing and existing.get("status") == "running" and _alive(existing.get("pid")) and _supervisor_not_gone(existing, runs_dir):
                if _cancelling(existing, runs_dir):
                    return "cancelling", existing
                return "attach", existing
            if reusable(existing, runs_dir):
                return "dedup", existing
            write(state_dir, key, {"run_id": run_id, "status": "running", "pid": os.getpid()})
            return "new", None
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def write(state_dir: Path, key: str, record: dict):
    path = Path(state_dir) / (key + ".json")
    tmp = path.with_suffix(".tmp%d" % os.getpid())
    tmp.write_text(json.dumps(record))
    os.replace(tmp, path)
