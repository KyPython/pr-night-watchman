"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. P18 (comparison with policy 1) and P19 (stage gates).

Contract: p2_synth.py (`compare`, `pre-replay-report`, `run --profile node`). Canned rows and synthetic repositories only.
The real pre-replay report on the 20 LamportLogic PRs, the real replay, and the git history order spec -> tests -> implementation
-> review -> report -> authorization are not testable here (stage report).
"""
import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest

import pilot_synth as ps
import p2_synth as p2


# ---------------------------------------------------------------- P18 comparison
class Cmp:
    def __init__(self, scratch, env, p1_rows=None, p2_rows=None, p1_numbers=None, p2_numbers=None):
        self.scratch, self.env = scratch, env
        self.p1_rows = p1_rows or p2.p1_rows()
        self.p2_rows = p2_rows or p2.p2_rows()
        cp1, o1 = p2.aggregate_json(self.p1_rows, scratch, env, profile=None, name="a1")
        assert cp1.returncode == 0, ps.tail(cp1)
        cp2, o2 = p2.aggregate_json(self.p2_rows, scratch, env, profile="node", name="a2")
        assert cp2.returncode == 0, ps.tail(cp2)
        self.a1, self.a2 = p2.read_agg(o1), p2.read_agg(o2)
        self.f1 = p2.write_json(scratch / "r1.json", p2.results_doc(self.p1_rows, self.a1, p1_numbers))
        self.f2 = p2.write_json(scratch / "r2.json", p2.results_doc(self.p2_rows, self.a2, p2_numbers))
        self.out = scratch / "cmp"

    def run(self):
        before = (ps.fingerprint(self.f1), ps.fingerprint(self.f2))
        cp = p2.p2_pilot("compare", "--policy1", self.f1, "--policy2", self.f2, "--out", self.out, env=self.env)
        assert before == (ps.fingerprint(self.f1), ps.fingerprint(self.f2)), "compare modified an input results file"
        return cp

    def ok(self):
        cp = self.run()
        assert cp.returncode == 0, "compare should exit 0. %s" % ps.tail(cp)
        self.j = json.loads((self.out / "comparison.json").read_text(encoding="utf-8"))
        self.md = (self.out / "comparison.md").read_text(encoding="utf-8")
        return self


@pytest.fixture
def cmp_(scratch, env):
    return Cmp(scratch, env).ok()


P1_FIELDS = ("outcome_counts", "budget_exceeded", "no_applicable_checks", "coverage", "omissions", "runtime_median_s", "runtime_max_s",
             "cleanup_not_removed")


def test_p18_both_columns_cover_the_same_prs_and_carry_the_recorded_policy_1_values_unchanged(cmp_):
    assert cmp_.j["pr_numbers"] == list(range(1, 9))
    for f in P1_FIELDS:
        assert cmp_.j["policy1"][f] == cmp_.a1[f], "policy-1 column field %s must be the recorded value unchanged" % f
        assert cmp_.j["policy2"][f] == cmp_.a2[f], "policy-2 column field %s must be the recorded value" % f


def test_p18_not_verifiable_rows_are_counted_separately_with_denominators(cmp_):
    c = cmp_.j["policy2"]
    full = lambda k: {"count": k, "denominator": 8}
    assert c["not_verifiable_drift_prs"] == full(1) and c["not_verifiable_setup_prs"] == full(1)
    assert c["fail_new_prs"] == full(1) and c["fails_on_base_prs"] == full(1) and c["baseline_unknown_prs"] == full(1)
    assert c["pass_prs"] == full(1)
    for f in ("pass_prs", "fail_new_prs", "fails_on_base_prs", "not_verifiable_drift_prs", "not_verifiable_setup_prs", "baseline_unknown_prs"):
        assert cmp_.j["policy1"][f] == "NOT_APPLICABLE", "%s exists only in policy 2" % f


def test_p18_baseline_runtime_is_reported_separately_from_head_runtime(cmp_):
    c = cmp_.j["policy2"]
    assert c["baseline_runtime_median_s"] == 2.0 and c["baseline_runtime_max_s"] == 2.0
    assert c["runtime_max_s"] == cmp_.a2["runtime_max_s"]
    assert cmp_.j["policy1"]["baseline_runtime_median_s"] == "NOT_APPLICABLE"


def test_p18_runs_with_a_verify_result_other_than_pass_are_counted_head_and_baseline(scratch, env):
    rows = p2.p2_rows()
    rows[7]["baseline"]["verify"] = {"exit_code": 1, "result": "FAIL"}
    rows[0]["verify"] = {"exit_code": 1, "result": "FAIL"}
    c = Cmp(scratch, env, p2_rows=rows).ok()
    assert c.j["policy2"]["verify_not_pass"] == {"count": 2, "denominator": 11}, "8 head runs plus 3 baseline runs"
    assert c.j["policy1"]["verify_not_pass"] == {"count": 0, "denominator": 8}


def test_p18_the_markdown_prints_both_columns_denominators_and_ci_not_measured(cmp_):
    md = cmp_.md
    assert "POLICY 1" in md and "POLICY 2" in md
    assert "CI COMPARISON NOT MEASURED" in md and cmp_.j["ci_comparison"] == "NOT_MEASURED"
    for needle in ("1 of 8", "NOT_VERIFIABLE_DRIFT", "NOT_VERIFIABLE_SETUP", "FAIL_NEW", "FAILS_ON_BASE", "BASELINE_UNKNOWN", "BUDGET_EXCEEDED",
                   "NO_APPLICABLE_CHECKS"):
        assert needle in md, "comparison.md lacks %s" % needle


def test_p18_the_value_question_is_stated_honestly(cmp_):
    md = cmp_.md
    m = re.search(r"^VALUE QUESTION:(.*?)(\n\s*\n|\Z)", md, re.S | re.M)
    assert m, "comparison.md needs a paragraph starting VALUE QUESTION:"
    para = m.group(1)
    assert "CI" in para and "verify" in para and "does not show" in para, para
    assert re.search(r"^SAMPLE: .*supports no claim beyond them", md, re.M)
    assert re.search(r"design properties.*not a measured gain", md, re.I | re.S), "second-run properties must not be presented as measured"
    assert re.search(r"^DECISION:\s*$", md, re.M), "the decision line stays empty"
    assert "NO THRESHOLD SET IN ADVANCE" in md


def test_p18_no_equivalence_merge_safety_or_approval_wording(cmp_):
    for pat in ps.FORBIDDEN_PHRASES:
        assert not re.search(pat, cmp_.md, re.I), "forbidden wording %r in comparison.md" % pat
    assert not re.search(r"value (was|is) (shown|demonstrated|proven)", cmp_.md, re.I)


def test_p18_with_a_known_ci_result_the_agreement_is_shown_and_the_not_measured_line_is_gone(scratch, env):
    rows = p2.p2_rows()
    rows[6]["ci_result"] = {"status": "KNOWN", "source": "test-supplied", "value": "success"}
    c = Cmp(scratch, env, p2_rows=rows).ok()
    assert c.j["ci_comparison"] == "MEASURED" and "CI COMPARISON NOT MEASURED" not in c.md
    assert "test-supplied" in c.md and "AGREE" in c.md


def test_p18_a_different_pr_set_is_refused_and_nothing_is_written(scratch, env):
    c = Cmp(scratch, env, p2_numbers=[1, 2, 3, 4, 5, 6, 7, 9])
    cp = c.run()
    assert cp.returncode == 2 and "PR_SET_MISMATCH" in p2.text(cp), ps.tail(cp)
    assert not (c.out / "comparison.md").exists() and not (c.out / "comparison.json").exists()


# ---------------------------------------------------------------- P19 pre-replay report
def fake_docker_env(scratch, env):
    bindir = scratch / "fakebin"
    bindir.mkdir()
    log = scratch / "docker-called.log"
    d = bindir / "docker"
    d.write_text("#!/bin/sh\necho \"$@\" >> %s\nexit 1\n" % log)
    d.chmod(0o755)
    e = dict(env)
    e["PATH"] = "%s:%s" % (bindir, env["PATH"])
    return e, log


class Report:
    def __init__(self, scratch, env, n=6):
        self.scratch = scratch
        self.synth = p2.build_drift_history(scratch / "hist")
        self.cut = self.synth.rec["cutoff"]
        self.record = p2.make_record(self.synth, self.cut)
        self.rec_f = p2.write_json(scratch / "record.json", self.record)
        self.pol_f = p2.write_json(scratch / "policy2.json", p2.make_policy2(self.record))
        self.out = scratch / "pre" / "report.json"
        self.env, self.log = fake_docker_env(scratch, env)
        self.n = n

    def run(self, *extra):
        before = ps.fingerprint(self.synth.path)
        cp = p2.p2_pilot("pre-replay-report", "--mirror", self.synth.path, "--cutoff", self.cut, "--n", self.n, "--policy", self.pol_f,
                         "--build-record", self.rec_f, "--out", self.out, *extra, env=self.env)
        assert ps.fingerprint(self.synth.path) == before, "the report wrote to the source or mirror"
        assert not self.log.exists(), "the report must be offline: it called docker: %s" % (self.log.read_text() if self.log.exists() else "")
        return cp

    def doc(self):
        return json.loads(self.out.read_text(encoding="utf-8"))


@pytest.fixture
def report(scratch, env):
    return Report(scratch, env)


def test_p19_the_report_states_per_pr_whether_head_and_base_equal_the_baked_set(report):
    cp = report.run()
    assert cp.returncode == 0, ps.tail(cp)
    d = report.doc()
    by = {p["number"]: p for p in d["prs"]}
    assert sorted(by) == [501, 502, 503, 504, 505, 506]
    want = {501: (False, False), 502: (False, False), 503: (False, False), 504: (True, False), 505: (True, True), 506: (False, True)}
    for k, (head_ok, base_ok) in want.items():
        assert (by[k]["head_matches_baked"], by[k]["base_matches_baked"]) == (head_ok, base_ok), "PR %d: %r" % (k, by[k])
        assert by[k]["verifiable"] is (head_ok and base_ok)
    assert by[505]["first_difference_head"] is None and by[505]["first_difference_base"] is None
    assert by[506]["first_difference_head"] == "pnpm-lock.yaml" and by[506]["first_difference_base"] is None
    assert by[504]["first_difference_base"] == "pnpm-lock.yaml"
    assert d["verifiable_count"] == 1 and d["not_verifiable_count"] == 5
    assert d["offline"] is True and d["cutoff_sha"] == report.cut and d["n"] == 6


def test_p19_the_report_binds_the_policy_hash_and_the_image(report):
    assert report.run().returncode == 0
    d = report.doc()
    assert d["policy_sha256"] == hashlib.sha256(Path(report.pol_f).read_bytes()).hexdigest()
    assert d["image_ref"] == report.record["image_ref"]


def test_p19_anything_not_supplied_is_unknown_never_omitted_or_estimated(report):
    assert report.run().returncode == 0
    d = report.doc()
    for k in ("clean_snapshot_records", "peaks", "i6", "i7", "dropped_candidates"):
        assert d[k] == "UNKNOWN", "%s must be the string UNKNOWN when nothing was supplied, got %r" % (k, d.get(k))


def test_p19_supplied_records_peaks_and_dropped_candidates_are_carried_unchanged(report):
    dropped = p2.write_json(report.scratch / "dropped.json", [{"id": "tsc_billing", "reason": "needs a built sibling"}])
    peaks = p2.write_json(report.scratch / "peaks.json", {"jest_billing": {"peak_memory_bytes": 123, "duration_s": 4.5}})
    clean = p2.write_json(report.scratch / "clean.json", {"gate_unit": {"exit_code": 0, "duration_s": 1.0, "stdout_sha256": "a" * 64}})
    assert report.run("--dropped", dropped, "--peaks", peaks, "--clean-records", clean).returncode == 0
    d = report.doc()
    assert d["dropped_candidates"] == [{"id": "tsc_billing", "reason": "needs a built sibling"}]
    assert d["peaks"] == {"jest_billing": {"peak_memory_bytes": 123, "duration_s": 4.5}}
    assert d["clean_snapshot_records"]["gate_unit"]["stdout_sha256"] == "a" * 64
    assert d["i6"] == "UNKNOWN" and d["i7"] == "UNKNOWN"


# ---------------------------------------------------------------- P19 run gates (policy-2 replay needs the report and a full authorization)
class RunCase:
    def __init__(self, scratch):
        from harness.runner import Runner
        from harness.stub_model import StubModel
        self.scratch = scratch
        self.synth = p2.node_repo(scratch / "source")
        self.synth.rec[601] = self.synth.simple_pr(601, {"docs/readme.md": "changed\n"})
        self.cut = self.synth.rec[601]["merge"]
        self.record = p2.make_record(self.synth, self.synth.rev("HEAD"))
        self.rec_f = p2.write_json(scratch / "record.json", self.record)
        self.pol_f = p2.write_json(scratch / "policy2.json", p2.make_policy2(self.record))
        self.policy_sha = hashlib.sha256(self.pol_f.read_bytes()).hexdigest()
        (scratch / "runner").mkdir()
        self.runner = Runner(scratch / "runner")
        self.stub = StubModel(ps.selecting_model).start()
        self.env = self.runner.env(self.runner.stub_ref(self.stub), shim="unavailable")
        self.env.update({"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"})
        self.results = scratch / "results"
        self.good_report = {"policy_sha256": self.policy_sha, "image_ref": self.record["image_ref"], "offline": True}
        self.full_auth = ("KyJahn authorised the policy-2 replay on 2026-11-29 for cut-off %s, N=1, policy file sha256 %s, image digest %s"
                          % (self.cut, self.policy_sha, p2.GOOD_DIGEST))

    def run(self, report="good", auth="full"):
        args = ["run", "--source", self.synth.path, "--cutoff", self.cut, "--n", 1, "--policy", self.pol_f, "--results", self.results,
                "--repo-id", ps.TEST_REPO_ID, "--profile", "node", "--build-record", self.rec_f, "--runtime-digest", p2.GOOD_DIGEST]
        if report == "good":
            args += ["--pre-replay-report", p2.write_json(self.scratch / "pre.json", self.good_report)]
        elif report == "mismatch":
            bad = dict(self.good_report, policy_sha256="0" * 64)
            args += ["--pre-replay-report", p2.write_json(self.scratch / "pre.json", bad)]
        elif report == "missing":
            args += ["--pre-replay-report", self.scratch / "no-such-report.json"]
        if auth == "full":
            args += ["--authorization", self.full_auth]
        elif auth is not None:
            args += ["--authorization", auth]
        return p2.p2_pilot(*args, env=self.env)

    def nothing_written(self):
        return not self.results.exists() or not any(self.results.iterdir())

    def close(self):
        self.stub.stop()


@pytest.fixture
def rc(scratch):
    c = RunCase(scratch)
    yield c
    c.close()


def test_p19_replay_is_refused_without_a_pre_replay_report(rc):
    for kind in ("missing", None):
        cp = rc.run(report=kind)
        assert cp.returncode == 2 and "PRE_REPLAY_REPORT_MISSING" in p2.text(cp), "%s: %s" % (kind, ps.tail(cp))
        assert rc.nothing_written(), "rows or files were written before the report gate passed"


def test_p19_replay_is_refused_when_the_report_does_not_match_the_policy_or_image(rc):
    cp = rc.run(report="mismatch")
    assert cp.returncode == 2 and "PRE_REPLAY_REPORT_MISMATCH" in p2.text(cp), ps.tail(cp)
    assert rc.nothing_written()


@pytest.mark.parametrize("auth", [None, "", "   "])
def test_p19_replay_is_refused_without_an_authorization_text(rc, auth):
    cp = rc.run(auth=auth)
    assert cp.returncode == 2 and "AUTHORIZATION_MISSING" in p2.text(cp), ps.tail(cp)
    assert rc.nothing_written()


def test_p19_the_policy_1_wording_rules_still_apply_to_the_authorization(rc):
    cp = rc.run(auth="KyJahn approved this replay with policy %s and digest %s" % (rc.policy_sha, p2.GOOD_DIGEST))
    assert cp.returncode == 2 and "AUTHORIZATION_WORDING" in p2.text(cp), ps.tail(cp)
    assert rc.nothing_written()


@pytest.mark.parametrize("what", ["no policy hash", "no image digest", "neither"])
def test_p19_an_authorization_without_the_policy_hash_and_image_digest_is_incomplete(rc, what):
    parts = ["KyJahn authorised this replay on 2026-11-29 for cut-off %s, N=1" % rc.cut]
    if what != "no policy hash" and what != "neither":
        parts.append("policy %s" % rc.policy_sha)
    if what != "no image digest" and what != "neither":
        parts.append("image digest %s" % p2.GOOD_DIGEST)
    cp = rc.run(auth="; ".join(parts))
    assert cp.returncode == 2 and "AUTHORIZATION_INCOMPLETE" in p2.text(cp), ps.tail(cp)
    assert rc.nothing_written()


def test_p19_a_complete_authorization_is_written_before_the_first_row(rc):
    cp = rc.run()
    assert cp.returncode == 0, ps.tail(cp)
    lines = [l for l in (rc.results / "rows.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    first = json.loads(lines[0])
    assert "pr_number" not in first and rc.policy_sha in json.dumps(first) and p2.GOOD_DIGEST in json.dumps(first)
    assert any("pr_number" in json.loads(l) for l in lines[1:])
