"""Child processes that a kill request can interrupt (spec section 5, requirement R10).

Every `git` or `docker` call the supervisor waits on goes through `run`. The child gets its own process group and is polled,
so a cancel request, or a timeout, ends it and everything it started within the poll interval.
"""
import os
import signal
import subprocess
import threading
import time

POLL_S = 0.05


class Cancelled(Exception):
    pass


_current = None  # the cancel flag of the run in this process; set once by the supervisor


def set_cancel(flag):
    global _current
    _current = flag


def kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except (subprocess.TimeoutExpired, OSError):
        pass


def _drain(stream, sink):
    try:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                return
            sink.append(chunk)
    except (OSError, ValueError):
        return


def _feed(stream, data):
    try:
        stream.write(data)
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


def run(cmd, *, env=None, input=None, timeout=30, cancellable=True):
    """Like `subprocess.run(capture_output=True)`, but a cancel request raises `Cancelled` and a timeout raises
    `subprocess.TimeoutExpired`; in both cases the child's whole process group has been killed.

    Input is written and output read on their own threads, so a child that reads its input late still receives all of it.
    """
    cancel = _current if cancellable else None
    proc = subprocess.Popen(list(cmd), stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, start_new_session=True)
    out, err = [], []
    threads = [threading.Thread(target=_drain, args=(proc.stdout, out), daemon=True),
               threading.Thread(target=_drain, args=(proc.stderr, err), daemon=True)]
    if input is not None:
        threads.append(threading.Thread(target=_feed, args=(proc.stdin, input), daemon=True))
    for t in threads:
        t.start()
    deadline = time.monotonic() + timeout
    while True:
        if cancel is not None and cancel.is_set():
            kill_group(proc)
            raise Cancelled()
        if time.monotonic() > deadline:
            kill_group(proc)
            raise subprocess.TimeoutExpired(list(cmd), timeout)
        try:
            proc.wait(timeout=POLL_S)
        except subprocess.TimeoutExpired:
            continue
        break
    # The child has exited. A process it left behind may still hold the pipes open; give the output 1 s to finish, then
    # end the whole group so nothing it started outlives the call.
    end = time.monotonic() + 1.0
    for t in threads:
        t.join(max(0.0, end - time.monotonic()))
    if any(t.is_alive() for t in threads):
        kill_group(proc)
        for t in threads:
            t.join(2)
    return subprocess.CompletedProcess(list(cmd), proc.returncode, b"".join(out), b"".join(err))
