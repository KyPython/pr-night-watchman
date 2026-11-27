"""Read-only PR fixture intake and snapshot freezer (spec section 5, R02, R08)."""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .canon import canonical, sha256_hex

_DIFF_HEADER_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")
_PLUS_PATH_RE = re.compile(r"^\+\+\+ b/(.+)$")


class MalformedMetadata(Exception):
    """Raised when pr.json or the PR directory structure is invalid."""


@dataclass(frozen=True)
class PRIntake:
    pr_dir: Path
    repo_id: str
    number: int
    title: str
    author: str
    body: str
    pr_metadata_sha256: str
    has_snapshot: bool
    base_sha: str | None
    head_sha: str | None
    head_tree_sha: str | None
    diff_bytes: bytes
    diff_sha256: str
    changed_paths: tuple[str, ...]
    snapshot_dir: Path | None

    @property
    def diff_text(self) -> str:
        return self.diff_bytes.decode("utf-8", errors="replace")

    def cleanup(self) -> None:
        if self.snapshot_dir is not None and self.snapshot_dir.exists():
            shutil.rmtree(self.snapshot_dir, ignore_errors=True)


def _git_readonly(repo: Path, *args: str, binary: bool = False) -> bytes | str:
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args]
    proc = subprocess.run(cmd, capture_output=True, text=not binary, env=env, check=False)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace") if binary else proc.stderr
        raise MalformedMetadata("git %s failed: %s" % (" ".join(args), err.strip()))
    return proc.stdout


def _safe_extract_tar(tar_bytes: bytes, dest: Path) -> None:
    root = dest.resolve()
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tf:
        for member in tf.getmembers():
            if member.issym() or member.islnk() or member.isdev():
                raise MalformedMetadata("unsafe tar member in snapshot: %r" % member.name)
            target = (root / member.name).resolve()
            if target != root and not target.is_relative_to(root):
                raise MalformedMetadata("tar member escapes snapshot root: %r" % member.name)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                fh = tf.extractfile(member)
                if fh is None:
                    raise MalformedMetadata("could not extract %r" % member.name)
                target.write_bytes(fh.read())


def _parse_changed_paths_from_diff(diff_text: str) -> tuple[str, ...]:
    paths: list[str] = []
    seen: set[str] = set()
    for line in diff_text.splitlines():
        m = _PLUS_PATH_RE.match(line)
        if m:
            rel = m.group(1).strip()
            if rel != "/dev/null" and rel not in seen:
                seen.add(rel)
                paths.append(rel)
            continue
        m2 = _DIFF_HEADER_RE.match(line)
        if m2:
            rel = m2.group(2).strip()
            if rel not in seen:
                seen.add(rel)
                paths.append(rel)
    return tuple(paths)


def _req_str(meta: dict, key: str) -> str:
    val = meta.get(key)
    if not isinstance(val, str) or not val.strip():
        raise MalformedMetadata("pr.json missing or invalid string field: %s" % key)
    return val


def load_pr_intake(pr_dir: str | Path, *, extract_snapshot: bool = True) -> PRIntake:
    root = Path(pr_dir).resolve()
    meta_path = root / "pr.json"
    if not meta_path.is_file():
        raise MalformedMetadata("pr.json not found in %s" % root)

    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MalformedMetadata("invalid pr.json: %s" % exc) from exc

    if not isinstance(meta, dict):
        raise MalformedMetadata("pr.json must be a JSON object")

    pr_metadata_sha256 = sha256_hex(canonical(meta))

    repo_id = _req_str(meta, "repo_id").strip()
    number = meta.get("number")
    if isinstance(number, bool) or not isinstance(number, int):
        raise MalformedMetadata("pr.json.number must be an integer")
    title = _req_str(meta, "title")
    author = _req_str(meta, "author")
    body = meta.get("body")
    if not isinstance(body, str):
        raise MalformedMetadata("pr.json.body must be a string")

    repo_path = root / "repo"
    diff_path = root / "diff.patch"

    if repo_path.is_dir():
        base_ref = _req_str(meta, "base").strip()
        head_ref = _req_str(meta, "head").strip()
        base_sha = str(_git_readonly(repo_path, "rev-parse", "--verify", f"{base_ref}^{{commit}}")).strip()
        head_sha = str(_git_readonly(repo_path, "rev-parse", "--verify", f"{head_ref}^{{commit}}")).strip()
        head_tree_sha = str(_git_readonly(repo_path, "rev-parse", "--verify", f"{head_sha}^{{tree}}")).strip()

        diff_bytes = _git_readonly(
            repo_path, "diff", "--no-color", "--no-ext-diff", "--binary", base_sha, head_sha, binary=True
        )
        assert isinstance(diff_bytes, bytes)
        names_raw = str(_git_readonly(repo_path, "diff", "--name-only", base_sha, head_sha))
        changed = tuple(x.strip() for x in names_raw.splitlines() if x.strip())

        snap_dir: Path | None = None
        if extract_snapshot:
            snap_dir = Path(tempfile.mkdtemp(prefix="prnw_snap_")).resolve()
            try:
                tar_bytes = _git_readonly(repo_path, "archive", "--format=tar", head_sha, binary=True)
                assert isinstance(tar_bytes, bytes)
                _safe_extract_tar(tar_bytes, snap_dir)
            except Exception:
                shutil.rmtree(snap_dir, ignore_errors=True)
                raise

        return PRIntake(
            pr_dir=root,
            repo_id=repo_id,
            number=number,
            title=title,
            author=author,
            body=body,
            pr_metadata_sha256=pr_metadata_sha256,
            has_snapshot=True,
            base_sha=base_sha,
            head_sha=head_sha,
            head_tree_sha=head_tree_sha,
            diff_bytes=diff_bytes,
            diff_sha256=sha256_hex(diff_bytes),
            changed_paths=changed,
            snapshot_dir=snap_dir,
        )

    if diff_path.is_file():
        diff_bytes = diff_path.read_bytes()
        changed = _parse_changed_paths_from_diff(diff_bytes.decode("utf-8", errors="replace"))
        return PRIntake(
            pr_dir=root,
            repo_id=repo_id,
            number=number,
            title=title,
            author=author,
            body=body,
            pr_metadata_sha256=pr_metadata_sha256,
            has_snapshot=False,
            base_sha=None,
            head_sha=None,
            head_tree_sha=None,
            diff_bytes=diff_bytes,
            diff_sha256=sha256_hex(diff_bytes),
            changed_paths=changed,
            snapshot_dir=None,
        )

    raise MalformedMetadata("PR directory must contain either repo/ or diff.patch")
