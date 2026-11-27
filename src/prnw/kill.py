"""Out-of-band kill switch command and supervisor kill watcher (spec section 5, R10)."""
from __future__ import annotations

import json
import os
import signal
import threading
from pathlib import Path

from .sandbox import kill_run_containers
from .trace import utc_now

EXIT_KILL_OK = 0
EXIT_RUN_NOT_FOUND = 5
EXIT_ALREADY_TERMINAL = 6


def run_dir_for(out_dir: str | Path, run_id: str) -> Path:
    return Path(out_dir).resolve() / "runs" / run_id


def kill_marker_path(run_dir: Path) -> Path:
    return run_dir / "kill.request"


def pid_file_path(run_dir: Path) -> Path:
    return run_dir / "pid"


def is_run_terminal(run_dir: Path) -> bool:
    rep = run_dir / "report.json"
    if rep.is_file():
        return True
    trace = run_dir / "trace.jsonl"
    if trace.is_file():
        try:
            lines = [l for l in trace.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
            if lines:
                last = json.loads(lines[-1])
                if isinstance(last, dict) and last.get("kind") == "terminal":
                    return True
        except (OSError, json.JSONDecodeError):
            pass
    return False


def execute_kill(out_dir: str | Path, run_id: str) -> tuple[int, str]:
    rdir = run_dir_for(out_dir, run_id)
    if not rdir.is_dir():
        return EXIT_RUN_NOT_FOUND, f"RUN_NOT_FOUND {run_id}"
    if is_run_terminal(rdir):
        return EXIT_ALREADY_TERMINAL, f"ALREADY_TERMINAL {run_id}"

    marker = kill_marker_path(rdir)
    tmp = rdir / ".kill.request.tmp"
    payload = json.dumps({"run_id": run_id, "requested_at_utc": utc_now()}) + "\n"
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, marker)
    except OSError as exc:
        return 1, f"KILL_WRITE_FAILED {exc}"

    kill_run_containers(run_id)

    pfile = pid_file_path(rdir)
    if pfile.is_file():
        try:
            pid = int(pfile.read_text(encoding="utf-8").strip())
            if pid > 0 and pid != os.getpid():
                os.kill(pid, signal.SIGTERM)
        except (OSError, ValueError):
            pass

    return EXIT_KILL_OK, f"KILLED {run_id}"


class KillWatcher:
    """Watches a run directory's kill.request marker + SIGTERM and trips cancel_event."""

    def __init__(self, run_dir: Path, *, poll_s: float = 0.05) -> None:
        self._run_dir = run_dir
        self._poll_s = poll_s
        self.cancel_event = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._prev_sigterm = None
        self._prev_sigint = None

    def _on_signal(self, _signum: int, _frame) -> None:
        self.cancel_event.set()

    def _loop(self) -> None:
        marker = kill_marker_path(self._run_dir)
        while not self._stop.is_set() and not self.cancel_event.is_set():
            if marker.exists():
                self.cancel_event.set()
                return
            self._stop.wait(timeout=self._poll_s)

    def start(self) -> None:
        pid_file_path(self._run_dir).write_text(str(os.getpid()) + "\n", encoding="utf-8")
        if threading.current_thread() is threading.main_thread():
            self._prev_sigterm = signal.getsignal(signal.SIGTERM)
            self._prev_sigint = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGTERM, self._on_signal)
            signal.signal(signal.SIGINT, self._on_signal)
        if kill_marker_path(self._run_dir).exists():
            self.cancel_event.set()
            return
        self._thread = threading.Thread(target=self._loop, name="prnw-kill-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        if threading.current_thread() is threading.main_thread():
            if self._prev_sigterm is not None:
                signal.signal(signal.SIGTERM, self._prev_sigterm)
            if self._prev_sigint is not None:
                signal.signal(signal.SIGINT, self._prev_sigint)
        pfile = pid_file_path(self._run_dir)
        if pfile.exists():
            try:
                pfile.unlink()
            except OSError:
                pass

    def __enter__(self) -> KillWatcher:
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()
