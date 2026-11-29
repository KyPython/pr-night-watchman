#!/usr/bin/env python3
"""PR Night-Watchman pilot: read-only replay of merged PRs (spec section 12). Operator tooling, not product code.

DRAFT, implementation stage, 2026-11-29. Independent review and an owner authorization are required before any
replay on the real repository (P07). Standard library only. The product is only ever run as
`python -m prnw run|verify` (P08); no prnw module is imported.

Subcommands: select | fixture | check-policy | run | aggregate | audit.
The command-line contract is written at the top of tests/pilot/pilot_synth.py.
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


def build_fixture(repo, selection, number, out, repo_id):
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
        git("-C", work, "-c", "uploadpack.allowAnySHA1InWant=true", "-c", "protocol.file.allow=always", "fetch", "-q", "--no-tags",
            "--", repo, "%s:refs/heads/pr-head" % entry["head_sha"])
        rc, _ = git("-C", work, "cat-file", "-e", entry["base_sha"] + "^{commit}", check=False)
        if rc != 0:
            raise Refusal("FIXTURE_INCOMPLETE", "the base commit is not in the fixture repository")
    except BaseException:
        # a partial fixture must not block a retry
        discard(work)
        if created_out:
            try:
                out.rmdir()
            except OSError:
                pass
        raise
    meta = {"repo_id": repo_id, "number": entry["number"], "title": entry["title"], "author": entry["author"],
            "body": entry["body"], "base": entry["base_sha"], "head": entry["head_sha"]}
    (out / "pr.json").write_text(dump_json(meta), encoding="utf-8")
    return out


def cmd_fixture(args):
    selection = json.loads(Path(args.selection).read_text(encoding="utf-8"))
    build_fixture(args.repo, selection, args.number, args.out, args.repo_id)
    print("fixture for PR #%d written" % args.number)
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


def cmd_check_policy(args):
    try:
        policy = json.loads(Path(args.policy).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print("POLICY_INVALID: cannot read the policy: %s" % exc, file=sys.stderr)
        return 2
    bad = policy_violations(policy, args.repo_id)
    for line in bad:
        print(line, file=sys.stderr)
    if bad:
        return 2
    print("policy ok")
    return 0


# ------------------------------------------------------------------ aggregate (P04, P05)
def validate_rows(rows):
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


def finalize_rows(rows):
    out = []
    for r in rows:
        r = dict(r)
        if r["outcome"] == "CHECKS-FAILED":
            r["failure_class"] = classify(r)
        out.append(r)
    return out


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
    failed = [r for r in rows if r["outcome"] == "CHECKS-FAILED"]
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
    L += ["## Rows"] + [row_line(r) for r in rows] + ["", "DECISION:", ""]
    text = "\n".join(L)
    for pat in FORBIDDEN_WORDING:
        if re.search(pat, text, re.I):
            raise Refusal("SUMMARY_WORDING", "the generated summary contains forbidden wording %r" % pat, 2)
    return text


def cmd_aggregate(args):
    rows = json.loads(Path(args.rows).read_text(encoding="utf-8"))
    validate_rows(rows)
    rows = finalize_rows(rows)
    agg = compute_aggregate(rows)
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


def attempt_row(number, results, fixture, out_dir, rc, stdout, seconds, baseline):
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
           "executed": [{"id": e["id"], "exit_code": e["exit_code"]} for e in checks.get("executed") or []],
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


def cmd_run(args):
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
    bad = policy_violations(policy, args.repo_id)
    if bad:
        raise Refusal("POLICY_REFUSED", "; ".join(bad))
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


def run_replay(args, source, results, policy, policy_bytes, baseline):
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
        f.write(json.dumps({"record": "authorization", "authorization": args.authorization, "cutoff_sha": args.cutoff, "n": args.n,
                            "repo_id": args.repo_id, "policy_sha256": policy_sha}, sort_keys=True) + "\n")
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
            row = attempt_row(number, results, fx, out_dir, rc, stdout, seconds, baseline)
            row["fixture_build_s"] = round(build_s, 3)
        except Exception as exc:  # noqa: BLE001  every attempt gets a row
            row = pilot_error_row(number, "the pilot failed on this PR: %s" % type(exc).__name__)
        rows.append(row)
        with open(journal, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
    validate_rows(rows)
    rows = finalize_rows(rows)
    agg = compute_aggregate(rows)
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
    write_text_atomic(results / "results.json", dump_json(doc))
    write_text_atomic(results / "summary.md", render_summary(rows, agg, meta))
    print("replay finished: %d attempts, outcomes %s" % (agg["attempts"], json.dumps(agg["outcome_counts"], sort_keys=True)))
    if agg["ci_comparison"] == "NOT_MEASURED":
        print("CI COMPARISON NOT MEASURED")
    print("summary: %s" % (results / "summary.md"))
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
    f.set_defaults(func=cmd_fixture)
    c = sub.add_parser("check-policy")
    c.add_argument("--policy", required=True)
    c.add_argument("--repo-id", default=DEFAULT_REPO_ID)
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
    r.set_defaults(func=cmd_run)
    a = sub.add_parser("aggregate")
    a.add_argument("--rows", required=True)
    a.add_argument("--out", required=True)
    a.set_defaults(func=cmd_aggregate)
    u = sub.add_parser("audit")
    u.add_argument("--results", required=True)
    u.set_defaults(func=cmd_audit)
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
