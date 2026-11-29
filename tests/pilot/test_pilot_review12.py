"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. Review12 findings G1 and G2, approved by KyJahn on 2026-11-29.

G1: a refusal after the policy copy, in a pre-existing EMPTY results directory, must leave that directory empty so the
    reworded retry into the same directory is not refused with RESULTS_DIR_NOT_EMPTY.
G2: the baseline sentence must not claim a baseline-failing check "is not caused by the PR"; it must state uncertainty.
Synthetic repositories only. Nothing here reads or runs anything in a LamportLogic clone.
"""
import re
from pathlib import Path

import pytest

import pilot_synth as ps
from test_pilot_review11 import Quick, build_bad_base  # noqa: F401  (Quick is the shared one-run helper)

SCRATCH3 = Path("/Users/ky/pnw-task1/pilot-teststage3/tmp")


@pytest.fixture
def wd(monkeypatch):
    monkeypatch.setattr(ps, "PRIVATE_ROOT", SCRATCH3)
    d = ps.private_dir("r12")
    yield d
    ps.rmtree_force(d)


def listing(p):
    return sorted(str(x.relative_to(p)) for x in Path(p).rglob("*"))


# ---------------------------------------------------------------- G1
@pytest.mark.parametrize("bad_auth", ["KyJahn approved this replay on 2026-11-29", "", None])
def test_g1_refusal_in_an_existing_empty_results_dir_leaves_it_empty_and_the_retry_succeeds(wd, bad_auth):
    res = wd / "results"
    res.mkdir()
    q = Quick(wd, ps.build_single, 1, auth=bad_auth, results=res)
    try:
        q.go()
        assert q.cp.returncode == 2, "the first run must refuse. %s" % ps.tail(q.cp)
        left = listing(res)
        assert left == [], "the refusal left files in the pre-existing empty results directory (policy.json, mirror ...): %r" % left
        retry = ps.pilot("run", "--source", q.source.path, "--cutoff", q.source.rec["cutoff"], "--n", 1,
                         "--policy", q.policy_path, "--results", res, "--repo-id", ps.TEST_REPO_ID,
                         "--authorization", ps.AUTHORIZATION_TEXT, env=q.env)
        assert "RESULTS_DIR_NOT_EMPTY" not in retry.stdout + retry.stderr, \
            "the reworded retry was refused because the refusal left files behind. %s" % ps.tail(retry)
        assert retry.returncode == 0, "the retry into the same directory should succeed. %s" % ps.tail(retry)
    finally:
        q.close()


# ---------------------------------------------------------------- G2
def test_g2_summary_does_not_claim_a_baseline_failing_check_is_not_caused_by_the_pr(wd):
    """The reviewer's case: py_ast fails on the recorded baseline, and PR #302 also adds a syntax error. The whole-tree check
    cannot tell the two causes apart, so the summary may only say the cause is not separated."""
    env = ps.base_env(wd)
    rows = ps.canned_rows()
    for r in rows:
        r["baseline_check_exit_codes"] = {"py_ast": 1}
    bad = ps.row(302, "CHECKS-FAILED", applicable=["py_ast"], selected=["py_ast"], executed=[("py_ast", 1)], cites=["e302"])
    bad["baseline_check_exit_codes"] = {"py_ast": 1}   # and its own diff adds a syntax error
    rows.append(bad)
    cp, out = ps.run_aggregate(rows, wd, env)
    ps.expect_ok(cp, "aggregate")
    s = (out / "summary.md").read_text(encoding="utf-8")
    flat = re.sub(r"\s+", " ", s).lower()
    assert "py_ast" in flat and "baseline" in flat, "control: the summary must still report the baseline failure"
    assert not re.search(r"not caused by (the|this) pr", flat), \
        "the summary claims the failure is not caused by the PR: %r" % [l for l in s.splitlines() if "caused" in l]
    assert re.search(r"(may|might|could|cannot be ruled out|not separated|uncertain|unknown)[^.]*caus|caus[^.]*(not separated|uncertain|unknown)", flat), \
        "the baseline sentence states no uncertainty about the cause: %r" % [l for l in s.splitlines() if "baseline" in l.lower()]
