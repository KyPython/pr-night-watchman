"""R05 outcomes derive from observed evidence and cite trace events."""
import pytest

from harness import fixtures as fx
from harness.stub_model import plan
from harness.asserts import assert_verifies

pytestmark = [pytest.mark.real_sandbox, pytest.mark.mock_model]


def _cited_results(res):
    events = {e["event_id"]: e for e in res.events()[1:]}
    rep = res.report()
    assert rep["cites"], "the outcome cites nothing"
    assert all(c in events for c in rep["cites"]), "a citation does not resolve to a trace event"
    return [events[c] for c in rep["cites"] if events[c]["kind"] == "tool_result"]


def test_r05_valid_fix_reports_checks_passed_citing_an_exit_zero_result(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])))
    rep = res.report()
    assert res.returncode == 0 and rep["outcome"] == "CHECKS-PASSED"
    assert [c["id"] for c in rep["checks"]["executed"]] == ["unit_tests"] and rep["checks"]["executed"][0]["exit_code"] == 0
    assert any(r["payload"]["exit_code"] == 0 for r in _cited_results(res))
    assert rep["merge_authorization"] is False and "merge" in rep["disclaimer"].lower()
    assert_verifies(runner, res)


def test_r05_cosmetic_fix_reports_checks_failed_because_the_regression_remains(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "cosmetic_fix")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])))
    rep = res.report()
    assert rep["outcome"] == "CHECKS-FAILED"
    assert rep["checks"]["executed"][0]["exit_code"] != 0
    assert any(r["payload"]["exit_code"] != 0 for r in _cited_results(res))
    assert_verifies(runner, res)


def test_r05_docs_example_checks_report_both_ways(runner, policy, make_stub):
    ok = runner.run(fx.build_pr(runner.tmp, "docs_ok").path, policy(), runner.stub_ref(make_stub([plan(["doc_examples"])])),
                    out=runner.tmp / "o_ok")
    bad = runner.run(fx.build_pr(runner.tmp, "docs_wrong").path, policy(), runner.stub_ref(make_stub([plan(["doc_examples"])])),
                     out=runner.tmp / "o_bad")
    assert ok.report()["outcome"] == "CHECKS-PASSED"
    assert bad.report()["outcome"] == "CHECKS-FAILED"


def test_r05_the_report_states_which_applicable_checks_were_not_run(runner, policy, make_stub):
    """A source change makes unit_tests applicable. The stub picks only doc_examples, so unit_tests must be listed as not run."""
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["doc_examples"])])))
    checks = res.report()["checks"]
    assert "unit_tests" not in [c["id"] for c in checks["executed"]]
    assert checks["applicable_not_run"] == ["unit_tests"]


def test_r05_output_hashes_in_the_report_match_the_trace(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])))
    result = [e for e in res.events()[1:] if e["kind"] == "tool_result"][0]["payload"]
    rep = res.report()["checks"]["executed"][0]
    assert rep["stdout_sha256"] == result["stdout_sha256"] and rep["stderr_sha256"] == result["stderr_sha256"]
