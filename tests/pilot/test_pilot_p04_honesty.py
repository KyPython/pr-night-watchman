"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. P04 honesty counts (spec section 12.3).

Real runs through `replay.py run` on a synthetic source (real Docker sandbox, stub model). The mixed set has four PRs:
301 passes, 302 fails, 303 is oversized (> diff_max_bytes 4000), 304 touches only docs (no applicable check). A second
run forces SANDBOX_UNAVAILABLE. Canned-row tests check the summary wording.
"""
import re

import pytest

import pilot_synth as ps


def test_p04_mixed_set_has_one_row_per_pr_with_outcome_and_reason(mixed_run):
    r = mixed_run().require_ok()
    rows = r.rows()
    assert sorted(rows) == [301, 302, 303, 304], "a PR is missing or duplicated: %r" % sorted(rows)
    assert len(r.doc["rows"]) == 4 and len({x["run_id"] for x in r.doc["rows"]}) == 4, "one attempt per PR, no re-runs"
    assert rows[301]["outcome"] == "CHECKS-PASSED" and rows[301]["terminal_state"] == "DONE"
    assert rows[302]["outcome"] == "CHECKS-FAILED"
    assert rows[303]["outcome"] == "INCONCLUSIVE" and "BUDGET_EXCEEDED" in rows[303]["reason_codes"]
    assert rows[304]["outcome"] == "INCONCLUSIVE" and "NO_APPLICABLE_CHECKS" in rows[304]["reason_codes"]


def test_p04_oversized_and_no_applicable_are_counted_not_dropped(mixed_run):
    r = mixed_run().require_ok()
    agg = r.doc["aggregate"]
    assert agg["budget_exceeded"] == 1 and agg["no_applicable_checks"] == 1
    assert agg["attempts"] == 4
    s = r.summary
    for n in (301, 302, 303, 304):
        assert "#%d" % n in s, "PR %d is missing from the summary" % n
    assert "BUDGET_EXCEEDED" in s and "NO_APPLICABLE_CHECKS" in s


def test_p04_forced_sandbox_unavailable_still_gets_a_row():
    run = ps.ReplayRun(ps.build_single, n=1, shim="unavailable", prefix="unavail")
    try:
        run.execute().require_ok()
        rows = run.rows()
        assert list(rows) == [401]
        assert rows[401]["outcome"] == "INCONCLUSIVE" and "SANDBOX_UNAVAILABLE" in rows[401]["reason_codes"], rows[401]
        assert rows[401]["run_id"] and rows[401]["merge_authorization"] is False
    finally:
        run.close()


def test_p04_merge_authorization_is_false_on_every_row(mixed_run):
    r = mixed_run().require_ok()
    assert all(x["merge_authorization"] is False for x in r.doc["rows"])


def _text(env, scratch, rows):
    cp, out = ps.run_aggregate(rows, scratch, env)
    ps.expect_ok(cp, "aggregate")
    return (out / "summary.md").read_text(encoding="utf-8")


def test_p04_summary_has_no_ci_equivalence_or_merge_recommendation_wording(env, scratch):
    text = _text(env, scratch, ps.canned_rows())
    for pat in ps.FORBIDDEN_PHRASES:
        assert not re.search(pat, text, re.I), "forbidden wording %r in the summary" % pat


def test_p04_real_run_summary_has_no_forbidden_wording(mixed_run):
    s = mixed_run().require_ok().summary
    for pat in ps.FORBIDDEN_PHRASES:
        assert not re.search(pat, s, re.I), "forbidden wording %r in the summary" % pat


def test_p04_checks_passed_is_worded_as_the_listed_checks_and_names_what_did_not_run(env, scratch):
    text = _text(env, scratch, ps.canned_rows())
    lines = [l for l in text.splitlines() if "the listed checks passed" in l]
    assert len(lines) == 2, "one line per CHECKS-PASSED row (PR 1 and PR 5): %r" % lines
    l1 = [l for l in lines if "#1" in l and "#10" not in l]
    assert l1 and "py_ast" in l1[0] and "json_parse" in l1[0] and "did not run" in l1[0] and "never_ran_check" in l1[0], lines
