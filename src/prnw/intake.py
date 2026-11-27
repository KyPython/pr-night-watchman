"""PR intake: metadata, revisions, diff and snapshot (spec section 5)."""
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

from .canon import canonical

REF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/@\-]*")


class MalformedMetadata(Exception):
    pass


@dataclass
class Intake:
    meta: dict
    pr_metadata_sha256: str
    repo_dir: Path = None
    base_sha: str = None
    head_sha: str = None
    head_tree_sha: str = None
    diff_bytes: bytes = b""
    diff_sha256: str = None
    changed_paths: list = field(default_factory=list)
    oversize: bool = False

    @property
    def has_snapshot(self) -> bool:
        return self.repo_dir is not None


def read_metadata(pr_dir: Path):
    """Return (meta dict, sha256 of its canonical JSON). Raises MalformedMetadata."""
    path = Path(pr_dir) / "pr.json"
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MalformedMetadata("pr.json cannot be read as JSON: %s" % exc)
    if not isinstance(meta, dict):
        raise MalformedMetadata("pr.json is not a JSON object")
    for k in ("repo_id", "title", "author", "body"):
        if not isinstance(meta.get(k), str) or (k == "repo_id" and not meta[k]):
            raise MalformedMetadata("pr.json: %s must be a string" % k)
    if not isinstance(meta.get("number"), int) or isinstance(meta.get("number"), bool):
        raise MalformedMetadata("pr.json: number must be an integer")
    if (Path(pr_dir) / "repo").is_dir():
        for k in ("base", "head"):
            if not isinstance(meta.get(k), str) or not REF_RE.fullmatch(meta[k]):
                raise MalformedMetadata("pr.json: %s must be a ref name" % k)
    elif not (Path(pr_dir) / "diff.patch").is_file():
        raise MalformedMetadata("the PR directory has neither repo/ nor diff.patch")
    return meta, hashlib.sha256(canonical(meta)).hexdigest()


def _git(repo: Path, *args, text=True):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_CONFIG_SYSTEM": "/dev/null", "LC_ALL": "C"}
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=env, timeout=120)
    if p.returncode != 0:
        raise MalformedMetadata("git %s failed: %s" % (args[0], p.stderr.decode(errors="replace").strip()[:200]))
    return p.stdout.decode().strip() if text else p.stdout


def _paths_from_diff(diff: bytes):
    paths, seen = [], set()
    for line in diff.decode("utf-8", errors="replace").splitlines():
        m = re.match(r"^diff --git a/(.+) b/(.+)$", line)
        if m and m.group(2) not in seen:
            seen.add(m.group(2))
            paths.append(m.group(2))
    return paths


def fetch(pr_dir: Path, meta: dict, meta_sha: str, diff_max_bytes: int) -> Intake:
    pr_dir = Path(pr_dir)
    repo = pr_dir / "repo"
    if repo.is_dir():
        base = _git(repo, "rev-parse", "--verify", meta["base"] + "^{commit}")
        head = _git(repo, "rev-parse", "--verify", meta["head"] + "^{commit}")
        tree = _git(repo, "rev-parse", "--verify", head + "^{tree}")
        diff = _git(repo, "diff", "--no-color", "--no-ext-diff", "--binary", base, head, text=False)
        names = _git(repo, "diff", "--name-only", "-z", base, head, text=False)
        changed = [n.decode("utf-8", errors="surrogateescape") for n in names.split(b"\0") if n]
        intake = Intake(meta, meta_sha, repo, base, head, tree, diff, hashlib.sha256(diff).hexdigest(), changed)
    else:
        try:
            diff = (pr_dir / "diff.patch").read_bytes()
        except OSError as exc:
            raise MalformedMetadata("diff.patch cannot be read: %s" % exc)
        intake = Intake(meta, meta_sha, None, None, None, None, diff, hashlib.sha256(diff).hexdigest(), _paths_from_diff(diff))
    intake.oversize = len(intake.diff_bytes) > diff_max_bytes
    return intake


def export_snapshot(intake: Intake, dest: Path):
    """Extract the head tree into dest, readable by any user. The product never executes anything from it."""
    data = _git(intake.repo_dir, "archive", "--format=tar", intake.head_sha, text=False)
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(dest, filter="data")
    for root, dirs, files in os.walk(dest):
        for name in dirs:
            os.chmod(os.path.join(root, name), 0o755)
        for name in files:
            p = os.path.join(root, name)
            os.chmod(p, (os.stat(p).st_mode | 0o444) & ~0o022)
    os.chmod(dest, 0o755)


def remove_tree(path):
    shutil.rmtree(path, ignore_errors=True)
