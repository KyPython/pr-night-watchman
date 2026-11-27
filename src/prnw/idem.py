"""Idempotency (spec section 5, requirement R09)."""
import hashlib
import json
import os
import time
from pathlib import Path

from .canon import canonical

KEYS = ("repo_id", "number", "base_sha", "head_sha", "head_tree_sha", "diff_sha256", "pr_metadata_sha256", "policy_sha256",
        "model_digest", "sandbox_image_digest")
ENVIRONMENTAL = {"MODEL_UNAVAILABLE", "SANDBOX_UNAVAILABLE"}


def key_of(inputs: dict) -> str:
    return hashlib.sha256(canonical({k: inputs.get(k) for k in KEYS})).hexdigest()


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, TypeError, ValueError):
        return False
    return True


def _read(path):
    for _ in range(40):
        try:
            return json.loads(Path(path).read_text())
        except (OSError, ValueError):
            time.sleep(0.025)
    return None


def reusable(rec) -> bool:
    return bool(rec) and rec.get("status") == "finished" and rec.get("terminal_state") == "DONE" \
        and not (set(rec.get("reason_codes") or []) & ENVIRONMENTAL)


def acquire(state_dir: Path, key: str, run_id: str):
    """Return ("new", None), ("attach", record) or ("dedup", record). The caller owns the run only on "new"."""
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / (key + ".json")
    record = {"run_id": run_id, "status": "running", "pid": os.getpid()}
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        existing = _read(path)
        if existing and existing.get("status") == "running" and _alive(existing.get("pid")):
            return "attach", existing
        if reusable(existing):
            return "dedup", existing
        write(state_dir, key, record)
        return "new", None
    with os.fdopen(fd, "w") as handle:
        json.dump(record, handle)
    return "new", None


def write(state_dir: Path, key: str, record: dict):
    path = Path(state_dir) / (key + ".json")
    tmp = path.with_suffix(".tmp%d" % os.getpid())
    tmp.write_text(json.dumps(record))
    os.replace(tmp, path)
