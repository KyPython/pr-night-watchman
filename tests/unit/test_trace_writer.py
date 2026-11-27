"""Unit tests for the product's trace writer (Task 4). Written alongside the implementation.

They recompute hashes with plain hashlib and json, not with the product's own helpers.
"""
import hashlib
import json
import os
import resource
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runner import REPO_ROOT

pytestmark = pytest.mark.infra


def _env():
    return {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO_ROOT / "src"), "HOME": "/tmp"}


def _write_trace(path: Path, states=("TRIGGERED", "FETCHING")):
    code = (
        "import sys\n"
        "from prnw.trace import TraceWriter\n"
        "w = TraceWriter(sys.argv[1], {'run_id': 'r1', 'idempotency_key': 'k', 'trigger': {}, 'pins': {}})\n"
        "for s in sys.argv[2:]:\n"
        "    w.emit('state', s, 'supervisor')\n"
        "w.emit('terminal', 'ABORTED', 'supervisor', {'terminal_state': 'ABORTED'})\n"
    )
    return subprocess.run([sys.executable, "-c", code, str(path), *states], env=_env(), capture_output=True, text=True)


def _recompute_ok(path: Path):
    prev = "GENESIS"
    for i, raw in enumerate(path.read_text(encoding="utf-8").splitlines()):
        obj = json.loads(raw)
        body = {k: v for k, v in obj.items() if k != "event_hash"}
        assert obj["seq"] == i and body["prev_hash"] == prev
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        assert obj["event_hash"] == digest
        assert raw == json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False), "line is not canonical"
        prev = obj["event_hash"]


def test_writer_output_is_canonical_and_chain_recomputes_independently(tmp_path):
    p = tmp_path / "t" / "trace.jsonl"
    r = _write_trace(p)
    assert r.returncode == 0, r.stderr
    _recompute_ok(p)


def test_writer_output_verifies_with_the_product_verifier(tmp_path):
    p = tmp_path / "trace.jsonl"
    assert _write_trace(p).returncode == 0
    v = subprocess.run([sys.executable, "-m", "prnw", "verify", str(p)], env=_env(), capture_output=True, text=True)
    assert v.returncode == 0 and v.stdout.startswith("VERIFY PASS"), v.stdout


def test_writer_never_overwrites_an_existing_trace(tmp_path):
    p = tmp_path / "trace.jsonl"
    assert _write_trace(p).returncode == 0
    before = p.read_bytes()
    again = _write_trace(p)
    assert again.returncode != 0 and "AuditFailed" in again.stderr
    assert p.read_bytes() == before


def test_writer_refuses_events_after_the_terminal_event(tmp_path):
    code = (
        "import sys\nfrom prnw.trace import TraceWriter, AuditFailed\n"
        "w = TraceWriter(sys.argv[1], {'run_id': 'r1'})\n"
        "w.emit('terminal', 'ABORTED', 'supervisor')\n"
        "try:\n    w.emit('state', 'ABORTED', 'supervisor')\nexcept AuditFailed:\n    print('REFUSED')\n"
    )
    r = subprocess.run([sys.executable, "-c", code, str(tmp_path / "t.jsonl")], env=_env(), capture_output=True, text=True)
    assert "REFUSED" in r.stdout, r.stderr


def test_writer_raises_audit_failed_when_the_location_is_not_writable(tmp_path):
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o555)
    try:
        r = _write_trace(ro / "sub" / "trace.jsonl")
    finally:
        ro.chmod(0o755)
    assert r.returncode != 0 and "AuditFailed" in r.stderr


def test_writer_failure_part_way_through_leaves_a_valid_but_unsealed_prefix(tmp_path):
    """A write that fails mid-trace (file size limit) raises AuditFailed and leaves an honest, unsealed trace."""
    p = tmp_path / "trace.jsonl"
    code = (
        "import resource, sys\nfrom prnw.trace import TraceWriter, AuditFailed\n"
        "resource.setrlimit(resource.RLIMIT_FSIZE, (int(sys.argv[2]), int(sys.argv[2])))\n"
        "try:\n"
        "    w = TraceWriter(sys.argv[1], {'run_id': 'r1'})\n"
        "    for _ in range(40):\n        w.emit('state', 'TRIGGERED', 'supervisor')\n"
        "except AuditFailed as exc:\n    print('AUDIT_FAILED'); sys.exit(4)\n"
    )
    r = subprocess.run([sys.executable, "-c", code, str(p), "1500"], env=_env(), capture_output=True, text=True)
    assert r.returncode == 4 and "AUDIT_FAILED" in r.stdout, (r.stdout, r.stderr)
    assert 0 < p.stat().st_size <= 1500
    v = subprocess.run([sys.executable, "-m", "prnw", "verify", str(p)], env=_env(), capture_output=True, text=True)
    assert v.returncode == 1 and v.stdout.startswith("VERIFY FAIL UNSEALED"), v.stdout
