"""Test stage, written by a Kiro test-stage session, 2026-11-28, DRAFT.

Acceptance tests for the call 10 changes to R02 (oversized diff) and R09 (prompt fingerprint, cancelling-run refusal).
Source: docs/spec.md R02, R09, section 5 "Fixture boundary", "Prompt fingerprint", "Historical traces",
"Missing diff hash and the key", "Duplicate triggers: RUN_CANCELLING". Written against the spec, not the implementation.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from harness import call10 as c10
from harness import fixtures as fx
from harness.runner import REPO_ROOT, SRC_DIR
from harness.stub_model import plan
from harness.trace_ref import TraceBuilder, canonical, seal
import hashlib

DATA = Path(__file__).parent / "data"
ABSTAIN = plan((), "ABSTAIN")


def _diff_only(tmp, name, size):
    base = fx.diff_between({"src/shipcalc.py": fx.SRC_BASE}, {"src/shipcalc.py": fx.SRC_FIXED})
    text = base + "\n" + ("# padding line for the size limit\n" * (size // 30 + 1))
    return fx.build_diff_only(tmp, name, text)


# ---------------- R02: oversized diff ----------------

@pytest.mark.infra
@pytest.mark.mock_model
def test_r02_an_over_limit_diff_only_diff_has_null_hash_ends_budget_exceeded_and_calls_nothing(runner, policy, make_stub):
    stub = make_stub([ABSTAIN])
    pr = _diff_only(runner.tmp, "big", 6000)
    res = runner.run(pr, policy(diff_max_bytes=1000), runner.stub_ref(stub))
    env = res.envelope()
    assert env["trigger"]["diff_sha256"] is None, "diff_sha256 must be JSON null for an over-limit diff, got %r" % env["trigger"]["diff_sha256"]
    assert env["idempotency_inputs"]["diff_sha256"] is None
    rep = res.report()
    assert rep["outcome"] == "INCONCLUSIVE" and "BUDGET_EXCEEDED" in rep["reason_codes"]
    assert stub.requests == [], "a model request was sent for an over-limit diff"
    assert res.docker_runs() == []
    assert env["pins"].get("prompt_sha256", "MISSING") is None, "prompt_sha256 must be present and null when no request is built"


@pytest.mark.infra
@pytest.mark.mock_model
def test_r02_an_over_limit_repo_diff_has_null_hash_and_still_records_the_revisions(runner, policy, make_stub):
    stub = make_stub([ABSTAIN])
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(diff_max_bytes=200), runner.stub_ref(stub))
    t = res.envelope()["trigger"]
    assert t["diff_sha256"] is None, "diff_sha256 must be JSON null, got %r" % t["diff_sha256"]
    assert t["base_sha"] == pr.base_sha and t["head_sha"] == pr.head_sha and t["head_tree_sha"] and t["pr_metadata_sha256"]
    assert "BUDGET_EXCEEDED" in res.report()["reason_codes"]
    assert stub.requests == [] and res.docker_runs() == []


@pytest.mark.infra
@pytest.mark.mock_model
def test_r02_an_at_limit_diff_is_hashed_normally_control(runner, policy, make_stub):
    """Control: a diff at or below the limit is read in full and hashed (spec section 5, 'The diff is read in full and hashed only if...')."""
    pr = fx.build_diff_only(runner.tmp, "ok", fx.diff_between({"src/shipcalc.py": fx.SRC_BASE}, {"src/shipcalc.py": fx.SRC_FIXED}))
    data = (pr / "diff.patch").read_bytes()
    res = runner.run(pr, policy(diff_max_bytes=len(data)), runner.stub_ref(make_stub([ABSTAIN])), shim="unavailable")
    assert res.envelope()["trigger"]["diff_sha256"] == c10.sha256(data)


@pytest.mark.infra
@pytest.mark.mock_model
def test_r02_the_supervisor_does_not_read_a_huge_diff_patch_beyond_the_limit(runner, policy, make_stub):
    """A 3 GiB sparse diff.patch against a 1000-byte limit. Reading and hashing it whole takes far longer than a bounded read.

    This is a timing proxy for 'not read beyond limit + 1 bytes' (the spec's exact observable is not pinned): see the report."""
    pr = fx.build_diff_only(runner.tmp, "huge", "x")
    c10.sparse_file(pr / "diff.patch", 3 * 1024 ** 3)
    t0 = time.time()
    res = runner.run(pr, policy(diff_max_bytes=1000), runner.stub_ref(make_stub([ABSTAIN])), timeout=170)
    elapsed = time.time() - t0
    assert res.envelope()["trigger"]["diff_sha256"] is None
    assert "BUDGET_EXCEEDED" in res.report()["reason_codes"]
    assert elapsed < 8.0, "the run took %.1fs; the over-limit diff was probably read in full" % elapsed


@pytest.mark.infra
@pytest.mark.mock_model
def test_r09_two_byte_identical_over_limit_diff_only_triggers_are_two_separate_runs(runner, policy, make_stub):
    stub = make_stub([ABSTAIN])
    pol = policy(diff_max_bytes=1000)
    a = runner.run(_diff_only(runner.tmp, "a", 6000), pol, runner.stub_ref(stub))
    b = runner.run(_diff_only(runner.tmp, "b", 6000), pol, runner.stub_ref(stub))
    assert (runner.tmp / "diff_a" / "diff.patch").read_bytes() == (runner.tmp / "diff_b" / "diff.patch").read_bytes()
    assert a.run_id != b.run_id, "the second over-limit diff-only trigger reused or attached to the first run"
    assert "DEDUPLICATED" not in b.stdout and "ATTACHED" not in b.stdout
    for r in (a, b):
        assert "BUDGET_EXCEEDED" in r.report()["reason_codes"] and (r.run_dir / "trace.jsonl").exists()


@pytest.mark.infra
@pytest.mark.mock_model
def test_r09_an_over_limit_repo_trigger_keeps_the_existing_reuse_rule_control(runner, policy, make_stub):
    """Control: a repo/ intake fixes its diff by SHAs, so an identical over-limit trigger is reused (spec 'repo/ intake')."""
    pr = fx.build_pr(runner.tmp, "valid_fix")
    pol = policy(diff_max_bytes=200)
    stub = make_stub([ABSTAIN])
    a = runner.run(pr.path, pol, runner.stub_ref(stub))
    b = runner.run(pr.path, pol, runner.stub_ref(stub))
    assert b.run_id == a.run_id and "DEDUPLICATED" in b.stdout


# ---------------- R09: prompt_sha256 ----------------

@pytest.mark.infra
@pytest.mark.mock_model
def test_r09_prompt_sha256_is_the_hash_of_the_exact_request_bytes_sent(runner, policy):
    stub = c10.RawStub(ABSTAIN)
    try:
        pr = fx.build_pr(runner.tmp, "valid_fix")
        res = runner.run(pr.path, policy(), runner.stub_ref(stub), shim="unavailable")
        assert len(stub.bodies) == 1, "no model request was captured"
        want = c10.sha256(stub.bodies[0])
        env = res.envelope()
        assert env["pins"].get("prompt_sha256") == want, "pins.prompt_sha256 is %r" % env["pins"].get("prompt_sha256")
        assert env["idempotency_inputs"].get("prompt_sha256") == want
        dec = [e for e in res.of_kind("decision") if e["actor"] == "model"][0]
        assert dec["payload"].get("prompt_sha256") == want
    finally:
        stub.stop()


@pytest.mark.infra
@pytest.mark.mock_model
def test_r09_prompt_sha256_is_null_but_present_when_no_request_can_be_built(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix", repo_id="other/outside")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub()), shim="unavailable")
    env = res.envelope()
    assert "prompt_sha256" in env["pins"] and env["pins"]["prompt_sha256"] is None
    assert "prompt_sha256" in env["idempotency_inputs"] and env["idempotency_inputs"]["prompt_sha256"] is None


@pytest.mark.infra
@pytest.mark.mock_model
def test_r09_a_prompt_content_change_under_an_unchanged_label_is_a_new_run(runner, policy, make_stub, tmp_path):
    """The copy of src differs from the real one only in the system prompt text. prompt_version is 'v2b' in both."""
    alt = tmp_path / "alt_src"
    shutil.copytree(SRC_DIR, alt, ignore=shutil.ignore_patterns("__pycache__"))
    m = alt / "prnw" / "model.py"
    text = m.read_text()
    assert "Choose only from the permitted check ids." in text, "fixture precondition: the prompt text moved"
    m.write_text(text.replace("Choose only from the permitted check ids.", "Choose only from the permitted check ids. Be brief."))
    stub = make_stub([ABSTAIN])
    pr = fx.build_pr(runner.tmp, "valid_fix")
    pol = policy()
    a = runner.run(pr.path, pol, runner.stub_ref(stub), shim="unavailable")
    b = runner.run(pr.path, pol, runner.stub_ref(stub), shim="unavailable", extra_env={"PYTHONPATH": str(alt)})
    assert b.envelope()["pins"]["prompt_version"] == a.envelope()["pins"]["prompt_version"] == "v2b"
    assert b.run_id != a.run_id and "DEDUPLICATED" not in b.stdout, "changed prompt content with the same label was reused"
    assert len(stub.requests) == 2


@pytest.mark.infra
@pytest.mark.mock_model
def test_r09_unchanged_prompt_content_still_deduplicates_control(runner, policy, make_stub):
    stub = make_stub([ABSTAIN])
    pr = fx.build_pr(runner.tmp, "valid_fix")
    a = runner.run(pr.path, policy(), runner.stub_ref(stub), shim="unavailable")
    b = runner.run(pr.path, policy(), runner.stub_ref(stub), shim="unavailable")
    assert b.run_id == a.run_id and "DEDUPLICATED" in b.stdout and len(stub.requests) == 1


# ---------------- PIN_MISMATCH and historical traces ----------------

KEYS12 = ["repo_id", "number", "base_sha", "head_sha", "head_tree_sha", "diff_sha256", "pr_metadata_sha256", "policy_sha256",
          "model_digest", "prompt_version", "prompt_sha256", "sandbox_image_digest"]


def _new_format_trace(mutate=None, decision_hash="same"):
    """A structurally valid KILLED trace with a twelve-key envelope. `mutate(env)` edits the envelope before it is sealed."""
    P = "a1" * 32
    inputs = {"repo_id": "fixture/shipcalc", "number": 7, "base_sha": "a" * 40, "head_sha": "b" * 40, "head_tree_sha": "c" * 40,
              "diff_sha256": "d" * 64, "pr_metadata_sha256": "9" * 64, "policy_sha256": "e" * 64, "model_digest": "f" * 64,
              "prompt_version": "v2b", "prompt_sha256": P, "sandbox_image_digest": "sha256:" + "1" * 64}
    env = {"seq": 0, "kind": "envelope", "state": "IDLE", "run_id": "run_ref_0002", "started_at_utc": "2026-11-28T10:00:00Z",
           "idempotency_inputs": inputs, "idempotency_key": hashlib.sha256(canonical(inputs)).hexdigest(),
           "trigger": {k: inputs[k] for k in ("repo_id", "number", "base_sha", "head_sha", "head_tree_sha", "diff_sha256", "pr_metadata_sha256")},
           "pins": {"policy_sha256": inputs["policy_sha256"], "model_id": "ref", "model_digest": inputs["model_digest"],
                    "prompt_version": "v2b", "prompt_sha256": P, "sandbox_image_digest": inputs["sandbox_image_digest"]}}
    if mutate:
        mutate(env)
    t = TraceBuilder()
    t.lines = [seal(env, "GENESIS")]
    t.add("state", "TRIGGERED")
    t.add("state", "FETCHING")
    t.add("state", "SCOPING", payload={"applicable_check_ids": []})
    t.add("state", "PLANNING")
    t.add("decision", "PLANNING", "model", {"plan": {"action": "ABSTAIN", "selected_check_ids": []},
                                            "prompt_sha256": P if decision_hash == "same" else "0" * 64})
    t.add("kill", "KILLED", "supervisor", {"reason": "x"})
    t.add("terminal", "KILLED", "supervisor", {"terminal_state": "KILLED"})
    return t


def _verify(runner, t, tmp_path, name):
    p = t.write(tmp_path / (name + ".jsonl")) or (tmp_path / (name + ".jsonl"))
    return runner.verify(tmp_path / (name + ".jsonl"))


@pytest.mark.infra
def test_verifier_accepts_a_consistent_new_format_trace_control(runner, tmp_path):
    rc, out = _verify(runner, _new_format_trace(), tmp_path, "ok")
    assert rc == 0 and out.startswith("VERIFY PASS"), out


def _drop_from_pins(e):
    e["pins"].pop("prompt_sha256")


def _drop_from_inputs(e):
    e["idempotency_inputs"].pop("prompt_sha256")


def _differ(e):
    e["pins"]["prompt_sha256"] = "b2" * 32


def _bad_key(e):
    e["idempotency_key"] = "0" * 64


def _trigger_differs(e):
    e["idempotency_inputs"]["diff_sha256"] = "7" * 64


@pytest.mark.infra
@pytest.mark.parametrize("name,mutate", [("only_in_inputs", _drop_from_pins), ("only_in_pins", _drop_from_inputs), ("values_differ", _differ),
                                          ("bad_key", _bad_key), ("trigger_field_differs", _trigger_differs)])
def test_verifier_prints_pin_mismatch_for_an_inconsistent_new_format_envelope(runner, tmp_path, name, mutate):
    rc, out = _verify(runner, _new_format_trace(mutate), tmp_path, name)
    assert rc == 1 and re.match(r"VERIFY FAIL PIN_MISMATCH seq=\d+", out), out


@pytest.mark.infra
def test_verifier_prints_pin_mismatch_when_the_decision_hash_differs_from_the_envelope(runner, tmp_path):
    rc, out = _verify(runner, _new_format_trace(decision_hash="other"), tmp_path, "dec")
    assert rc == 1 and re.match(r"VERIFY FAIL PIN_MISMATCH seq=\d+", out), out


@pytest.mark.infra
def test_a_historical_eleven_key_trace_verifies_exactly_as_before_control(runner):
    """The trace was produced by the code at 033004c (before this change) and is committed under tests/acceptance/data/."""
    p = DATA / "historical_eleven_key_trace.jsonl"
    assert c10.sha256(p.read_bytes()) == "b5a9a02807fa390ea2eacd4ce0109fd556acb80c7a49a851ac03950fa794b60a", "the fixture file changed"
    env = json.loads(p.read_text().splitlines()[0])
    assert len(env["idempotency_inputs"]) == 11 and "prompt_sha256" not in env["pins"]
    rc, out = runner.verify(p)
    assert rc == 0 and out.strip() == "VERIFY PASS | events=9 | chain=INTACT | fsm=VALID | citations=0/0 RESOLVED | terminal=DONE | outcome=INCONCLUSIVE"


COMMITTED = {"attempt-16-1": "VERIFY PASS | events=9 | chain=INTACT | fsm=VALID | citations=0/0 RESOLVED | terminal=DONE | outcome=INCONCLUSIVE",
             "attempt-17-1": "VERIFY PASS | events=11 | chain=INTACT | fsm=VALID | citations=0/0 RESOLVED | terminal=DONE | outcome=INCONCLUSIVE",
             "attempt-17-2": "VERIFY PASS | events=15 | chain=INTACT | fsm=VALID | citations=1/1 RESOLVED | terminal=DONE | outcome=CHECKS-PASSED"}


@pytest.mark.infra
@pytest.mark.parametrize("attempt", sorted(COMMITTED))
def test_committed_historical_traces_verify_exactly_as_before_control(runner, attempt):
    """Read-only: only the trace file is passed to the verifier. Expected verdicts were captured with the code at 033004c."""
    traces = list((REPO_ROOT / "tests" / "trap-pack" / "traces" / attempt / "out" / "runs").glob("*/trace.jsonl"))
    assert len(traces) == 1
    rc, out = runner.verify(traces[0])
    assert rc == 0 and out.strip() == COMMITTED[attempt]


# ---------------- RUN_CANCELLING ----------------

@pytest.mark.infra
@pytest.mark.mock_model
def test_r09_a_repeated_trigger_against_a_cancelling_run_is_refused_with_exit_8(runner, policy, make_stub):
    """The first supervisor is stopped (SIGSTOP) after a kill is acknowledged, so it is alive, cancelling and has no terminal record."""
    stub = make_stub([ABSTAIN], delay=40)
    ref = runner.stub_ref(stub)
    pr = fx.build_pr(runner.tmp, "valid_fix")
    pol = policy(model_timeout_s=60)
    live = runner.start(pr.path, pol, ref, shim="unavailable")
    rid = live.run_id
    live.wait_for(r"PLANNING", 30)
    pid = c10.pid_of(runner.out / "runs" / rid)
    try:
        os.kill(pid, signal.SIGSTOP)
        p, _, _ = runner.kill(rid, ref)
        assert p.returncode == 0 and "KILL_ACKNOWLEDGED" in p.stdout, "precondition: the kill was not acknowledged: %r" % (p.stdout + p.stderr)
        runs_before = sorted(d.name for d in (runner.out / "runs").iterdir())
        state_before = {f.name: f.read_bytes() for f in (runner.out / "state").iterdir()}
        trace_before = (runner.out / "runs" / rid / "trace.jsonl").read_bytes()
        second = runner.run(pr.path, pol, ref, shim="unavailable", timeout=60)
        lines = [l for l in second.stdout.splitlines() if l.strip()]
        assert lines[:2] == ["RUN_ID=%s" % rid, "RUN_CANCELLING"], "stdout was %r" % lines[:4]
        assert second.returncode == 8, "exit code %s" % second.returncode
        assert "ATTACHED" not in second.stdout
        assert sorted(d.name for d in (runner.out / "runs").iterdir()) == runs_before, "a run directory was created"
        assert {f.name: f.read_bytes() for f in (runner.out / "state").iterdir()} == state_before, "the state record changed"
        assert (runner.out / "runs" / rid / "trace.jsonl").read_bytes() == trace_before
        assert second.docker_runs() == [] and len(stub.requests) == 1
    finally:
        c10.reap(pid)
        live.abort()
