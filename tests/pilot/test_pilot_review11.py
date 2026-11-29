"""Test stage, corrective round for review findings F1 to F10 (review11), 2026-11-29, DRAFT.

Owner decisions of KyJahn (2026-11-29) are the authority for the expectations below; spec section 12 gives the rest.
Every repository here is synthetic. Nothing names, reads or runs anything in a LamportLogic clone, and the only network
object is a loopback HTTP server that counts requests (it must receive none).
Where the owner fixed the behaviour but not a file layout or a token, the test asserts only what was decided and says so.
"""
import http.server
import json
import os
import re
import stat
import subprocess
import threading
from pathlib import Path

import pytest

import pilot_synth as ps
from pilot_synth import Synth

SCRATCH2 = Path("/Users/ky/pnw-task1/pilot-teststage2/tmp")


# ---------------------------------------------------------------- fixtures and helpers
@pytest.fixture
def wd(monkeypatch):
    monkeypatch.setattr(ps, "PRIVATE_ROOT", SCRATCH2)
    d = ps.private_dir("r11")
    yield d
    ps.rmtree_force(d)


@pytest.fixture
def scratch(wd):
    return wd


@pytest.fixture
def env(wd):
    return ps.base_env(wd)


class Quick:
    """One `run` of the pilot on a synthetic source with a stub model. The docker shim is `unavailable` unless a test needs a
    real sandbox, so most runs finish in about a second per PR and never start a container."""

    def __init__(self, wd, builder, n, shim="unavailable", auth=ps.AUTHORIZATION_TEXT, extra=(), results=None, source_arg=None,
                 cwd=None, env_patch=None):
        self.wd, self.builder, self.n, self.shim, self.auth, self.extra = wd, builder, n, shim, auth, list(extra)
        self.results, self.source_arg, self.cwd, self.env_patch = results, source_arg, cwd, env_patch
        self.stub = None
        self.cp = None

    def go(self):
        ps.require_impl()
        if self.shim == "passthrough":
            why = ps.docker_ready()
            if why:
                pytest.skip("NOT_RUN: %s" % why)
        from harness.runner import Runner
        from harness.stub_model import StubModel
        self.source = self.builder(self.wd / "source")
        (self.wd / "runner").mkdir(parents=True, exist_ok=True)
        self.runner = Runner(self.wd / "runner")
        self.stub = StubModel(ps.selecting_model).start()
        self.policy_path = self.runner.write_policy(ps.make_policy())
        self.env = self.runner.env(self.runner.stub_ref(self.stub), shim=self.shim)
        self.env.update({"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"})
        self.env.update(self.env_patch or {})
        if self.results is None:
            self.results = self.wd / "results"
        elif callable(self.results):
            self.results = self.results(self)
        src = self.source_arg(self) if callable(self.source_arg) else (self.source_arg or self.source.path)
        argv = ["run", "--source=" + str(src) if str(src).startswith("-") else "--source", *([] if str(src).startswith("-") else [src]),
                "--cutoff", self.source.rec["cutoff"], "--n", self.n, "--policy", self.policy_path,
                "--results", self.results, "--repo-id", ps.TEST_REPO_ID]
        if self.auth is not None:
            argv += ["--authorization", self.auth]
        self.cp = ps.pilot(*argv, *self.extra, env=self.env, cwd=self.cwd)
        return self

    @property
    def text(self):
        return self.cp.stdout + self.cp.stderr

    @property
    def doc(self):
        return json.loads((Path(self.results) / "results.json").read_text(encoding="utf-8"))

    @property
    def summary(self):
        return (Path(self.results) / "summary.md").read_text(encoding="utf-8")

    def close(self):
        if self.stub:
            self.stub.stop()


@pytest.fixture
def quick(wd):
    made = []

    def make(builder, n, **kw):
        q = Quick(wd, builder, n, **kw)
        made.append(q)
        return q

    yield make
    for q in made:
        q.close()


def nothing_replayed(results):
    """No row, no per-PR directory and no final record: the pilot stopped before any PR ran."""
    results = Path(results)
    if not results.exists():
        return []
    problems = []
    for name in ("rows.jsonl", "results.json", "summary.md"):
        if (results / name).exists():
            problems.append(name)
    problems += [p.name for p in results.glob("pr-*")]
    return problems


# ---------------------------------------------------------------- F1 (P01): --source must be a local directory
class _Hits(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.hits.append(self.path)
        self.send_response(404)
        self.end_headers()

    do_POST = do_GET

    def log_message(self, *a):
        pass


@pytest.fixture
def loopback():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Hits)
    srv.hits = []
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def test_f1_a_url_source_is_refused_and_the_network_is_never_contacted(quick, loopback):
    url = "http://127.0.0.1:%d/r.git" % loopback.server_address[1]
    q = quick(ps.build_single, 1, source_arg=url).go()
    assert loopback.hits == [], "the pilot contacted a network remote through --source: %r" % loopback.hits[:3]
    assert q.cp.returncode == 2, q.cp.returncode
    assert not (Path(q.results) / "mirror.git").exists()


def test_f1_a_file_url_source_is_refused_even_when_it_names_a_real_repository(quick):
    q = quick(ps.build_single, 1, source_arg=lambda q: "file://" + str(q.source.path)).go()
    assert q.cp.returncode == 2, "a source containing :// must be refused. %s" % ps.tail(q.cp)
    assert not (Path(q.results) / "mirror.git").exists(), "a clone was made from a URL source"


def test_f1_an_scp_style_source_is_refused_and_ssh_is_never_started(quick, wd):
    fake = wd / "fakebin"
    fake.mkdir()
    marker = wd / "SSH_WAS_STARTED"
    (fake / "ssh").write_text("#!/bin/sh\ntouch '%s'\nexit 255\n" % marker)
    (fake / "ssh").chmod(0o755)
    path = str(fake) + ":/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"
    q = quick(ps.build_single, 1, source_arg="someone@127.0.0.1:/srv/r.git", env_patch={"PATH": path}).go()
    assert not marker.exists(), "the pilot started ssh for an scp-style --source"
    assert q.cp.returncode == 2, q.cp.returncode


@pytest.mark.parametrize("kind", ["leading_dash_directory", "nonexistent_path"])
def test_f1_guard_option_like_or_missing_sources_are_refused_with_no_clone(quick, wd, kind):
    """GUARD (green on the current code: git itself rejects both). Kept so the F1 fix cannot loosen them."""
    if kind == "leading_dash_directory":
        def src(q):
            os.rename(q.source.path, wd / "-src")
            return "-src"
        q = quick(ps.build_single, 1, source_arg=src, cwd=wd).go()
    else:
        q = quick(ps.build_single, 1, source_arg=str(wd / "does-not-exist")).go()
    assert q.cp.returncode == 2, ps.tail(q.cp)
    assert not (Path(q.results) / "mirror.git").exists()


def test_f1_the_source_reaches_git_only_after_a_double_dash(quick):
    q = quick(ps.build_single, 1).go()
    ps.expect_ok(q.cp, "pilot run")
    clones = [e for e in q.doc["command_log"] if "clone" in e["argv"] and str(q.source.path) in json.dumps(e)]
    assert len(clones) == 1, clones
    argv = clones[0]["argv"]
    i = argv.index(str(q.source.path))
    assert argv[i - 1] == "--", "the source must follow `--` so it can never be read as an option: %r" % argv


# ---------------------------------------------------------------- F2 (P06): not inside any git work tree or git directory
def _results_in_git_dir(kind):
    def results(q):
        if kind == "worktree_dot_git":
            return q.source.path / ".git" / "pnwres"
        bare = q.wd / "bare.git"
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True,
                       env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin", "GIT_CONFIG_GLOBAL": "/dev/null"})
        if kind == "bare_root":
            return bare / "pnwres"
        if kind == "bare_objects":
            return bare / "objects" / "pnwres"
        if kind == "symlink_to_dot_git":
            link = q.wd / "link"
            os.symlink(q.source.path / ".git", link)
            return link / "pnwres"
        if kind == "symlink_to_bare_nested":
            link = q.wd / "link2"
            os.symlink(bare / "objects", link)
            return link / "deeper" / "pnwres"
        raise AssertionError(kind)
    return results


@pytest.mark.parametrize("kind", ["worktree_dot_git", "bare_root", "bare_objects", "symlink_to_dot_git", "symlink_to_bare_nested"])
def test_f2_a_results_dir_inside_a_git_directory_or_bare_repository_is_refused_and_nothing_is_written(quick, kind):
    q = quick(ps.build_single, 1, results=_results_in_git_dir(kind)).go()
    assert q.cp.returncode == 2 and "RESULTS_DIR" in q.text, \
        "the pilot accepted a results directory inside a git directory (%s). %s" % (kind, ps.tail(q.cp))
    res = Path(q.results)
    assert not res.exists() or not any(res.iterdir()), "the pilot wrote into a git directory: %r" % sorted(os.listdir(res))[:5]


# ---------------------------------------------------------------- F3 (P04/P07): authorization required, checked first, recorded first
def test_f3_an_authorization_with_a_banned_word_is_refused_before_any_pr_runs(quick):
    q = quick(ps.build_single, 1, auth="KyJahn approved this replay on 2026-11-29, cut-off X, N=1").go()
    assert q.cp.returncode == 2, "a banned word in --authorization must refuse the run. %s" % ps.tail(q.cp)
    assert nothing_replayed(q.results) == [], "the replay ran before the wording was checked: %r" % nothing_replayed(q.results)


def test_f3_every_banned_phrase_in_the_authorization_is_refused_up_front(quick, wd):
    for i, text in enumerate(["this is safe to merge", "ready to merge", "it will replace CI", "equivalent to the CI",
                              "same as CI"]):
        q = quick(ps.build_single, 1, auth="KyJahn: " + text, results=wd / ("res%d" % i)).go()
        assert q.cp.returncode == 2 and nothing_replayed(q.results) == [], "%r: %s" % (text, ps.tail(q.cp))
        ps.rmtree_force(wd / "source")


@pytest.mark.parametrize("auth", [None, "", "   "])
def test_f3_run_without_an_authorization_text_is_refused_and_nothing_runs(quick, auth):
    q = quick(ps.build_single, 1, auth=auth).go()
    assert q.cp.returncode == 2, "run must require a non-empty --authorization. %s" % ps.tail(q.cp)
    assert nothing_replayed(q.results) == [], nothing_replayed(q.results)


def test_f3_the_authorization_is_the_first_record_in_the_results_before_any_run_row(quick):
    q = quick(ps.build_single, 1).go()
    ps.expect_ok(q.cp, "pilot run")
    lines = [l for l in (Path(q.results) / "rows.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(lines) >= 2, "expected an authorization record and one row: %r" % lines
    first, second = json.loads(lines[0]), json.loads(lines[1])
    assert ps.AUTHORIZATION_TEXT in json.dumps(first), "the first record must hold the authorization text: %r" % lines[0][:200]
    assert "pr_number" not in first, "the first record is a run row, not the authorization"
    assert "pr_number" in second
    assert q.doc["authorization"] == ps.AUTHORIZATION_TEXT
    assert ps.AUTHORIZATION_TEXT in q.summary


# ---------------------------------------------------------------- F4 (P03): recorded baseline on the clean cut-off snapshot
def build_bad_base(path):
    """The cut-off snapshot is itself dirty: a JSON file with comments (tsconfig style) and an invalid Python file. Both policy
    checks scan the whole tree, so each fails on the clean base for any PR that triggers it."""
    s = Synth(path)
    s.commit({"pkg/ok.py": "X = 1\n", "data/c.json": '{"k": 1}\n', "scripts/bad_base.py": "def broken(:\n",
              "tsconfig.json": '{\n  // a comment makes this invalid JSON\n  "a": 1\n}\n'}, "Initial commit")
    s.rec[501] = s.simple_pr(501, {"pkg/ok.py": "X = 2\n"})
    s.rec[502] = s.simple_pr(502, {"data/c.json": '{"k": 2}\n'})
    s.rec["cutoff"] = s.rec[502]["merge"]
    return s


def baseline_lines(summary):
    return [l for l in summary.splitlines() if "baseline" in l.lower()]


def test_f4_run_reports_every_check_whose_recorded_baseline_exit_is_non_zero(quick, wd):
    base = wd / "baseline.json"
    base.write_text(json.dumps({"py_ast": 1, "json_parse": 1}), encoding="utf-8")
    q = quick(build_bad_base, 2, shim="passthrough", extra=["--baseline", base]).go()
    ps.expect_ok(q.cp, "pilot run")
    rows = {r["pr_number"]: r for r in q.doc["rows"]}
    # control: the synthetic base really is dirty, so both PRs fail on checks that also fail on the base
    assert rows[501]["outcome"] == "CHECKS-FAILED" and rows[502]["outcome"] == "CHECKS-FAILED", {k: v["outcome"] for k, v in rows.items()}
    assert rows[501]["failure_class"] == rows[502]["failure_class"] == "FAILS_ON_BASE"
    lines = baseline_lines(q.summary)
    for cid in ("py_ast", "json_parse"):
        assert any(cid in l for l in lines), \
            "the summary does not report that %s fails on the clean baseline (no line holds both 'baseline' and %s)" % (cid, cid)
    assert q.doc["baseline_sha256"], "the baseline file must stay hashed in the results"


def test_f4_aggregate_summary_reports_a_non_zero_baseline_and_not_a_zero_one(env, scratch):
    rows = ps.canned_rows()
    for r in rows:
        r["baseline_check_exit_codes"] = {"py_ast": 1, "json_parse": 0}
    cp, out = ps.run_aggregate(rows, scratch, env)
    ps.expect_ok(cp, "aggregate")
    s = (out / "summary.md").read_text(encoding="utf-8")
    lines = baseline_lines(s)
    assert any("py_ast" in l for l in lines), "a check that fails on the clean baseline must be reported in the summary"
    assert not any("json_parse" in l for l in lines), "a check that passes on the baseline must not be listed as failing"


# ---------------------------------------------------------------- F5 (P05): per-state cleanup counts
def with_cleanup(states):
    rows = ps.canned_rows()
    for r, (c, w) in zip(rows, states):
        r["cleanup"] = {"containers": c, "work_dir": w}
    return rows


def segment(summary, key, other):
    """The summary lines that report `key` (from its first line up to the first line of `other`, at most 6 lines)."""
    lines = summary.splitlines()
    i = next((k for k, l in enumerate(lines) if key in l), None)
    assert i is not None, "the summary has no line for %s" % key
    j = next((k for k in range(i + 1, min(len(lines), i + 7)) if other in lines[k]), min(len(lines), i + 7))
    return " ".join(lines[i:j])


def find_dict_with(obj, expected):
    if isinstance(obj, dict):
        if all(obj.get(k) == v for k, v in expected.items()):
            return True
        return any(find_dict_with(v, expected) for v in obj.values())
    if isinstance(obj, list):
        return any(find_dict_with(v, expected) for v in obj)
    return False


def test_f5_all_absent_verified_is_not_reported_as_a_removed_count_and_states_are_counted(env, scratch):
    rows = with_cleanup([("ABSENT_VERIFIED", "REMOVED_VERIFIED")] * 6)
    cp, out = ps.run_aggregate(rows, scratch, env)
    ps.expect_ok(cp, "aggregate")
    s = (out / "summary.md").read_text(encoding="utf-8")
    assert not re.search(r"other than removed: 6 of 6", s), "ABSENT_VERIFIED is counted as not removed with a single N of N claim"
    cont, work = segment(s, "containers", "work_dir"), segment(s, "work_dir", "containers")
    assert re.search(r"ABSENT_VERIFIED[ :=]+6\b", cont), "no per-state count for containers: %r" % cont
    assert re.search(r"REMOVED_VERIFIED[ :=]+6\b", work), "no per-state count for work_dir: %r" % work
    for bad in ("REMAINING", "NOT_VERIFIED"):
        assert re.search(r"%s[ :=]+0\b" % bad, cont) and re.search(r"%s[ :=]+0\b" % bad, work), "%s must be listed, with 0" % bad
    agg = json.loads((out / "aggregate.json").read_text(encoding="utf-8"))
    assert find_dict_with(agg, {"ABSENT_VERIFIED": 6}), "aggregate.json has no per-state count for containers"


def test_f5_mixed_states_are_each_counted_per_field(env, scratch):
    states = [("REMOVED_VERIFIED", "REMOVED_VERIFIED"), ("ABSENT_VERIFIED", "REMOVED_VERIFIED"), ("ABSENT_VERIFIED", "NOT_CREATED"),
              ("REMAINING", "REMAINING"), ("NOT_VERIFIED", "NOT_VERIFIED"), ("NONE_LAUNCHED", "REMOVED_VERIFIED")]
    cp, out = ps.run_aggregate(with_cleanup(states), scratch, env)
    ps.expect_ok(cp, "aggregate")
    s = (out / "summary.md").read_text(encoding="utf-8")
    cont, work = segment(s, "containers", "work_dir"), segment(s, "work_dir", "containers")
    exp_c = {"REMOVED_VERIFIED": 1, "ABSENT_VERIFIED": 2, "REMAINING": 1, "NOT_VERIFIED": 1, "NONE_LAUNCHED": 1}
    exp_w = {"REMOVED_VERIFIED": 3, "NOT_CREATED": 1, "REMAINING": 1, "NOT_VERIFIED": 1}
    for k, v in exp_c.items():
        assert re.search(r"%s[ :=]+%d\b" % (k, v), cont), "containers %s should show %d: %r" % (k, v, cont)
    for k, v in exp_w.items():
        assert re.search(r"%s[ :=]+%d\b" % (k, v), work), "work_dir %s should show %d: %r" % (k, v, work)
    agg = json.loads((out / "aggregate.json").read_text(encoding="utf-8"))
    assert find_dict_with(agg, exp_c) and find_dict_with(agg, exp_w), "aggregate.json lacks the per-state counts"


# ---------------------------------------------------------------- F6 (P02): octopus merges are excluded and counted
def build_octopus(path):
    s = Synth(path)
    s.commit({"pkg/ok.py": "X = 1\n"}, "Initial commit")
    s.rec[601] = s.simple_pr(601, {"pkg/p601.py": "P = 601\n"})
    s.checkout("main")
    tip = s.rev("HEAD")
    for i in (1, 2, 3):
        s.git("checkout", "-q", "-b", "oct%d" % i, tip)
        s.commit({"pkg/oct%d.py" % i: "O = %d\n" % i}, "oct%d work" % i)
    s.checkout("main")
    s.git("merge", "--no-ff", "-q", "-m", "Merge pull request #602 from synthetic/oct\n\nOctopus merge of three branches", "oct1", "oct2",
          "oct3", author="Merge Author")
    s.rec[602] = {"merge": s.rev("HEAD")}
    assert len(s.git("rev-list", "--parents", "-n", "1", "HEAD").split()) == 5, "FIXTURE BUG: not a 3-parent merge"
    s.rec[603] = s.simple_pr(603, {"pkg/p603.py": "P = 603\n"})
    s.rec["cutoff"] = s.rec[603]["merge"]
    return s


def test_f6_an_octopus_merge_is_excluded_by_name_and_counted_not_silently_replayed(env, wd):
    s = build_octopus(wd / "oct")
    out = wd / "sel.json"
    ps.expect_ok(ps.pilot("select", "--repo", s.path, "--cutoff", s.rec["cutoff"], "--n", 2, "--out", out, env=env), "select")
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert 602 not in [e["number"] for e in doc["selected"]], "the 3-parent merge was selected with its extra parents dropped silently"
    excl = [e for e in doc["excluded"] if e["merge_sha"] == s.rec[602]["merge"]]
    assert len(excl) == 1 and "OCTOPUS" in excl[0]["reason"].upper(), "the octopus merge must be excluded with a named reason: %r" % excl
    assert excl[0]["number"] == 602
    counted = {k: v for k, v in doc["excluded_counts"].items() if "OCTOPUS" in k.upper()}
    assert sum(counted.values()) == 1, "the exclusion must be counted in excluded_counts: %r" % doc["excluded_counts"]


# ---------------------------------------------------------------- F7 (P02/P06): a repeated PR number is handled explicitly
def build_repeat(path):
    s = Synth(path)
    s.commit({"pkg/ok.py": "X = 1\n"}, "Initial commit")

    def pr(branch, files):
        s.checkout("main")
        base = s.rev("HEAD")
        s.git("checkout", "-q", "-b", branch)
        head = s.commit(files, branch + " work")
        r = s.merge_pr(branch, 12, "Title of " + branch)
        r.update(base=base, head=head)
        return r
    s.rec["older"] = pr("a", {"pkg/a.py": "A = 1\n"})
    s.rec["newer"] = pr("b", {"pkg/b.py": "B = 1\n"})
    s.rec["cutoff"] = s.rec["newer"]["merge"]
    return s


def test_f7_two_merges_with_the_same_pr_number_each_get_a_row_or_a_named_exclusion_never_a_pilot_error(quick):
    q = quick(build_repeat, 2).go()
    ps.expect_ok(q.cp, "pilot run")
    doc = q.doc
    rows = doc["rows"]
    errors = [r for r in rows if r["terminal_state"] == "PILOT_ERROR" or "PILOT_ERROR" in r["reason_codes"]]
    assert not errors, "a repeated PR number produced an unexplained PILOT_ERROR row: %r" % [
        (r["pr_number"], r.get("trace_missing_reason")) for r in errors]
    sel = doc["selection"]
    assert len(rows) == len(sel["selected"]), "every selected merge needs exactly one row"
    both_replayed = len(sel["selected"]) == 2
    named = [e for e in sel["excluded"] if e["number"] == 12 and "DUPLICATE" in e["reason"].upper()]
    assert both_replayed or named, "the second merge of #12 is neither replayed nor excluded with a named DUPLICATE reason"
    if named:
        assert any("DUPLICATE" in k.upper() for k in sel["excluded_counts"]), "the duplicate exclusion is not counted"


# ---------------------------------------------------------------- F8: `fixture` with a relative --repo, and a retry after failure
def _selection(env, scratch):
    s = ps.build_single(scratch / "single")
    sel = scratch / "sel.json"
    ps.expect_ok(ps.pilot("select", "--repo", s.path, "--cutoff", s.rec["cutoff"], "--n", 1, "--out", sel, env=env), "select")
    return s, sel


def test_f8_fixture_works_with_a_relative_repo_path(env, scratch):
    s, sel = _selection(env, scratch)
    out = scratch / "fx"
    cp = ps.pilot("fixture", "--repo", s.path.name, "--selection", sel, "--number", 401, "--out", out, "--repo-id", ps.TEST_REPO_ID,
                  env=env, cwd=s.path.parent)
    assert cp.returncode == 0, "a relative --repo must work. %s" % ps.tail(cp)
    assert (out / "pr.json").is_file() and (out / "repo").is_dir()


def test_f8_a_failed_fixture_leaves_no_partial_directory_that_blocks_the_retry(env, scratch):
    s, sel = _selection(env, scratch)
    out = scratch / "fx"
    bad = ps.pilot("fixture", "--repo", scratch / "no-such-repo", "--selection", sel, "--number", 401, "--out", out, "--repo-id",
                   ps.TEST_REPO_ID, env=env)
    assert bad.returncode != 0, "FIXTURE BUG: the fixture of a missing repository should fail. %s" % ps.tail(bad)
    assert not (out / "repo").exists() and not (out / "pr.json").exists(), "a partial fixture was left behind: %r" % os.listdir(out)
    retry = ps.pilot("fixture", "--repo", s.path, "--selection", sel, "--number", 401, "--out", out, "--repo-id", ps.TEST_REPO_ID,
                     env=env)
    assert retry.returncode == 0, "the retry after a failed fixture was blocked. %s" % ps.tail(retry)


# ---------------------------------------------------------------- F9 (P03): policy lint sees network tools inside sh -c / bash -c
def lint(env, scratch, argv, name="pol"):
    pol = ps.make_policy()
    pol["checks"][0]["argv"] = argv
    path = scratch / (name + ".json")
    path.write_text(json.dumps(pol), encoding="utf-8")
    return ps.pilot("check-policy", "--policy", path, "--repo-id", ps.TEST_REPO_ID, env=env)


@pytest.mark.parametrize("payload", ["curl http://127.0.0.1/x", "cd /tmp && git log", "echo hi; npm ci", "echo $(/usr/bin/wget http://x)",
                                     "ssh host true", "pnpm install"])
@pytest.mark.parametrize("shell", ["sh", "bash"])
def test_f9_a_forbidden_program_inside_a_shell_c_string_is_refused(env, scratch, shell, payload):
    cp = lint(env, scratch, [shell, "-c", payload])
    assert cp.returncode == 2 and "FORBIDDEN_ARGV" in cp.stdout + cp.stderr, \
        "%s -c %r passed the policy lint. %s" % (shell, payload, ps.tail(cp))


def test_f9_guard_a_harmless_shell_c_string_is_still_accepted(env, scratch):
    cp = lint(env, scratch, ["sh", "-c", "echo hello && test -d /tmp"])
    assert cp.returncode == 0, "the lint over-blocks a harmless sh -c. %s" % ps.tail(cp)


# ---------------------------------------------------------------- F10 (P05): CI KNOWN needs a source; summary wording follows CI knowledge
def with_ci(ci):
    rows = ps.canned_rows()
    rows[0]["ci_result"] = ci
    return rows


@pytest.mark.parametrize("ci", [{"status": "KNOWN", "value": "success"}, {"status": "KNOWN", "value": "success", "source": ""},
                                {"status": "KNOWN", "value": "success", "source": "   "}])
def test_f10b_a_known_ci_result_without_a_stated_source_is_refused(env, scratch, ci):
    cp, out = ps.run_aggregate(with_ci(ci), scratch, env)
    assert cp.returncode == 2 and "source" in (cp.stdout + cp.stderr).lower(), "KNOWN without a source was accepted. %s" % ps.tail(cp)
    assert not (out / "summary.md").exists()


def test_f10c_the_summary_does_not_say_it_has_no_ci_comparison_when_a_ci_result_is_known(env, scratch):
    cp, out = ps.run_aggregate(with_ci({"status": "KNOWN", "source": "gh api, run 1", "value": "success"}), scratch, env)
    ps.expect_ok(cp, "aggregate")
    s = (out / "summary.md").read_text(encoding="utf-8")
    assert "CI COMPARISON NOT MEASURED" not in s
    assert not re.search(r"does not compare against LamportLogic'?s? CI", s), \
        "the summary still says it does not compare against CI although a CI result is known"
    assert "#1: AGREE" in s or "#1: DISAGREE" in s or "#1: NOT_COMPARABLE" in s


def test_f10c_guard_the_no_comparison_wording_stays_when_no_ci_result_is_known(env, scratch):
    cp, out = ps.run_aggregate(ps.canned_rows(), scratch, env)
    ps.expect_ok(cp, "aggregate")
    s = (out / "summary.md").read_text(encoding="utf-8")
    assert "CI COMPARISON NOT MEASURED" in s and re.search(r"does not compare against LamportLogic'?s? CI", s)
