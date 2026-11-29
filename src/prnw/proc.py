"""Child processes that a kill request can interrupt (spec section 5, requirement R10).

Every `git` or `docker` call the supervisor waits on goes through `run`. The child gets its own process group and is polled,
so a cancel request, or a timeout, ends it and everything it started within the poll interval.
R02: `run` can stop reading a child's output at a byte cap. R10: `identify` verifies the process behind a recorded pid.
"""
import contextlib
import fcntl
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


def check_cancel():
    """R10: raise Cancelled if a cancellation has been accepted. Long reads call this between chunks."""
    if _current is not None and _current.is_set():
        raise Cancelled()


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


def operation_name(cmd):
    """A short, non-sensitive name for a started operation: the program and, when it is a plain word, its subcommand."""
    argv = [os.path.basename(str(x)) if i == 0 else str(x) for i, x in enumerate(cmd[:2])]
    if len(argv) > 1 and not (argv[1].replace("-", "").isalnum() and not argv[1].startswith("-") and len(argv[1]) <= 20):
        argv = argv[:1]
    return " ".join(argv)


def guarded_start(cancel, operation, start):
    """R10: decide whether an operation may start, and start it (`start()` spawns it), ordered against acceptance.

    With a real cancel token the check and the start run while this process holds `commit.lock`, which the kill command
    also needs to write `kill.request`. A CLI cancellation (acceptance a) therefore lands either before the check, and nothing
    starts, or after the start, and the operation began before acceptance. A termination signal (acceptance b) is handled by
    a signal handler in this process and is NOT ordered by the lock: it can land between the check and the start. The
    token records such a start (operation and times) when acceptance was seen no later than the start returned; the
    exact order inside the start call is UNKNOWN. The caller's poll loop then interrupts the operation and discards its result.
    """
    if cancel is None:
        return start()
    lock = getattr(cancel, "lock_start", None)
    with (lock() if lock else contextlib.nullcontext()):
        if cancel.is_set():
            raise Cancelled()
        t_pre = time.time()
        result = start()
        t_post = time.time()
        record = getattr(cancel, "record_start", None)
        if record:
            record(operation, t_pre, t_post)
    return result


def _drain(stream, sink, cap=None, over=None):
    """Collect the stream. With a cap, keep at most `cap` bytes, then set `over` and stop reading (R02)."""
    held = 0
    try:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                return
            if cap is not None:
                chunk = chunk[:max(0, cap - held)]
                held += len(chunk)
            sink.append(chunk)
            if cap is not None and held >= cap:
                over.set()
                return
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


def run(cmd, *, env=None, input=None, timeout=30, cancellable=True, max_bytes=None):
    """Like `subprocess.run(capture_output=True)`, but a cancel request raises `Cancelled` and a timeout raises
    `subprocess.TimeoutExpired`; in both cases the child's whole process group has been killed.

    Input is written and output read on their own threads, so a child that reads its input late still receives all of it.
    With `max_bytes`, standard output is kept to at most `max_bytes` bytes; when the child prints more, its group is killed
    and the result has `truncated` set (R02: pass limit + 1 to learn that a limit was exceeded).
    """
    cancel = _current if cancellable else None
    over = threading.Event()

    def spawn():
        return subprocess.Popen(list(cmd), stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, start_new_session=True)

    if cancel is not None:
        proc = guarded_start(cancel, operation_name(cmd), spawn)
    else:
        proc = spawn()
    out, err = [], []
    threads = [threading.Thread(target=_drain, args=(proc.stdout, out, max_bytes, over), daemon=True),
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
        if over.is_set():
            kill_group(proc)
            break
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
    done = subprocess.CompletedProcess(list(cmd), proc.returncode, b"".join(out), b"".join(err))
    done.truncated = over.is_set()
    return done


def _probe_life_lock(pidfile):
    """The supervisor holds an exclusive `flock` on its pid file from before it writes the pid until it ends; the kernel
    drops the lock when the process ends. Return "held", "free" or "error". The probe takes a shared lock without
    blocking and releases it at once."""
    try:
        fd = os.open(pidfile, os.O_RDONLY)
    except OSError:
        return "error"
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return "held"
        except OSError:
            return "error"
        fcntl.flock(fd, fcntl.LOCK_UN)
        return "free"
    finally:
        os.close(fd)


def identify(pid, pidfile=None):
    """R10, process identity. Return "alive", "gone" or "unknown" for the supervisor a pid file names.

    The only identity evidence is the supervisor's exclusive `flock` on its pid file, taken before the pid is written and
    held until the supervisor ends (the kernel drops it then). No clock, file time or process start time is used.
      - no process at the pid (`ESRCH`): "gone";
      - pid file locked by another open file description: "alive". This shows that the supervisor that locked the file
        still runs. It does not compare the recorded pid with the lock holder's pid;
      - pid file not locked: nothing holds the supervisor's lock, so the supervisor is not running and a process at that
        pid is not it: "gone";
      - another user's process (`EPERM`), a probe that cannot be completed, an unreadable pid or no pid file: "unknown".
    Callers call this again at each consequential step; a result is not reused across a wait.
    """
    try:
        pid = int(pid)
        os.kill(pid, 0)  # signal 0 delivers nothing; it only asks whether the pid exists
    except ProcessLookupError:
        return "gone"
    except (OSError, ValueError, TypeError):
        return "unknown"
    if not pidfile:
        return "unknown"
    state = _probe_life_lock(pidfile)
    if state == "held":
        return "alive"
    if state == "free":
        return "gone"
    return "unknown"
