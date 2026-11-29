"""PR intake: metadata, revisions, diff and snapshot (spec section 5).

The PR repository is hostile input. Git is run with every repository-controlled execution path switched off
(no text conversion, no external diff, no hooks, no filesystem monitor), and the snapshot is built from tree objects
only, so no attribute, filter or archive rule in the repository can change what is tested or run a command.

R06/R07: fixture inputs are opened once, without following a symlink and without blocking on a FIFO.
R02: a diff over `diff_max_bytes` is not read or hashed in full.
"""
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from . import proc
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
    oversize: bool = False  # R02: the diff exceeded diff_max_bytes; it was not read in full, not hashed, and diff_sha256 is None

    @property
    def has_snapshot(self) -> bool:
        return self.repo_dir is not None


CHUNK = 1 << 20


def _open_fixture(path):
    """R06/R07 (fixture boundary): open a fixture input once, without following a final symlink and without blocking on a FIFO.

    Returns (fd, size) for a regular file. Every other kind is refused, and the message names the class, never the content.
    """
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise MalformedMetadata("%s is a symbolic link" % Path(path).name)
        raise MalformedMetadata("%s cannot be opened (%s)" % (Path(path).name, errno.errorcode.get(exc.errno, "error")))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise MalformedMetadata("%s is not a regular file" % Path(path).name)
    except BaseException:
        os.close(fd)
        raise
    return fd, st.st_size


def _read_all(fd) -> bytes:
    """Read the opened handle to its end (no size limit is invented for pr.json), checking for a cancellation between chunks."""
    parts = []
    try:
        while True:
            proc.check_cancel()
            chunk = os.read(fd, CHUNK)
            if not chunk:
                return b"".join(parts)
            parts.append(chunk)
    finally:
        os.close(fd)


def read_metadata(pr_dir: Path):
    """Return (meta dict, sha256 of its canonical JSON). Raises MalformedMetadata."""
    path = Path(pr_dir) / "pr.json"
    fd, _ = _open_fixture(path)
    try:
        meta = json.loads(_read_all(fd).decode("utf-8"))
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
    elif not os.path.lexists(Path(pr_dir) / "diff.patch"):
        raise MalformedMetadata("the PR directory has neither repo/ nor diff.patch")
    return meta, hashlib.sha256(canonical(meta)).hexdigest()


# Settings that would change what git prints or runs. Each is forced to git's default, so a repository's own
# configuration cannot alter the diff that is hashed or start a program.
_GIT_FORCED = ("core.fsmonitor=false", "core.hooksPath=/dev/null", "core.pager=cat", "core.attributesFile=/dev/null",
               "core.quotePath=true", "diff.external=", "diff.suppressBlankEmpty=false", "diff.noprefix=false",
               "diff.mnemonicPrefix=false", "diff.srcPrefix=a/", "diff.dstPrefix=b/", "diff.relative=false", "diff.context=3",
               "diff.interHunkContext=0", "diff.algorithm=myers", "diff.renames=false", "diff.orderFile=/dev/null",
               "diff.indentHeuristic=true", "color.ui=false", "core.abbrev=auto", "diff.submodule=short",
               # No transport of any kind, so a missing object can never be fetched and no helper program can start.
               "protocol.allow=never", "core.sshCommand=/usr/bin/false", "core.gitProxy=/usr/bin/false", "core.askPass=/usr/bin/false",
               "credential.helper=", "fetch.recurseSubmodules=false", "submodule.recurse=false")


def _git(repo: Path, *args, text=True, stdin=None, cap=None):
    """Run git. With `cap`, return (output, truncated) where the output stops at `cap` bytes and git is then ended (R02)."""
    repo = Path(repo)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_ATTR_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
           "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_PROTOCOL_FROM_USER": "0",
           "GIT_ALLOW_PROTOCOL": "none", "GIT_ASKPASS": "/usr/bin/false", "SSH_ASKPASS": "/usr/bin/false", "GIT_DIR": str(repo / ".git"), "GIT_WORK_TREE": str(repo),
           "GIT_CEILING_DIRECTORIES": str(repo.parent), "LC_ALL": "C"}
    cmd = ["git"]
    for setting in _GIT_FORCED:
        cmd += ["-c", setting]
    cmd += ["-C", str(repo), *args]
    try:
        p = proc.run(cmd, env=env, timeout=GIT_TIMEOUT, input=stdin, max_bytes=cap)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MalformedMetadata("git %s could not complete: %s" % (args[0], type(exc).__name__))
    if cap is not None:
        if p.truncated:
            return p.stdout, True
        if p.returncode != 0:
            raise MalformedMetadata("git %s failed: %s" % (args[0], p.stderr.decode(errors="replace").strip()[:200]))
        return p.stdout, False
    if p.returncode != 0:
        raise MalformedMetadata("git %s failed: %s" % (args[0], p.stderr.decode(errors="replace").strip()[:200]))
    return p.stdout.decode().strip() if text else p.stdout


def check_repo_shape(pr_dir: Path, repo: Path):
    """Refuse a repository that could make git read objects or refs from outside the PR directory."""
    pr_real = os.path.realpath(pr_dir)
    if os.path.islink(repo) or not repo.is_dir():
        raise MalformedMetadata("repo/ must be a real directory, not a symlink")
    if os.path.commonpath([pr_real, os.path.realpath(repo)]) != pr_real:
        raise MalformedMetadata("repo/ resolves outside the PR directory")
    gitdir = repo / ".git"
    if os.path.islink(gitdir) or not gitdir.is_dir():
        raise MalformedMetadata("repo/.git must be a real directory (a .git file or link can point at another repository)")
    for sub in ("objects", "refs"):
        if os.path.islink(gitdir / sub):
            raise MalformedMetadata("repo/.git/%s must not be a symlink" % sub)
    for bad in ("objects/info/alternates", "objects/info/http-alternates", "commondir", "info/grafts", "shallow"):
        if os.path.lexists(gitdir / bad):
            raise MalformedMetadata("repo/.git/%s is not allowed: it can redirect object or history lookups" % bad)
    for dirpath, dirnames, filenames in os.walk(gitdir):
        for name in dirnames + filenames:
            if os.path.islink(os.path.join(dirpath, name)):
                raise MalformedMetadata("repo/.git holds a symlink (%s): it could make git read another repository" % name)
    if (gitdir / "worktrees").exists():
        raise MalformedMetadata("linked worktrees are not allowed")
    _check_config(gitdir / "config")
    replace = gitdir / "refs" / "replace"
    if replace.exists() and any(replace.rglob("*")):
        raise MalformedMetadata("replace refs are not allowed: they change what a commit id means")
    packed = gitdir / "packed-refs"
    if packed.is_file() and b" refs/replace/" in packed.read_bytes():
        raise MalformedMetadata("replace refs are not allowed: they change what a commit id means")


# The repository's own configuration is hostile input. It is accepted only if every key is one that git writes itself
# when it creates a repository, or one that is neutralized on the command line (_GIT_FORCED, --no-ext-diff,
# --no-textconv, core.hooksPath and core.fsmonitor forced off), or one that cannot start a program, reach another
# repository or change what a commit id means. Anything else (every remote, promisor, partial-clone, include, URL rewrite,
# transport, credential, filter, alias, pager or editor setting) refuses the run.
_ALLOWED_CONFIG = {"core.repositoryformatversion", "core.filemode", "core.bare", "core.logallrefupdates", "core.ignorecase",
                   "core.precomposeunicode", "core.symlinks", "core.autocrlf", "core.eol", "core.safecrlf", "core.quotepath",
                   "core.abbrev", "init.defaultbranch", "core.fsmonitor", "core.hookspath", "core.pager"}
_ALLOWED_PREFIXES = ("user.", "branch.", "diff.")


def _check_config(path: Path):
    if not path.exists():
        return
    try:
        p = proc.run(["git", "config", "--file", str(path), "--no-includes", "--list", "-z"],
                     env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": "/dev/null",
                          "GIT_CONFIG_NOSYSTEM": "1", "LC_ALL": "C"}, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MalformedMetadata("the repository configuration could not be read: %s" % type(exc).__name__)
    if p.returncode != 0:
        raise MalformedMetadata("the repository configuration could not be read")
    for entry in p.stdout.decode("utf-8", errors="replace").split("\0"):
        if not entry:
            continue
        name, _, value = entry.partition("\n")
        low = name.lower()
        if low not in _ALLOWED_CONFIG and not low.startswith(_ALLOWED_PREFIXES):
            raise MalformedMetadata("repository configuration %r is not allowed" % name[:80])
        if low == "core.repositoryformatversion" and value.strip() != "0":
            raise MalformedMetadata("repository format version %r is not allowed" % value.strip()[:20])
        if low == "core.bare" and value.strip().lower() not in ("false", "no", "off", "0", ""):
            raise MalformedMetadata("a bare repository is not allowed")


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


def _read_diff_patch(path, limit):
    """R02: read diff.patch through one handle. Returns (bytes, sha256) or (None, None) when it is over `limit` bytes.

    The size of the opened handle is checked first, and the read is bounded to limit + 1 bytes in case the file grows.
    """
    fd, size = _open_fixture(path)
    if size > limit:
        os.close(fd)
        return None, None
    held = bytearray()
    try:
        while len(held) <= limit:
            proc.check_cancel()
            chunk = os.read(fd, min(CHUNK, limit + 1 - len(held)))
            if not chunk:
                break
            held += chunk
    finally:
        os.close(fd)
    if len(held) > limit:
        return None, None
    data = bytes(held)
    return data, hashlib.sha256(data).hexdigest()


def fetch(pr_dir: Path, meta: dict, meta_sha: str, diff_max_bytes: int) -> Intake:
    pr_dir = Path(os.path.abspath(pr_dir))
    repo = pr_dir / "repo"
    limit = int(diff_max_bytes)
    if repo.is_dir() or os.path.islink(repo):
        check_repo_shape(pr_dir, repo)
        base, head = _resolve(repo, meta["base"]), _resolve(repo, meta["head"])
        tree = _git(repo, "rev-parse", "--verify", head + "^{tree}")
        flags = ("--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--text", "--ignore-submodules=none")
        diff, truncated = _git(repo, "diff", *flags, "--binary", base, head, text=False, cap=limit + 1)
        if truncated or len(diff) > limit:
            # R02: over the limit. Nothing of the diff is kept or hashed, and a path list from it would be incomplete.
            return Intake(meta, meta_sha, repo, base, head, tree, b"", None, [], True)
        names, cut = _git(repo, "diff", "--no-renames", "--ignore-submodules=none", "--name-only", "-z", base, head, text=False,
                          cap=limit + 1)
        if cut:
            return Intake(meta, meta_sha, repo, base, head, tree, b"", None, [], True)
        changed = [n.decode("utf-8", errors="backslashreplace") for n in names.split(b"\0") if n]
        return Intake(meta, meta_sha, repo, base, head, tree, diff, hashlib.sha256(diff).hexdigest(), changed)
    diff, digest = _read_diff_patch(pr_dir / "diff.patch", limit)
    if diff is None:
        return Intake(meta, meta_sha, None, None, None, None, b"", None, [], True)
    return Intake(meta, meta_sha, None, None, None, None, diff, digest, _paths_from_diff(diff))


def _safe_parts(path: bytes):
    parts = path.split(b"/")
    if not path or path.startswith(b"/") or any(p in (b"", b".", b"..") or p.lower() == b".git" for p in parts):
        raise SnapshotIncomplete("unsafe path in the tree: %r" % path[:80])
    return parts


def _fold(part: bytes) -> str:
    """The name as a case-insensitive, Unicode-normalizing filesystem would see it."""
    return unicodedata.normalize("NFC", part.decode("utf-8", errors="surrogateescape")).casefold()


def _check_layout(entries):
    """Refuse any tree whose names would collide on disk, or where a path runs through another entry.

    On a filesystem that folds case or normalizes Unicode, two different tree entries can name one file, and a
    symlink entry can become a directory that a later entry writes through. Either would make the snapshot differ
    from the frozen tree, or let a write escape it.
    """
    files, dirs = {}, {}
    for _, _, _, path in entries:
        parts = _safe_parts(path)
        folded = tuple(_fold(p) for p in parts)
        if folded in files:
            raise SnapshotIncomplete("two tree entries name the same file on disk: %r" % path[:80])
        files[folded] = path
        for k in range(1, len(folded)):
            original = tuple(parts[:k])
            if dirs.setdefault(folded[:k], original) != original:
                raise SnapshotIncomplete("two directories in the tree name the same directory on disk: %r" % b"/".join(original)[:80])
    clash = dirs.keys() & files.keys()
    if clash:
        raise SnapshotIncomplete("a tree entry is also used as a directory: %r" % files[sorted(clash)[0]][:80])


def _make_dirs(root: bytes, parts):
    """Create each parent directory without ever following a link."""
    cur = root
    for part in parts:
        cur = os.path.join(cur, part)
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            os.mkdir(cur, 0o755)
            os.chmod(cur, 0o755)  # exact, whatever the umask: the container user must be able to read the tree
            continue
        if not stat.S_ISDIR(st.st_mode):
            raise SnapshotIncomplete("a parent of a tree entry is not a plain directory: %r" % cur[-80:])
    return cur


def export_snapshot(intake: Intake, dest: Path):
    """Write the frozen head tree to dest from tree objects. No attribute, filter or archive rule applies.

    Returns the number of entries written. Raises SnapshotIncomplete if any entry cannot be written faithfully.
    Files are created with O_EXCL and O_NOFOLLOW, and symlinks are written last, so no write can pass through a link.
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
    _check_layout(entries)
    dest = Path(dest)
    root = os.fsencode(str(dest))
    os.makedirs(root, exist_ok=True)
    os.chmod(root, 0o755)
    blobs = _git(intake.repo_dir, "cat-file", "--batch", text=False, stdin=("".join(e[2] + "\n" for e in entries)).encode())
    pos, contents = 0, []
    for mode, _, sha, path in entries:
        nl = blobs.index(b"\n", pos)
        head = blobs[pos:nl].split(b" ")
        if len(head) != 3 or head[0].decode() != sha or head[1] != b"blob":
            raise SnapshotIncomplete("unexpected object listing for %s" % sha)
        size = int(head[2])
        contents.append((mode, path, blobs[nl + 1:nl + 1 + size]))
        pos = nl + 1 + size + 1
    links = []
    for mode, path, data in contents:
        if mode == b"120000":
            links.append((path, data))
            continue
        parts = _safe_parts(path)
        try:
            parent = _make_dirs(root, parts[:-1])
            fd = os.open(os.path.join(parent, parts[-1]), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o755 if mode == b"100755" else 0o644)
            os.fchmod(fd, 0o755 if mode == b"100755" else 0o644)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        except (OSError, ValueError) as exc:
            raise SnapshotIncomplete("cannot write %r: %s" % (path[:80], getattr(exc, "strerror", None) or type(exc).__name__))
    for path, data in links:
        parts = _safe_parts(path)
        try:
            parent = _make_dirs(root, parts[:-1])
            os.symlink(data, os.path.join(parent, parts[-1]))
        except (OSError, ValueError) as exc:
            raise SnapshotIncomplete("cannot write the link %r: %s" % (path[:80], getattr(exc, "strerror", None) or type(exc).__name__))
    # os.walk lists a link to a directory among the directories, so count links there too. It does not follow them.
    written = sum(len(fs) + sum(os.path.islink(os.path.join(r, d)) for d in ds) for r, ds, fs in os.walk(root))
    if written != len(entries):
        raise SnapshotIncomplete("wrote %d entries but the tree lists %d" % (written, len(entries)))
    return len(entries)


def remove_tree(path):
    shutil.rmtree(path, ignore_errors=True)
