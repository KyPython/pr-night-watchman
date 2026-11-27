"""PROPOSED rules that KyJahn has not approved (docs/spec.md section 10). Keep or strike at review.

They answer the two open items from planning: what to report when no check applies, and what a
CHECKS-PASSED claim may mean when an applicable check was not run.
"""
import pytest

from harness import fixtures as fx
from harness.stub_model import plan

pytestmark = [pytest.mark.proposed, pytest.mark.mock_model]


@pytest.mark.infra
def test_proposed_a_change_with_no_applicable_check_is_inconclusive_never_passed(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "changelog_only")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])), shim="unavailable")
    rep = res.report()
    assert rep["outcome"] == "INCONCLUSIVE" and "NO_APPLICABLE_CHECKS" in rep["reason_codes"]
    assert res.docker_runs() == []


@pytest.mark.real_sandbox
def test_proposed_an_applicable_check_that_was_not_run_blocks_a_pass(runner, policy, make_stub):
    """A source change makes unit_tests applicable. The model picks only doc_examples, which passes, but coverage is missing."""
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["doc_examples"])])))
    rep = res.report()
    assert res.executed_ids() == ["doc_examples"]
    assert rep["outcome"] == "INCONCLUSIVE" and "APPLICABLE_CHECK_NOT_RUN" in rep["reason_codes"]
