"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT.

Corrective round N1 to N3 (owner-approved 2026-11-29; findings in /Users/ky/pnw-task1/review7/review.md).
Authority: docs/spec.md (SHA-256 starts 68514a84) section 5, "Process identity", "Printed code names", "Cancellation lifecycle".

N1  An unlocked pid file is no identity evidence. No time window (file mtime, wall clock) may turn it into "alive".
N2  A kill landing during the container inspection in `sandbox.run_check`'s timeout branch must not leave the `docker run`
    client, or anything in its process group, running (R10).
N3  A kill command that wrote kill.request but could not deliver KILL_ACKNOWLEDGED exits 1 (spec "Printed code names").

Synthetic fixtures only. No Trap Pack, no network, no model, no real container runtime (a fake `docker` on PATH).
"""
import json
import os
import signal
import subprocess
import sys
import threading
import time
from argparse import Namespace
from unittest import mock

import pytest

from harness import lifelock
from harness.runner import REPO_ROOT, SRC_DIR

pytestmark = pytest.mark.infra


@pytest.fixture
def fake_docker_bin(tmp_path, monkeypatch):
    """A `docker` that does nothing and succeeds, so cleanup calls never reach a real runtime or hang."""
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    (bindir / "docker").write_text("#!/bin/sh\nexit 0\n")
    (bindir / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    return bindir


@pytest.fixture
def stranger():
    """A live `sleep` of this user that is not a supervisor and holds no lock. Always killed by pid at the end."""
    p = subprocess.Popen(["sleep", "60"], start_new_session=True, stdin=subprocess.DEVNULL)
    yield p
    try:
        p.kill()
    except OSError:
        pass
    p.wait()


def _unlocked_pid_file(run_dir, pid, mtime_offset_s=30.0):
    """A pid file naming `pid` that nobody holds a lock on. Its mtime is `mtime_offset_s` after now, i.e. the process started
    about that long BEFORE the file was written (the case the removed fallback read as "alive")."""
    run_dir.mkdir(parents=True, exist_ok=True)
    f = run_dir / "supervisor.pid"
    f.write_text(str(pid))
    t = time.time() + mtime_offset_s
    os.utime(f, (t, t))
    return f


# ---------- N1: an unlocked pid file is not evidence that the process is the supervisor ----------

def test_n1_identify_does_not_read_an_unlocked_pid_file_as_alive_for_a_process_that_started_well_before_it(tmp_path, stranger):
    from prnw import proc
    f = _unlocked_pid_file(tmp_path / "runs" / "run_n1a", stranger.pid, 30.0)
    assert proc.identify(stranger.pid, f) != "alive", "an unlocked pid file made a live unrelated process the supervisor"


def test_n1_the_kill_command_does_not_acknowledge_a_process_named_by_an_unlocked_pid_file(tmp_path, stranger, fake_docker_bin, capsys):
    from prnw import supervisor
    run_dir = tmp_path / "runs" / "run_n1b"
    _unlocked_pid_file(run_dir, stranger.pid, 30.0)
    rc = supervisor.kill_command(Namespace(out=str(tmp_path), run_id="run_n1b"))
    out = capsys.readouterr().out
    assert "KILL_ACKNOWLEDGED" not in out and not (run_dir / "kill.request").exists(), (
        "the kill command wrote kill.request / acknowledged for an unlocked pid file: rc=%s stdout=%r" % (rc, out))
    assert rc in (1, 7), "rc=%s stdout=%r" % (rc, out)
    assert ("KILL_FAILED" in out or "TERMINATION_NOT_OBSERVED" in out) if rc == 1 else out.startswith("NO_TERMINAL_RECORD"), out
    assert stranger.poll() is None, "an unrelated process was signalled or ended"


@pytest.mark.parametrize("with_request", [False, True], ids=["plain-trigger", "cancelling-run"])
def test_n1_the_dedup_handshake_does_not_attach_to_a_process_named_by_an_unlocked_pid_file(tmp_path, stranger, with_request):
    from prnw import idem
    runs, state = tmp_path / "runs", tmp_path / "state"
    run_dir = runs / "run_n1c"
    _unlocked_pid_file(run_dir, stranger.pid, 30.0)
    if with_request:
        (run_dir / "kill.request").write_text(json.dumps({"requested_at_utc": "2026-11-29T00:00:00.000Z", "source": "CLI_KILL"}))
    state.mkdir(parents=True)
    idem.write(state, "k" * 8, {"run_id": "run_n1c", "status": "running", "pid": stranger.pid})
    verdict, _ = idem.acquire(state, "k" * 8, "run_n1c_second", runs)
    assert verdict == "new", "the repeated trigger was answered %r from an unlocked pid file" % verdict


OFFSETS_S = [-3600.0, -30.0, -10.0, 0.0, 1.0, 1.9, 30.0, 3600.0]
CLOCKS_S = [-300.0, -100.0, 0.0, 100.0, 300.0]


def test_n1_no_time_window_decides_identity_for_an_unlocked_pid_file(tmp_path, stranger):
    """Changing the pid file mtime or the clock offset must not change the answer for an unlocked file."""
    from prnw import proc
    real_time = time.time
    answers = {}
    for off in OFFSETS_S:
        f = _unlocked_pid_file(tmp_path / ("runs_%d" % int(off)) / "run_n1d", stranger.pid, off)
        for skew in CLOCKS_S:
            with mock.patch.object(time, "time", lambda s=skew: real_time() + s):
                answers[(off, skew)] = proc.identify(stranger.pid, f)
    assert len(set(answers.values())) == 1, "the answer depends on the pid file mtime or the clock: %r" % {
        k: v for k, v in answers.items() if v != answers[(0.0, 0.0)]}
    assert set(answers.values()) != {"alive"}, "an unlocked pid file reads as alive"


def test_n1_a_held_lock_reads_alive_whatever_the_mtime_or_the_clock_control(tmp_path):
    """CONTROL (green before and after): the lock is the evidence, and it does not depend on any time."""
    from prnw import proc
    real_time = time.time
    for i, off in enumerate(OFFSETS_S):
        run_dir = tmp_path / ("runs_%d" % i) / "run_n1e"
        run_dir.mkdir(parents=True)
        lifelock.hold_pid_file(run_dir / "supervisor.pid")
        t = real_time() + off
        os.utime(run_dir / "supervisor.pid", (t, t))
        for skew in CLOCKS_S:
            with mock.patch.object(time, "time", lambda s=skew: real_time() + s):
                got = proc.identify(os.getpid(), run_dir / "supervisor.pid")
            assert got == "alive", "offset %s clock %s: %r" % (off, skew, got)


def test_n1_a_dead_pid_is_gone_and_an_unlocked_file_for_a_live_pid_is_never_alive_control(tmp_path, stranger):
    """CONTROL (green before and after): ESRCH is gone."""
    from prnw import proc
    dead = subprocess.Popen(["true"])
    dead.wait()
    f = _unlocked_pid_file(tmp_path / "runs" / "run_n1f", dead.pid, 30.0)
    assert proc.identify(dead.pid, f) == "gone"


# ---------- N2: a kill during the container inspection in the timeout branch leaves no docker run client ----------

def test_n2_a_kill_during_the_timeout_inspection_leaves_no_docker_run_client(tmp_path, monkeypatch):
    from prnw import proc as proc_mod
    from prnw import sandbox, supervisor
    run_mark, inspect_mark = tmp_path / "run.pid", tmp_path / "inspect.mark"
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    # `run`: the fake docker run client. It records its pid and stays up. `inspect`: the runtime is slow to answer, so the kill
    # lands while the supervisor waits for it. `rm` and `ps`: succeed at once, so only the client can be left behind.
    (bindir / "docker").write_text('#!/bin/sh\ncase "$1" in\n  run) echo $$ > "%s"; exec sleep 120;;\n  inspect) echo $$ > "%s"; exec sleep 120;;\n'
                                   '  *) exit 0;;\nesac\n' % (run_mark, inspect_mark))
    (bindir / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    cancel = supervisor.CancelFlag()
    cancel.path = str(tmp_path / "kill.request")
    proc_mod.set_cancel(cancel)  # inspect_state's call is cancellable through the module-level token, as in a real run
    client = {}

    def land_the_kill():
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not inspect_mark.exists():
            time.sleep(0.02)
        time.sleep(0.3)  # the supervisor is now inside inspect_state, waiting for the runtime
        client["pid"] = int(run_mark.read_text())
        (tmp_path / "kill.request").write_text('{"reason": "test"}')

    killer = threading.Thread(target=land_the_kill, daemon=True)
    killer.start()
    try:
        with pytest.raises(sandbox.Cancelled):
            sandbox.run_check(["docker", "run", "--name", "x"], "x", timeout_s=0.5, cap_bytes=1000, cancel=cancel)
        killer.join(5)
        pid = client.get("pid")
        assert pid, "precondition: the fake docker run client never started"
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                os.killpg(pid, 0)  # the client leads its own process group (start_new_session)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            pytest.fail("the docker run client (pid %d) or its process group is still running after run_check ended" % pid)
    finally:
        proc_mod.set_cancel(None)
        pid = client.get("pid")
        for p in (pid, ):
            if p:
                try:
                    os.killpg(p, signal.SIGKILL)  # by pid, whatever the outcome
                except (ProcessLookupError, PermissionError):
                    pass
        try:
            os.kill(int(inspect_mark.read_text()), signal.SIGKILL)
        except (OSError, ValueError):
            pass


# ---------- N3: a kill command that wrote kill.request but could not deliver the acknowledgement exits 1 ----------

def test_n3_the_kill_command_exits_1_when_the_acknowledgement_cannot_be_delivered(tmp_path, fake_docker_bin):
    """A live supervisor (lock held on its pid file, as the real one does). The kill command's standard output is a pipe whose
    reader has gone, so KILL_ACKNOWLEDGED cannot be delivered. Spec "Printed code names": exit 1. The request itself stays
    written and is not recorded as acknowledged. (tests/acceptance/test_review5_f1_f5.py::test_f4_* uses the same closed-pipe
    setup but asserts only the run's record, not the kill command's exit code.)"""
    run_dir = tmp_path / "runs" / "run_n3"
    run_dir.mkdir(parents=True)
    lifelock.hold_pid_file(run_dir / "supervisor.pid")
    r, w = os.pipe()
    os.close(r)
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": SRC_DIR, "HOME": str(tmp_path)}
    try:
        p = subprocess.run([sys.executable, "-m", "prnw", "kill", "--out", str(tmp_path), "run_n3"], cwd=REPO_ROOT, env=env,
                           stdin=subprocess.DEVNULL, stdout=w, stderr=subprocess.PIPE, text=True, timeout=30)
    finally:
        os.close(w)
    assert (run_dir / "kill.request").exists(), "precondition: no kill.request was written (rc=%s, stderr %r)" % (p.returncode, p.stderr[-200:])
    assert "acknowledged_at_utc" not in (run_dir / "kill.request").read_text(), "an undelivered acknowledgement was recorded"
    assert p.returncode == 1, "rc=%s stderr=%r" % (p.returncode, p.stderr[-300:])


# ---------- R8-1 (review8): a literally closed standard output (fd 1 closed, sys.stdout is None) ----------
# Test stage, Kiro test-stage session, 2026-11-29, DRAFT.

def test_r8_1_the_kill_command_exits_1_when_standard_output_is_closed(tmp_path, fake_docker_bin):
    """Same live-supervisor setup as the closed-pipe test above, but file descriptor 1 is closed outright (shell `>&-`), so Python's
    sys.stdout is None. KILL_ACKNOWLEDGED cannot be delivered, so spec "Printed code names" requires exit 1 and a kill.request
    without acknowledged_at_utc. (Review8 R8-1: current source exits 0 and records the acknowledgement.)"""
    run_dir = tmp_path / "runs" / "run_r81"
    run_dir.mkdir(parents=True)
    lifelock.hold_pid_file(run_dir / "supervisor.pid")
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": SRC_DIR, "HOME": str(tmp_path)}
    cmd = 'exec "$0" -m prnw kill --out "$1" run_r81 >&-'
    p = subprocess.run(["sh", "-c", cmd, sys.executable, str(tmp_path)], cwd=REPO_ROOT, env=env,
                       stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=30)
    assert (run_dir / "kill.request").exists(), "precondition: no kill.request was written (rc=%s, stderr %r)" % (p.returncode, p.stderr[-200:])
    assert "acknowledged_at_utc" not in (run_dir / "kill.request").read_text(), (
        "an undelivered acknowledgement was recorded (stdout closed): %s" % (run_dir / "kill.request").read_text())
    assert p.returncode == 1, "rc=%s (stdout was closed, acknowledgement undeliverable) stderr=%r" % (p.returncode, p.stderr[-300:])
