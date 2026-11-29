"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT.

A pid file written the way a real supervisor writes it (src/prnw/supervisor.py `make_run_dir`): created with O_EXCL, locked
with an exclusive `flock`, then the pid is written and synced, and the descriptor stays open (the lock stays held) for the
simulated supervisor's lifetime. Here that lifetime is the test; `release_all` (an autouse fixture in conftest.py) closes
the descriptors after each test.

`flock` locks belong to the open file description, so the kill command's and `proc.identify`'s own `open` in the same process
sees the lock as held, exactly as it would see a lock held by another process.
"""
import fcntl
import os
import threading

_held = []
_guard = threading.Lock()


def hold_pid_file(path, pid=None):
    """Create `path`, take the exclusive lock, write `pid` (default: this process) and keep the lock held. Returns the handle."""
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    handle = os.fdopen(fd, "w")
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    handle.write(str(os.getpid() if pid is None else pid))
    handle.flush()
    os.fsync(handle.fileno())
    with _guard:
        _held.append(handle)
    return handle


def release_all():
    with _guard:
        handles, _held[:] = list(_held), []
    for h in handles:
        try:
            h.close()
        except OSError:
            pass
