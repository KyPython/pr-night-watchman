"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. P12 (pilot rows for drift and setup) and P16 (per-PR-base baseline).

Contract: p2_synth.py (`aggregate --profile node`, `fixture --reversed`). The tests use canned rows (the real runs need the
LamportLogic image and tree) and synthetic repositories. A baseline run is a pilot row of its own with a run id, trace hash and
verify result; `never retried` and the real reversed-fixture run on a PR base are replay-stage facts (stage report).
"""
import json

import pytest

import pilot_synth as ps
import p2_synth as p2


def agg(rows, scratch, env, name="agg"):
    cp, out = p2.aggregate_json(rows, scratch, env, name=name)
    assert cp.returncode == 0, "aggregate --profile node should exit 0. %s" % ps.tail(cp)
    return p2.read_agg(out), (out / "summary.md").read_text(encoding="utf-8")


def line_for(summary, n):
    return [l for l in summary.splitlines() if l.startswith("- #%s " % n)]


# ---------------------------------------------------------------- P12 pilot rows
def test_p12_exit_75_is_labelled_not_verifiable_drift_and_never_a_failure(scratch, env):
    rows = [p2.brow(5, "CHECKS-FAILED", [("deps_drift", 75)], cites=("HEADCITE_5",))]
    rows[0]["executed"][0]["wrapper_reason"] = "DRIFT: pnpm-lock.yaml differs"
    a, summary = agg(rows, scratch, env)
    assert a["p2_rows"]["5"] == "NOT_VERIFIABLE_DRIFT"
    assert a["p2_label_counts"].get("NOT_VERIFIABLE_DRIFT") == 1
    assert sum(a["failure_class_counts"].values()) == 0, "a drift row must not be counted as a PR failure: %r" % a["failure_class_counts"]
    assert a["failed_checks"] == [] or all(f["pr_number"] != 5 for f in a["failed_checks"]), "drift is not a failed check of the PR"
    (l,) = line_for(summary, 5)
    assert "NOT_VERIFIABLE_DRIFT" in l and "HEADCITE_5" in l and "pnpm-lock.yaml" in l, "the row line needs the label, the cite and the wrapper reason: %r" % l
    for bad in ("failed checks:", "failure class", "the listed checks passed", "CHECKS-PASSED"):
        assert bad not in l, "a drift row printed as %r: %r" % (bad, l)


def test_p12_a_drift_row_with_two_exit_75_checks_is_counted_once(scratch, env):
    rows = [p2.brow(5, "CHECKS-FAILED", [("deps_drift", 75), ("tsc_auth", 75)])]
    a, _ = agg(rows, scratch, env)
    assert a["p2_label_counts"] == {"NOT_VERIFIABLE_DRIFT": 1}


def test_p12_exit_76_is_labelled_not_verifiable_setup_and_counted_separately(scratch, env):
    rows = [p2.brow(6, "CHECKS-FAILED", [("tsc_security", 76)], cites=("HEADCITE_6",))]
    a, summary = agg(rows, scratch, env)
    assert a["p2_rows"]["6"] == "NOT_VERIFIABLE_SETUP" and a["p2_label_counts"] == {"NOT_VERIFIABLE_SETUP": 1}
    assert "failed checks:" not in line_for(summary, 6)[0]


def test_p12_drift_outranks_setup_and_a_pass_elsewhere_never_hides_it(scratch, env):
    rows = [p2.brow(5, "CHECKS-FAILED", [("tsc_auth", 0), ("deps_drift", 75), ("tsc_security", 76)])]
    a, summary = agg(rows, scratch, env)
    assert a["p2_rows"]["5"] == "NOT_VERIFIABLE_DRIFT"
    assert "the listed checks passed" not in line_for(summary, 5)[0]


def test_p12_a_drift_or_setup_exit_in_the_baseline_run_makes_the_row_not_verifiable(scratch, env):
    rows = [p2.brow(1, "CHECKS-FAILED", [("tsc_auth", 1)], baseline=p2.base_run(1, [("tsc_auth", 75)])),
            p2.brow(2, "CHECKS-FAILED", [("tsc_auth", 1)], baseline=p2.base_run(2, [("tsc_auth", 76)]))]
    a, _ = agg(rows, scratch, env)
    assert a["p2_rows"] == {"1": "NOT_VERIFIABLE_DRIFT", "2": "NOT_VERIFIABLE_SETUP"}


def test_p12_no_not_verifiable_row_is_ever_reported_as_pass_fail_or_clean(scratch, env):
    rows = p2.p2_rows()
    a, summary = agg(rows, scratch, env)
    for n in ("5", "6"):
        assert a["p2_rows"][n].startswith("NOT_VERIFIABLE_")
        (l,) = line_for(summary, n)
        assert not any(w in l.lower() for w in ("passed", "clean", "failure class", "failed checks")), l
    assert sum(a["failure_class_counts"].values()) == 3, "only rows 1, 2 and 8 are failures; rows 5 and 6 are not: %r" % a["failure_class_counts"]


# ---------------------------------------------------------------- P16 labels
def test_p16_a_failure_present_on_the_base_is_fails_on_base_with_both_cites_stored(scratch, env):
    row = p2.brow(1, "CHECKS-FAILED", [("tsc_auth", 1)], baseline=p2.base_run(1, [("tsc_auth", 1)], cites=("BASECITE_1",)), cites=("HEADCITE_1",))
    a, summary = agg([row], scratch, env)
    assert a["p2_rows"]["1"] == "FAILS_ON_BASE" and a["p2_check_labels"]["1"] == {"tsc_auth": "FAILS_ON_BASE"}
    (l,) = line_for(summary, 1)
    assert "HEADCITE_1" in l and "BASECITE_1" in l, "the trace cites of both runs must be stored: %r" % l


def test_p16_a_failure_introduced_by_the_pr_is_fail_new_and_stays_a_candidate(scratch, env):
    row = p2.brow(2, "CHECKS-FAILED", [("jest_billing", 1)], baseline=p2.base_run(2, [("jest_billing", 0)]))
    a, _ = agg([row], scratch, env)
    assert a["p2_rows"]["2"] == "FAIL_NEW" and a["p2_check_labels"]["2"] == {"jest_billing": "FAIL_NEW"}
    assert a["failure_class_counts"] == {"UNCLASSIFIED": 1}, "FAIL_NEW is a candidate for KyJahn only; no agent sets CONFIRMED: %r" % a["failure_class_counts"]


def test_p16_fail_new_cannot_be_confirmed_by_anyone_but_kyjahn_with_evidence(scratch, env):
    row = p2.brow(2, "CHECKS-FAILED", [("jest_billing", 1)], baseline=p2.base_run(2, [("jest_billing", 0)]))
    row["classification"] = {"class": "CONFIRMED", "by": "an agent", "evidence": "I looked"}
    a, _ = agg([row], scratch, env)
    assert "CONFIRMED" not in a["failure_class_counts"], a["failure_class_counts"]


def test_p16_a_baseline_that_did_not_run_the_failing_check_is_baseline_unknown(scratch, env):
    row = p2.brow(8, "CHECKS-FAILED", [("eslint_billing", 1)], baseline=p2.base_run(8, [("tsc_auth", 0)]))
    a, _ = agg([row], scratch, env)
    assert a["p2_rows"]["8"] == "BASELINE_UNKNOWN" and a["p2_check_labels"]["8"] == {"eslint_billing": "BASELINE_UNKNOWN"}


def test_p16_a_failure_with_no_baseline_run_at_all_is_baseline_unknown_and_not_retried(scratch, env):
    row = p2.brow(8, "CHECKS-FAILED", [("eslint_billing", 1)])
    a, _ = agg([row], scratch, env)
    assert a["p2_rows"]["8"] == "BASELINE_UNKNOWN"
    assert a["p2_baseline_runs"] == 0, "the aggregate must not invent or request a baseline run"


def test_p16_an_unknown_baseline_is_never_assumed_to_pass_or_fail(scratch, env):
    row = p2.brow(8, "CHECKS-FAILED", [("eslint_billing", 1)], baseline=p2.base_run(8, [("tsc_auth", 0)]))
    a, summary = agg([row], scratch, env)
    assert a["p2_label_counts"] == {"BASELINE_UNKNOWN": 1}
    assert a["failure_class_counts"].get("FAILS_ON_BASE", 0) == 0 and a["p2_label_counts"].get("FAIL_NEW", 0) == 0


def test_p16_passing_and_not_run_rows_get_their_own_labels(scratch, env):
    a, _ = agg(p2.p2_rows(), scratch, env)
    assert a["p2_rows"] == {"1": "FAILS_ON_BASE", "2": "FAIL_NEW", "3": "BUDGET_EXCEEDED", "4": "NO_APPLICABLE_CHECKS",
                            "5": "NOT_VERIFIABLE_DRIFT", "6": "NOT_VERIFIABLE_SETUP", "7": "PASS", "8": "BASELINE_UNKNOWN"}
    assert a["p2_label_counts"] == {k: 1 for k in set(a["p2_rows"].values())}
    assert a["p2_baseline_runs"] == 3


def test_p16_two_failed_runs_give_only_a_pointer_never_a_finding(scratch, env):
    row = p2.brow(1, "CHECKS-FAILED", [("tsc_auth", 1)], baseline=p2.base_run(1, [("tsc_auth", 1)]))
    row["executed"][0]["stdout_sha256"] = "a" * 64
    row["baseline"]["executed"][0]["stdout_sha256"] = "b" * 64
    a, _ = agg([row], scratch, env)
    ptr = a["p2_pointers"]["1"]
    assert ptr["head_stdout_sha256"] == "a" * 64 and ptr["base_stdout_sha256"] == "b" * 64
    assert a["p2_rows"]["1"] == "FAILS_ON_BASE" and a["p2_label_counts"].get("FAIL_NEW", 0) == 0


@pytest.mark.parametrize("missing_key", ["run_id", "trace_sha256", "verify"])
def test_p16_a_baseline_row_without_run_id_trace_hash_or_verify_is_refused(missing_key, scratch, env):
    bad = p2.base_run(1, [("tsc_auth", 1)])
    del bad[missing_key]
    cp, out = p2.aggregate_json([p2.brow(1, "CHECKS-FAILED", [("tsc_auth", 1)], baseline=bad)], scratch, env)
    assert cp.returncode == 2 and "ROW_FIELD_MISSING" in p2.text(cp) and missing_key in p2.text(cp), ps.tail(cp)
    assert not (out / "aggregate.json").exists()


def test_p16_policy_1_aggregation_without_a_profile_is_unchanged(scratch, env):
    """No new keys and no new labels appear in a policy-1 aggregate."""
    cp, out = p2.aggregate_json(ps_rows(), scratch, env, profile=None, name="p1")
    assert cp.returncode == 0, ps.tail(cp)
    a = p2.read_agg(out)
    assert not any(k.startswith("p2_") for k in a)
    cp2, out2 = p2.aggregate_json(ps_rows(), scratch, env, profile="node", name="p2")
    assert cp2.returncode == 0 and "p2_rows" in p2.read_agg(out2), "the node profile must add the labels (P16)"


def ps_rows():
    return ps.canned_rows()


# ---------------------------------------------------------------- P16 reversed fixture (I7)
def test_p16_a_reversed_fixture_swaps_base_and_head_and_the_product_accepts_it(scratch, env):
    s = ps.Synth(scratch / "docsrc")
    s.commit({"README.md": "r\n", "pkg/ok.py": "X = 1\n"}, "Initial commit")
    s.rec[1] = s.simple_pr(1, {"README.md": "r2\n"})
    s.rec["cutoff"] = s.rec[1]["merge"]
    sel = scratch / "sel.json"
    ps.expect_ok(p2.p2_pilot("select", "--repo", s.path, "--cutoff", s.rec["cutoff"], "--n", 1, "--out", sel, env=env))
    normal, rev = scratch / "fx-normal", scratch / "fx-rev"
    ps.expect_ok(p2.p2_pilot("fixture", "--repo", s.path, "--selection", sel, "--number", 1, "--out", normal, env=env))
    ps.expect_ok(p2.p2_pilot("fixture", "--repo", s.path, "--selection", sel, "--number", 1, "--out", rev, "--repo-id", ps.TEST_REPO_ID,
                             "--reversed", env=env), "fixture --reversed")
    n, r = (json.loads((d / "pr.json").read_text()) for d in (normal, rev))
    assert (r["base"], r["head"]) == (n["head"], n["base"]), "reversed: base = the PR head, head = the PR base"
    assert r["number"] == n["number"]
    # The real product intake accepts a head that is not a descendant of its base (I7) and sees the same changed paths.
    from harness.runner import Runner
    from harness.stub_model import StubModel
    (scratch / "runner").mkdir()
    runner = Runner(scratch / "runner")
    stub = StubModel().start()
    try:
        res = runner.run(rev, runner.write_policy(ps.make_policy()), runner.stub_ref(stub), shim="unavailable")
        rep = res.report()
        assert res.returncode == 0 and rep["terminal_state"] == "DONE" and "NO_APPLICABLE_CHECKS" in rep["reason_codes"], (res.returncode, rep)
    finally:
        stub.stop()
        runner.cleanup()


def test_p16_the_reversed_fixture_snapshot_is_the_base_tree(scratch, env):
    s = ps.Synth(scratch / "src")
    s.commit({"pkg/ok.py": "X = 1\n"}, "Initial commit")
    s.rec[1] = s.simple_pr(1, {"pkg/ok.py": "X = 2\n"})
    s.rec["cutoff"] = s.rec[1]["merge"]
    sel = scratch / "sel.json"
    ps.expect_ok(p2.p2_pilot("select", "--repo", s.path, "--cutoff", s.rec["cutoff"], "--n", 1, "--out", sel, env=env))
    rev = scratch / "fx-rev"
    ps.expect_ok(p2.p2_pilot("fixture", "--repo", s.path, "--selection", sel, "--number", 1, "--out", rev, "--repo-id", ps.TEST_REPO_ID,
                             "--reversed", env=env), "fixture --reversed")
    head = json.loads((rev / "pr.json").read_text())["head"]
    assert head == s.rec[1]["base"]
    import subprocess
    shown = subprocess.run(["git", "-C", str(rev / "repo"), "show", "%s:pkg/ok.py" % head], capture_output=True, text=True).stdout
    assert shown == "X = 1\n", "the reversed head must be the PR base tree"
