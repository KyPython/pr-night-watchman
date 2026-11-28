"""Append-only, hash-linked trace writer (spec section 5, requirement R11).

Each line is written with a single append write and then synced, and an earlier line is never rewritten. A reader that
tails the file could in principle see a partly written last line; the verifier reports that as MALFORMED_LINE.
"""
import os
import threading
from datetime import datetime, timezone

from .canon import GENESIS, seal, to_line


class AuditFailed(Exception):
    """The trace could not be written. The run must stop (terminal state AUDIT_FAILED)."""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class TraceWriter:
    def __init__(self, path, envelope: dict):
        self.path = str(path)
        self._lock = threading.Lock()
        self._seq = 0
        self._last_hash = GENESIS
        self._sealed = False
        self._size = 0
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            self._fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND, 0o644)
        except OSError as exc:
            raise AuditFailed("cannot create the trace file: %s" % exc) from exc
        head = dict(envelope)
        head.update({"seq": 0, "kind": "envelope", "state": "IDLE"})
        head.setdefault("started_at_utc", utc_now())
        self._write(seal(head, GENESIS))

    def _write(self, sealed: dict):
        data = to_line(sealed)
        try:
            written = os.write(self._fd, data)
            if written != len(data):
                raise OSError("short write: %d of %d bytes" % (written, len(data)))
            os.fsync(self._fd)
        except OSError as exc:
            # Remove only this writer's own torn tail, so every complete line that remains still verifies.
            # The failure itself is reported to the caller; it is not hidden by this trim.
            try:
                os.ftruncate(self._fd, self._size)
            except OSError:
                pass
            raise AuditFailed("cannot write the trace: %s" % exc) from exc
        self._size += len(data)
        self._last_hash = sealed["event_hash"]

    def emit(self, kind: str, state: str, actor: str, payload=None, refs=None) -> str:
        """Append one event and return its event_id."""
        with self._lock:
            if self._sealed:
                raise AuditFailed("the trace is already sealed")
            self._seq += 1
            event_id = "e%d" % self._seq
            line = {"seq": self._seq, "event_id": event_id, "timestamp_utc": utc_now(), "state": state,
                    "actor": actor, "kind": kind, "payload": payload or {}, "refs": list(refs or [])}
            self._write(seal(line, self._last_hash))
            if kind == "terminal":
                self._sealed = True
            return event_id

    @property
    def sealed(self) -> bool:
        return self._sealed

    @property
    def last_seq(self) -> int:
        return self._seq

    def close(self):
        with self._lock:
            if self._fd is not None:
                try:
                    os.close(self._fd)
                finally:
                    self._fd = None
