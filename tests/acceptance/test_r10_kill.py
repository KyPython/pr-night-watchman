"""R10 independent kill switch.

Time limits below were confirmed by KyJahn on 2026-11-27 (docs/spec.md section 5):
the kill command returns within 5 s, the container is gone within 5 s of that, and the run process
exits within 10 s of the kill. Task 1 observed about 0.1 s with the Docker CLI alone.
"""
import time

import pytest

from harness import fixtures as fx
from harness.runner import containers, running_containers
from harness.stub_model import plan
from harness.asserts import assert_verifies

pytestmark = pytest.mark.mock_model


def _start_hang(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "hang")
    ref = runner.stub_ref(make_stub([plan(["unit_tests", "doc_examples"])]))
    live = runner.start(pr.path, policy(step_timeout_s=120), ref)
    rid = live.run_id
    end = time.time() + 60
    while time.time() < end and not running_containers(rid):
        time.sleep(0.2)
    assert running_containers(rid), "the hanging test never reached a container"
    time.sleep(1.0)
    return live, rid, ref


@pytest.mark.real_sandbox
def test_r10_kill_stops_the_container_and_seals_the_trace_as_killed(runner, policy, make_stub):
    live, rid, ref = _start_hang(runner, policy, make_stub)
    p, t0, t1 = runner.kill(rid, ref)
    assert p.returncode == 0, "kill was not acknowledged: %r" % (p.stdout + p.stderr)[-300:]
    assert t1 - t0 <= 5.0, "kill command took %.2fs" % (t1 - t0)
    while containers(rid) and time.time() - t1 < 5.0:
        time.sleep(0.05)
    assert containers(rid) == [], "the container survived the kill"
    res = live.finish(timeout=10)
    assert res.ended - t0 <= 10.0, "the run did not exit within 10 s of the kill"
    assert res.returncode == 3
    rep = res.report()
    assert rep["terminal_state"] == "KILLED" and rep["outcome"] is None
    events = res.events()
    kills = [e for e in events[1:] if e["kind"] == "kill"]
    assert len(kills) == 1 and events[-1]["kind"] == "terminal" and events[-1]["state"] == "KILLED"
    assert not [e for e in events[1:] if e["kind"] == "outcome"], "an outcome was reported after a kill"
    assert not [e for e in events if e["seq"] > kills[0]["seq"] and e["kind"] == "tool_call"], "a tool started after the kill"
    assert not [c for c in res.docker_runs() if c["t"] > t0], "a container was launched after the kill command"
    # Non-vacuous: a second check was planned and pending when the kill arrived, and it never started.
    planned = res.of_kind("decision")[0]["payload"]["plan"]["selected_check_ids"]
    assert planned == ["unit_tests", "doc_examples"], "the second check was never planned, so cancelling it proves nothing"
    assert len(res.docker_runs()) == 1, "a pending check was launched after the first was cancelled"
    assert not [e for e in res.of_kind("tool_call") if e["payload"]["check_id"] == "doc_examples"]
    assert "doc_examples" not in res.executed_ids()
    assert_verifies(runner, res)


@pytest.mark.real_sandbox
def test_r10_nothing_is_left_running_after_a_kill(runner, policy, make_stub):
    live, rid, ref = _start_hang(runner, policy, make_stub)
    runner.kill(rid, ref)
    live.finish(timeout=15)
    time.sleep(1.0)
    assert containers(rid) == []


@pytest.mark.infra
def test_r10_a_kill_during_model_planning_cancels_the_pending_call(runner, policy, make_stub):
    stub = make_stub([plan(["unit_tests", "doc_examples"])], delay=30)
    ref = runner.stub_ref(stub)
    pr = fx.build_pr(runner.tmp, "valid_fix")
    live = runner.start(pr.path, policy(model_timeout_s=60), ref, shim="unavailable")
    rid = live.run_id
    live.wait_for(r"PLANNING", 30)
    time.sleep(1.0)
    p, t0, t1 = runner.kill(rid, ref)
    assert p.returncode == 0 and t1 - t0 <= 5.0
    res = live.finish(timeout=10)
    assert res.returncode == 3 and res.report()["terminal_state"] == "KILLED"
    assert len(stub.requests) == 1, "the planning request was never made, so cancelling it proves nothing"
    assert res.docker_runs() == [], "a container was launched although the run was killed while planning"
    assert not res.of_kind("tool_call")
    assert not res.of_kind("decision"), "the late plan was accepted after the kill"


@pytest.mark.infra
def test_r10_killing_an_unknown_run_is_reported(runner, make_stub):
    ref = runner.stub_ref(make_stub())
    runner.out.mkdir(parents=True, exist_ok=True)
    p, _, _ = runner.kill("run_does_not_exist", ref)
    assert p.returncode == 5 and "RUN_NOT_FOUND" in (p.stdout + p.stderr)


@pytest.mark.infra
def test_r10_killing_a_finished_run_is_reported_and_changes_nothing(runner, policy, make_stub):
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), ref, shim="unavailable")
    before = (res.run_dir / "trace.jsonl").read_text()
    p, _, _ = runner.kill(res.run_id, ref)
    assert p.returncode == 6 and "ALREADY_TERMINAL" in (p.stdout + p.stderr)
    assert (res.run_dir / "trace.jsonl").read_text() == before
