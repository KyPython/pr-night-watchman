#!/usr/bin/env python3
"""PR Night-Watchman pilot: read-only replay of merged PRs (spec section 12). Operator tooling, not product code.

DRAFT, implementation stage, 2026-11-29. Independent review and an owner authorization are required before any
replay on the real repository (P07). Standard library only. The product is only ever run as
`python -m prnw run|verify` (P08); no prnw module is imported.

Subcommands: select | fixture | check-policy | run | aggregate | audit | compare | pre-replay-report.
The command-line contract is written at the top of tests/pilot/pilot_synth.py (policy 1) and tests/pilot/p2_synth.py (policy 2,
spec 12.6). Policy 2 is selected with `--profile node` (check-policy, aggregate, run); without it every command behaves as before.
Exit codes: 0 ok | 1 audit finding | 2 usage error or refusal | 3 count shortfall | 4 cut-off commit missing.
"""
import argparse
import hashlib
import json
import os
import posixpath
import re
import shutil
import signal
import statistics
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

DEFAULT_REPO_ID = "KyLamportLogic/LamportLogic"
PINNED_IMAGE_NAME = "python"
PINNED_IMAGE_DIGEST = "sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b"
PINNED_IMAGE = PINNED_IMAGE_NAME + "@" + PINNED_IMAGE_DIGEST
SHELL_PROGRAMS = {"sh", "bash", "dash", "zsh", "ksh", "ash"}
SHELL_SPLIT_RE = re.compile(r"[\s;&|()<>`$'\"{}=,]+")
FORBIDDEN_PROGRAMS = {"git", "pnpm", "npm", "npx", "yarn", "node", "curl", "wget", "ssh", "gh"}
SHA_RE = re.compile(r"[0-9a-f]{40}")
PR_SUBJECT_RE = re.compile(r"Merge pull request #(\d+) from ")
CLEAN_CLEANUP = {"REMOVED_VERIFIED", "NONE_LAUNCHED", "NOT_CREATED"}
CLEANUP_STATES = ["REMOVED_VERIFIED", "ABSENT_VERIFIED", "NONE_LAUNCHED", "NOT_CREATED", "REMAINING", "NOT_VERIFIED"]
CLEANUP_UNCLEAN = {"REMAINING", "NOT_VERIFIED"}
ROW_REQUIRED = ("pr_number", "run_id", "terminal_state", "outcome", "reason_codes", "applicable_check_ids", "selected_check_ids",
                "applicable_not_run", "not_selected_check_ids", "executed", "runtime_s", "cleanup", "fixture_bytes", "ci_result",
                "trace_path", "trace_sha256", "verify", "cites", "merge_authorization")
FORBIDDEN_WORDING = [r"safe to merge", r"ready to merge", r"approve", r"replace", r"equivalent", r"same as (the )?ci"]

WRAPPER_PATH = "/opt/prnw/run-check"
NODE_ARGV0 = ("node", WRAPPER_PATH)
NODE_FORBIDDEN_PROGRAMS = FORBIDDEN_PROGRAMS - {"node"}
NODE_ALLOWED_ABS_PREFIXES = ("/tmp/", "/opt/repo/node_modules/")
# P17: the frozen policy-2 limits. A policy with any other value is refused by the policy-2 lint.
P2_LIMITS = {"cpus": 1.0, "memory": "1g", "pids": 256, "tmpfs_size": "256m", "stdout_cap_bytes": 65536, "step_timeout_s": 300,
             "run_timeout_s": 900, "max_model_calls": 2, "max_tool_calls": 8, "diff_max_bytes": 200000, "model_timeout_s": 120}
P2_CHECK_TIMEOUT_S = 300
WHOLE_TREE_GLOBS = {"**", "**/*", "*", "**/*.*", ""}
NV_DRIFT, NV_SETUP = "NOT_VERIFIABLE_DRIFT", "NOT_VERIFIABLE_SETUP"
IMAGE_REF_RE = re.compile(r"[a-z0-9][a-z0-9._/\-]*@sha256:[0-9a-f]{64}")

COMMAND_LOG = []


class Refusal(Exception):
    def __init__(self, code, message, exit_code=2):
        super().__init__(message)
        self.code, self.message, self.exit_code = code, message, exit_code

    def text(self):
        return "%s: %s" % (self.code, self.message)


# ------------------------------------------------------------------ helpers
def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def dump_json(obj):
    return json.dumps(obj, indent=2, sort_keys=True) + "\n"


def write_text_atomic(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def git_env():
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "file", "LC_ALL": "C"}


def git(*args, cwd=None, check=True):
    """Run git with a fixed environment and no optional locks. Every call is recorded in COMMAND_LOG."""
    argv = ["git", *[str(a) for a in args]]
    env = git_env()
    COMMAND_LOG.append({"argv": argv, "env": {k: v for k, v in env.items() if k not in ("PATH", "HOME")}})
    p = subprocess.run(argv, env=env, cwd=cwd, capture_output=True, stdin=subprocess.DEVNULL)
    out = p.stdout.decode("utf-8", errors="replace")
    if check and p.returncode != 0:
        raise Refusal("GIT_FAILED", "git %s failed (exit %d): %s" % (" ".join(str(a) for a in args[:3]), p.returncode,
                                                                      p.stderr.decode("utf-8", errors="replace").strip()[-300:]))
    return p.returncode, out


def is_inside_git_work_tree(path):
    """True if `path` (or its nearest existing ancestor) lies inside any git work tree, a .git directory or a bare repository
    (symlinks resolved first). Fails closed."""
    p = Path(os.path.realpath(path))
    while not p.exists():
        p = p.parent
    p = p if p.is_dir() else p.parent
    return _probe_git(p)


def _probe_git(directory):
    """`rev-parse --git-dir` succeeds inside a work tree, inside a .git directory and inside a bare repository (the
    `--is-inside-work-tree` probe prints false in the last two)."""
    argv = ["git", "-C", str(directory), "rev-parse", "--git-dir"]
    p = subprocess.run(argv, env=git_env(), capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if p.returncode == 0:
        return True
    return "dubious ownership" in p.stderr


def require_sha(value, what):
    if not SHA_RE.fullmatch(value or ""):
        raise Refusal("USAGE", "%s must be a full 40-hex SHA" % what)


# ------------------------------------------------------------------ select (P02)
def select_set(repo, cutoff, n):
    """Return the selection document. Raises Refusal (CUTOFF_NOT_FOUND exit 4, SHORTFALL exit 3)."""
    require_sha(cutoff, "--cutoff")
    if n < 1:
        raise Refusal("USAGE", "--n must be at least 1")
    rc, _ = git("-C", repo, "cat-file", "-e", cutoff + "^{commit}", check=False)
    if rc != 0:
        raise Refusal("CUTOFF_NOT_FOUND", "the commit %s is not in %s; the pilot does not fetch" % (cutoff, "the repository"), 4)
    sep, rec = "\x1f", "\x1e"
    _, log = git("-C", repo, "log", "--first-parent", "--min-parents=2", "--format=%H" + sep + "%P" + sep + "%an" + sep + "%B" + rec,
                 cutoff)
    merges = []
    for chunk in log.split(rec):
        chunk = chunk.lstrip("\n")
        if not chunk:
            continue
        sha, parents, author, message = chunk.split(sep, 3)
        message = message.rstrip()
        first = message.splitlines()[0] if message else ""
        m = PR_SUBJECT_RE.match(first)
        merges.append({"sha": sha, "parents": parents.split(), "author": author, "message": message,
                       "number": int(m.group(1)) if m else None})
    candidates = [m for m in merges if m["number"] is not None]
    if len(candidates) < n:
        raise Refusal("SHORTFALL", "found %d merge commits matching the PR subject rule, need %d" % (len(candidates), n), 3)
    chosen = candidates[:n]
    last = chosen[-1]["sha"]
    chosen_shas = {c["sha"] for c in chosen}
    selected, excluded, seen_numbers = [], [], set()
    for m in merges:
        if m["sha"] in chosen_shas and len(m["parents"]) > 2:
            excluded.append({"merge_sha": m["sha"], "reason": "OCTOPUS_MERGE", "number": m["number"]})
        elif m["sha"] in chosen_shas and m["number"] in seen_numbers:
            excluded.append({"merge_sha": m["sha"], "reason": "DUPLICATE_PR_NUMBER", "number": m["number"]})
        elif m["sha"] in chosen_shas:
            seen_numbers.add(m["number"])
            p1, p2 = m["parents"][0], m["parents"][1]
            rc, out = git("-C", repo, "merge-base", "--all", p1, p2, check=False)
            bases = out.split()
            if len(bases) == 1 and rc == 0:
                lines = [l for l in m["message"].splitlines()[1:] if l.strip()]
                selected.append({"number": m["number"], "merge_sha": m["sha"], "first_parent": p1, "second_parent": p2,
                                 "base_sha": bases[0], "head_sha": p2, "author": m["author"],
                                 "title": lines[0].strip() if lines else m["message"].splitlines()[0], "body": m["message"]})
            else:
                excluded.append({"merge_sha": m["sha"], "reason": "AMBIGUOUS_BASE" if len(bases) > 1 else "NO_MERGE_BASE",
                                 "number": m["number"]})
        else:
            excluded.append({"merge_sha": m["sha"], "reason": "NO_PR_SUBJECT", "number": None})
        if m["sha"] == last:
            break
    counts = dict(Counter(e["reason"] for e in excluded))
    return {"cutoff_sha": cutoff, "n": n, "replayed_count": len(selected), "matching_count": len(candidates),
            "excluded_counts": counts, "selected": selected, "excluded": excluded}


def cmd_select(args):
    doc = select_set(args.repo, args.cutoff, args.n)
    write_text_atomic(args.out, dump_json(doc))
    print("selected %d of %d requested (matching merge commits: %d, excluded: %s)" % (
        doc["replayed_count"], doc["n"], doc["matching_count"], json.dumps(doc["excluded_counts"], sort_keys=True)))
    return 0


# ------------------------------------------------------------------ fixture (P02)
def discard(path):
    """Remove a directory this pilot created itself, whatever its permission bits."""
    path = str(path)
    if os.path.islink(path):
        os.unlink(path)
        return
    if not os.path.lexists(path):
        return
    if not os.path.isdir(path):
        os.chmod(path, os.lstat(path).st_mode | 0o200)
        os.unlink(path)
        return
    for dirpath, dirnames, filenames in os.walk(path):
        for name in dirnames + filenames:
            q = os.path.join(dirpath, name)
            if not os.path.islink(q):
                os.chmod(q, os.lstat(q).st_mode | 0o200 | (0o100 if os.path.isdir(q) else 0))
    os.chmod(path, 0o700)
    shutil.rmtree(path, ignore_errors=True)


def build_fixture(repo, selection, number, out, repo_id, reversed_=False):
    entry = next((e for e in selection["selected"] if e["number"] == number), None)
    if entry is None:
        raise Refusal("USAGE", "PR #%d is not in the selection" % number)
    out = Path(os.path.abspath(out))
    repo = os.path.abspath(repo)
    if (out / "repo").exists() or (out / "pr.json").exists():
        raise Refusal("USAGE", "the fixture directory already holds a fixture; a fixture is never rewritten")
    created_out = not out.exists()
    out.mkdir(parents=True, exist_ok=True)
    work = out / "repo"
    try:
        git("init", "-q", "--template=", "-b", "unborn", str(work))
        refspecs = ["%s:refs/heads/pr-head" % entry["head_sha"]]
        if reversed_:   # P16: the fixture holds both histories, because the reversed head is the PR base
            refspecs.append("%s:refs/heads/pr-base" % entry["base_sha"])
        git("-C", work, "-c", "uploadpack.allowAnySHA1InWant=true", "-c", "protocol.file.allow=always", "fetch", "-q", "--no-tags",
            "--", repo, *refspecs)
        for sha in (entry["base_sha"], entry["head_sha"]):
            rc, _ = git("-C", work, "cat-file", "-e", sha + "^{commit}", check=False)
            if rc != 0:
                raise Refusal("FIXTURE_INCOMPLETE", "a commit of the PR is not in the fixture repository")
    except BaseException:
        # a partial fixture must not block a retry
        discard(work)
        if created_out:
            try:
                out.rmdir()
            except OSError:
                pass
        raise
    base, head = (entry["head_sha"], entry["base_sha"]) if reversed_ else (entry["base_sha"], entry["head_sha"])
    meta = {"repo_id": repo_id, "number": entry["number"], "title": entry["title"], "author": entry["author"],
            "body": entry["body"], "base": base, "head": head}
    (out / "pr.json").write_text(dump_json(meta), encoding="utf-8")
    return out


def cmd_fixture(args):
    selection = json.loads(Path(args.selection).read_text(encoding="utf-8"))
    build_fixture(args.repo, selection, args.number, args.out, args.repo_id, reversed_=args.reversed)
    print("fixture for PR #%d written%s" % (args.number, " (reversed: base = the PR head, head = the PR base)" if args.reversed else ""))
    return 0


# ------------------------------------------------------------------ check-policy (P03)
def policy_violations(policy, repo_id):
    bad = []
    if not isinstance(policy, dict):
        return ["POLICY_INVALID: the policy is not a JSON object"]
    image = policy.get("image")
    if not isinstance(image, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._/\-]*@sha256:[0-9a-f]{64}", image):
        bad.append("IMAGE_NOT_PINNED: the image must be a digest reference")
    elif image.split("@", 1)[0] != PINNED_IMAGE_NAME:
        bad.append("IMAGE_NOT_PYTHON: only the pinned python image may be used")
    elif image != PINNED_IMAGE:
        bad.append("IMAGE_DIGEST_MISMATCH: the digest is not the owner-approved one")
    if policy.get("allowed_repo_ids") != [repo_id]:
        bad.append("REPO_ID_NOT_ALLOWED: allowed_repo_ids must be exactly [%s]" % repo_id)
    checks = policy.get("checks")
    if not isinstance(checks, list) or not checks:
        bad.append("POLICY_INVALID: checks must be a non-empty list")
        checks = []
    for c in checks:
        if not isinstance(c, dict):
            bad.append("POLICY_INVALID: a check is not an object")
            continue
        cid = c.get("id")
        if c.get("kind", "verification") != "verification":
            bad.append("SUPPLIED_EVIDENCE_FORBIDDEN: check %s has kind %r" % (cid, c.get("kind")))
        argv = c.get("argv")
        if not isinstance(argv, list):
            bad.append("POLICY_INVALID: check %s has no argv list" % cid)
            continue
        for i, a in enumerate(argv):
            if not isinstance(a, str):
                bad.append("POLICY_INVALID: check %s argv holds a non-string" % cid)
                continue
            if i > 0 and isinstance(argv[0], str) and posixpath.basename(argv[0]).lower() in SHELL_PROGRAMS:
                for tok in SHELL_SPLIT_RE.split(a):
                    if tok and posixpath.basename(tok).lower() in FORBIDDEN_PROGRAMS:
                        bad.append("FORBIDDEN_ARGV: check %s runs %s inside a shell string" % (cid, posixpath.basename(tok)))
            if posixpath.basename(a).lower() in FORBIDDEN_PROGRAMS:
                bad.append("FORBIDDEN_ARGV: check %s names %s" % (cid, posixpath.basename(a)))
            elif a.startswith("/"):
                norm = posixpath.normpath(a)
                if not (norm == "/tmp" or norm.startswith("/tmp/")):
                    bad.append("FORBIDDEN_ARGV: check %s names a path outside /tmp: %s" % (cid, a[:80]))
    return bad


def load_build_record(path):
    """The policy-2 build record (P11). Refuses a record that is not a finished, successful build."""
    if not path:
        raise Refusal("USAGE", "--build-record is required with --profile node")
    try:
        record = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refusal("BUILD_RECORD_INVALID", "cannot read the build record: %s" % exc)
    if not isinstance(record, dict) or record.get("status") != "BUILT" or not isinstance(record.get("image_ref"), str) \
            or not IMAGE_REF_RE.fullmatch(record["image_ref"]):
        raise Refusal("BUILD_RECORD_NOT_BUILT", "the build record is not a BUILT record with an image reference name@sha256:<digest>")
    return record


def read_runtime_digest(image):
    """The digest the container runtime holds for the image reference, as sha256:<hex>; None if it cannot be read."""
    argv = ["docker", "image", "inspect", "--format", "{{.Id}}", image]
    COMMAND_LOG.append({"argv": argv, "env": {}})
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = p.stdout.strip()
    return out if p.returncode == 0 and re.fullmatch(r"sha256:[0-9a-f]{64}", out) else None


def policy_violations_node(policy, repo_id, record, runtime_digest):
    """The policy-2 profile of the lint (P15, P14, P17). `record` is a BUILT build record; `runtime_digest` is sha256:<hex> or None."""
    bad = []
    if not isinstance(policy, dict):
        return ["POLICY_INVALID: the policy is not a JSON object"]
    image = policy.get("image")
    if not isinstance(image, str) or not IMAGE_REF_RE.fullmatch(image):
        bad.append("IMAGE_NOT_PINNED: the image must be a digest reference name@sha256:<64 hex>")
    else:
        name, digest = image.split("@", 1)
        rec_name, rec_digest = record["image_ref"].split("@", 1)
        if name != rec_name:
            bad.append("IMAGE_NAME_MISMATCH: the image name differs from the build record")
        elif digest != rec_digest:
            bad.append("IMAGE_DIGEST_MISMATCH: the image digest differs from the build record")
        if runtime_digest is None:
            bad.append("IMAGE_RUNTIME_MISMATCH: the digest the runtime holds could not be read")
        elif runtime_digest != digest:
            bad.append("IMAGE_RUNTIME_MISMATCH: the image digest differs from the digest the runtime holds")
    if policy.get("allowed_repo_ids") != [repo_id]:
        bad.append("REPO_ID_NOT_ALLOWED: allowed_repo_ids must be exactly [%s]" % repo_id)
    if policy.get("limits") != P2_LIMITS:
        bad.append("LIMIT_MISMATCH: every limits value must equal the value frozen by P17")
    checks = policy.get("checks")
    if not isinstance(checks, list) or not checks:
        bad.append("POLICY_INVALID: checks must be a non-empty list")
        checks = []
    for c in checks:
        if not isinstance(c, dict):
            bad.append("POLICY_INVALID: a check is not an object")
            continue
        cid = c.get("id")
        if c.get("kind", "verification") != "verification":
            bad.append("SUPPLIED_EVIDENCE_FORBIDDEN: check %s has kind %r" % (cid, c.get("kind")))
        if c.get("timeout_s") != P2_CHECK_TIMEOUT_S:
            bad.append("LIMIT_MISMATCH: check %s timeout_s must be %d" % (cid, P2_CHECK_TIMEOUT_S))
        when = c.get("applies_when")
        if not isinstance(when, list) or not when or any(not isinstance(g, str) or g in WHOLE_TREE_GLOBS for g in when):
            bad.append("WHOLE_TREE_CHECK: check %s must tie applies_when to what the PR changed" % cid)
        argv = c.get("argv")
        if not isinstance(argv, list) or not argv:
            bad.append("POLICY_INVALID: check %s has no argv list" % cid)
            continue
        if not all(isinstance(a, str) for a in argv):
            bad.append("POLICY_INVALID: check %s argv holds a non-string" % cid)
            continue
        if argv[0] not in NODE_ARGV0:
            bad.append("FORBIDDEN_ARGV: check %s starts %s; only node and %s are allowed" % (cid, posixpath.basename(argv[0]) or argv[0][:40],
                                                                                              WRAPPER_PATH))
        for a in argv:
            if posixpath.basename(a).lower() in NODE_FORBIDDEN_PROGRAMS or posixpath.basename(a).lower() in SHELL_PROGRAMS:
                bad.append("FORBIDDEN_ARGV: check %s names %s" % (cid, posixpath.basename(a)))
            elif a.startswith("/"):
                norm = posixpath.normpath(a)
                if not (norm == WRAPPER_PATH or any(norm.startswith(p) for p in NODE_ALLOWED_ABS_PREFIXES)):
                    bad.append("FORBIDDEN_ARGV: check %s names a path outside the allowed set: %s" % (cid, a[:80]))
    return bad


def cmd_check_policy(args):
    try:
        policy = json.loads(Path(args.policy).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print("POLICY_INVALID: cannot read the policy: %s" % exc, file=sys.stderr)
        return 2
    if getattr(args, "profile", None) == "node":
        record = load_build_record(args.build_record)
        image = policy.get("image") if isinstance(policy, dict) else None
        runtime = args.runtime_digest or (read_runtime_digest(image) if isinstance(image, str) and IMAGE_REF_RE.fullmatch(image) else None)
        bad = policy_violations_node(policy, args.repo_id, record, runtime)
    else:
        bad = policy_violations(policy, args.repo_id)
    for line in bad:
        print(line, file=sys.stderr)
    if bad:
        return 2
    print("policy ok")
    return 0


# ------------------------------------------------------------------ aggregate (P04, P05)
def validate_rows(rows, node=False):
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise Refusal("USAGE", "the rows file must be a JSON list of row objects")
    for r in rows:
        for f in ROW_REQUIRED:
            if f not in r:
                raise Refusal("ROW_FIELD_MISSING", "row for PR %s lacks the field %s" % (r.get("pr_number"), f))
        ci = r["ci_result"]
        if isinstance(ci, dict) and ci.get("status") == "KNOWN" and not str(ci.get("source") or "").strip():
            raise Refusal("ROW_FIELD_MISSING", "row for PR %s has a KNOWN ci_result with no source" % r.get("pr_number"))
        if r["trace_sha256"] == "none" and not str(r.get("trace_missing_reason") or "").strip():
            raise Refusal("ROW_FIELD_MISSING", "row for PR %s has trace_sha256 none and no trace_missing_reason" % r["pr_number"])
        if node and "baseline" in r:   # P16: a baseline is a pilot row of its own
            b = r["baseline"]
            for f in ("run_id", "trace_sha256", "verify"):
                if not isinstance(b, dict) or f not in b:
                    raise Refusal("ROW_FIELD_MISSING", "the baseline of PR %s lacks the field %s" % (r.get("pr_number"), f))


def classify(row):
    """Failure class of a CHECKS-FAILED row. Only KyJahn can set FALSE_FLAG or CONFIRMED; CONFIRMED needs evidence."""
    cls = row.get("classification")
    if isinstance(cls, dict) and cls.get("by") == "KyJahn":
        if cls.get("class") == "FALSE_FLAG":
            return "FALSE_FLAG"
        if cls.get("class") == "CONFIRMED" and str(cls.get("evidence") or "").strip():
            return "CONFIRMED"
    failing = [e["id"] for e in row["executed"] if e.get("exit_code") not in (0, None)]
    base = row.get("baseline_check_exit_codes") or {}
    if failing and all(base.get(i) not in (None, 0) for i in failing):
        return "FAILS_ON_BASE"
    return "UNCLASSIFIED"


def finalize_rows(rows, node=False):
    out = []
    for r in rows:
        r = dict(r)
        if r["outcome"] == "CHECKS-FAILED":
            if not node:
                r["failure_class"] = classify(r)
            else:
                row_label, _checks = p2_label_row(r)
                if row_label not in (NV_DRIFT, NV_SETUP):   # a NOT_VERIFIABLE_* row is not a failure of the PR (P12)
                    r["failure_class"] = classify_node(r, row_label)
        out.append(r)
    return out


# ------------------------------------------------------------------ policy-2 labels (P12, P16)
def _failing(executed):
    return [e for e in executed if e.get("exit_code") not in (0, None)]


def p2_label_row(r):
    """Mechanical labels from recorded exit codes only (P16). Returns (row_label, {check_id: label} of the head's non-zero checks)."""
    base = r.get("baseline") if isinstance(r.get("baseline"), dict) else None
    head_exec = r.get("executed") or []
    base_exec = (base.get("executed") if base else None) or []
    codes = [e.get("exit_code") for e in head_exec] + [e.get("exit_code") for e in base_exec]
    failing = _failing(head_exec)
    if 75 in codes or 76 in codes:
        row_label = NV_DRIFT if 75 in codes else NV_SETUP
        per_check = {}
        for e in failing:
            per_check[e["id"]] = NV_DRIFT if e["exit_code"] == 75 else NV_SETUP if e["exit_code"] == 76 else row_label
        return row_label, per_check
    if failing and r.get("outcome") == "CHECKS-FAILED":
        base_codes = {e["id"]: e.get("exit_code") for e in base_exec}
        per_check = {}
        for e in failing:
            b = base_codes.get(e["id"], "ABSENT")
            per_check[e["id"]] = ("BASELINE_UNKNOWN" if b in ("ABSENT", None) else "FAIL_NEW" if b == 0 else "FAILS_ON_BASE")
        vals = set(per_check.values())
        for label in ("FAIL_NEW", "BASELINE_UNKNOWN", "FAILS_ON_BASE"):   # an unknown is never read as a pass or a fail
            if label in vals:
                return label, per_check
    reasons = r.get("reason_codes") or []
    if r.get("outcome") == "CHECKS-PASSED":
        return "PASS", {}
    if "BUDGET_EXCEEDED" in reasons:
        return "BUDGET_EXCEEDED", {}
    if "NO_APPLICABLE_CHECKS" in reasons:
        return "NO_APPLICABLE_CHECKS", {}
    return str(r.get("outcome")), {}


def classify_node(row, row_label):
    """Only KyJahn sets FALSE_FLAG or CONFIRMED (CONFIRMED needs evidence); FAIL_NEW stays a candidate (P16, P05)."""
    cls = row.get("classification")
    if isinstance(cls, dict) and cls.get("by") == "KyJahn":
        if cls.get("class") == "FALSE_FLAG":
            return "FALSE_FLAG"
        if cls.get("class") == "CONFIRMED" and str(cls.get("evidence") or "").strip():
            return "CONFIRMED"
    return "FAILS_ON_BASE" if row_label == "FAILS_ON_BASE" else "UNCLASSIFIED"


def p2_aggregate_fields(rows):
    labels, check_labels, pointers = {}, {}, {}
    for r in rows:
        key = str(r["pr_number"])
        labels[key], per_check = p2_label_row(r)
        if per_check:
            check_labels[key] = per_check
        base = r.get("baseline") if isinstance(r.get("baseline"), dict) else None
        if labels[key] == "FAILS_ON_BASE" and base:
            base_hash = {e["id"]: e.get("stdout_sha256") for e in base.get("executed") or []}
            for e in _failing(r["executed"]):
                if per_check.get(e["id"]) == "FAILS_ON_BASE" and e.get("stdout_sha256") and base_hash.get(e["id"]):
                    pointers[key] = {"check_id": e["id"], "head_stdout_sha256": e["stdout_sha256"], "base_stdout_sha256": base_hash[e["id"]],
                                     "note": "a pointer for the human reader, not a finding"}
                    break
    return {"p2_rows": labels, "p2_check_labels": check_labels, "p2_label_counts": dict(Counter(labels.values())),
            "p2_baseline_runs": sum(1 for r in rows if isinstance(r.get("baseline"), dict)), "p2_pointers": pointers}


def ci_agreement(row):
    ci = row["ci_result"]
    if not isinstance(ci, dict) or ci.get("status") != "KNOWN":
        return "UNKNOWN"
    v, o = ci.get("value"), row["outcome"]
    if v == "success" and o == "CHECKS-PASSED" or v == "failure" and o == "CHECKS-FAILED":
        return "AGREE"
    if v == "success" and o == "CHECKS-FAILED" or v == "failure" and o == "CHECKS-PASSED":
        return "DISAGREE"
    return "NOT_COMPARABLE"


def compute_aggregate(rows):
    n = len(rows)
    covered = sum(1 for r in rows if {e["id"] for e in r["executed"]} & set(r["applicable_check_ids"]))
    omitted = sum(len(r["applicable_not_run"]) for r in rows)
    applicable = sum(len(r["applicable_check_ids"]) for r in rows)
    times = [r["runtime_s"] for r in rows]
    failed = [r for r in rows if r["outcome"] == "CHECKS-FAILED" and "failure_class" in r]
    known = any(isinstance(r["ci_result"], dict) and r["ci_result"].get("status") == "KNOWN" for r in rows)

    def not_removed(r):
        c = r["cleanup"] if isinstance(r["cleanup"], dict) else {}
        return c.get("containers") not in CLEAN_CLEANUP or c.get("work_dir") not in CLEAN_CLEANUP

    def states(field):
        counts = {k: 0 for k in CLEANUP_STATES}
        for r in rows:
            c = r["cleanup"] if isinstance(r["cleanup"], dict) else {}
            k = str(c.get(field))
            counts[k] = counts.get(k, 0) + 1
        return counts

    baseline = {}
    for r in rows:
        for cid, code in (r.get("baseline_check_exit_codes") or {}).items():
            if code not in (0, None):
                baseline.setdefault(cid, set()).add(code)
    return {"attempts": n,
            "cleanup_states": {"containers": states("containers"), "work_dir": states("work_dir")},
            "baseline_failing_checks": {k: sorted(v) for k, v in sorted(baseline.items())},
            "outcome_counts": dict(Counter(r["outcome"] for r in rows)),
            "coverage": {"numerator": covered, "denominator": n},
            "omissions": {"count": omitted, "denominator": applicable, "rate": (omitted / applicable) if applicable else 0.0},
            "budget_exceeded": sum(1 for r in rows if "BUDGET_EXCEEDED" in r["reason_codes"]),
            "no_applicable_checks": sum(1 for r in rows if "NO_APPLICABLE_CHECKS" in r["reason_codes"]),
            "runtime_median_s": statistics.median(times) if times else 0.0,
            "runtime_max_s": max(times) if times else 0.0,
            "cleanup_not_removed": sum(1 for r in rows if not_removed(r)),
            "failure_class_counts": dict(Counter(r["failure_class"] for r in failed)),
            "failed_checks": [{"pr_number": r["pr_number"], "run_id": r["run_id"], "cites": r["cites"],
                               "failure_class": r["failure_class"]} for r in failed],
            "ci_comparison": "MEASURED" if known else "NOT_MEASURED",
            "ci_agreement": {str(r["pr_number"]): ci_agreement(r) for r in rows}}


def row_line_node(r, label):
    """Policy-2 summary line. A NOT_VERIFIABLE_* row is never printed as a pass, a fail or clean (P12)."""
    base = r.get("baseline") if isinstance(r.get("baseline"), dict) else None
    if label in (NV_DRIFT, NV_SETUP):
        both = r["executed"] + ((base or {}).get("executed") or [])
        reasons = [str(e["wrapper_reason"]) for e in both if e.get("wrapper_reason")]
        codes = sorted({e.get("exit_code") for e in both if e.get("exit_code") in (75, 76)})
        cites = list(r["cites"]) + list((base or {}).get("cites") or [])
        v = r["verify"] if isinstance(r["verify"], dict) else {}
        trace = ("trace: none (%s)" % str(r.get("trace_missing_reason")).strip()) if r["trace_sha256"] == "none" \
            else "trace sha256 %s" % r["trace_sha256"]
        head = "- #%s %s %s: not a result about the PR; the product's own outcome was %s; wrapper exit %s; reason: %s; cites: %s; %s verify %s" % (
            r["pr_number"], r["run_id"], label, r["outcome"], "/".join(str(c) for c in codes), "; ".join(reasons) or "none recorded",
            ", ".join(str(c) for c in cites) or "none", trace, v.get("result", "NOT_RUN"))
    else:
        head = row_line(r) + "; label: %s" % label
    if base:
        bv = base["verify"] if isinstance(base["verify"], dict) else {}
        head += "; baseline run %s cites: %s; trace sha256 %s verify %s" % (
            base["run_id"], ", ".join(str(c) for c in base.get("cites") or []) or "none", base["trace_sha256"], bv.get("result", "NOT_RUN"))
    return head


def row_line(r):
    """One summary line per PR. It carries only ids, outcome words, check ids, cites, hashes and verifier results."""
    head = "- #%s %s %s" % (r["pr_number"], r["run_id"], r["outcome"])
    if r["reason_codes"]:
        head += " reasons=%s" % ",".join(r["reason_codes"])
    if r["outcome"] == "CHECKS-PASSED":
        ran = [e["id"] for e in r["executed"]]
        notrun = sorted(set(r["not_selected_check_ids"]) | set(r["applicable_not_run"]) | (set(r["selected_check_ids"]) - set(ran)))
        head += ": the listed checks passed: %s; checks that did not run: %s" % (", ".join(ran) or "none", ", ".join(notrun) or "none")
    elif r["outcome"] == "CHECKS-FAILED":
        bad = [e["id"] for e in r["executed"] if e.get("exit_code") not in (0, None)]
        head += ": failed checks: %s" % (", ".join(bad) or "none")
    if r["cites"]:
        head += "; cites: %s" % ", ".join(str(c) for c in r["cites"])
    if r["outcome"] == "CHECKS-FAILED":
        head += "; failure class: %s" % r["failure_class"]
    v = r["verify"] if isinstance(r["verify"], dict) else {}
    if r["trace_sha256"] == "none":
        head += "; trace: none (%s); verify %s" % (str(r.get("trace_missing_reason")).strip(), v.get("result", "NOT_RUN"))
    else:
        head += "; trace sha256 %s verify %s" % (r["trace_sha256"], v.get("result", "NOT_RUN"))
    return head


def render_summary(rows, agg, meta=None):
    meta = meta or {}
    node = "p2_rows" in agg
    n = agg["attempts"]
    L = ["# Night-Watchman pilot summary (DRAFT, for KyJahn's review before anything is committed)", ""]
    if meta.get("cutoff_sha"):
        L += ["Repository id: %s" % meta["repo_id"], "Cut-off commit: %s" % meta["cutoff_sha"],
              "N requested: %d; replayed: %d" % (meta["n"], meta["replayed_count"]),
              "Policy SHA-256: %s" % meta["policy_sha256"], "Image digest: %s" % meta["image_digest"],
              "Model digest (SHA-256 of the model file): %s" % meta["model_digest"],
              "Authorization record: %s" % (meta.get("authorization") or "none recorded"), ""]
    L += ["PR text source: the PR title and body are the merge commit message, not the GitHub PR text.",
          "SAMPLE: %s; this supports no claim beyond them." % (
              "the %d most recent PR merge commits up to the cut-off, as selected" % meta["replayed_count"] if meta.get("cutoff_sha")
              else "the %d attempts listed here" % n),
          "NO THRESHOLD SET IN ADVANCE; the decision is KyJahn's judgement after reading this summary.",
          "This summary lists which checks ran and their exit codes. It makes no statement about whether any PR should be merged." + (
              " It does not compare against LamportLogic's CI." if agg["ci_comparison"] == "NOT_MEASURED" else
              " CI results are recorded only for the PRs listed below, each with its stated source."), ""]
    if agg["ci_comparison"] == "NOT_MEASURED":
        L += ["CI COMPARISON NOT MEASURED", ""]
    else:
        src = {str(r["pr_number"]): r["ci_result"].get("source") for r in rows if isinstance(r["ci_result"], dict)
               and r["ci_result"].get("status") == "KNOWN"}
        L += ["CI comparison per PR:"] + ["- #%s: %s%s" % (k, v, " (CI source: %s)" % src[k] if k in src else "")
                                          for k, v in agg["ci_agreement"].items()] + [""]
    cov, om = agg["coverage"], agg["omissions"]
    L += ["## Counts", "Attempts: %d" % n,
          "Outcomes: %s" % ", ".join("%s %d of %d" % (k, v, n) for k, v in sorted(agg["outcome_counts"].items())),
          "Coverage: %d of %d PRs had at least one applicable check executed." % (cov["numerator"], cov["denominator"]),
          "Model omissions: %d of %d applicable checks were not run (rate %.3f)." % (om["count"], om["denominator"], om["rate"]),
          "BUDGET_EXCEEDED: %d of %d PRs." % (agg["budget_exceeded"], n),
          "NO_APPLICABLE_CHECKS: %d of %d PRs." % (agg["no_applicable_checks"], n),
          "Runtime: median %.3f s, maximum %.3f s." % (agg["runtime_median_s"], agg["runtime_max_s"]),
          "Cleanup states of containers: %s." % ", ".join("%s %d" % kv for kv in agg["cleanup_states"]["containers"].items()),
          "Cleanup states of work_dir: %s." % ", ".join("%s %d" % kv for kv in agg["cleanup_states"]["work_dir"].items()),
          "Runs with a cleanup state of REMAINING or NOT_VERIFIED in either field: %d of %d." % (
              sum(1 for r in rows if CLEANUP_UNCLEAN & {str((r["cleanup"] if isinstance(r["cleanup"], dict) else {}).get(f))
                                                        for f in ("containers", "work_dir")}), n), ""]
    if node:
        L += ["## Policy-2 labels (mechanical, from recorded exit codes)",
              "Labels: %s." % (", ".join("%s %d of %d" % (k, v, n) for k, v in sorted(agg["p2_label_counts"].items())) or "none"),
              "Baseline runs (per PR base): %d." % agg["p2_baseline_runs"],
              "NOT_VERIFIABLE_* rows are not failures of the PR and are not in the failure classes. FAIL_NEW is a candidate for KyJahn's "
              "review only; no agent sets CONFIRMED.", ""]
    if agg["baseline_failing_checks"]:
        L += ["Recorded clean-tree baseline: %s exits non-zero on the clean tree, so a failure of it may not be caused by the PR." % (
            ", ".join("%s (exit %s)" % (k, "/".join(str(c) for c in v)) for k, v in agg["baseline_failing_checks"].items())), ""]
    elif any(r.get("baseline_check_exit_codes") for r in rows):
        L += ["Recorded clean-tree baseline: no check exits non-zero on the clean tree.", ""]
    else:
        L += ["Recorded clean-tree baseline: none supplied.", ""]
    if agg["failure_class_counts"]:
        L += ["Failure classes: %s" % ", ".join("%s %d" % kv for kv in sorted(agg["failure_class_counts"].items())), ""]
    if meta.get("selected") is not None:
        L += ["## Selected merge commits (newest first)"]
        L += ["- #%s merge %s base %s head %s" % (e["number"], e["merge_sha"], e["base_sha"], e["head_sha"]) for e in meta["selected"]]
        L += ["", "## Excluded merge commits in the window (counts: %s)" % json.dumps(meta["excluded_counts"], sort_keys=True)]
        L += ["- %s %s %s" % (e["merge_sha"], e["reason"], "#%s" % e["number"] if e["number"] is not None else "no PR number")
              for e in meta["excluded"]]
        L += [""]
    L += ["## Rows"] + [row_line_node(r, agg["p2_rows"][str(r["pr_number"])]) if node else row_line(r) for r in rows] + ["", "DECISION:", ""]
    text = "\n".join(L)
    for pat in FORBIDDEN_WORDING:
        if re.search(pat, text, re.I):
            raise Refusal("SUMMARY_WORDING", "the generated summary contains forbidden wording %r" % pat, 2)
    return text


def cmd_aggregate(args):
    node = getattr(args, "profile", None) == "node"
    rows = json.loads(Path(args.rows).read_text(encoding="utf-8"))
    validate_rows(rows, node)
    rows = finalize_rows(rows, node)
    agg = compute_aggregate(rows)
    if node:
        agg.update(p2_aggregate_fields(rows))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    write_text_atomic(out / "aggregate.json", dump_json(agg))
    write_text_atomic(out / "summary.md", render_summary(rows, agg))
    print("aggregate written for %d attempts" % agg["attempts"])
    if agg["ci_comparison"] == "NOT_MEASURED":
        print("CI COMPARISON NOT MEASURED")
    return 0


# ------------------------------------------------------------------ run (P01 to P06, P08)
def prnw_cmd(*args):
    return [sys.executable, "-m", "prnw", *args]


def make_read_only(root):
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        for name in filenames:
            p = os.path.join(dirpath, name)
            if not os.path.islink(p):
                os.chmod(p, os.lstat(p).st_mode & ~0o222)
        os.chmod(dirpath, os.lstat(dirpath).st_mode & ~0o222)


def fixture_bytes(root):
    total = 0
    for dirpath, _d, files in os.walk(root):
        for f in files:
            p = os.path.join(dirpath, f)
            if not os.path.islink(p):
                total += os.lstat(p).st_size
    return total


def run_logged(argv, env_extra, cwd, timeout):
    """Run a prnw command. Returns (returncode or None on timeout, stdout, seconds)."""
    env = dict(os.environ)
    env.update(env_extra)
    COMMAND_LOG.append({"argv": argv, "env": dict(env_extra)})
    t0 = time.monotonic()
    p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         errors="replace")
    try:
        out, _err = p.communicate(timeout=timeout)
        return p.returncode, out, time.monotonic() - t0
    except subprocess.TimeoutExpired:
        p.send_signal(signal.SIGTERM)  # the product cleans up its own containers on SIGTERM
        try:
            out, _err = p.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            p.kill()
            out, _err = p.communicate()
        return None, out or "", time.monotonic() - t0
    except BaseException:
        p.kill()
        p.communicate()
        raise


def read_trace_events(trace):
    events = []
    try:
        for line in Path(trace).read_text(encoding="utf-8").splitlines():
            if line.strip():
                events.append(json.loads(line))
    except (OSError, ValueError):
        pass
    return events


def verify_trace(trace, cwd):
    rc, out, _ = run_logged(prnw_cmd("verify", str(trace)), {}, cwd, 300)
    return {"exit_code": rc, "result": "PASS" if rc == 0 else "FAIL"}


def wrapper_reason(events, check_id):
    """The first DRIFT: or SETUP: line the wrapper printed for a check, read from the trace's tool_result excerpt."""
    for e in events:
        p = e.get("payload") or {}
        if p.get("check_id") == check_id and "stdout_excerpt" in p:
            for line in str(p["stdout_excerpt"]).splitlines():
                if line.startswith("DRIFT:") or line.startswith("SETUP:"):
                    return line[:300]
    return None


def executed_entry(e, events, node):
    entry = {"id": e["id"], "exit_code": e["exit_code"]}
    if node:   # policy 2 keeps the stdout hash (P16 pointer) and the wrapper's reason line (P12)
        if e.get("stdout_sha256"):
            entry["stdout_sha256"] = e["stdout_sha256"]
        if e["exit_code"] in (75, 76):
            reason = wrapper_reason(events, e["id"])
            if reason:
                entry["wrapper_reason"] = reason
    return entry


def attempt_row(number, results, fixture, out_dir, rc, stdout, seconds, baseline, node=False):
    m = re.search(r"^RUN_ID=(\S+)", stdout or "", re.M)
    runs = out_dir / "runs"
    run_dir = runs / m.group(1) if m and (runs / m.group(1)).is_dir() else None
    if run_dir is None and runs.is_dir():
        found = sorted(p for p in runs.iterdir() if p.is_dir())
        run_dir = found[0] if len(found) == 1 else None
    report, trace = None, None
    if run_dir is not None:
        try:
            report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            report = None
        if (run_dir / "trace.jsonl").is_file():
            trace = run_dir / "trace.jsonl"
    events = read_trace_events(trace) if trace else []
    applicable = []
    for e in events[1:]:
        payload = e.get("payload") or {}
        if e.get("state") == "SCOPING" and "applicable_check_ids" in payload:
            applicable = list(payload["applicable_check_ids"])
            break
    checks = (report or {}).get("checks") or {}
    row = {"pr_number": number,
           "run_id": (report or {}).get("run_id") or (m.group(1) if m else (run_dir.name if run_dir else "no_run_id_pr_%d" % number)),
           "terminal_state": (report or {}).get("terminal_state") or ("PILOT_TIMEOUT" if rc is None else "NO_REPORT"),
           "outcome": (report or {}).get("outcome") or "NONE",
           "reason_codes": list((report or {}).get("reason_codes") or ([] if report else ["NO_REPORT"])),
           "applicable_check_ids": applicable,
           "selected_check_ids": list(checks.get("selected") or []),
           "applicable_not_run": list(checks.get("applicable_not_run") or []),
           "not_selected_check_ids": list(checks.get("not_selected") or []),
           "executed": [executed_entry(e, events, node) for e in checks.get("executed") or []],
           "runtime_s": round(seconds, 3),
           "cleanup": (report or {}).get("cleanup") or {"containers": "NOT_VERIFIED", "work_dir": "NOT_VERIFIED"},
           "ci_result": {"status": "UNKNOWN"},
           "cites": list((report or {}).get("cites") or []),
           "merge_authorization": bool((report or {}).get("merge_authorization", False)),
           "prnw_exit_code": rc}
    if trace:
        row["trace_path"] = os.path.relpath(trace, results)
        row["trace_sha256"] = sha256_file(trace)
        row["verify"] = verify_trace(trace, results)
    else:
        row["trace_path"] = None
        row["trace_sha256"] = "none"
        row["trace_missing_reason"] = "no trace.jsonl was written (prnw run exit code %s)" % ("none, timed out" if rc is None else rc)
        row["verify"] = {"exit_code": None, "result": "NOT_RUN"}
    if baseline:
        row["baseline_check_exit_codes"] = dict(baseline)
    row["fixture_bytes"] = fixture_bytes(fixture)
    return row


def pilot_error_row(number, text):
    return {"pr_number": number, "run_id": "no_run_pr_%d" % number, "terminal_state": "PILOT_ERROR", "outcome": "NONE",
            "reason_codes": ["PILOT_ERROR"], "applicable_check_ids": [], "selected_check_ids": [], "applicable_not_run": [],
            "not_selected_check_ids": [], "executed": [], "runtime_s": 0.0,
            "cleanup": {"containers": "NOT_VERIFIED", "work_dir": "NOT_VERIFIED"}, "fixture_bytes": 0,
            "ci_result": {"status": "UNKNOWN"}, "trace_path": None, "trace_sha256": "none", "trace_missing_reason": text,
            "verify": {"exit_code": None, "result": "NOT_RUN"}, "cites": [], "merge_authorization": False}


def check_source(source):
    """P01: a local directory only. Anything that could make git use the network or an external helper is refused."""
    if not source or source.startswith("-"):
        raise Refusal("SOURCE_REFUSED", "--source must be a local directory path and must not start with a dash")
    if "://" in source or re.match(r"[^/]*:", source):
        raise Refusal("SOURCE_REFUSED", "--source must be a local directory, not a URL or a host:path address")
    if not os.path.isdir(source):
        raise Refusal("SOURCE_REFUSED", "--source is not an existing local directory")
    return os.path.abspath(source)


def check_authorization(text):
    """P04/P07: required, and checked against the summary's banned wording before any PR runs."""
    if not text or not text.strip():
        raise Refusal("AUTHORIZATION_MISSING", "run requires --authorization: who authorized the replay, when, which cut-off and N")
    for pat in FORBIDDEN_WORDING:
        if re.search(pat, text, re.I):
            raise Refusal("AUTHORIZATION_WORDING", "the authorization text contains wording the summary may not carry (%r); "
                          "reword it and run again before any PR is replayed" % pat)


def check_pre_replay_report(path, policy_sha, image):
    """P19: a policy-2 replay needs the offline pre-replay report, bound to this policy file and this image."""
    if not path or not os.path.isfile(path):
        raise Refusal("PRE_REPLAY_REPORT_MISSING", "run --profile node requires --pre-replay-report: the offline report of P19")
    try:
        report = json.loads(Path(path).read_text(encoding="utf-8"))
    except ValueError:
        raise Refusal("PRE_REPLAY_REPORT_MISMATCH", "the pre-replay report is not valid JSON")
    if not isinstance(report, dict) or report.get("policy_sha256") != policy_sha or report.get("image_ref") != image:
        raise Refusal("PRE_REPLAY_REPORT_MISMATCH", "the pre-replay report names another policy file hash or another image")


def check_authorization_complete(text, policy_sha, image):
    """P19: the authorization text carries the policy file SHA-256 and the image digest, before the first row."""
    digest = image.split("@sha256:", 1)[1]
    if policy_sha not in text or digest not in text:
        raise Refusal("AUTHORIZATION_INCOMPLETE", "the authorization text must carry the policy file SHA-256 (%s) and the image digest "
                      "(sha256:%s)" % (policy_sha, digest))


def cmd_run(args):
    node = getattr(args, "profile", None) == "node"
    source = check_source(args.source)
    results = Path(os.path.abspath(args.results))
    if is_inside_git_work_tree(results):
        raise Refusal("RESULTS_DIR_IN_GIT_WORKTREE", "the results directory lies inside a git work tree; nothing was written")
    if os.path.lexists(results) and not results.is_dir():
        raise Refusal("RESULTS_DIR_NOT_EMPTY", "the results path already exists and is not a directory; it is left untouched")
    if results.exists() and any(results.iterdir()):
        raise Refusal("RESULTS_DIR_NOT_EMPTY", "the results directory is not empty; rows are never rewritten")
    policy_bytes = Path(args.policy).read_bytes()
    try:
        policy = json.loads(policy_bytes.decode("utf-8"))
    except ValueError as exc:
        raise Refusal("POLICY_INVALID", "the policy is not valid JSON: %s" % exc)
    if node:
        record = load_build_record(args.build_record)
        image = policy.get("image") if isinstance(policy, dict) else None
        runtime = args.runtime_digest or (read_runtime_digest(image) if isinstance(image, str) and IMAGE_REF_RE.fullmatch(image) else None)
        bad = policy_violations_node(policy, args.repo_id, record, runtime)
    else:
        bad = policy_violations(policy, args.repo_id)
    if bad:
        raise Refusal("POLICY_REFUSED", "; ".join(bad))
    if node:
        check_pre_replay_report(args.pre_replay_report, sha256_bytes(policy_bytes), policy["image"])
        check_authorization(args.authorization)
        check_authorization_complete(args.authorization, sha256_bytes(policy_bytes), policy["image"])
    baseline = None
    if args.baseline:
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    created = not os.path.lexists(results)
    try:
        return run_replay(args, source, results, policy, policy_bytes, baseline)
    except BaseException:
        if (results / "rows.jsonl").exists():
            raise  # the replay started: the record stays
        # a refusal before the first PR leaves nothing behind
        if created:
            discard(results)
        elif results.is_dir():
            for child in results.iterdir():
                discard(child)
        raise


def baseline_row(number, results, mirror, selection, args, timeout):
    """P16: one recorded run of the product on a reversed fixture (snapshot = the PR base tree). Never retried, never edited."""
    pr_dir = results / ("pr-%d" % number)
    fx, out_dir = pr_dir / "base-fixture", pr_dir / "base-out"
    try:
        build_fixture(mirror, selection, number, fx, args.repo_id, reversed_=True)
        rc, stdout, seconds = run_logged(
            prnw_cmd("run", "--pr", str(fx), "--policy", str(results / "policy.json"), "--out", str(out_dir)),
            {"PRNW_WORK_DIR": str(results / "workdirs")}, str(results), timeout)
        b = attempt_row(number, results, fx, out_dir, rc, stdout, seconds, None, node=True)
    except Exception as exc:  # noqa: BLE001  a baseline that could not run is recorded, not retried
        b = pilot_error_row(number, "the baseline run failed: %s" % type(exc).__name__)
        b["run_id"] = "no_run_base_pr_%d" % number
    keep = ("run_id", "trace_path", "trace_sha256", "trace_missing_reason", "verify", "cites", "executed", "runtime_s", "terminal_state",
            "outcome", "reason_codes", "cleanup", "prnw_exit_code")
    return {k: b[k] for k in keep if k in b}


def run_replay(args, source, results, policy, policy_bytes, baseline):
    node = getattr(args, "profile", None) == "node"
    results.mkdir(parents=True, mode=0o700, exist_ok=True)
    (results / "workdirs").mkdir(mode=0o700, exist_ok=True)
    policy_copy = results / "policy.json"
    policy_copy.write_bytes(policy_bytes)
    policy_sha = sha256_bytes(policy_bytes)
    # The one command that names the source: a read-only mirror clone (P01).
    mirror = results / "mirror.git"
    rc, _ = git("clone", "-q", "--mirror", "--no-hardlinks", "--", source, str(mirror), check=False)
    if rc != 0:
        raise Refusal("SOURCE_CLONE_FAILED", "the source repository could not be cloned")
    git("-C", mirror, "config", "--remove-section", "remote.origin", check=False)
    make_read_only(mirror)
    selection = select_set(mirror, args.cutoff, args.n)
    check_authorization(args.authorization)
    write_text_atomic(results / "selection.json", dump_json(selection))
    timeout = float(policy.get("limits", {}).get("run_timeout_s", 600)) + 120
    rows, journal = [], results / "rows.jsonl"
    with open(journal, "a", encoding="utf-8") as f:
        first = {"record": "authorization", "authorization": args.authorization, "cutoff_sha": args.cutoff, "n": args.n,
                 "repo_id": args.repo_id, "policy_sha256": policy_sha}
        if node:
            first.update({"profile": "node", "image_digest": policy["image"].split("@", 1)[1],
                          "build_record_sha256": sha256_file(args.build_record), "pre_replay_report_sha256": sha256_file(args.pre_replay_report)})
        f.write(json.dumps(first, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())
    for entry in selection["selected"]:
        number = entry["number"]
        pr_dir = results / ("pr-%d" % number)
        fx, out_dir = pr_dir / "fixture", pr_dir / "out"
        try:
            t0 = time.monotonic()
            build_fixture(mirror, selection, number, fx, args.repo_id)
            build_s = time.monotonic() - t0
            rc, stdout, seconds = run_logged(
                prnw_cmd("run", "--pr", str(fx), "--policy", str(policy_copy), "--out", str(out_dir)),
                {"PRNW_WORK_DIR": str(results / "workdirs")}, str(results), timeout)
            row = attempt_row(number, results, fx, out_dir, rc, stdout, seconds, baseline, node=node)
            row["fixture_build_s"] = round(build_s, 3)
            if node and any(e.get("exit_code") not in (0, None, 75, 76) for e in row["executed"]) \
                    and not any(e.get("exit_code") in (75, 76) for e in row["executed"]):
                row["baseline"] = baseline_row(number, results, mirror, selection, args, timeout)
        except Exception as exc:  # noqa: BLE001  every attempt gets a row
            row = pilot_error_row(number, "the pilot failed on this PR: %s" % type(exc).__name__)
        rows.append(row)
        with open(journal, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
    validate_rows(rows, node)
    rows = finalize_rows(rows, node)
    agg = compute_aggregate(rows)
    if node:
        agg.update(p2_aggregate_fields(rows))
    model_path = os.environ.get("PRNW_MODEL_PATH")
    meta = {"repo_id": args.repo_id, "cutoff_sha": args.cutoff, "n": args.n, "replayed_count": selection["replayed_count"],
            "policy_sha256": policy_sha, "image_digest": policy["image"].split("@", 1)[1],
            "model_digest": sha256_file(model_path) if model_path and os.path.isfile(model_path) else "UNKNOWN",
            "authorization": args.authorization, "selected": selection["selected"], "excluded": selection["excluded"],
            "excluded_counts": selection["excluded_counts"]}
    doc = {"cutoff_sha": args.cutoff, "n": args.n, "replayed_count": selection["replayed_count"], "repo_id": args.repo_id,
           "selection": selection, "policy_sha256": policy_sha, "image_digest": meta["image_digest"],
           "model_digest": meta["model_digest"], "pr_text_source": "MERGE_COMMIT_MESSAGE", "authorization": args.authorization,
           "baseline_sha256": sha256_bytes(Path(args.baseline).read_bytes()) if args.baseline else None,
           "command_log": COMMAND_LOG, "rows": rows, "aggregate": agg, "decision": "", "no_threshold_set_in_advance": True}
    if node:
        doc.update({"profile": "node", "build_record_sha256": sha256_file(args.build_record),
                    "pre_replay_report_sha256": sha256_file(args.pre_replay_report), "limits": policy.get("limits")})
    write_text_atomic(results / "results.json", dump_json(doc))
    write_text_atomic(results / "summary.md", render_summary(rows, agg, meta))
    print("replay finished: %d attempts, outcomes %s" % (agg["attempts"], json.dumps(agg["outcome_counts"], sort_keys=True)))
    if agg["ci_comparison"] == "NOT_MEASURED":
        print("CI COMPARISON NOT MEASURED")
    print("summary: %s" % (results / "summary.md"))
    return 0


# ------------------------------------------------------------------ compare (P18)
COMPARE_P2_ONLY = ("pass_prs", "fail_new_prs", "fails_on_base_prs", "not_verifiable_drift_prs", "not_verifiable_setup_prs",
                   "baseline_unknown_prs", "baseline_runtime_median_s", "baseline_runtime_max_s")
COMPARE_LABEL_FIELDS = {"pass_prs": "PASS", "fail_new_prs": "FAIL_NEW", "fails_on_base_prs": "FAILS_ON_BASE",
                        "not_verifiable_drift_prs": NV_DRIFT, "not_verifiable_setup_prs": NV_SETUP, "baseline_unknown_prs": "BASELINE_UNKNOWN"}


def _load_results(path, what):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        selected = [int(e["number"]) for e in doc["selection"]["selected"]]
        doc["rows"], doc["aggregate"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise Refusal("RESULTS_INVALID", "cannot read the %s results file: %s" % (what, type(exc).__name__))
    return doc, sorted(selected)


def _column(doc, n, node):
    agg, rows = doc["aggregate"], doc["rows"]
    col = {f: agg[f] for f in ("outcome_counts", "budget_exceeded", "no_applicable_checks", "coverage", "omissions", "runtime_median_s",
                               "runtime_max_s", "cleanup_not_removed")}
    bases = [r["baseline"] for r in rows if isinstance(r.get("baseline"), dict)] if node else []
    runs = [r.get("verify") for r in rows] + [b.get("verify") for b in bases]
    col["verify_not_pass"] = {"count": sum(1 for v in runs if not (isinstance(v, dict) and v.get("result") == "PASS")), "denominator": len(runs)}
    for f in COMPARE_P2_ONLY:
        col[f] = "NOT_APPLICABLE"
    if node:
        counts = agg.get("p2_label_counts") or {}
        for f, label in COMPARE_LABEL_FIELDS.items():
            col[f] = {"count": counts.get(label, 0), "denominator": n}
        times = [b.get("runtime_s") for b in bases if isinstance(b.get("runtime_s"), (int, float))]
        col["baseline_runtime_median_s"] = statistics.median(times) if times else "NO_BASELINE_RUNS"
        col["baseline_runtime_max_s"] = max(times) if times else "NO_BASELINE_RUNS"
    return col


def _ci_lines(doc, title):
    rows = {str(r["pr_number"]): r for r in doc["rows"]}
    out = []
    for k, v in (doc["aggregate"].get("ci_agreement") or {}).items():
        ci = rows.get(k, {}).get("ci_result")
        if isinstance(ci, dict) and ci.get("status") == "KNOWN":
            out.append("- %s #%s: %s (CI source: %s)" % (title, k, v, ci.get("source")))
    return out


def render_comparison(j, p1, p2, numbers):
    n = len(numbers)
    c1, c2 = j["policy1"], j["policy2"]

    def cnt(v):
        return "NOT_APPLICABLE (policy 1 has no such field)" if v == "NOT_APPLICABLE" else "%d of %d" % (v["count"], v["denominator"])

    def column(title, c, node):
        L = ["## %s" % title,
             "Outcomes: %s." % (", ".join("%s %d of %d" % (k, v, n) for k, v in sorted(c["outcome_counts"].items())) or "none"),
             "BUDGET_EXCEEDED: %d of %d PRs." % (c["budget_exceeded"], n),
             "NO_APPLICABLE_CHECKS: %d of %d PRs." % (c["no_applicable_checks"], n),
             "PRs with at least one applicable check executed: %d of %d." % (c["coverage"]["numerator"], c["coverage"]["denominator"]),
             "Model omissions of applicable checks: %d of %d (rate %.3f)." % (c["omissions"]["count"], c["omissions"]["denominator"],
                                                                             c["omissions"]["rate"]),
             "Runtime (head runs): median %s s, maximum %s s." % (c["runtime_median_s"], c["runtime_max_s"]),
             "Runs with cleanup REMAINING or NOT_VERIFIED: %d of %d." % (c["cleanup_not_removed"], n),
             "Runs with a verify result other than PASS: %s." % cnt(c["verify_not_pass"])]
        for f, label in (("pass_prs", "PASS (all executed checks pass)"), ("fail_new_prs", "FAIL_NEW"), ("fails_on_base_prs", "FAILS_ON_BASE"),
                         ("not_verifiable_drift_prs", NV_DRIFT), ("not_verifiable_setup_prs", NV_SETUP),
                         ("baseline_unknown_prs", "BASELINE_UNKNOWN")):
            L.append("%s: %s." % (label, cnt(c[f])))
        L.append("Baseline runtime: median %s, maximum %s." % (c["baseline_runtime_median_s"], c["baseline_runtime_max_s"]))
        return L + [""]

    L = ["# Night-Watchman pilot comparison: policy 1 and policy 2 (DRAFT, for KyJahn's review before anything is committed)", "",
         "PR set (the same in both columns): %s." % ", ".join("#%d" % k for k in numbers),
         "SAMPLE: these %d PRs, as selected; this supports no claim beyond them." % n,
         "NO THRESHOLD SET IN ADVANCE; the decision is KyJahn's judgement after reading this comparison.",
         "Policy 1 values are copied unchanged from its recorded results file; nothing was re-run.", ""]
    if j["ci_comparison"] == "NOT_MEASURED":
        L += ["CI COMPARISON NOT MEASURED", ""]
    else:
        L += ["CI comparison, only where a CI result is known (the source is stated for each):"] + _ci_lines(p1, "policy 1") + _ci_lines(p2, "policy 2") + [""]
    L += column("POLICY 1", c1, False) + column("POLICY 2", c2, True)
    L += ["VALUE QUESTION: LamportLogic's CI `verify` already runs lint, type-check, the gate and tests, and a merged PR presumably passed "
          "it (INFERENCE; UNKNOWN whether any merge bypassed it). On merged PRs the expected number of FAIL_NEW rows is therefore close "
          "to zero, and a count of zero does not show that Night-Watchman adds value or lacks it. What this comparison can measure is "
          "coverage with a result a reader can trust (executed, verifiable, not failing on the base), runtime, omissions, and agreement "
          "of a head pass with CI where a CI result is known.", "",
          "The second-run properties (isolated sandbox, image by digest, trace verified offline) are design properties checked by P06 "
          "and the R-requirements. They are not a count and not a measured gain.", "",
          "This comparison makes no statement about whether any PR should be merged.", "", "DECISION:", ""]
    text = "\n".join(L)
    for pat in FORBIDDEN_WORDING:
        if re.search(pat, text, re.I):
            raise Refusal("SUMMARY_WORDING", "the generated comparison contains forbidden wording %r" % pat)
    return text


def cmd_compare(args):
    p1, nums1 = _load_results(args.policy1, "policy 1")
    p2, nums2 = _load_results(args.policy2, "policy 2")
    if nums1 != nums2:
        raise Refusal("PR_SET_MISMATCH", "the two results files do not list the same PR numbers (only in policy 1: %s; only in policy 2: %s)" % (
            sorted(set(nums1) - set(nums2)), sorted(set(nums2) - set(nums1))))
    if "p2_label_counts" not in p2["aggregate"]:
        raise Refusal("RESULTS_INVALID", "the policy-2 results file has no p2_label_counts (it was not aggregated with --profile node)")
    n = len(nums1)
    measured = "MEASURED" if "MEASURED" in (p1["aggregate"].get("ci_comparison"), p2["aggregate"].get("ci_comparison")) else "NOT_MEASURED"
    j = {"policy1": _column(p1, n, False), "policy2": _column(p2, n, True), "pr_numbers": nums1, "ci_comparison": measured}
    text = render_comparison(j, p1, p2, nums1)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    write_text_atomic(out / "comparison.json", dump_json(j))
    write_text_atomic(out / "comparison.md", text)
    print("comparison written for %d PRs" % n)
    if measured == "NOT_MEASURED":
        print("CI COMPARISON NOT MEASURED")
    return 0


# ------------------------------------------------------------------ pre-replay-report (P19)
def install_blobs(mirror, commit, pm):
    """{path: git blob id} of the install inputs of a commit, from git objects only."""
    rc, out = git("-C", mirror, "ls-tree", "-r", "-z", commit, check=False)
    if rc != 0:
        raise Refusal("GIT_FAILED", "the tree of %s cannot be listed" % commit[:12])
    lock = "pnpm-lock.yaml" if pm == "pnpm" else "package-lock.json"
    found = {}
    for rec in out.split("\0"):
        if not rec:
            continue
        meta, path = rec.split("\t", 1)
        parts = path.split("/")
        if path in (lock, "pnpm-workspace.yaml", "package.json", ".npmrc") or (len(parts) == 3 and parts[0] == "packages" and parts[2] == "package.json"):
            found[path] = meta.split()[2]
    return found


def first_difference(candidate, baked):
    for path in sorted(set(candidate) | set(baked)):
        if candidate.get(path) != baked.get(path):
            return path
    return None


def _optional_json(path):
    if not path:
        return "UNKNOWN"
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Refusal("USAGE", "cannot read %s as JSON" % path)


def cmd_pre_replay_report(args):
    record = load_build_record(args.build_record)
    policy_sha = sha256_file(args.policy)
    selection = select_set(args.mirror, args.cutoff, args.n)
    pm = (record.get("package_manager") or {}).get("name", "pnpm")
    baked = {i["path"]: i["git_blob"] for i in record.get("inputs") or []}
    prs = []
    for e in selection["selected"]:
        fd_head = first_difference(install_blobs(args.mirror, e["head_sha"], pm), baked)
        fd_base = first_difference(install_blobs(args.mirror, e["base_sha"], pm), baked)
        prs.append({"number": e["number"], "head_matches_baked": fd_head is None, "base_matches_baked": fd_base is None,
                    "first_difference_head": fd_head, "first_difference_base": fd_base, "verifiable": fd_head is None and fd_base is None})
    proofs = _optional_json(args.proofs)
    proofs = proofs if isinstance(proofs, dict) else {}
    ok = sum(1 for p in prs if p["verifiable"])
    doc = {"cutoff_sha": args.cutoff, "n": args.n, "replayed_count": selection["replayed_count"], "policy_sha256": policy_sha,
           "image_ref": record["image_ref"], "runtime_digest": args.runtime_digest or "UNKNOWN", "offline": True, "prs": prs,
           "verifiable_count": ok, "not_verifiable_count": len(prs) - ok,
           "clean_snapshot_records": _optional_json(args.clean_records), "peaks": _optional_json(args.peaks),
           "i6": proofs.get("i6", "UNKNOWN"), "i7": proofs.get("i7", "UNKNOWN"), "dropped_candidates": _optional_json(args.dropped)}
    write_text_atomic(args.out, dump_json(doc))
    print("pre-replay report: %d of %d PRs verifiable (head and base install inputs equal the baked set)" % (ok, len(prs)))
    return 0


# ------------------------------------------------------------------ audit (P06)
def cmd_audit(args):
    results = Path(args.results)
    doc = json.loads((results / "results.json").read_text(encoding="utf-8"))
    problems, listed = [], set()
    for row in doc["rows"]:
        if row["trace_sha256"] == "none":
            continue
        trace = results / row["trace_path"]
        listed.add(os.path.realpath(trace))
        if not trace.is_file() or sha256_file(trace) != row["trace_sha256"]:
            problems.append("TRACE_HASH_MISMATCH: PR %s %s" % (row["pr_number"], row["trace_path"]))
            continue
        fresh = verify_trace(trace, results)
        if fresh != row["verify"]:
            problems.append("VERIFY_MISMATCH: PR %s recorded %s, now %s" % (row["pr_number"], row["verify"], fresh))
    for row in doc["rows"]:   # policy 2: a baseline run is a row of its own, with its own trace
        b = row.get("baseline")
        if not isinstance(b, dict) or b.get("trace_sha256") in (None, "none"):
            continue
        trace = results / b["trace_path"]
        listed.add(os.path.realpath(trace))
        if not trace.is_file() or sha256_file(trace) != b["trace_sha256"]:
            problems.append("TRACE_HASH_MISMATCH: PR %s baseline %s" % (row["pr_number"], b["trace_path"]))
            continue
        fresh = verify_trace(trace, results)
        if fresh != b["verify"]:
            problems.append("VERIFY_MISMATCH: PR %s baseline recorded %s, now %s" % (row["pr_number"], b["verify"], fresh))
    for dirpath, _dirs, files in os.walk(results):
        for f in files:
            if f == "trace.jsonl" and os.path.realpath(os.path.join(dirpath, f)) not in listed:
                problems.append("UNLISTED_TRACE: %s" % os.path.relpath(os.path.join(dirpath, f), results))
    for line in problems:
        print(line)
    if problems:
        return 1
    print("audit ok: %d rows" % len(doc["rows"]))
    return 0


# ------------------------------------------------------------------ main
def build_parser():
    ap = argparse.ArgumentParser(prog="replay.py", description="PR Night-Watchman pilot (read-only replay)")
    sub = ap.add_subparsers(dest="command", required=True)
    s = sub.add_parser("select")
    s.add_argument("--repo", required=True)
    s.add_argument("--cutoff", required=True)
    s.add_argument("--n", type=int, required=True)
    s.add_argument("--out", required=True)
    s.set_defaults(func=cmd_select)
    f = sub.add_parser("fixture")
    f.add_argument("--repo", required=True)
    f.add_argument("--selection", required=True)
    f.add_argument("--number", type=int, required=True)
    f.add_argument("--out", required=True)
    f.add_argument("--repo-id", default=DEFAULT_REPO_ID)
    f.add_argument("--reversed", action="store_true", help="policy 2 (P16): base := the PR head, head := the PR base")
    f.set_defaults(func=cmd_fixture)
    c = sub.add_parser("check-policy")
    c.add_argument("--policy", required=True)
    c.add_argument("--repo-id", default=DEFAULT_REPO_ID)
    c.add_argument("--profile", choices=["node"], default=None, help="policy-2 lint (P15); without it the policy-1 lint runs unchanged")
    c.add_argument("--build-record", default=None)
    c.add_argument("--runtime-digest", default=None, help="sha256:<hex> the runtime holds; read from the runtime when omitted")
    c.set_defaults(func=cmd_check_policy)
    r = sub.add_parser("run")
    r.add_argument("--source", required=True)
    r.add_argument("--cutoff", required=True)
    r.add_argument("--n", type=int, required=True)
    r.add_argument("--policy", required=True)
    r.add_argument("--results", required=True)
    r.add_argument("--repo-id", default=DEFAULT_REPO_ID)
    r.add_argument("--baseline", help="JSON {check_id: exit_code} from a recorded run of each check on the clean cut-off tree")
    r.add_argument("--authorization", default=None, help="REQUIRED: who authorized this replay, when, which cut-off and N "
                                                          "(recorded verbatim, first, in rows.jsonl)")
    r.add_argument("--profile", choices=["node"], default=None, help="policy 2 (spec 12.6)")
    r.add_argument("--build-record", default=None)
    r.add_argument("--pre-replay-report", default=None)
    r.add_argument("--runtime-digest", default=None)
    r.set_defaults(func=cmd_run)
    a = sub.add_parser("aggregate")
    a.add_argument("--rows", required=True)
    a.add_argument("--out", required=True)
    a.add_argument("--profile", choices=["node"], default=None, help="policy 2: add the P12/P16 labels")
    a.set_defaults(func=cmd_aggregate)
    u = sub.add_parser("audit")
    u.add_argument("--results", required=True)
    u.set_defaults(func=cmd_audit)
    k = sub.add_parser("compare")
    k.add_argument("--policy1", required=True)
    k.add_argument("--policy2", required=True)
    k.add_argument("--out", required=True)
    k.set_defaults(func=cmd_compare)
    p = sub.add_parser("pre-replay-report")
    p.add_argument("--mirror", required=True)
    p.add_argument("--cutoff", required=True)
    p.add_argument("--n", type=int, required=True)
    p.add_argument("--policy", required=True)
    p.add_argument("--build-record", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--clean-records", default=None)
    p.add_argument("--peaks", default=None)
    p.add_argument("--dropped", default=None)
    p.add_argument("--proofs", default=None)
    p.add_argument("--runtime-digest", default=None)
    p.set_defaults(func=cmd_pre_replay_report)
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except Refusal as exc:
        print(exc.text(), file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    sys.exit(main())
