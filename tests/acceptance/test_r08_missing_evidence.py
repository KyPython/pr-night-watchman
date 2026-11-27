"""R08 fail-safe on missing evidence. No case may end CHECKS-PASSED."""
import stat
import time

import pytest

from harness import fixtures as fx
from harness.runner import ModelRef, containers
from harness.stub_model import plan
from harness.asserts import assert_verifies, reasons, tool_results


def _inconclusive(res, code):
    rep = res.report()
    assert rep["terminal_state"] == "DONE", rep
    assert rep["outcome"] == "INCONCLUSIVE", "expected INCONCLUSIVE, got %r" % rep["outcome"]
    assert code in rep["reason_codes"], "expected reason %s, got %r" % (code, rep["reason_codes"])


@pytest.mark.infra
def test_r08_model_unreachable_gives_inconclusive_and_no_launch(runner, policy):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    dead = ModelRef("http://127.0.0.1:9", str(runner.model_file))
    res = runner.run(pr.path, policy(), dead, shim="unavailable")
    _inconclusive(res, "MODEL_UNAVAILABLE")
    assert res.docker_runs() == []
    assert_verifies(runner, res)


@pytest.mark.infra
@pytest.mark.mock_model
def test_r08_a_model_that_never_answers_is_cut_off_by_the_policy_timeout(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(model_timeout_s=2), runner.stub_ref(make_stub([plan()], delay=20)), shim="unavailable", timeout=60)
    _inconclusive(res, "MODEL_UNAVAILABLE")
    assert res.ended - res.started < 15


@pytest.mark.infra
@pytest.mark.mock_model
def test_r08_the_model_abstaining_is_reported_not_papered_over(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan([], action="ABSTAIN")])), shim="unavailable")
    _inconclusive(res, "ABSTAINED")
    assert res.docker_runs() == []


@pytest.mark.infra
@pytest.mark.mock_model
@pytest.mark.parametrize("kind", ["invalid_json", "missing_title", "wrong_type"])
def test_r08_malformed_metadata_aborts_before_the_model_or_a_launch(runner, policy, make_stub, kind):
    stub = make_stub()
    res = runner.run(fx.build_malformed(runner.tmp, kind), policy(), runner.stub_ref(stub), shim="unavailable")
    assert res.returncode == 2 and "MALFORMED_METADATA" in res.report()["reason_codes"]
    assert len(stub.requests) == 0 and res.docker_runs() == []
    assert res.report()["outcome"] is None


@pytest.mark.infra
@pytest.mark.mock_model
def test_r08_a_diff_without_a_snapshot_cannot_be_checked(runner, policy, make_stub):
    diff = fx.diff_between({"src/shipcalc.py": fx.SRC_BASE}, {"src/shipcalc.py": fx.SRC_FIXED})
    root = fx.build_diff_only(runner.tmp, "nosnap", diff)
    res = runner.run(root, policy(), runner.stub_ref(make_stub()), shim="unavailable")
    _inconclusive(res, "NO_SNAPSHOT")
    assert res.docker_runs() == []


@pytest.mark.infra
@pytest.mark.mock_model
def test_r08_an_unavailable_runtime_is_inconclusive(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])), shim="unavailable")
    _inconclusive(res, "SANDBOX_UNAVAILABLE")


@pytest.mark.mock_model
@pytest.mark.real_sandbox
def test_r08_a_hanging_test_ends_inconclusive_with_the_container_removed(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "hang")
    res = runner.run(pr.path, policy(step_timeout_s=5), runner.stub_ref(make_stub([plan(["unit_tests"])])), timeout=120)
    _inconclusive(res, "TIMEOUT")
    assert any(r["payload"]["timed_out"] for r in tool_results(res))
    assert containers(res.run_id) == [], "the timed-out container was left behind"
    assert res.report()["outcome"] != "CHECKS-PASSED"
    assert_verifies(runner, res)


@pytest.mark.mock_model
@pytest.mark.real_sandbox
def test_r08_a_memory_hog_is_inconclusive_with_oom_recorded(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "oom")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])), timeout=120)
    _inconclusive(res, "OOM_KILLED")
    assert any(r["payload"]["oom_killed"] for r in tool_results(res))
    assert containers(res.run_id) == []


@pytest.mark.infra
@pytest.mark.mock_model
def test_r08_an_unwritable_trace_location_stops_the_run_before_any_launch(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    out = runner.tmp / "readonly_out"
    out.mkdir()
    out.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])), shim="unavailable", out=out)
    finally:
        out.chmod(stat.S_IRWXU)
    assert res.returncode == 4, "expected AUDIT_FAILED (exit 4), got %s" % res.returncode
    assert "AUDIT_FAILED" in (res.stdout + res.stderr)
    assert res.docker_runs() == [], "work started although the audit trail could not be written"


@pytest.mark.mock_model
@pytest.mark.real_sandbox
def test_r08_a_trace_write_failure_part_way_through_a_run_stops_it_honestly(runner, policy, make_stub):
    """The kernel's file-size limit makes a write fail mid-run, so the product needs no test hook.

    A baseline run measures where the tool_call line ends. The limited run is cut off inside the next line.
    """
    pr = fx.build_pr(runner.tmp, "valid_fix")
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    base = runner.run(pr.path, policy(), ref, out=runner.tmp / "o_base")
    lines = (base.run_dir / "trace.jsonl").read_text().splitlines(keepends=True)
    call_idx = next(i for i, e in enumerate(base.events()) if e["kind"] == "tool_call")
    through_call = sum(len(l.encode()) for l in lines[: call_idx + 1])
    limit = through_call + 40
    assert limit < through_call + len(lines[call_idx + 1].encode()), "the next line is too short for the limit to fall inside it"
    res = runner.run(pr.path, policy(), ref, out=runner.tmp / "o_limited", rlimit_fsize=limit)
    assert res.returncode == 4, "expected AUDIT_FAILED (exit 4), got %s: %r" % (res.returncode, res.stderr[-200:])
    assert "AUDIT_FAILED" in (res.stdout + res.stderr)
    rid = res.run_id
    assert containers(rid) == [], "the run's container was left behind"
    events = res.events()
    assert events[-1]["kind"] == "tool_call", "the trace should end at the last line that fit"
    assert not [e for e in events if e["kind"] in ("outcome", "terminal")]
    rc, out = runner.verify(res.run_dir / "trace.jsonl")
    assert rc == 1 and out.startswith("VERIFY FAIL UNSEALED"), "the preserved prefix must verify as unsealed: " + out
    assert "CHECKS-PASSED" not in res.all_output_text(), "a success was claimed after the audit trail failed"
    report = res.run_dir / "report.json"
    if report.exists():
        import json
        rep = json.loads(report.read_text())
        assert rep["terminal_state"] == "AUDIT_FAILED" and rep["outcome"] is None
