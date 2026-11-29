"""Test stage, Kiro test-stage session, 2026-11-28, DRAFT.

Acceptance tests for the review-5 corrective round, findings F1 to F5 (/Users/ky/pnw-task1/teststage2/2026-11-28-review.md).
Authority: docs/spec.md (SHA-256 starts 9b8d635a), section 5 "Cancellation lifecycle" (Source; Relationship to tool starts;
Process identity) and "Printed code names". Owner decisions of 2026-11-28 are recorded in the test-stage report.

Naming: test_f<N>_... demonstrates a failure mechanism and must be RED on the code that was reviewed.
        test_..._control demonstrates behavior that must stay the same and must be GREEN before and after.

Not demonstrable black-box (listed in the test-stage report, not tested here):
  - that the code does not CLAIM the signal window closed (acceptance (b) between check and start): the claim lives in comments
    and docs; the behavioral part (a late start after a signal is recorded) is tested in test_f1_late_start_is_recorded.
  - the width of the window before the signal handlers exist, and what a model server keeps computing: UNKNOWN in the spec.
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
from harness import review5 as r5
from harness.runner import REPO_ROOT, containers, running_containers
from harness.stub_model import plan

ABSTAIN = plan((), "ABSTAIN")
UNIT = plan(["unit_tests"])
NO_ACK = re.compile(r"no acknowledg(e)?ment", re.I)


def _kill_event(res):
    ks = res.of_kind("kill")
    assert len(ks) == 1, "expected one kill event, got %d" % len(ks)
    return ks[0]["payload"]


def _planning_run(runner, policy, make_stub):
    stub = make_stub([UNIT], delay=30)
    ref = runner.stub_ref(stub)
    pr, pol = fx.build_pr(runner.tmp, "valid_fix").path, policy(model_timeout_s=60)
    runner.f_pr, runner.f_pol = pr, pol   # kept so a second trigger can use the same inputs
    live = runner.start(pr, pol, ref, shim="unavailable")
    rid = live.run_id
    live.wait_for(r"PLANNING", 30)
    time.sleep(0.3)
    return live, rid, runner.out / "runs" / rid, ref


def _sigkill(live, rd):
    os.kill(c10.pid_of(rd), signal.SIGKILL)
    live.proc.wait(10)


# =====================================================================================================================
# F1 + F2. A cancellation that lands between the "may I start" check and the start.
#   The launcher (tests/harness/review5.py) runs the unmodified product, and at the first start of the chosen kind it
#   (cli) runs the real `prnw kill` and waits for kill.request to exist, or (signal) sends SIGTERM to the supervisor, and only
#   then lets the real start go ahead. The check already happened, so the acceptance lands inside the window.
#   If the design orders the start against acceptance (a lock), the kill command is held back, the start happens first, and
#   `accepted_before_spawn` is False: the F2 tests pass and the F1 tests have nothing to record.
# =====================================================================================================================

SITES = [
    pytest.param("git", "git", marks=[pytest.mark.infra, pytest.mark.mock_model], id="git"),
    pytest.param("model", "model", marks=[pytest.mark.infra, pytest.mark.mock_model], id="model"),
    pytest.param("docker_run", "docker", marks=[pytest.mark.real_sandbox, pytest.mark.mock_model], id="docker_run"),
]


def _window_run(runner, policy, make_stub, tmp_path, site, how):
    stub = make_stub([UNIT], delay=8 if site == "model" else 0.0)
    ref = runner.stub_ref(stub)
    shim = "passthrough"
    live, log, kill_out = r5.start_wrapped(runner, fx.build_pr(runner.tmp, "valid_fix").path, policy(model_timeout_s=60), ref, site, how,
                                           tmp_path, shim=shim)
    res = live.finish(timeout=60)
    return res, stub, r5.spawn_records(log), kill_out


def _wait_kill_cli(kill_out, how):
    if how != "cli":
        return ""
    end = time.time() + 12
    while time.time() < end:
        txt = Path(kill_out).read_text() if Path(kill_out).exists() else ""
        if re.search(r"TERMINATION_(NOT_)?OBSERVED|KILL_FAILED|ALREADY_TERMINAL|NO_TERMINAL_RECORD", txt):
            return txt
        time.sleep(0.1)
    return Path(kill_out).read_text() if Path(kill_out).exists() else ""


@pytest.mark.parametrize("site,word", SITES)
def test_f2_cli_kill_cannot_be_accepted_between_the_start_decision_and_the_start(runner, policy, make_stub, tmp_path, site, word):
    """F2 (owner decision): for a CLI kill the decision to start and the start are ordered against acceptance, so no operation
    begins after acceptance. Mechanism: the real kill command is launched at the moment the supervisor has decided to start
    (check passed) and is given 1.5 s to write kill.request before the start proceeds. RED when kill.request already exists at the
    instant the operation starts (proc.py:88/91, sandbox.py:181/184, model.py:101/119 are not ordered with the kill's write)."""
    res, stub, spawns, kill_out = _window_run(runner, policy, make_stub, tmp_path, site, "cli")
    _wait_kill_cli(kill_out, "cli")
    assert len(spawns) == 1, "the launcher never reached the %s start: %r (stderr %r)" % (site, spawns, res.stderr[-300:])
    assert not spawns[0]["accepted_before_spawn"], (
        "a %s operation began with a CLI cancellation already accepted (kill.request existed at the instant of the start); "
        "the start decision was not ordered against acceptance" % site)


@pytest.mark.parametrize("how", ["cli", "signal"])
@pytest.mark.parametrize("site,word", SITES)
def test_f1_late_start_is_recorded_in_the_kill_event_and_the_report_and_its_result_discarded(runner, policy, make_stub, tmp_path, site, word, how):
    """F1 (owner decision): an operation that starts after acceptance is interrupted, its result discarded, AND recorded (operation
    and spawn time) in the `kill` trace event and in report.cancellation. The disjunction for the CLI path: if the design ordered
    the start before acceptance there is nothing late to record and the test passes on the first branch. The signal path (b)
    cannot be ordered cheaply, so the late start is always observed there and the record is always required."""
    res, stub, spawns, kill_out = _window_run(runner, policy, make_stub, tmp_path, site, how)
    _wait_kill_cli(kill_out, how)
    assert len(spawns) == 1, "the launcher never reached the %s start: %r (stderr %r)" % (site, spawns, res.stderr[-300:])
    late = spawns[0]["accepted_before_spawn"]
    if how == "signal":
        assert late, "precondition: the signal was not observed before the start"
    # interrupt and discard hold on every branch
    assert res.returncode == 3, "exit %s, stderr %r" % (res.returncode, res.stderr[-300:])
    rep = res.report()
    assert rep["terminal_state"] == "KILLED" and rep["outcome"] is None and not res.of_kind("outcome")
    if site == "docker_run":
        assert c10.docker_ps_absent(res.run_id, 5.0), "a container started after acceptance was not removed"
    if site == "git":
        assert stub.requests == [], "a model request followed a git call that was interrupted"
    if not late:
        return  # the start was ordered before acceptance: nothing started after acceptance, nothing to record
    kp = _kill_event(res)
    ok, why = r5.records_late_start(kp, word, spawns[0]["t"])
    assert ok, "late %s start (spawn t=%.3f) is not recorded in the kill event: %s" % (site, spawns[0]["t"], why)
    canc = rep.get("cancellation")
    ok, why = r5.records_late_start(canc, word, spawns[0]["t"])
    assert ok, "late %s start (spawn t=%.3f) is not recorded in report.cancellation: %s" % (site, spawns[0]["t"], why)


@pytest.mark.infra
@pytest.mark.mock_model
def test_f1_no_late_start_record_is_invented_for_a_start_before_acceptance_control(runner, policy, make_stub):
    """CONTROL (green before and after): a kill that lands while a model request that started BEFORE acceptance is in flight
    records no late start. Guards the F1 fix against recording every interrupted operation as a violation."""
    live, rid, rd, ref = _planning_run(runner, policy, make_stub)
    p, _, _ = runner.kill(rid, ref)
    assert p.returncode == 0 and "KILL_ACKNOWLEDGED" in p.stdout
    res = live.finish(timeout=20)
    assert res.returncode == 3
    kp = _kill_event(res)
    stray = {k: v for k, v in r5.extra_fields(kp).items() if re.search(r"late|after|violat|start", k, re.I) and v}
    assert not stray, "a start before acceptance was recorded as a late start: %r" % stray


# =====================================================================================================================
# F3. Process identity must not rely on an approximate time window.
# =====================================================================================================================

def _bare_run_dir(runner, name):
    rd = runner.out / "runs" / name
    rd.mkdir(parents=True)
    return rd


def _assert_not_read_as_the_supervisor(p, rd, other):
    time.sleep(0.3)
    assert other.poll() is None, "an unrelated process was signalled or ended"
    assert "KILL_ACKNOWLEDGED" not in p.stdout and not (rd / "kill.request").exists(), (
        "a process younger than the pid file was read as the supervisor: the kill command wrote kill.request / acknowledged. "
        "rc=%s stdout=%r" % (p.returncode, p.stdout))
    assert "ALREADY_TERMINAL" not in p.stdout
    assert p.returncode in (1, 7), "rc=%s stdout=%r" % (p.returncode, p.stdout)
    if p.returncode == 7:  # only identity EVIDENCE may confirm termination; the spec leaves the mechanism to the design
        assert p.stdout.startswith("NO_TERMINAL_RECORD")
    else:
        assert p.stdout.startswith("KILL_FAILED") and "TERMINATION_NOT_OBSERVED" in p.stdout


@pytest.mark.infra
@pytest.mark.parametrize("offset", [0.0, 1.0, 1.9])
def test_f3_a_process_younger_than_the_pid_file_is_not_the_supervisor_for_the_kill_command(runner, make_stub, offset):
    """F3: proc.identify() returns "alive" when the process started up to ~2 s after the pid file (proc.py:175). Real `sleep`
    process, pid file mtime = process start - offset (the reviewer measured 0, 1.0 and 1.9 as alive). RED while the kill command
    acknowledges / writes kill.request for it."""
    ref = runner.stub_ref(make_stub())
    rd = _bare_run_dir(runner, "run_20261128T000000Z_f3%04d" % int(offset * 10))
    other = r5.younger_process(rd / "supervisor.pid", offset)
    try:
        p, _, _ = runner.kill(rd.name, ref)
        _assert_not_read_as_the_supervisor(p, rd, other)
    finally:
        other.kill()
        other.wait()


@pytest.mark.infra
@pytest.mark.parametrize("offset", [4.0, 10.0])
def test_f3_a_process_far_younger_than_the_pid_file_is_not_the_supervisor_control(runner, make_stub, offset):
    """CONTROL (green before and after): the cases the current time window already gets right."""
    ref = runner.stub_ref(make_stub())
    rd = _bare_run_dir(runner, "run_20261128T000000Z_f3c%03d" % int(offset))
    other = r5.younger_process(rd / "supervisor.pid", offset)
    try:
        p, _, _ = runner.kill(rd.name, ref)
        _assert_not_read_as_the_supervisor(p, rd, other)
    finally:
        other.kill()
        other.wait()


@pytest.mark.infra
@pytest.mark.mock_model
def test_f3_a_genuine_live_supervisor_is_still_alive_when_its_pid_file_is_much_older(runner, policy, make_stub):
    """F3, the other direction of the same time-window mechanism: a real supervisor whose pid file mtime is an hour older than the
    process (a clock step, a touch, a restore) must still be identified as the supervisor. The window test reads it as "gone",
    prints NO_TERMINAL_RECORD and runs leftover cleanup against a LIVE run. RED while identity depends on the file's mtime."""
    live, rid, rd, ref = _planning_run(runner, policy, make_stub)
    pid = c10.pid_of(rd)
    try:
        old = time.time() - 3600
        os.utime(rd / "supervisor.pid", (old, old))
        p, _, _ = runner.kill(rid, ref)
        assert "NO_TERMINAL_RECORD" not in p.stdout and not p.stdout.startswith("ALREADY_TERMINAL"), (
            "a genuine live supervisor was read as gone: rc=%s stdout=%r" % (p.returncode, p.stdout))
        assert p.returncode == 0 and "KILL_ACKNOWLEDGED run_id=%s" % rid in p.stdout, "rc=%s stdout=%r" % (p.returncode, p.stdout)
        res = live.finish(timeout=20)
        assert res.returncode == 3
    finally:
        c10.reap(pid)
        live.abort()


@pytest.mark.infra
@pytest.mark.mock_model
def test_f3_a_genuine_live_supervisor_is_alive_for_the_kill_command_control(runner, policy, make_stub):
    """CONTROL (green before and after): an untouched live supervisor is acknowledged, source CLI_KILL."""
    live, rid, rd, ref = _planning_run(runner, policy, make_stub)
    p, _, _ = runner.kill(rid, ref)
    assert p.returncode == 0 and "KILL_ACKNOWLEDGED run_id=%s" % rid in p.stdout
    res = live.finish(timeout=20)
    assert res.returncode == 3 and _kill_event(res)["source"] == "CLI_KILL"


@pytest.mark.infra
@pytest.mark.mock_model
def test_f3_identity_is_checked_again_at_the_write_when_the_supervisor_ends_after_the_first_check(runner, policy, make_stub):
    """F3, identity changes between the check and the consequential operation. The test holds commit.lock, so the real kill
    command passes its identity check against the live supervisor and then waits for the lock (it is still running 0.9 s later,
    which is the only reason it can be). The supervisor is then SIGKILLed and reaped and the lock released. The kill command may
    not write kill.request or print KILL_ACKNOWLEDGED for a supervisor that is gone at the point of the write. RED while the
    identity result of the first check is reused."""
    import fcntl
    live, rid, rd, ref = _planning_run(runner, policy, make_stub)
    pid = c10.pid_of(rd)
    lock = open(rd / "commit.lock", "a+")
    fcntl.flock(lock, fcntl.LOCK_EX)
    kill = subprocess.Popen([sys.executable, "-m", "prnw", "kill", "--out", str(runner.out), rid], cwd=REPO_ROOT, env=runner.env(ref),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        time.sleep(0.9)
        assert kill.poll() is None, "precondition: the kill command should be waiting for commit.lock, it returned %r" % kill.returncode
        os.kill(pid, signal.SIGKILL)
        live.proc.wait(10)
        time.sleep(0.3)
        fcntl.flock(lock, fcntl.LOCK_UN)
        out, err = kill.communicate(timeout=30)
    finally:
        lock.close()
        if kill.poll() is None:
            kill.kill()
        c10.reap(pid)
        live.abort()
    assert "KILL_ACKNOWLEDGED" not in out and not (rd / "kill.request").exists(), (
        "the kill command acknowledged / wrote a request for a supervisor that ended before the write (identity not re-verified): "
        "rc=%s stdout=%r" % (kill.returncode, out))
    assert "ALREADY_TERMINAL" not in out
    assert kill.returncode in (1, 7), "rc=%s stdout=%r" % (kill.returncode, out)


def _crashed_run_with_state(runner, policy, make_stub):
    """A first run that is SIGKILLed in planning: state record says running, pid dead, no terminal record."""
    live, rid, rd, ref = _planning_run(runner, policy, make_stub)
    pr_path, pol = runner.f_pr, runner.f_pol
    _sigkill(live, rd)
    states = list((runner.out / "state").glob("*.json"))
    assert len(states) == 1, "precondition: expected one state record, found %r" % states
    return rid, rd, ref, states[0], pr_path, pol


@pytest.mark.infra
@pytest.mark.mock_model
@pytest.mark.parametrize("with_request", [False, True], ids=["plain-trigger", "cancelling-run"])
@pytest.mark.parametrize("offset", [0.0, 1.9, 10.0])
def test_f3_dedup_handshake_does_not_treat_a_recycled_pid_as_the_live_supervisor(runner, policy, make_stub, offset, with_request):
    """F3, the dedup handshake (idem.py:60 and the `_alive` probe in acquire). The first supervisor is SIGKILLed; its pid now
    belongs to a younger process (state record and pid file name it). A repeated trigger must start its own run. RED while it is
    answered ATTACHED (plain trigger, pid probe only) or RUN_CANCELLING exit 8 (kill.request present, window test)."""
    rid, rd, ref, state, pr_path, pol = _crashed_run_with_state(runner, policy, make_stub)
    young = r5.younger_process(rd / "supervisor.pid", offset)
    try:
        rec = json.loads(state.read_text())
        rec["pid"] = young.pid
        state.write_text(json.dumps(rec))
        if with_request:
            (rd / "kill.request").write_text(json.dumps({"requested_at_utc": "2026-11-28T00:00:00.000Z", "reason": "operator kill command",
                                                        "source": "CLI_KILL"}))
        ref2 = runner.stub_ref(make_stub([ABSTAIN]))
        second = runner.run(pr_path, pol, ref2, shim="unavailable", timeout=60)
        assert "ATTACHED" not in second.stdout and "RUN_CANCELLING" not in second.stdout and "DEDUPLICATED" not in second.stdout, (
            "the repeated trigger was bound to a recycled pid: stdout=%r" % second.stdout[:200])
        assert second.returncode != 8
        assert second.run_id != rid, "the repeated trigger did not start its own run"
    finally:
        young.kill()
        young.wait()


@pytest.mark.infra
@pytest.mark.mock_model
def test_f3_dedup_handshake_still_attaches_to_a_genuine_live_supervisor_control(runner, policy, make_stub):
    """CONTROL (green before and after): a repeated trigger against a genuinely live supervisor attaches to it."""
    live, rid, rd, ref = _planning_run(runner, policy, make_stub)
    pid = c10.pid_of(rd)
    try:
        second = runner.run(runner.f_pr, runner.f_pol, runner.stub_ref(make_stub([ABSTAIN])), shim="unavailable",
                            timeout=60)
        lines = [l for l in second.stdout.splitlines() if l.strip()]
        assert lines[:2] == ["RUN_ID=%s" % rid, "ATTACHED"], lines[:3]
    finally:
        c10.reap(pid)
        live.abort()


# =====================================================================================================================
# F4. A kill.request that was written but never acknowledged.
# =====================================================================================================================

def _assert_unacknowledged_request(res, rd):
    """Option (b), spec section 5 "Source": no CLI_KILL, no acknowledged cancellation, source absent/null, no invented value,
    and the report and stderr say that a request was written and no acknowledgement is evidenced."""
    trace_text = (rd / "trace.jsonl").read_text()
    report_text = (rd / "report.json").read_text() if (rd / "report.json").exists() else ""
    assert report_text, "no report.json was written"
    assert "CLI_KILL" not in trace_text, "the sealed trace records CLI_KILL for a request that was never acknowledged"
    assert "CLI_KILL" not in report_text, "report.json records CLI_KILL for a request that was never acknowledged"
    kills = res.of_kind("kill")
    for k in kills:
        assert k["payload"].get("source") is None, "kill event source is %r, expected absent/null" % k["payload"].get("source")
        assert "acknowledged" not in k["payload"], "an invented `acknowledged` key was recorded"
    canc = res.report().get("cancellation")
    if isinstance(canc, dict):
        assert canc.get("source") is None, "report.cancellation.source is %r, expected absent/null" % canc.get("source")
        assert "acknowledged" not in canc, "an invented `acknowledged` key was recorded"
    assert NO_ACK.search(report_text) and re.search(r"request", report_text, re.I), (
        "report.json does not state that a cancellation request was written and no acknowledgement is evidenced")
    assert NO_ACK.search(res.stderr) and re.search(r"request", res.stderr, re.I), (
        "stderr does not state that a cancellation request was written and no acknowledgement is evidenced: %r" % res.stderr[-300:])


@pytest.mark.infra
@pytest.mark.mock_model
def test_f4_a_request_whose_acknowledgement_could_not_be_printed_is_not_recorded_as_cli_kill(runner, policy, make_stub):
    """F4: the real kill command writes kill.request under the lock and then dies on its first print (its stdout is a pipe whose
    reader has gone: BrokenPipeError). KILL_ACKNOWLEDGED was never delivered. RED while the supervisor derives CLI_KILL from the
    file (supervisor.py:66-68 and :653)."""
    live, rid, rd, ref = _planning_run(runner, policy, make_stub)
    r, w = os.pipe()
    os.close(r)
    try:
        k = subprocess.run([sys.executable, "-m", "prnw", "kill", "--out", str(runner.out), rid], cwd=REPO_ROOT, env=runner.env(ref), stdin=subprocess.DEVNULL,
                           stdout=w, stderr=subprocess.PIPE, text=True, timeout=30)
    finally:
        os.close(w)
    assert (rd / "kill.request").exists(), "precondition: the kill command never wrote kill.request (rc=%s, stderr %r)" % (k.returncode, k.stderr[-200:])
    res = live.finish(timeout=20)
    _assert_unacknowledged_request(res, rd)


@pytest.mark.infra
@pytest.mark.mock_model
def test_f4_a_bare_kill_request_file_is_not_recorded_as_cli_kill(runner, policy, make_stub):
    """F4, same mechanism without the kill command: only the request file exists (the command died before it could acknowledge).
    The file has the shape the current kill command writes."""
    live, rid, rd, ref = _planning_run(runner, policy, make_stub)
    tmp = rd / "kill.request.tmp-f4"
    tmp.write_text(json.dumps({"requested_at_utc": "2026-11-28T00:00:00.000Z", "reason": "operator kill command", "source": "CLI_KILL"}))
    os.replace(tmp, rd / "kill.request")
    res = live.finish(timeout=20)
    _assert_unacknowledged_request(res, rd)


@pytest.mark.infra
@pytest.mark.mock_model
def test_f4_an_acknowledged_kill_still_records_cli_kill_control(runner, policy, make_stub):
    """CONTROL (green before and after): a kill whose KILL_ACKNOWLEDGED line was printed records CLI_KILL in the kill event and
    report.cancellation, and does not carry the no-acknowledgement statement."""
    live, rid, rd, ref = _planning_run(runner, policy, make_stub)
    p, _, _ = runner.kill(rid, ref)
    assert p.returncode == 0 and "KILL_ACKNOWLEDGED run_id=%s" % rid in p.stdout
    res = live.finish(timeout=20)
    assert res.returncode == 3
    assert _kill_event(res)["source"] == "CLI_KILL" and res.report()["cancellation"]["source"] == "CLI_KILL"
    assert not NO_ACK.search((rd / "report.json").read_text()) and not NO_ACK.search(res.stderr)


# =====================================================================================================================
# F5. ALREADY_TERMINAL only from a terminal or outcome event in the trace tail.
# =====================================================================================================================

def _crash_in_planning(runner, policy, make_stub):
    live, rid, rd, ref = _planning_run(runner, policy, make_stub)
    _sigkill(live, rd)
    return rid, ref, rd


@pytest.mark.infra
@pytest.mark.mock_model
def test_f5_a_dead_supervisor_with_a_report_but_no_terminal_event_is_no_terminal_record(runner, policy, make_stub):
    """F5, the reviewer's reproduction (teststage2/rev/out1): supervisor SIGKILLed, trace holds envelope and state events only,
    report.json present (what audit_failed / finish_internal_error leave behind). Spec: `ALREADY_TERMINAL` only when the trace tail
    holds a terminal or outcome event. RED while `_terminal()` accepts report.json (supervisor.py:770)."""
    rid, ref, rd = _crash_in_planning(runner, policy, make_stub)
    assert not any(e["kind"] in ("terminal", "outcome") for e in [json.loads(l) for l in (rd / "trace.jsonl").read_text().splitlines() if l.strip()]), \
        "precondition: the crashed trace already has a terminal event"
    (rd / "report.json").write_text(json.dumps({"run_id": rid, "terminal_state": "AUDIT_FAILED"}))
    before = (rd / "trace.jsonl").read_bytes()
    p, _, _ = runner.kill(rid, ref)
    lines = [l for l in p.stdout.splitlines() if l.strip()]
    assert "ALREADY_TERMINAL" not in p.stdout, "report.json was read as a terminal record: rc=%s stdout=%r" % (p.returncode, p.stdout)
    assert p.returncode == 7 and lines and lines[0] == "NO_TERMINAL_RECORD", "rc=%s stdout=%r" % (p.returncode, p.stdout)
    cl = c10.cleanup_line(p.stdout)
    assert cl and cl[0] in c10.CLEANUP_STATES and cl[1] in c10.CLEANUP_STATES, "CLEANUP line: %r" % (cl,)
    assert (rd / "trace.jsonl").read_bytes() == before and not (rd / "kill.request").exists()


@pytest.mark.real_sandbox
@pytest.mark.mock_model
def test_f5_a_dead_supervisor_with_a_report_gets_its_identity_verified_leftovers_removed(runner, policy, make_stub, tmp_path):
    """F5, cleanup half: the same case with a live container and a work directory left by the SIGKILL. Because the gone branch
    returned early (supervisor.py:927) the leftovers were never cleaned for a run that has a report. RED until fixed."""
    work = tmp_path / "work"
    ref = runner.stub_ref(make_stub([UNIT]))
    live = runner.start(fx.build_pr(runner.tmp, "hang").path, policy(step_timeout_s=120), ref, extra_env={"PRNW_WORK_DIR": str(work)})
    rid = live.run_id
    end = time.time() + 60
    while time.time() < end and not running_containers(rid):
        time.sleep(0.2)
    assert running_containers(rid)
    rd = runner.out / "runs" / rid
    _sigkill(live, rd)
    assert list(work.glob("prnw-%s-*" % rid)), "precondition: a work directory was left by the SIGKILL"
    (rd / "report.json").write_text(json.dumps({"run_id": rid, "terminal_state": "AUDIT_FAILED"}))
    p, t0, t1 = runner.kill(rid, ref)
    assert "ALREADY_TERMINAL" not in p.stdout, "report.json was read as a terminal record: rc=%s stdout=%r" % (p.returncode, p.stdout)
    cl = c10.cleanup_line(p.stdout)
    assert p.returncode == 7 and p.stdout.startswith("NO_TERMINAL_RECORD"), p.stdout
    assert cl == ("REMOVED_VERIFIED", "REMOVED_VERIFIED"), "CLEANUP line: %r" % (cl,)
    assert containers(rid) == [] and not list(work.glob("prnw-%s-*" % rid))


@pytest.mark.infra
@pytest.mark.mock_model
def test_f5_a_real_terminal_event_is_already_terminal_even_without_a_report_control(runner, policy, make_stub):
    """CONTROL (green before and after): the trace tail holds a real terminal event, report.json removed. Still ALREADY_TERMINAL,
    exit 6, nothing changed."""
    ref = runner.stub_ref(make_stub([ABSTAIN]))
    res = runner.run(fx.build_pr(runner.tmp, "valid_fix", repo_id="other/outside").path, policy(), ref, shim="unavailable")
    assert res.returncode == 2
    (res.run_dir / "report.json").unlink()
    before = (res.run_dir / "trace.jsonl").read_bytes()
    p, _, _ = runner.kill(res.run_id, ref)
    assert p.returncode == 6 and p.stdout.strip() == "ALREADY_TERMINAL", "rc=%s stdout=%r" % (p.returncode, p.stdout)
    assert (res.run_dir / "trace.jsonl").read_bytes() == before and not (res.run_dir / "kill.request").exists()


@pytest.mark.infra
@pytest.mark.mock_model
def test_f5_a_real_terminal_event_with_a_report_is_already_terminal_control(runner, policy, make_stub):
    """CONTROL (green before and after): terminal event and report both present."""
    ref = runner.stub_ref(make_stub([ABSTAIN]))
    res = runner.run(fx.build_pr(runner.tmp, "valid_fix", repo_id="other/outside").path, policy(), ref, shim="unavailable")
    assert res.returncode == 2 and (res.run_dir / "report.json").exists()
    p, _, _ = runner.kill(res.run_id, ref)
    assert p.returncode == 6 and p.stdout.strip() == "ALREADY_TERMINAL"
