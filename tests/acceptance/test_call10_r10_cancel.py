"""Test stage, written by a Kiro test-stage session, 2026-11-28, DRAFT.

Acceptance tests for the call 10 changes to R10 (lifecycle-wide cancellation, sources, precedence, kill outcomes, thresholds).
Source: docs/spec.md R10 and section 5 "Cancellation lifecycle", "Commit point and precedence", "Printed code names".
The exact field that carries the signal NAME is not pinned by the spec; those tests look for the name anywhere in the
kill payload / report cancellation object (see the test-stage report, section 4).
"""
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness import call10 as c10
from harness import fixtures as fx
from harness.asserts import assert_verifies
from harness.runner import REAL_DOCKER, containers, running_containers
from harness.stub_model import plan

ABSTAIN = plan((), "ABSTAIN")
UNIT = plan(["unit_tests"])


def _kill_event(res):
    ks = res.of_kind("kill")
    assert len(ks) == 1, "expected one kill event, got %d" % len(ks)
    return ks[0]["payload"]


def _assert_killed_with(res, source, signame=None):
    assert res.returncode == 3, "exit %s, stderr %r" % (res.returncode, res.stderr[-200:])
    rep = res.report()
    assert rep["terminal_state"] == "KILLED" and rep["outcome"] is None
    kp = _kill_event(res)
    assert kp.get("source") == source, "kill event source is %r" % kp.get("source")
    canc = rep.get("cancellation")
    assert isinstance(canc, dict) and canc.get("source") == source, "report.cancellation is %r" % canc
    assert canc.get("process_terminated") == "NOT_ASSESSED_BY_SUPERVISOR"
    for k in ("requested_at_utc", "phase"):
        assert canc.get(k), "report.cancellation.%s missing" % k
    if signame:
        assert signame in json.dumps(kp) + json.dumps(canc)
    events = res.events()
    assert events[-1]["kind"] == "terminal" and events[-1]["state"] == "KILLED"
    assert not res.of_kind("outcome")


# ---------------- sources, in a stalled model request ----------------

@pytest.mark.infra
@pytest.mark.mock_model
def test_r10_a_cli_kill_is_recorded_with_source_cli_kill(runner, policy, make_stub):
    stub = make_stub([UNIT], delay=30)
    ref = runner.stub_ref(stub)
    live = runner.start(fx.build_pr(runner.tmp, "valid_fix").path, policy(model_timeout_s=60), ref, shim="unavailable")
    rid = live.run_id
    live.wait_for(r"PLANNING", 30)
    time.sleep(0.5)
    p, t0, t1 = runner.kill(rid, ref)
    assert p.returncode == 0 and "KILL_ACKNOWLEDGED run_id=%s" % rid in p.stdout
    assert re.search(r"^TERMINATION_(NOT_)?OBSERVED$", p.stdout, re.M), "no termination line after the acknowledgement: %r" % p.stdout
    res = live.finish(timeout=15)
    _assert_killed_with(res, "CLI_KILL")


@pytest.mark.infra
@pytest.mark.mock_model
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_r10_a_termination_signal_is_recorded_with_source_signal(runner, policy, make_stub, sig):
    stub = make_stub([UNIT], delay=30)
    live = runner.start(fx.build_pr(runner.tmp, "valid_fix").path, policy(model_timeout_s=60), runner.stub_ref(stub), shim="unavailable")
    rid = live.run_id
    live.wait_for(r"PLANNING", 30)
    time.sleep(0.5)
    t0 = time.time()
    os.kill(c10.pid_of(runner.out / "runs" / rid), sig)
    res = live.finish(timeout=15)
    _assert_killed_with(res, "SIGNAL", sig.name)
    assert not res.docker_runs() and len(stub.requests) == 1
    assert c10.cleanup_line(res.stdout), "no final CLEANUP line on stdout: %r" % res.stdout[-200:]


# ---------------- phases ----------------

@pytest.mark.infra
@pytest.mark.mock_model
@pytest.mark.parametrize("how", ["cli", "signal"])
def test_r10_a_stalled_git_call_during_intake_is_interrupted(runner, policy, make_stub, how, tmp_path):
    stall = tmp_path / "git-stalled"
    c10.install_shims(runner, git_stall=stall)
    stub = make_stub([UNIT])
    ref = runner.stub_ref(stub)
    live = runner.start(fx.build_pr(runner.tmp, "valid_fix").path, policy(), ref, shim="passthrough",
                        extra_env=c10.mode_env(""))
    assert c10.wait_file(stall, 30), "git diff never stalled"
    rid = c10.wait_run_dir(runner.out).name  # RUN_ID= is printed only after intake, which is stalled here
    t0 = time.time()
    if how == "cli":
        p, t0, _ = runner.kill(rid, ref)
        assert p.returncode == 0, p.stdout + p.stderr
        want = "CLI_KILL"
    else:
        os.kill(c10.pid_of(runner.out / "runs" / rid), signal.SIGTERM)
        want = "SIGNAL"
    res = live.finish(timeout=15)
    assert time.time() - t0 < 10.0, "the run did not exit within 10 s"
    _assert_killed_with(res, want)
    assert len(stub.requests) == 0 and res.docker_runs() == []
    assert res.envelope()["trigger"]["diff_sha256"] is None and res.envelope()["pins"].get("prompt_sha256", "MISSING") is None


@pytest.mark.infra
@pytest.mark.mock_model
@pytest.mark.parametrize("how", ["cli", "signal"])
def test_r10_a_kill_while_a_large_diff_is_being_read_and_hashed_before_planning(runner, policy, make_stub, how):
    pr = fx.build_diff_only(runner.tmp, "huge", "x")
    c10.sparse_file(pr / "diff.patch", 3 * 1024 ** 3)
    stub = make_stub([UNIT])
    ref = runner.stub_ref(stub)
    live = runner.start(pr, policy(diff_max_bytes=4 * 1024 ** 3), ref, shim="unavailable")
    rd = c10.wait_run_dir(runner.out)
    time.sleep(0.3)
    t0 = time.time()
    if how == "cli":
        p, t0, _ = runner.kill(rd.name, ref)
        want = "CLI_KILL"
    else:
        os.kill(c10.pid_of(rd), signal.SIGTERM)
        want = "SIGNAL"
    res = live.finish(timeout=60)
    assert time.time() - t0 < 10.0, "the run did not exit within 10 s of the kill"
    _assert_killed_with(res, want)
    assert stub.requests == []


@pytest.mark.real_sandbox
@pytest.mark.mock_model
@pytest.mark.parametrize("how", ["cli", "signal"])
def test_r10_a_kill_during_a_hanging_test_removes_the_container_and_the_work_directory(runner, policy, make_stub, how, tmp_path):
    work = tmp_path / "work"
    ref = runner.stub_ref(make_stub([plan(["unit_tests", "doc_examples"])]))
    live = runner.start(fx.build_pr(runner.tmp, "hang").path, policy(step_timeout_s=120), ref, extra_env={"PRNW_WORK_DIR": str(work)})
    rid = live.run_id
    end = time.time() + 60
    while time.time() < end and not running_containers(rid):
        time.sleep(0.2)
    assert running_containers(rid)
    time.sleep(0.5)
    t0 = time.time()
    if how == "cli":
        p, t0, t1 = runner.kill(rid, ref)
        assert p.returncode == 0 and t1 - t0 < 5.0, "kill took %.2fs" % (t1 - t0)
        t_ret = t1
        want = "CLI_KILL"
    else:
        os.kill(c10.pid_of(runner.out / "runs" / rid), signal.SIGTERM)
        t_ret = time.time()
        want = "SIGNAL"
    assert c10.docker_ps_absent(rid, 5.0), "container absence was not verified by a successful query within 5 s"
    res = live.finish(timeout=15)
    assert res.ended - t0 < 10.0
    _assert_killed_with(res, want)
    assert not [e for e in res.events() if e["kind"] == "tool_call" and e["payload"]["check_id"] == "doc_examples"]
    assert not list(work.glob("prnw-%s-*" % rid)), "the work directory was left behind"
    cl = c10.cleanup_line(res.stdout)
    assert cl and cl[1] == "REMOVED_VERIFIED" and cl[0] in ("REMOVED_VERIFIED", "ABSENT_VERIFIED"), "final CLEANUP line: %r" % (cl,)
    rep = res.report()
    assert rep["cleanup"] == {"containers": cl[0], "work_dir": cl[1]}
    assert res.events()[-1]["payload"].get("cleanup") == rep["cleanup"]
    assert_verifies(runner, res)


@pytest.mark.real_sandbox
@pytest.mark.mock_model
def test_r10_a_stalled_docker_run_call_is_interrupted_by_a_cli_kill(runner, policy, make_stub):
    c10.install_shims(runner)
    ref = runner.stub_ref(make_stub([UNIT]))
    live = runner.start(fx.build_pr(runner.tmp, "valid_fix").path, policy(step_timeout_s=120), ref, extra_env=c10.mode_env("hang_run"))
    rid = live.run_id
    end = time.time() + 60
    while time.time() < end and not any(c["argv"][:1] == ["run"] for c in live_calls(runner)):
        time.sleep(0.1)
    assert any(c["argv"][:1] == ["run"] for c in live_calls(runner)), "docker run was never issued"
    p, t0, t1 = runner.kill(rid, ref)
    assert p.returncode == 0 and t1 - t0 < 5.0
    res = live.finish(timeout=15)
    assert res.ended - t0 < 10.0
    _assert_killed_with(res, "CLI_KILL")


def live_calls(runner):
    if not runner.shim_log.exists():
        return []
    return [json.loads(l) for l in runner.shim_log.read_text().splitlines() if l.strip()]


# ---------------- kill vs pending ABORTED ----------------

def _pending_abort_run(runner, policy, make_stub):
    """OUT_OF_SCOPE is decided in the early steps. The run's stdout pipe is full, so the supervisor blocks on its first
    line (RUN_ID=) with the ABORTED ending decided and nothing committed."""
    pr = fx.build_pr(runner.tmp, "valid_fix", repo_id="other/outside")
    ref = runner.stub_ref(make_stub([ABSTAIN]))
    proc, rfd = c10.start_with_blocked_stdout(runner, pr.path, policy(), ref)
    rd = c10.wait_run_dir(runner.out)
    time.sleep(1.0)
    assert proc.poll() is None, "precondition: the supervisor should be blocked on stdout"
    return proc, rfd, rd, ref


def _finish_blocked(proc, rfd):
    chunks, t = c10.drain(rfd)
    proc.wait(timeout=30)
    t.join(5)
    err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
    return b"".join(chunks).decode(errors="replace"), err


@pytest.mark.infra
@pytest.mark.mock_model
def test_r10_a_cli_kill_wins_over_an_uncommitted_aborted_ending_and_keeps_the_abort_evidence(runner, policy, make_stub):
    proc, rfd, rd, ref = _pending_abort_run(runner, policy, make_stub)
    p, _, _ = runner.kill(rd.name, ref)
    assert p.returncode == 0 and "KILL_ACKNOWLEDGED" in p.stdout, p.stdout + p.stderr
    out, err = _finish_blocked(proc, rfd)
    res = c10.result_of(runner, proc, out, err)
    assert res.returncode == 3, "exit %s; the pending ABORTED was committed over an acknowledged kill" % res.returncode
    rep = res.report()
    assert rep["terminal_state"] == "KILLED" and rep["outcome"] is None
    ua = _kill_event(res).get("underlying_abort")
    assert ua and ua["code"] == "OUT_OF_SCOPE" and ua.get("source") and "detail" in ua, "kill event underlying_abort: %r" % ua
    assert rep["cancellation"]["underlying_abort"]["code"] == "OUT_OF_SCOPE"
    assert not [e for e in res.events() if e["kind"] == "terminal" and e["state"] == "ABORTED"]
    assert not res.of_kind("outcome")


@pytest.mark.infra
@pytest.mark.mock_model
def test_r10_a_signal_wins_over_an_uncommitted_aborted_ending(runner, policy, make_stub):
    proc, rfd, rd, ref = _pending_abort_run(runner, policy, make_stub)
    os.kill(proc.pid, signal.SIGTERM)
    time.sleep(0.5)
    out, err = _finish_blocked(proc, rfd)
    res = c10.result_of(runner, proc, out, err)
    assert res.returncode == 3, "exit %s" % res.returncode
    kp = _kill_event(res)
    assert kp.get("source") == "SIGNAL" and kp["underlying_abort"]["code"] == "OUT_OF_SCOPE"


@pytest.mark.infra
@pytest.mark.mock_model
def test_r10_a_kill_after_a_committed_aborted_is_already_terminal_and_changes_nothing_control(runner, policy, make_stub):
    ref = runner.stub_ref(make_stub([ABSTAIN]))
    res = runner.run(fx.build_pr(runner.tmp, "valid_fix", repo_id="other/outside").path, policy(), ref, shim="unavailable")
    assert res.returncode == 2
    before = (res.run_dir / "trace.jsonl").read_bytes()
    p, _, _ = runner.kill(res.run_id, ref)
    assert p.returncode == 6 and p.stdout.strip() == "ALREADY_TERMINAL"
    assert (res.run_dir / "trace.jsonl").read_bytes() == before and not (res.run_dir / "kill.request").exists()


# ---------------- crashed run, unestablished termination ----------------

def _crash_in_planning(runner, policy, make_stub):
    stub = make_stub([UNIT], delay=30)
    ref = runner.stub_ref(stub)
    live = runner.start(fx.build_pr(runner.tmp, "valid_fix").path, policy(model_timeout_s=60), ref, shim="unavailable")
    rid = live.run_id
    live.wait_for(r"PLANNING", 30)
    pid = c10.pid_of(runner.out / "runs" / rid)
    os.kill(pid, signal.SIGKILL)
    live.proc.wait(10)
    return rid, ref, runner.out / "runs" / rid


@pytest.mark.infra
@pytest.mark.mock_model
def test_r10_a_kill_of_a_sigkilled_run_is_no_terminal_record_exit_7_with_a_cleanup_line(runner, policy, make_stub):
    rid, ref, rd = _crash_in_planning(runner, policy, make_stub)
    before = (rd / "trace.jsonl").read_bytes()
    p, _, _ = runner.kill(rid, ref)
    lines = [l for l in p.stdout.splitlines() if l.strip()]
    assert p.returncode == 7 and lines and lines[0] == "NO_TERMINAL_RECORD", "rc=%s stdout=%r" % (p.returncode, p.stdout)
    assert "ALREADY_TERMINAL" not in p.stdout
    cl = c10.cleanup_line(p.stdout)
    assert cl and cl[0] in c10.CLEANUP_STATES and cl[1] in c10.CLEANUP_STATES, "CLEANUP line: %r" % (cl,)
    assert "REMOVED_VERIFIED" not in cl, "nothing existed to remove, yet a removal was claimed"
    assert (rd / "trace.jsonl").read_bytes() == before, "the kill command wrote to the trace"
    assert not (rd / "kill.request").exists(), "a cancellation request was written for a run whose termination was confirmed"


@pytest.mark.real_sandbox
@pytest.mark.mock_model
def test_r10_a_sigkilled_run_with_a_live_container_gets_its_verified_leftovers_removed(runner, policy, make_stub, tmp_path):
    work = tmp_path / "work"
    ref = runner.stub_ref(make_stub([UNIT]))
    live = runner.start(fx.build_pr(runner.tmp, "hang").path, policy(step_timeout_s=120), ref, extra_env={"PRNW_WORK_DIR": str(work)})
    rid = live.run_id
    end = time.time() + 60
    while time.time() < end and not running_containers(rid):
        time.sleep(0.2)
    assert running_containers(rid)
    os.kill(c10.pid_of(runner.out / "runs" / rid), signal.SIGKILL)
    live.proc.wait(10)
    assert list(work.glob("prnw-%s-*" % rid)), "precondition: a work directory was left by the SIGKILL"
    p, t0, t1 = runner.kill(rid, ref)
    cl = c10.cleanup_line(p.stdout)
    assert p.returncode == 7 and p.stdout.startswith("NO_TERMINAL_RECORD"), p.stdout
    assert cl == ("REMOVED_VERIFIED", "REMOVED_VERIFIED"), "CLEANUP line: %r" % (cl,)
    assert t1 - t0 < 5.0
    assert containers(rid) == [] and not list(work.glob("prnw-%s-*" % rid))


@pytest.mark.real_sandbox
@pytest.mark.mock_model
def test_r10_leftover_cleanup_refuses_a_work_directory_that_grants_group_or_other_access(runner, policy, make_stub, tmp_path):
    work = tmp_path / "work"
    ref = runner.stub_ref(make_stub([UNIT]))
    live = runner.start(fx.build_pr(runner.tmp, "hang").path, policy(step_timeout_s=120), ref, extra_env={"PRNW_WORK_DIR": str(work)})
    rid = live.run_id
    end = time.time() + 60
    while time.time() < end and not running_containers(rid):
        time.sleep(0.2)
    os.kill(c10.pid_of(runner.out / "runs" / rid), signal.SIGKILL)
    live.proc.wait(10)
    leftovers = list(work.glob("prnw-%s-*" % rid))
    assert leftovers
    leftovers[0].chmod(0o755)
    p, _, _ = runner.kill(rid, ref)
    cl = c10.cleanup_line(p.stdout)
    assert leftovers[0].exists(), "a directory that failed the ownership/mode check was removed"
    assert cl and cl[1] == "REMAINING", "CLEANUP line: %r" % (cl,)
    leftovers[0].chmod(0o700)


@pytest.mark.infra
def test_r10_an_unreadable_pid_gives_kill_failed_and_termination_not_observed(runner, make_stub):
    ref = runner.stub_ref(make_stub())
    rd = runner.out / "runs" / "run_20261128T000000Z_aaaaaa"
    rd.mkdir(parents=True)
    t0 = time.time()
    p, _, _ = runner.kill(rd.name, ref)
    lines = [l for l in p.stdout.splitlines() if l.strip()]
    assert p.returncode == 1 and lines[0].startswith("KILL_FAILED") and lines[-1] == "TERMINATION_NOT_OBSERVED", (p.returncode, p.stdout)
    assert "ALREADY_TERMINAL" not in p.stdout and "NO_TERMINAL_RECORD" not in p.stdout
    assert time.time() - t0 < 5.0


@pytest.mark.infra
def test_r10_a_permission_error_on_the_pid_is_never_reported_as_termination(runner, make_stub):
    ref = runner.stub_ref(make_stub())
    rd = runner.out / "runs" / "run_20261128T000000Z_bbbbbb"
    rd.mkdir(parents=True)
    (rd / "supervisor.pid").write_text("1")  # launchd: exists, owned by root, os.kill(1, 0) raises PermissionError
    p, _, _ = runner.kill(rd.name, ref)
    lines = [l for l in p.stdout.splitlines() if l.strip()]
    assert p.returncode == 1 and lines[0].startswith("KILL_FAILED") and lines[-1] == "TERMINATION_NOT_OBSERVED", (p.returncode, p.stdout)
    assert "ALREADY_TERMINAL" not in p.stdout and "NO_TERMINAL_RECORD" not in p.stdout


@pytest.mark.infra
def test_r10_a_recycled_pid_is_never_signalled_control(runner, make_stub):
    """Control: an unrelated live process whose pid is in supervisor.pid is not signalled and not reported ALREADY_TERMINAL.
    The spec leaves the identity mechanism to design, so only the never-signalled property is pinned here."""
    ref = runner.stub_ref(make_stub())
    other = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        rd = runner.out / "runs" / "run_20261128T000000Z_cccccc"
        rd.mkdir(parents=True)
        (rd / "supervisor.pid").write_text(str(other.pid))
        p, _, _ = runner.kill(rd.name, ref)
        time.sleep(0.5)
        assert other.poll() is None, "an unrelated process was signalled"
        assert "ALREADY_TERMINAL" not in p.stdout
    finally:
        other.kill()
        other.wait()


# ---------------- thresholds ----------------

@pytest.mark.real_sandbox
@pytest.mark.mock_model
def test_r10_run_exit_and_container_absence_thresholds_with_the_approved_reference_points(runner, policy, make_stub):
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    live = runner.start(fx.build_pr(runner.tmp, "hang").path, policy(step_timeout_s=120), ref)
    rid = live.run_id
    end = time.time() + 60
    while time.time() < end and not running_containers(rid):
        time.sleep(0.2)
    t0 = time.time()  # immediately before the harness spawns the kill process
    p, _, t1 = runner.kill(rid, ref)
    assert p.returncode == 0 and t1 - t0 < 5.0, "kill return %.2fs from invocation" % (t1 - t0)
    ok = c10.docker_ps_absent(rid, 5.0)
    assert ok and time.time() - t1 <= 5.5, "container absence not verified by a successful query within 5 s after the kill returned"
    res = live.finish(timeout=15)
    assert res.ended - t0 < 10.0, "run exit %.2fs from invocation" % (res.ended - t0)
