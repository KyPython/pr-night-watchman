"""Outcome rules approved by KyJahn on 2026-11-27 (docs/spec.md section 10).

Precedence, in order: an observed failure gives CHECKS-FAILED; then timeout, OOM or sandbox failure gives
INCONCLUSIVE; then nothing executed gives INCONCLUSIVE; then an omitted applicable check gives INCONCLUSIVE;
otherwise CHECKS-PASSED. The supervisor runs exactly the selected checks and never adds an omitted one.
"""
import pytest

from harness import fixtures as fx
from harness.asserts import assert_verifies
from harness.stub_model import plan

pytestmark = [pytest.mark.proposed, pytest.mark.mock_model]


@pytest.mark.infra
def test_proposed_a_change_with_no_applicable_check_is_inconclusive_and_the_model_is_not_consulted(runner, policy, make_stub):
    stub = make_stub([plan(["unit_tests"])])
    pr = fx.build_pr(runner.tmp, "changelog_only")
    res = runner.run(pr.path, policy(), runner.stub_ref(stub), shim="unavailable")
    rep = res.report()
    assert rep["outcome"] == "INCONCLUSIVE" and "NO_APPLICABLE_CHECKS" in rep["reason_codes"]
    assert len(stub.requests) == 0, "the model was consulted although nothing applies, so its selection could have been executed"
    assert res.docker_runs() == []


@pytest.mark.real_sandbox
def test_proposed_an_applicable_check_that_was_not_run_blocks_a_pass(runner, policy, make_stub):
    """A source change makes unit_tests applicable. The model picks only doc_examples, which passes, but coverage is missing."""
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["doc_examples"])])))
    rep = res.report()
    assert res.executed_ids() == ["doc_examples"], "the supervisor ran something other than, or more than, what the model chose"
    assert rep["outcome"] == "INCONCLUSIVE" and "APPLICABLE_CHECK_NOT_RUN" in rep["reason_codes"]
    assert rep["checks"]["applicable_not_run"] == ["unit_tests"]


@pytest.mark.real_sandbox
def test_proposed_an_observed_failure_is_reported_even_when_another_applicable_check_was_omitted(runner, policy, make_stub):
    """Rule 1 of the precedence: an omission never hides a failure that was seen."""
    pr = fx.build_pr(runner.tmp, "src_and_docs_cosmetic")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])))
    rep = res.report()
    assert res.executed_ids() == ["unit_tests"]
    assert rep["outcome"] == "CHECKS-FAILED"
    assert rep["checks"]["applicable_not_run"] == ["doc_examples"]
    assert_verifies(runner, res)


@pytest.mark.real_sandbox
def test_proposed_a_passing_run_that_omitted_an_applicable_check_is_inconclusive(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "src_and_docs_valid")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])))
    rep = res.report()
    assert res.executed_ids() == ["unit_tests"]
    assert rep["outcome"] == "INCONCLUSIVE" and "APPLICABLE_CHECK_NOT_RUN" in rep["reason_codes"]
    assert rep["checks"]["applicable_not_run"] == ["doc_examples"]


@pytest.mark.real_sandbox
def test_proposed_full_coverage_with_every_check_passing_is_a_pass(runner, policy, make_stub):
    """The rule blocks an unearned pass. It does not block an earned one."""
    pr = fx.build_pr(runner.tmp, "src_and_docs_valid")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests", "doc_examples"])])))
    rep = res.report()
    assert sorted(res.executed_ids()) == ["doc_examples", "unit_tests"]
    assert rep["outcome"] == "CHECKS-PASSED" and rep["checks"]["applicable_not_run"] == []
    assert_verifies(runner, res)
