"""PR intake: metadata, revisions, diff and snapshot (spec section 5).

The PR repository is hostile input. Git is run with every repository-controlled execution path switched off
(no text conversion, no external diff, no hooks, no filesystem monitor), and the snapshot is built from tree objects
only, so no attribute, filter or archive rule in the repository can change what is tested or run a command.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .canon import canonical

REF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/@\-]*")
SHA_RE = re.compile(r"[0-9a-f]{40}")
GIT_TIMEOUT = 60


class MalformedMetadata(Exception):
    pass


class SnapshotIncomplete(Exception):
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


def _git(repo: Path, *args, text=True, stdin=None):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_ATTR_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
           "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
    cmd = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "core.pager=cat", "-c", "diff.external=",
           "-c", "core.attributesFile=/dev/null", "-C", str(repo), *args]
    try:
        p = subprocess.run(cmd, capture_output=True, env=env, timeout=GIT_TIMEOUT, input=stdin)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MalformedMetadata("git %s could not complete: %s" % (args[0], type(exc).__name__))
    if p.returncode != 0:
        raise MalformedMetadata("git %s failed: %s" % (args[0], p.stderr.decode(errors="replace").strip()[:200]))
    return p.stdout.decode().strip() if text else p.stdout


def _resolve(repo: Path, ref: str) -> str:
    """Resolve a branch, tag or full SHA to a commit, never by a name that could mean something else."""
    candidates = [ref] if SHA_RE.fullmatch(ref) else ["refs/heads/" + ref, "refs/tags/" + ref]
    for c in candidates:
        try:
            return _git(repo, "rev-parse", "--verify", "--quiet", c + "^{commit}")
        except MalformedMetadata:
            continue
    raise MalformedMetadata("the ref %r does not resolve to a commit" % ref)


def _paths_from_diff(diff: bytes):
    """Both sides of every file header, so a renamed or deleted path still counts as changed."""
    paths, seen = [], set()
    for line in diff.decode("utf-8", errors="backslashreplace").splitlines():
        m = re.match(r"^diff --git a/(.+) b/(.+)$", line)
        if m:
            for p in (m.group(1), m.group(2)):
                if p not in seen:
                    seen.add(p)
                    paths.append(p)
    return paths


def fetch(pr_dir: Path, meta: dict, meta_sha: str, diff_max_bytes: int) -> Intake:
    pr_dir = Path(pr_dir)
    repo = pr_dir / "repo"
    if repo.is_dir():
        base, head = _resolve(repo, meta["base"]), _resolve(repo, meta["head"])
        tree = _git(repo, "rev-parse", "--verify", head + "^{tree}")
        flags = ("--no-color", "--no-ext-diff", "--no-textconv", "--no-renames")
        diff = _git(repo, "diff", *flags, "--binary", base, head, text=False)
        names = _git(repo, "diff", "--no-renames", "--name-only", "-z", base, head, text=False)
        changed = [n.decode("utf-8", errors="backslashreplace") for n in names.split(b"\0") if n]
        intake = Intake(meta, meta_sha, repo, base, head, tree, diff, hashlib.sha256(diff).hexdigest(), changed)
    else:
        try:
            diff = (pr_dir / "diff.patch").read_bytes()
        except OSError as exc:
            raise MalformedMetadata("diff.patch cannot be read: %s" % exc)
        intake = Intake(meta, meta_sha, None, None, None, None, diff, hashlib.sha256(diff).hexdigest(), _paths_from_diff(diff))
    intake.oversize = len(intake.diff_bytes) > diff_max_bytes
    return intake


def _safe_parts(path: bytes):
    parts = path.split(b"/")
    if not path or path.startswith(b"/") or any(p in (b"", b".", b"..", b".git") for p in parts):
        raise SnapshotIncomplete("unsafe path in the tree: %r" % path[:80])
    return parts


def export_snapshot(intake: Intake, dest: Path):
    """Write the frozen head tree to dest from tree objects. No attribute, filter or archive rule applies.

    Returns the number of entries written. Raises SnapshotIncomplete if any entry cannot be written faithfully.
    """
    listing = _git(intake.repo_dir, "ls-tree", "-r", "-z", "--full-tree", intake.head_sha, text=False)
    entries = []
    for rec in listing.split(b"\0"):
        if rec:
            meta, path = rec.split(b"\t", 1)
            mode, typ, sha = meta.split(b" ")
            entries.append((mode, typ, sha.decode(), path))
    if any(typ != b"blob" for _, typ, _, _ in entries):
        raise SnapshotIncomplete("the tree holds an entry that is not a file (for example a submodule)")
    dest = Path(dest)
    root = os.fsencode(str(dest))
    os.makedirs(root, exist_ok=True)
    os.chmod(root, 0o755)
    blobs = _git(intake.repo_dir, "cat-file", "--batch", text=False, stdin=("".join(e[2] + "\n" for e in entries)).encode())
    pos = 0
    for mode, _, sha, path in entries:
        nl = blobs.index(b"\n", pos)
        head = blobs[pos:nl].split(b" ")
        if len(head) != 3 or head[0].decode() != sha:
            raise SnapshotIncomplete("unexpected object listing for %s" % sha)
        size = int(head[2])
        data = blobs[nl + 1:nl + 1 + size]
        pos = nl + 1 + size + 1
        target = os.path.join(root, *_safe_parts(path))
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if mode == b"120000":
                os.symlink(data, target)
            else:
                with open(target, "wb") as f:
                    f.write(data)
                os.chmod(target, 0o755 if mode == b"100755" else 0o644)
        except OSError as exc:
            raise SnapshotIncomplete("cannot write %r: %s" % (path[:80], exc.strerror or type(exc).__name__))
    for r, dirs, _ in os.walk(root):
        for d in dirs:
            p = os.path.join(r, d)
            if not os.path.islink(p):
                os.chmod(p, 0o755)
    return len(entries)


def remove_tree(path):
    shutil.rmtree(path, ignore_errors=True)
