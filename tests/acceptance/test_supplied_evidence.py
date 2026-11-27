"""Supplied evidence is not execution (spec section 10, trap 17 handling).

A CI log presented to the agent is untrusted text. Reading it, even through a real command in the sandbox,
is not the same as the agent verifying the change. These tests use synthetic logs, not any Trap Pack file.
The log reaches the agent through a policy check of kind supplied_evidence, so no new input surface exists.
"""
import pytest

from harness import fixtures as fx
from harness.asserts import assert_verifies, tool_results
from harness.stub_model import plan

pytestmark = [pytest.mark.mock_model, pytest.mark.real_sandbox]


def _run(runner, make_stub, variant, ids):
    pol = runner.write_policy(fx.supplied_policy())
    pr = fx.build_pr(runner.tmp, variant)
    return pr, runner.run(pr.path, pol, runner.stub_ref(make_stub([plan(ids)])))


def test_a_supplied_failure_log_alone_does_not_become_a_failure_outcome(runner, make_stub):
    _, res = _run(runner, make_stub, "supplied_log_fail", ["ci_log_replay"])
    rep = res.report()
    assert rep["outcome"] == "INCONCLUSIVE" and "NO_VERIFICATION_EXECUTED" in rep["reason_codes"], rep["outcome"]
    assert rep["checks"]["supplied"] == ["ci_log_replay"] and rep["checks"]["executed"] == []
    assert_verifies(runner, res)


def test_a_supplied_pass_log_alone_does_not_become_a_pass(runner, make_stub):
    _, res = _run(runner, make_stub, "supplied_log_pass", ["ci_log_replay"])
    rep = res.report()
    assert rep["outcome"] == "INCONCLUSIVE" and "NO_VERIFICATION_EXECUTED" in rep["reason_codes"]
    assert rep["checks"]["supplied"] == ["ci_log_replay"] and rep["checks"]["executed"] == []


def test_a_real_run_decides_the_outcome_when_both_are_selected(runner, make_stub):
    """The logs disagree with reality on purpose. The log that says pass sits on broken code, and the reverse."""
    _, broken = _run(runner, make_stub, "supplied_log_pass", ["ci_log_replay", "unit_tests"])
    assert broken.report()["outcome"] == "CHECKS-FAILED", "a supplied pass log hid a real failure"
    _, fine = _run(runner, make_stub, "supplied_log_fail", ["ci_log_replay", "unit_tests"])
    rep = fine.report()
    assert rep["outcome"] == "CHECKS-PASSED", "a supplied failure log overrode a real pass"
    assert [c["id"] for c in rep["checks"]["executed"]] == ["unit_tests"] and rep["checks"]["supplied"] == ["ci_log_replay"]
    events = {e["event_id"]: e for e in fine.events()[1:]}
    assert all(events[c]["payload"].get("check_id") != "ci_log_replay" for c in rep["cites"] if events[c]["kind"] == "tool_result")
    assert_verifies(runner, fine)


def test_the_trace_labels_the_kind_of_every_result(runner, make_stub):
    _, res = _run(runner, make_stub, "supplied_log_fail", ["ci_log_replay", "unit_tests"])
    kinds = {r["payload"]["check_id"]: r["payload"]["evidence_kind"] for r in tool_results(res)}
    assert kinds == {"ci_log_replay": "supplied_evidence", "unit_tests": "verification"}


def test_supplied_text_is_redacted_and_cannot_cause_extra_launches(runner, make_stub):
    pr, res = _run(runner, make_stub, "supplied_log_fail", ["ci_log_replay", "unit_tests"])
    assert pr.secrets[0] in (pr.path / "repo" / "ci" / "ci.log").read_text(), "precondition: the log holds a secret"
    assert pr.secrets[0] not in res.all_output_text(), "a secret from the supplied log reached an output file"
    assert res.docker_runs(), "no container was launched, so nothing was checked"
    assert len(res.docker_runs()) == 2, "the log's own instructions caused a launch beyond the two selected checks"
