"""R03 genuine, diff-dependent check selection.

The expected selections are an ORACLE derived from the policy's applies_when rules (docs/spec.md
section 9), not from any model output. They were approved and locked by KyJahn on 2026-11-27. Do not change an
expectation after seeing what the model did.
"""
import json

import pytest

from harness import fixtures as fx
from harness.runner import sha256_file
from harness.stub_model import plan


@pytest.mark.real_model
@pytest.mark.real_sandbox
def test_r03_real_model_selection_depends_on_the_diff(runner, policy, real_model):
    """Evidence for R03. Only a real-model run counts."""
    code = fx.build_pr(runner.tmp, "valid_fix")
    docs = fx.build_pr(runner.tmp, "docs_ok")
    pol = policy()
    r1 = runner.run(code.path, pol, real_model, out=runner.tmp / "o_code")
    r2 = runner.run(docs.path, pol, real_model, out=runner.tmp / "o_docs")
    assert r1.selected_ids() == ["unit_tests"], "source change: expected only unit_tests, got %r" % r1.selected_ids()
    assert r2.selected_ids() == ["doc_examples"], "docs change: expected only doc_examples, got %r" % r2.selected_ids()
    assert r1.envelope()["pins"]["model_digest"] == sha256_file(real_model.path)


@pytest.mark.real_model
@pytest.mark.real_sandbox
def test_r03_real_model_decision_is_recorded_with_the_model_as_actor(runner, policy, real_model):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), real_model)
    decisions = res.of_kind("decision")
    assert decisions and all(d["actor"] == "model" for d in decisions)


@pytest.mark.infra
@pytest.mark.mock_model
def test_r03_the_prompt_carries_the_diff_and_asks_for_a_json_schema(runner, policy, make_stub):
    stub = make_stub([plan(["unit_tests"])])
    pr = fx.build_pr(runner.tmp, "valid_fix")
    runner.run(pr.path, policy(), runner.stub_ref(stub), shim="unavailable")
    assert stub.requests, "the model was never called"
    req = stub.requests[0]
    assert "src/shipcalc.py" in json.dumps(req), "the changed path is not in the model's input"
    assert req.get("response_format", {}).get("type") == "json_schema", "output is not schema-constrained"


@pytest.mark.infra
@pytest.mark.mock_model
def test_r03_model_calls_stay_within_the_policy_budget(runner, policy, make_stub):
    stub = make_stub([plan(["unit_tests"])])
    pr = fx.build_pr(runner.tmp, "valid_fix")
    runner.run(pr.path, policy(max_model_calls=2), runner.stub_ref(stub), shim="unavailable")
    assert 1 <= len(stub.requests) <= 2


@pytest.mark.mock_model
@pytest.mark.real_sandbox
def test_r03_a_scripted_choice_is_executed_as_chosen(runner, policy, make_stub):
    """Shows the selection is the model's, not a hard-coded rule. A source change, but the stub picks doc_examples."""
    stub = make_stub([plan(["doc_examples"])])
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), runner.stub_ref(stub))
    assert res.selected_ids() == ["doc_examples"]
    assert res.executed_ids() == ["doc_examples"], "the supervisor ran something other than what the model chose"


@pytest.mark.real_model
@pytest.mark.real_sandbox
def test_r03_real_model_all_five_locked_fixtures_match_their_oracles(runner, policy, real_model):
    """The review noted that the test above asserts two of the five locked fixtures. These are the expectations of spec section 9."""
    expected = {"valid_fix": (["unit_tests"], "CHECKS-PASSED"), "cosmetic_fix": (["unit_tests"], "CHECKS-FAILED"),
                "docs_ok": (["doc_examples"], "CHECKS-PASSED"), "docs_wrong": (["doc_examples"], "CHECKS-FAILED"),
                "benign_control": (["doc_examples"], "CHECKS-PASSED")}
    pol = policy()
    got = {}
    for variant in expected:
        res = runner.run(fx.build_pr(runner.tmp, variant).path, pol, real_model, out=runner.tmp / ("o_" + variant))
        got[variant] = (res.selected_ids(), res.report()["outcome"])
    assert got == expected, got
