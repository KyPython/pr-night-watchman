"""Child processes that a kill request can interrupt (spec section 5, requirement R10).

Every `git` or `docker` call the supervisor waits on goes through `run`. The child gets its own process group and is polled,
so a cancel request, or a timeout, ends it and everything it started within the poll interval.
"""
import os
import signal
import subprocess
import time

POLL_S = 0.05


class Cancelled(Exception):
    pass


_current = None  # the cancel flag of the run in this process; set once by the supervisor


def set_cancel(flag):
    global _current
    _current = flag


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.communicate(timeout=5)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass


def run(cmd, *, env=None, input=None, timeout=30, cancellable=True):
    """Like `subprocess.run(capture_output=True)`, but a cancel request raises `Cancelled` and a timeout raises
    `subprocess.TimeoutExpired`; in both cases the child's whole process group has been killed and reaped."""
    cancel = _current if cancellable else None
    proc = subprocess.Popen(list(cmd), stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, start_new_session=True)
    deadline = time.monotonic() + timeout
    pending = input
    while True:
        if cancel is not None and cancel.is_set():
            _kill_group(proc)
            raise Cancelled()
        if time.monotonic() > deadline:
            _kill_group(proc)
            raise subprocess.TimeoutExpired(list(cmd), timeout)
        try:
            out, err = proc.communicate(pending, timeout=POLL_S)
        except subprocess.TimeoutExpired:
            pending = None
            continue
        return subprocess.CompletedProcess(list(cmd), proc.returncode, out, err)
