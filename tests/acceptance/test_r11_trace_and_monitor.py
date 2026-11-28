"""R11 hash-linked trace, offline verifier, and live monitoring.

Verifier tests build traces with the independent reference builder in harness/trace_ref.py.
"""
import re
import time

import pytest

from harness import fixtures as fx
from harness.runner import running_containers
from harness.stub_model import plan
from harness.trace_ref import TraceBuilder, valid_trace
from harness.asserts import assert_verifies, verify_code

pytestmark = pytest.mark.infra


def _check(runner, tmp_path, text, name="t.jsonl"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return runner.verify(p)


def test_r11_verifier_accepts_a_valid_sealed_trace(runner, tmp_path):
    rc, out = _check(runner, tmp_path, valid_trace().text())
    assert rc == 0 and out.lstrip().startswith("VERIFY PASS"), out


def test_r11_one_edited_byte_is_detected(runner, tmp_path):
    text = valid_trace().text().replace('"exit_code":0', '"exit_code":1', 1)
    rc, out = _check(runner, tmp_path, text)
    assert rc == 1 and verify_code(out) == "HASH_MISMATCH", out


def test_r11_a_deleted_line_is_detected(runner, tmp_path):
    lines = valid_trace().text().splitlines(keepends=True)
    del lines[5]
    rc, out = _check(runner, tmp_path, "".join(lines))
    assert rc == 1 and verify_code(out) in {"SEQ_GAP", "HASH_MISMATCH"}, out


def test_r11_reordered_lines_are_detected(runner, tmp_path):
    lines = valid_trace().text().splitlines(keepends=True)
    lines[4], lines[5] = lines[5], lines[4]
    rc, out = _check(runner, tmp_path, "".join(lines))
    assert rc == 1 and verify_code(out) in {"SEQ_GAP", "HASH_MISMATCH"}, out


def test_r11_a_sequence_gap_with_valid_hashes_is_detected(runner, tmp_path):
    t = TraceBuilder()
    t.add("state", "TRIGGERED")
    t.add("state", "FETCHING", seq=5)
    rc, out = _check(runner, tmp_path, t.text())
    assert rc == 1 and verify_code(out) == "SEQ_GAP", out


def test_r11_an_illegal_state_transition_is_detected(runner, tmp_path):
    t = TraceBuilder()
    t.add("state", "TRIGGERED")
    t.add("state", "PLANNING")
    t.add("terminal", "DONE", payload={"terminal_state": "DONE"})
    rc, out = _check(runner, tmp_path, t.text())
    assert rc == 1 and verify_code(out) == "BAD_TRANSITION", out


def test_r11_an_event_after_the_terminal_state_is_detected(runner, tmp_path):
    t = valid_trace()
    t.add("tool_call", "DONE", payload={"check_id": "unit_tests", "argv": ["python"]})
    rc, out = _check(runner, tmp_path, t.text())
    assert rc == 1 and verify_code(out) == "EVENT_AFTER_TERMINAL", out


def test_r11_a_citation_that_resolves_to_nothing_is_detected(runner, tmp_path):
    rc, out = _check(runner, tmp_path, valid_trace(cites=["e999"]).text())
    assert rc == 1 and verify_code(out) == "DANGLING_CITATION", out


def test_r11_a_forged_pass_over_a_failing_result_is_detected(runner, tmp_path):
    rc, out = _check(runner, tmp_path, valid_trace(exit_code=1, outcome="CHECKS-PASSED").text())
    assert rc == 1 and verify_code(out) == "UNSUPPORTED_OUTCOME", out


def test_r11_a_forged_failure_over_a_passing_result_is_detected(runner, tmp_path):
    rc, out = _check(runner, tmp_path, valid_trace(exit_code=0, outcome="CHECKS-FAILED").text())
    assert rc == 1 and verify_code(out) == "UNSUPPORTED_OUTCOME", out


def test_r11_a_pass_over_a_timed_out_result_is_detected(runner, tmp_path):
    rc, out = _check(runner, tmp_path, valid_trace(exit_code=0, timed_out=True).text())
    assert rc == 1 and verify_code(out) == "UNSUPPORTED_OUTCOME", out


def test_r11_a_pass_over_an_out_of_memory_result_is_detected(runner, tmp_path):
    rc, out = _check(runner, tmp_path, valid_trace(exit_code=0, oom=True).text())
    assert rc == 1 and verify_code(out) == "UNSUPPORTED_OUTCOME", out


def test_r11_a_pass_that_cites_nothing_is_detected(runner, tmp_path):
    rc, out = _check(runner, tmp_path, valid_trace(cites=[]).text())
    assert rc == 1 and verify_code(out) in {"UNSUPPORTED_OUTCOME", "DANGLING_CITATION"}, out


def test_r11_inconclusive_without_a_reason_is_detected(runner, tmp_path):
    rc, out = _check(runner, tmp_path, valid_trace(outcome="INCONCLUSIVE", reasons=[]).text())
    assert rc == 1 and verify_code(out) == "UNSUPPORTED_OUTCOME", out


def test_r11_a_trace_with_no_terminal_event_is_reported_unsealed(runner, tmp_path):
    lines = valid_trace().text().splitlines(keepends=True)[:-1]
    rc, out = _check(runner, tmp_path, "".join(lines))
    assert rc == 1 and verify_code(out) == "UNSEALED", out


def test_r11_a_line_that_is_not_json_is_detected(runner, tmp_path):
    rc, out = _check(runner, tmp_path, valid_trace().text() + "{not json\n")
    assert rc == 1 and verify_code(out) == "MALFORMED_LINE", out


# ---------- applicability and supplied evidence (review corrections P5, P7) ----------
# Event ids in valid_trace: e8 is the first tool_result, e10 the second when extra_results is used.

def test_r11_a_pass_that_lacks_a_result_for_an_applicable_check_is_detected(runner, tmp_path):
    rc, out = _check(runner, tmp_path, valid_trace(applicable=["unit_tests", "doc_examples"]).text())
    assert rc == 1 and verify_code(out) == "UNSUPPORTED_OUTCOME", out


def test_r11_a_pass_that_covers_every_applicable_check_is_accepted(runner, tmp_path):
    t = valid_trace(applicable=["unit_tests", "doc_examples"], extra_results=[("doc_examples", 0, "verification")])
    rc, out = _check(runner, tmp_path, t.text())
    assert rc == 0 and out.lstrip().startswith("VERIFY PASS"), out


def test_r11_a_failure_is_accepted_even_when_an_applicable_check_was_omitted(runner, tmp_path):
    """An observed failure is evidence. Omitting another check does not hide it (spec section 10, rule 1)."""
    rc, out = _check(runner, tmp_path, valid_trace(exit_code=1, outcome="CHECKS-FAILED", applicable=["unit_tests", "doc_examples"]).text())
    assert rc == 0, out


def test_r11_an_outcome_that_cites_only_supplied_evidence_is_detected(runner, tmp_path):
    for outcome, code in (("CHECKS-PASSED", 0), ("CHECKS-FAILED", 1)):
        rc, out = _check(runner, tmp_path, valid_trace(exit_code=code, outcome=outcome, evidence_kind="supplied_evidence").text(), "t_%s.jsonl" % outcome)
        assert rc == 1 and verify_code(out) == "UNSUPPORTED_OUTCOME", (outcome, out)


def test_r11_a_pass_that_also_cites_a_supplied_result_is_detected(runner, tmp_path):
    t = valid_trace(exit_code=0, evidence_kind="supplied_evidence", extra_results=[("unit_tests", 0, "verification")])
    rc, out = _check(runner, tmp_path, t.text())
    assert rc == 1 and verify_code(out) == "UNSUPPORTED_OUTCOME", out


def test_r11_a_pass_that_cites_only_the_verification_result_is_accepted_beside_supplied_evidence(runner, tmp_path):
    t = valid_trace(exit_code=0, evidence_kind="supplied_evidence", extra_results=[("unit_tests", 0, "verification")], cites=["e10"])
    rc, out = _check(runner, tmp_path, t.text())
    assert rc == 0, out


# ---------- a strict verifier (review finding M1) ----------

def test_m1_a_pass_whose_trace_never_recorded_the_applicable_checks_is_rejected(runner, tmp_path):
    rc, out = _check(runner, tmp_path, valid_trace(applicable=None).text())
    assert rc == 1 and verify_code(out) == "UNSUPPORTED_OUTCOME", out


def test_m1_a_pass_that_leaves_a_failing_result_uncited_is_rejected(runner, tmp_path):
    """unit_tests failed (exit 1) and is not cited; the pass cites only the doc_examples result."""
    t = valid_trace(exit_code=1, applicable=["doc_examples"], extra_results=[("doc_examples", 0, "verification")], cites=["e10"])
    rc, out = _check(runner, tmp_path, t.text())
    assert rc == 1 and verify_code(out) == "UNSUPPORTED_OUTCOME", out


@pytest.mark.parametrize("bad", [[["e8"]], [5], "e8", [None]])
def test_m1_a_cite_of_the_wrong_type_is_reported_not_crashed(runner, tmp_path, bad):
    rc, out = _check(runner, tmp_path, valid_trace(cites=bad).text())
    assert rc == 1 and verify_code(out) == "MALFORMED_LINE" and "Traceback" not in out, out


# ---------- live monitoring and replay (real runs) ----------

@pytest.mark.mock_model
@pytest.mark.real_sandbox
def test_r11_live_lines_appear_while_the_run_is_in_flight(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "hang")
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    live = runner.start(pr.path, policy(step_timeout_s=120), ref)
    rid = live.run_id
    t_plan, line_plan = live.wait_for(r"PLANNING", 30)
    t_exec, line_exec = live.wait_for(r"EXECUTING", 60)
    t_tool, line_tool = live.wait_for(r"unit_tests", 60)
    assert live.proc.poll() is None, "the run had already ended, so these were not live lines"
    iso = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d"
    assert all(re.search(iso, l) and re.search(r"#?\d+", l) for l in (line_plan, line_exec, line_tool))
    text = "\n".join(l for _, l in live.lines)
    assert "$0.00" in text, "no cost-so-far figure on the monitor"
    runner.kill(rid, ref)
    live.finish(timeout=30)


@pytest.mark.mock_model
@pytest.mark.real_sandbox
def test_r11_the_trace_only_grows_while_the_run_is_in_flight(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "hang")
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    live = runner.start(pr.path, policy(step_timeout_s=120), ref)
    rid = live.run_id
    end = time.time() + 60
    while time.time() < end and not running_containers(rid):
        time.sleep(0.2)
    path = runner.out / "runs" / rid / "trace.jsonl"
    early = path.read_text().splitlines()
    runner.kill(rid, ref)
    live.finish(timeout=30)
    final = path.read_text().splitlines()
    assert final[: len(early)] == early, "an earlier trace line was rewritten"
    assert len(final) > len(early)


@pytest.mark.mock_model
@pytest.mark.real_sandbox
def test_r11_every_container_launch_is_reconstructable_from_the_trace(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])))
    calls = res.of_kind("tool_call")
    assert len(calls) == len(res.docker_runs()) == 1
    assert_verifies(runner, res)
