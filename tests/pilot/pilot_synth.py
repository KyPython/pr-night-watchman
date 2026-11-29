"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. Helpers for the pilot tests (spec section 12).

Nothing here touches LamportLogic or any clone of it. Every repository below is synthetic and built in a
temporary directory.

==========================================================================================================
INTERFACE CONTRACT FIXED BY THE TEST STAGE (the implementation session must meet it)
The spec (section 12) names no script path, flags or file names. These are the minimal choices. Tests drive
the pilot only through its command line and files, never by importing it.

Location
  <repo>/pilot/replay.py    operator script, run as `python3 pilot/replay.py <subcommand> ...`
  <repo>/pilot/policy.json  the pilot policy (P03), owned by KyJahn
  The pilot runs the product only as `<sys.executable> -m prnw run|verify ...` (P08), inherits the
  environment (PRNW_MODEL_ENDPOINT, PRNW_MODEL_PATH, PATH, PYTHONPATH) and sets PRNW_WORK_DIR itself.
  Default repo_id is DEFAULT_REPO_ID below; `--repo-id` overrides it.

Exit codes of replay.py: 0 ok | 2 usage error or refusal | 3 count shortfall | 4 cut-off commit missing.
Refusal messages (stderr or stdout) carry these tokens: RESULTS_DIR_IN_GIT_WORKTREE, SHORTFALL (with the
numbers "found <k>" and "need <N>"), CUTOFF_NOT_FOUND.

Subcommands
  select --repo DIR --cutoff SHA --n N --out FILE
      DIR is any git repository (the pilot passes its own read-only mirror). Read-only git only
      (GIT_OPTIONAL_LOCKS=0). Writes FILE (JSON, sort_keys, indent 2, trailing newline, no time fields, so a
      second run is byte-identical). On exit != 0 FILE is not created.
      Rule (P02): walk the first-parent chain from the cut-off (inclusive), newest first. A selected
      candidate is a merge commit (>= 2 parents) whose first line matches `Merge pull request #<number> from `.
      Take the N newest candidates; fewer than N candidates in the whole chain -> exit 3 (SHORTFALL), no file.
      A candidate with more than one `git merge-base --all <p1> <p2>` result is excluded with reason
      AMBIGUOUS_BASE and is NOT replaced. Window = cut-off down to the Nth candidate inclusive. Every other
      merge commit inside the window is excluded with reason NO_PR_SUBJECT. Non-merge commits are ignored.
      Otherwise base_sha = the single merge base, head_sha = second parent (full 40-hex).
      JSON: {"cutoff_sha","n","replayed_count","matching_count","excluded_counts":{reason:int},
             "selected":[{"number","merge_sha","first_parent","second_parent","base_sha","head_sha",
                          "author","title","body"}],           # newest first
             "excluded":[{"merge_sha","reason","number"}]}      # newest first, number null if unparseable
      author = merge commit author name; body = full merge commit message; title = first non-empty line
      after the subject line (subject if there is no body).
  fixture --repo DIR --selection FILE --number K --out DIR [--repo-id ID]
      Writes <out>/pr.json {repo_id, number, title, author, body, base, head} (base/head full 40-hex) and
      <out>/repo/, a fresh repository with full ancestry of head, no remote, no alternates, no shallow file, no
      hardlinks to DIR, which the real intake accepts.
  check-policy --policy FILE [--repo-id ID]     exit 0 if the pilot-policy rules (P03) hold, else 2 with a token
      naming the rule: IMAGE_NOT_PINNED, IMAGE_NOT_PYTHON, REPO_ID_NOT_ALLOWED, SUPPLIED_EVIDENCE_FORBIDDEN,
      FORBIDDEN_ARGV (git, pnpm, npm, node, curl, or an absolute path outside /tmp).
  run --source DIR --cutoff SHA --n N --policy FILE --results DIR [--repo-id ID]
      Whole replay. `--results` is the private directory (P06) and holds everything:
        <results>/mirror.git/               read-only clone of DIR made with `git clone --no-hardlinks`
        <results>/selection.json            the select output
        <results>/pr-<number>/fixture/      the fixture
        <results>/pr-<number>/out/          the `--out` of that PR's `python -m prnw run` (fresh per PR)
        <results>/workdirs/                 PRNW_WORK_DIR for every run (outside every --out)
        <results>/results.json              private record (below)
        <results>/summary.md                the committable summary (hashes, SHAs, counts, aggregates only)
      Refuses (exit 2, RESULTS_DIR_IN_GIT_WORKTREE, writes nothing) if --results lies inside any git work tree.
      Exit 4 (CUTOFF_NOT_FOUND) if the mirror lacks the cut-off; it never fetches. Exit 0 once every selected
      PR has exactly one row, whatever the outcomes. Prints the summary's `CI COMPARISON NOT MEASURED` line.
      results.json: {"cutoff_sha","n","replayed_count","selection":{select output},"policy_sha256" (the
      envelope's policy hash), "image_digest" ("sha256:..."), "model_digest" (sha256 of PRNW_MODEL_PATH file),
      "pr_text_source":"MERGE_COMMIT_MESSAGE", "command_log":[{"argv":[...],"env":{...}}] (every command that
      names the source path, plus every `-m prnw run|verify` call; a prnw entry's env holds PRNW_WORK_DIR),
      "rows":[row...], "aggregate":{...}, "decision":"",
      "no_threshold_set_in_advance":true}
  aggregate --rows FILE --out DIR
      FILE is a JSON list of rows. Writes DIR/aggregate.json and DIR/summary.md. Exit 2 naming the missing field
      if a required row field is absent. Used by `run` for its own rows.
  audit --results DIR
      Recomputes every trace SHA-256 and re-runs `python -m prnw verify`; exit 0 if all equal the recorded
      values and every trace file under DIR has a row, else exit 1 with TRACE_HASH_MISMATCH, VERIFY_MISMATCH or
      UNLISTED_TRACE.

Row (P05/P06), required keys:
  pr_number, run_id, terminal_state, outcome, reason_codes, applicable_check_ids, selected_check_ids,
  applicable_not_run, not_selected_check_ids, executed [{"id","exit_code"}], runtime_s, cleanup
  {"containers","work_dir"}, fixture_bytes (sum of regular-file sizes under pr-<n>/fixture), ci_result
  {"status":"UNKNOWN"} or {"status":"KNOWN","source","value":"success"|"failure"}, trace_path,
  trace_sha256 (or "none" plus non-empty trace_missing_reason), verify {"exit_code","result":"PASS"|"FAIL"},
  cites, merge_authorization (false).
  A CHECKS-FAILED row also has failure_class in FAILS_ON_BASE | FALSE_FLAG | CONFIRMED | UNCLASSIFIED.
  Input-only keys of `aggregate`: baseline_check_exit_codes {check_id: exit} (a recorded run of that check on the
  clean base/cut-off tree), classification {"class","by","evidence"}. The tool sets FAILS_ON_BASE when a failing
  executed check has a non-zero baseline exit; it accepts FALSE_FLAG or CONFIRMED only from by == "KyJahn"
  (CONFIRMED also needs non-empty evidence); everything else is UNCLASSIFIED.
aggregate.json keys: attempts, outcome_counts {outcome:int}, coverage {numerator,denominator} (rows with >= 1
  applicable check executed / all rows), omissions {count (sum of len(applicable_not_run)), denominator (sum of
  len(applicable_check_ids)), rate (count/denominator, 0.0 if denominator 0)}, budget_exceeded,
  no_applicable_checks, runtime_median_s, runtime_max_s, cleanup_not_removed (rows whose containers or work_dir
  state is outside {REMOVED_VERIFIED, NONE_LAUNCHED, NOT_CREATED}), failure_class_counts, failed_checks
  [{"pr_number","run_id","cites","failure_class"}], ci_comparison ("NOT_MEASURED" if no row is KNOWN, else
  "MEASURED"), ci_agreement {str(pr_number): "AGREE"|"DISAGREE"|"NOT_COMPARABLE"|"UNKNOWN"} (AGREE = CI success
  with CHECKS-PASSED or CI failure with CHECKS-FAILED; INCONCLUSIVE is NOT_COMPARABLE).
summary.md must contain, as literal text: the line `CI COMPARISON NOT MEASURED` when no row is KNOWN; a line
  `SAMPLE: ... supports no claim beyond them`; a line `NO THRESHOLD SET IN ADVANCE`; an empty decision line
  `DECISION:`; the denominators as "<k> of <n>"; for each CHECKS-PASSED row a line containing `#<number>`,
  `the listed checks passed` and `did not run`; one line per CHECKS-FAILED row with the run id, its cites and
  its failure class; a statement that the PR text is the merge commit message. It contains none of: safe to merge, ready to merge, approve, replace, equivalent.
==========================================================================================================
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PILOT_DIR = REPO / "pilot"
REPLAY = PILOT_DIR / "replay.py"
PILOT_POLICY = PILOT_DIR / "policy.json"
DEFAULT_REPO_ID = "KyLamportLogic/LamportLogic"   # a plain string; nothing contacts it
TEST_REPO_ID = "synthetic/source"
PRIVATE_ROOT = Path(os.environ.get("PNW_PILOT_TEST_PRIVATE_ROOT", "/Users/ky/pnw-task1/pilot-teststage/tmp"))

# Round 2 (review11, owner decision F3): `run` requires --authorization. A natural sentence that avoids the summary's banned words.
AUTHORIZATION_TEXT = "KyJahn authorised this synthetic replay on 2026-11-29 for the stated cut-off and N"

SENT_TITLE = "LLSENTINEL_TITLE_7c1e"
SENT_BODY = "LLSENTINEL_BODY_52ab"
SENT_DIFF = "LLSENTINEL_DIFF_AB12"
SENT_PATH = "llsentinel_path_ef56"
SENT_OUTPUT = "LLSENTINEL_OUTPUT_CD34"


# ---------------------------------------------------------------- failure helpers
def missing(what):
    pytest.fail("MISSING IMPLEMENTATION: %s" % what, pytrace=False)


def require_impl():
    if not REPLAY.is_file():
        missing("pilot/replay.py does not exist yet (the pilot is not implemented)")


def base_env(home):
    from harness.runner import SRC_DIR
    return {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(home), "LANG": "en_US.UTF-8",
            "PYTHONPATH": SRC_DIR, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
            "PYTHONDONTWRITEBYTECODE": "1"}


def pilot(*args, env, timeout=900, cwd=None):
    require_impl()
    return subprocess.run([sys.executable, str(REPLAY), *[str(a) for a in args]], env=env, capture_output=True,
                          text=True, timeout=timeout, cwd=str(cwd) if cwd else None, stdin=subprocess.DEVNULL)


def tail(cp):
    return "rc=%s stdout=%r stderr=%r" % (cp.returncode, cp.stdout[-600:], cp.stderr[-600:])


def expect_ok(cp, what="pilot command"):
    assert cp.returncode == 0, "%s should exit 0. %s" % (what, tail(cp))


# ---------------------------------------------------------------- filesystem helpers
def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def sha256_path(p):
    return sha256_bytes(Path(p).read_bytes())


def private_dir(prefix="t"):
    """A scratch directory under the owner's home (the container runtime shares it) and outside every git work tree."""
    PRIVATE_ROOT.mkdir(parents=True, exist_ok=True)
    import tempfile
    p = Path(tempfile.mkdtemp(prefix=prefix + "-", dir=str(PRIVATE_ROOT)))
    inside = subprocess.run(["git", "-C", str(p), "rev-parse", "--is-inside-work-tree"], capture_output=True, text=True)
    assert inside.returncode != 0, "FIXTURE BUG: the private scratch root %s is inside a git work tree" % PRIVATE_ROOT
    return p


def rmtree_force(p):
    for dirpath, dirnames, filenames in os.walk(p):
        for n in dirnames + filenames:
            q = os.path.join(dirpath, n)
            if not os.path.islink(q):
                try:
                    os.chmod(q, os.lstat(q).st_mode | stat.S_IWUSR | stat.S_IXUSR if os.path.isdir(q) else os.lstat(q).st_mode | stat.S_IWUSR)
                except OSError:
                    pass
    try:
        os.chmod(p, 0o700)
    except OSError:
        pass
    shutil.rmtree(p, ignore_errors=True)


def fingerprint(root):
    """Every path under root with type, mode, size, mtime_ns and content hash. Detects any write, lock or index refresh."""
    entries = {}
    root = str(root)

    def one(path):
        st = os.lstat(path)
        digest = None
        if stat.S_ISREG(st.st_mode):
            digest = sha256_path(path)
        elif stat.S_ISLNK(st.st_mode):
            digest = os.readlink(path)
        entries[os.path.relpath(path, root)] = (stat.S_IFMT(st.st_mode), stat.S_IMODE(st.st_mode), st.st_size, st.st_mtime_ns, digest)

    one(root)
    for dirpath, dirnames, filenames in os.walk(root):
        for n in dirnames + filenames:
            one(os.path.join(dirpath, n))
    return entries


def diff_fingerprints(a, b):
    out = []
    for k in sorted(set(a) | set(b)):
        if a.get(k) != b.get(k):
            out.append("%s: %r -> %r" % (k, a.get(k), b.get(k)))
    return out[:10]


def dir_file_bytes(root):
    total = 0
    for dirpath, _d, files in os.walk(root):
        for f in files:
            p = os.path.join(dirpath, f)
            if os.path.isfile(p) and not os.path.islink(p):
                total += os.lstat(p).st_size
    return total


# ---------------------------------------------------------------- synthetic repositories
class Synth:
    """A synthetic source repository (the stand-in for the checkout). Fixed identities and dates make runs reproducible."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.mkdir(parents=True)
        self.t = 1700000000
        self.rec = {}
        self.git("init", "-q", "-b", "main")

    def git(self, *args, author="Synth Author", check=True, cwd=None):
        self.t += 60
        env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(self.path), "GIT_CONFIG_GLOBAL": "/dev/null",
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": author, "GIT_AUTHOR_EMAIL": "a@example.invalid",
               "GIT_COMMITTER_NAME": author, "GIT_COMMITTER_EMAIL": "a@example.invalid",
               "GIT_AUTHOR_DATE": "%d +0000" % self.t, "GIT_COMMITTER_DATE": "%d +0000" % self.t}
        p = subprocess.run(["git", "-C", str(cwd or self.path), *args], env=env, capture_output=True, text=True)
        if check and p.returncode:
            raise AssertionError("FIXTURE BUG: git %s failed: %s" % (" ".join(args), p.stderr[-300:]))
        return p.stdout.strip()

    def write(self, files):
        for rel, text in files.items():
            p = self.path / rel
            if text is None:
                p.unlink()
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")

    def commit(self, files, msg):
        self.write(files)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)
        return self.rev("HEAD")

    def rev(self, ref):
        return self.git("rev-parse", ref)

    def checkout(self, *a):
        self.git("checkout", "-q", *a)

    def merge_pr(self, branch, number, title, extra="Body line for PR %d. " + SENT_BODY):
        self.checkout("main")
        msg = "Merge pull request #%d from synthetic/%s\n\n%s\n\n%s" % (number, branch, title, extra % number if "%d" in extra else extra)
        self.git("merge", "--no-ff", "-q", "-m", msg, branch, author="Merge Author")
        return self.merge_record(self.rev("HEAD"), number, title)

    def merge_record(self, sha, number, title):
        return {"number": number, "merge": sha, "title": title, "message": self.git("log", "-1", "--format=%B", sha)}

    def simple_pr(self, number, files, title=None):
        """A branch from the current main tip, one commit, no main movement. base = the old main tip."""
        title = title or "Title of PR %d %s" % (number, SENT_TITLE)
        self.checkout("main")
        base = self.rev("HEAD")
        self.git("checkout", "-q", "-b", "pr%d" % number)
        head = self.commit(files, "pr%d work" % number)
        r = self.merge_pr("pr%d" % number, number, title)
        r.update(base=base, head=head)
        return r


def build_history(path):
    """The P02 selection fixture. Chain order on main, oldest to newest:
    101 squash (not a merge), 102, 103, hotfix merge, P merge, 104 (criss-cross, AMBIGUOUS_BASE), 105,
    nonum merge (no PR number), 106, 107 (= cut-off), 108 (after cut-off), 109 squash (after cut-off)."""
    s = Synth(path)
    s0 = s.commit({"pkg/mod.py": "VALUE = 0\n", "data/config.json": '{"a": 1}\n', "docs/notes.md": "notes\n",
                   "scripts/run.sh": "echo hi\n"}, "Initial commit")
    R = s.rec
    # 102: main moves after the branch point, so the merge base differs from the first parent.
    s.git("checkout", "-q", "-b", "pr102")
    h102 = s.commit({"pkg/pr102.py": "P = 102\n"}, "pr102 work")
    s.checkout("main")
    sq101 = s.commit({"docs/squash.md": "squash\n"}, "Add squash thing (#101)")
    R[102] = s.merge_pr("pr102", 102, "Title of PR 102 " + SENT_TITLE)
    R[102].update(base=s0, head=h102, first_parent=sq101, files={"pkg/pr102.py"})
    # 103: the branch merged main into itself (a merge commit on the branch, not on the main chain).
    s.git("checkout", "-q", "-b", "pr103")
    s.commit({"pkg/pr103a.py": "A = 1\n"}, "pr103 a")
    s.checkout("main")
    x = s.commit({"docs/main_only.md": "x\n"}, "main only change")
    s.checkout("pr103")
    s.git("merge", "--no-ff", "-q", "-m", "Merge branch 'main' into pr103", "main")
    b = s.commit({"pkg/pr103b.py": "B = 1\n"}, "pr103 b")
    R[103] = s.merge_pr("pr103", 103, "Title of PR 103 " + SENT_TITLE)
    R[103].update(base=x, head=b, files={"pkg/pr103a.py", "pkg/pr103b.py"})
    # hotfix: a merge commit that is not a PR merge.
    s.git("checkout", "-q", "-b", "hotfix")
    s.commit({"pkg/hotfix.py": "H = 1\n"}, "hotfix work")
    s.checkout("main")
    s.commit({"docs/unrelated.md": "u\n"}, "unrelated main change")
    s.git("merge", "--no-ff", "-q", "-m", "Merge branch 'hotfix'", "hotfix", author="Merge Author")
    R["hotfix"] = {"merge": s.rev("HEAD")}
    # criss-cross: P (a non-PR merge on main) and the topic tip S2 have two merge bases (a1 and b1).
    o = s.rev("HEAD")
    s.git("checkout", "-q", "-b", "brA", o)
    a1 = s.commit({"pkg/a1.py": "a = 1\n"}, "a1")
    s.checkout(o)
    s.git("checkout", "-q", "-b", "brB", o)
    b1 = s.commit({"pkg/b1.py": "b = 1\n"}, "b1")
    s.checkout("main")
    s.git("merge", "--ff-only", "-q", "brA")
    s.git("merge", "--no-ff", "-q", "-m", "Merge branch 'brB'", "brB", author="Merge Author")
    R["P"] = {"merge": s.rev("HEAD")}
    s.git("checkout", "-q", "-b", "topic104", b1)
    s.git("merge", "--no-ff", "-q", "-m", "Merge branch 'brA' into topic104", a1)
    s.commit({"pkg/t104.py": "t = 1\n"}, "topic 104 work")
    both = s.git("merge-base", "--all", R["P"]["merge"], "topic104").split()
    assert sorted(both) == sorted([a1, b1]), "FIXTURE BUG: criss-cross did not produce two merge bases: %r" % both
    R[104] = s.merge_pr("topic104", 104, "Title of PR 104 " + SENT_TITLE)
    R[104].update(ambiguous=True, bases=sorted(both))
    R[105] = s.simple_pr(105, {"pkg/pr105.py": "P = 105\n"})
    # a merge with no PR number
    s.git("checkout", "-q", "-b", "nonum")
    s.commit({"pkg/nonum.py": "N = 1\n"}, "nonum work")
    s.checkout("main")
    s.git("merge", "--no-ff", "-q", "-m", "Merge pull request from synthetic/nonum\n\nNo number in this subject.", "nonum", author="Merge Author")
    R["nonum"] = {"merge": s.rev("HEAD")}
    R[106] = s.simple_pr(106, {"pkg/pr106.py": "P = 106\n"})
    R[107] = s.simple_pr(107, {"pkg/pr107.py": "P = 107\n"})
    R["cutoff"] = R[107]["merge"]
    R[108] = s.simple_pr(108, {"pkg/pr108.py": "P = 108\n"})
    s.commit({"docs/late.md": "late\n"}, "Late change (#109)")
    s.checkout("main")
    return s


def build_mixed(path):
    """Four PRs on main, oldest first: 301 passes, 302 fails (a syntax error), 303 is oversized, 304 has no applicable
    check. A non-merge commit removes 302's file again, so the clean cut-off tree and every base tree are clean."""
    s = Synth(path)
    s.commit({"pkg/ok.py": "X = 1\n", "data/c.json": '{"k": 1}\n', "docs/notes.md": "notes\n"}, "Initial commit")
    R = s.rec
    R[301] = s.simple_pr(301, {"pkg/ok.py": "X = 2\n", "pkg/%s.py" % SENT_PATH: "# %s\nY = 1\n" % SENT_DIFF}, "Pass PR %s" % SENT_TITLE)
    R[302] = s.simple_pr(302, {"pkg/broken.py": "%s = = 1\n" % SENT_OUTPUT}, "Fail PR %s" % SENT_TITLE)
    s.commit({"pkg/broken.py": None}, "Remove broken file (#999)")
    R[303] = s.simple_pr(303, {"docs/big.txt": "".join("line %04d %s\n" % (i, "x" * 30) for i in range(300))}, "Big PR %s" % SENT_TITLE)
    R[304] = s.simple_pr(304, {"docs/notes.md": "notes changed\n"}, "Docs PR %s" % SENT_TITLE)
    R["cutoff"] = R[304]["merge"]
    return s


def build_single(path):
    s = Synth(path)
    s.commit({"pkg/ok.py": "X = 1\n", "docs/notes.md": "notes\n"}, "Initial commit")
    s.rec[401] = s.simple_pr(401, {"pkg/ok.py": "X = 2\n"})
    s.rec["cutoff"] = s.rec[401]["merge"]
    return s


# ---------------------------------------------------------------- policy and model for the synthetic runs
_PY = ("import ast, pathlib, sys\n"
       "bad = 0\n"
       "for p in sorted(pathlib.Path('.').rglob('*.py')):\n"
       "    try:\n"
       "        ast.parse(p.read_text(), str(p))\n"
       "    except SyntaxError as e:\n"
       "        print('SYNTAX', p, e); bad = 1\n"
       "sys.exit(bad)\n")
_JSON = ("import json, pathlib, sys\n"
         "bad = 0\n"
         "for p in sorted(pathlib.Path('.').rglob('*.json')):\n"
         "    try:\n"
         "        json.loads(p.read_text())\n"
         "    except ValueError as e:\n"
         "        print('JSON', p, e); bad = 1\n"
         "sys.exit(bad)\n")


def make_policy(repo_id=TEST_REPO_ID, diff_max_bytes=4000, applies_nothing=False):
    from harness.runner import IMAGE
    lim = {"cpus": 1.0, "memory": "512m", "pids": 64, "tmpfs_size": "64m", "stdout_cap_bytes": 65536, "step_timeout_s": 30,
           "run_timeout_s": 120, "max_model_calls": 2, "max_tool_calls": 4, "diff_max_bytes": diff_max_bytes, "model_timeout_s": 60}
    nothing = ["__never__/**"]
    return {"policy_version": 1, "allowed_repo_ids": [repo_id], "image": IMAGE, "limits": lim, "checks": [
        {"id": "py_ast", "argv": ["python", "-c", _PY], "env": {}, "applies_when": nothing if applies_nothing else ["**/*.py"],
         "timeout_s": 30, "kind": "verification"},
        {"id": "json_parse", "argv": ["python", "-c", _JSON], "env": {}, "applies_when": nothing if applies_nothing else ["**/*.json"],
         "timeout_s": 30, "kind": "verification"}]}


def selecting_model(req, n):
    """Stub model: select the check whose file type appears among the changed paths."""
    from harness.stub_model import plan
    user = json.loads(req["messages"][1]["content"])
    paths = user.get("changed_paths", [])
    ids = []
    if any(p.endswith(".py") for p in paths):
        ids.append("py_ast")
    if any(p.endswith(".json") for p in paths):
        ids.append("json_parse")
    return plan(ids)


def docker_ready():
    from harness.runner import REAL_DOCKER, IMAGE
    try:
        p = subprocess.run([REAL_DOCKER, "info"], capture_output=True, text=True, timeout=30)
        if p.returncode != 0:
            return "container runtime not reachable"
        q = subprocess.run([REAL_DOCKER, "image", "inspect", IMAGE], capture_output=True, text=True, timeout=30)
        if q.returncode != 0:
            return "pinned image not present locally"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "container runtime not reachable (%s)" % exc
    return None


def leftover_containers():
    from harness.runner import REAL_DOCKER
    return subprocess.run([REAL_DOCKER, "ps", "-aq", "--filter", "label=prnw.run_id"], capture_output=True, text=True).stdout.split()


# ---------------------------------------------------------------- a replay run, reused by many tests
class ReplayRun:
    """One complete `run` of the pilot on a synthetic source. Built once, then read by many tests."""

    def __init__(self, builder, n, shim="passthrough", diff_max_bytes=4000, responses=selecting_model, prefix="run"):
        self.builder, self.n, self.shim, self.diff_max_bytes, self.responses, self.prefix = builder, n, shim, diff_max_bytes, responses, prefix
        self.cp = None
        self.base = None
        self.stub = None

    def execute(self):
        require_impl()
        if self.shim == "passthrough":
            why = docker_ready()
            if why:
                pytest.skip("NOT_RUN: %s" % why)
        from harness.runner import Runner
        from harness.stub_model import StubModel
        self.base = private_dir(self.prefix)
        self.source = self.builder(self.base / "source")
        (self.base / "runner").mkdir(parents=True, exist_ok=True)
        self.runner = Runner(self.base / "runner")
        self.stub = StubModel(self.responses).start()
        self.policy_path = self.runner.write_policy(make_policy(diff_max_bytes=self.diff_max_bytes))
        self.env = self.runner.env(self.runner.stub_ref(self.stub), shim=self.shim)
        self.env.update({"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"})
        self.results = self.base / "results"
        self.before = fingerprint(self.source.path)
        self.cp = pilot("run", "--source", self.source.path, "--cutoff", self.source.rec["cutoff"], "--n", self.n, "--policy",
                        self.policy_path, "--results", self.results, "--repo-id", TEST_REPO_ID,
                        "--authorization", AUTHORIZATION_TEXT, env=self.env)
        self.after = fingerprint(self.source.path)
        return self

    def require_ok(self):
        expect_ok(self.cp, "pilot run")
        for name in ("results.json", "summary.md"):
            assert (self.results / name).is_file(), "run exited 0 but %s is missing" % name
        return self

    @property
    def doc(self):
        return json.loads((self.results / "results.json").read_text(encoding="utf-8"))

    @property
    def summary(self):
        return (self.results / "summary.md").read_text(encoding="utf-8")

    def rows(self):
        return {r["pr_number"]: r for r in self.doc["rows"]}

    def close(self):
        if self.stub:
            self.stub.stop()
        if self.base:
            rmtree_force(self.base)


# ---------------------------------------------------------------- canned rows for the measurement tests
def row(n, outcome, reasons=(), applicable=(), selected=(), not_run=(), executed=(), runtime=1.0, cleanup=None, ci=None,
        not_selected=(), cites=(), extra=None, state="DONE"):
    r = {"pr_number": n, "run_id": "run_canned_%03d" % n, "terminal_state": state, "outcome": outcome, "reason_codes": list(reasons),
         "applicable_check_ids": list(applicable), "selected_check_ids": list(selected), "applicable_not_run": list(not_run),
         "not_selected_check_ids": list(not_selected), "executed": [{"id": i, "exit_code": c} for i, c in executed],
         "runtime_s": runtime, "cleanup": cleanup or {"containers": "NONE_LAUNCHED", "work_dir": "REMOVED_VERIFIED"},
         "fixture_bytes": 1000 + n, "ci_result": ci or {"status": "UNKNOWN"}, "trace_path": "pr-%d/out/runs/x/trace.jsonl" % n,
         "trace_sha256": "%064x" % n, "verify": {"exit_code": 0, "result": "PASS"}, "cites": list(cites), "merge_authorization": False}
    r.update(extra or {})
    return r


def canned_rows():
    return [
        row(1, "CHECKS-PASSED", applicable=["py_ast", "json_parse"], selected=["py_ast", "json_parse"],
            executed=[("py_ast", 0), ("json_parse", 0)], runtime=4.0, not_selected=["never_ran_check"], cites=["e5", "e6"]),
        row(2, "CHECKS-FAILED", applicable=["py_ast", "json_parse"], selected=["py_ast"], not_run=["json_parse"],
            executed=[("py_ast", 1)], runtime=6.0, cites=["e7"]),
        row(3, "INCONCLUSIVE", ["BUDGET_EXCEEDED"], runtime=1.0),
        row(4, "INCONCLUSIVE", ["NO_APPLICABLE_CHECKS"], runtime=2.0),
        row(5, "CHECKS-PASSED", applicable=["py_ast"], selected=["py_ast"], executed=[("py_ast", 0)], runtime=10.0,
            cleanup={"containers": "REMOVED_VERIFIED", "work_dir": "REMAINING"}, cites=["e9"]),
        row(6, "INCONCLUSIVE", ["APPLICABLE_CHECK_NOT_RUN"], applicable=["py_ast", "json_parse"], selected=["py_ast"],
            not_run=["json_parse"], executed=[("py_ast", 0)], runtime=3.0, cites=["e11"]),
    ]


def run_aggregate(rows, tmp, env, name="agg"):
    rows_file = Path(tmp) / (name + "-rows.json")
    rows_file.write_text(json.dumps(rows), encoding="utf-8")
    out = Path(tmp) / name
    cp = pilot("aggregate", "--rows", rows_file, "--out", out, env=env)
    return cp, out


FORBIDDEN_PHRASES = [r"safe to merge", r"ready to merge", r"approve", r"replace", r"equivalent", r"same as (the )?ci"]
