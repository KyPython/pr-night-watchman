"""Idempotency (spec section 5, requirement R09)."""
import fcntl
import hashlib
import json
import os
import time
from pathlib import Path

from .canon import canonical

KEYS = ("repo_id", "number", "base_sha", "head_sha", "head_tree_sha", "diff_sha256", "pr_metadata_sha256", "policy_sha256",
        "model_digest", "prompt_version", "sandbox_image_digest")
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


def acquire(state_dir: Path, key: str, run_id: str, runs_dir: Path):
    """Return ("new", None), ("attach", record) or ("dedup", record). The caller owns the run only on "new".

    Reading, deciding and writing happen under one exclusive lock, so two triggers can never both become the owner.
    """
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    with open(state_dir / (key + ".lock"), "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            existing = _read(state_dir / (key + ".json"))
            if existing and existing.get("status") == "running" and _alive(existing.get("pid")):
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
