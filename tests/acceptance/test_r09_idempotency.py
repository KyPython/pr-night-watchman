"""R09 identical events must not cause duplicate execution."""
import json
import re
import time

import pytest

from harness import fixtures as fx
from harness.runner import ModelRef, containers, running_containers
from harness.stub_model import plan
from harness.trace_ref import canonical
import hashlib

pytestmark = [pytest.mark.mock_model]


@pytest.mark.real_sandbox
def test_r09_a_repeated_identical_trigger_reuses_the_finished_run(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    pol = policy()
    first = runner.run(pr.path, pol, ref)
    launches = len(first.docker_runs())
    second = runner.run(pr.path, pol, ref)
    assert second.run_id == first.run_id, "an identical trigger started a new run"
    assert "DEDUPLICATED" in second.stdout
    assert len(second.docker_runs()) == launches == 1, "a second container was launched"


@pytest.mark.real_sandbox
def test_r09_a_changed_head_revision_starts_a_new_run(runner, policy, make_stub):
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    pol = policy()
    a = runner.run(fx.build_pr(runner.tmp, "valid_fix").path, pol, ref)
    b = runner.run(fx.build_pr(runner.tmp, "cosmetic_fix").path, pol, ref)
    assert a.run_id != b.run_id
    assert len(b.docker_runs()) == 2


@pytest.mark.real_sandbox
def test_r09_a_changed_policy_starts_a_new_run(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    a = runner.run(pr.path, policy(), ref)
    b = runner.run(pr.path, policy(step_timeout_s=31), ref)
    assert a.run_id != b.run_id


@pytest.mark.real_sandbox
def test_r09_an_identical_trigger_during_a_run_attaches_instead_of_launching(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "hang")
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    pol = policy(step_timeout_s=120)
    first = runner.start(pr.path, pol, ref)
    rid = first.run_id
    end = time.time() + 60
    while time.time() < end and not running_containers(rid):
        time.sleep(0.2)
    assert running_containers(rid), "the first run never started a container"
    second = runner.start(pr.path, pol, ref)
    res2 = second.finish(timeout=30)
    assert res2.run_id == rid and "ATTACHED" in res2.stdout
    assert len(running_containers(rid)) == 1
    assert len(res2.docker_runs()) == 1, "the duplicate trigger launched a second container"
    runner.kill(rid, ref)
    first.finish(timeout=30)


# ---------- complete fingerprint (review correction P1) ----------

def _diff(head):
    return fx.diff_between({"src/shipcalc.py": fx.SRC_BASE}, {"src/shipcalc.py": head})


@pytest.mark.infra
def test_r09_different_diffs_for_the_same_repo_and_number_are_different_triggers(runner, policy, make_stub):
    ref = runner.stub_ref(make_stub())
    a = runner.run(fx.build_diff_only(runner.tmp, "a", _diff(fx.SRC_FIXED)), policy(), ref, shim="unavailable")
    b = runner.run(fx.build_diff_only(runner.tmp, "b", _diff(fx.SRC_COSMETIC)), policy(), ref, shim="unavailable")
    assert a.run_id != b.run_id, "two different diffs collided because their revisions are both null"
    assert "DEDUPLICATED" not in b.stdout


@pytest.mark.infra
def test_r09_identical_diff_only_triggers_are_one_run(runner, policy, make_stub):
    ref = runner.stub_ref(make_stub())
    a = runner.run(fx.build_diff_only(runner.tmp, "a", _diff(fx.SRC_FIXED)), policy(), ref, shim="unavailable")
    b = runner.run(fx.build_diff_only(runner.tmp, "b", _diff(fx.SRC_FIXED)), policy(), ref, shim="unavailable")
    assert b.run_id == a.run_id and "DEDUPLICATED" in b.stdout


@pytest.mark.infra
def test_r09_changed_pr_text_alone_starts_a_new_run(runner, policy, make_stub):
    ref = runner.stub_ref(make_stub())
    a = runner.run(fx.build_diff_only(runner.tmp, "a", _diff(fx.SRC_FIXED), body="first wording"), policy(), ref, shim="unavailable")
    b = runner.run(fx.build_diff_only(runner.tmp, "b", _diff(fx.SRC_FIXED), body="second wording"), policy(), ref, shim="unavailable")
    assert a.run_id != b.run_id, "PR text feeds the model, so a change in it is a different trigger"


@pytest.mark.infra
def test_r09_the_recorded_key_recomputes_from_its_recorded_inputs(runner, policy, make_stub):
    # Changed by the test stage, 2026-11-28 (DRAFT), because docs/spec.md section 5 "Idempotency key" now says: "with exactly the keys
    # `repo_id`, ..., `prompt_version`, `prompt_sha256`, `sandbox_image_digest`" (twelve keys; prompt_sha256 is also a pin field).
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub()), shim="unavailable")
    env = res.envelope()
    inputs = env["idempotency_inputs"]
    assert sorted(inputs) == sorted(["repo_id", "number", "base_sha", "head_sha", "head_tree_sha", "diff_sha256",
                                     "pr_metadata_sha256", "policy_sha256", "model_digest", "prompt_version", "prompt_sha256", "sandbox_image_digest"])
    assert env["idempotency_key"] == hashlib.sha256(canonical(inputs)).hexdigest()
    trig, pins = env["trigger"], env["pins"]
    assert all(inputs[k] == trig[k] for k in ("repo_id", "number", "base_sha", "head_sha", "head_tree_sha", "diff_sha256", "pr_metadata_sha256"))
    assert all(inputs[k] == pins[k] for k in ("policy_sha256", "model_digest", "prompt_version", "prompt_sha256", "sandbox_image_digest"))


@pytest.mark.infra
def test_r09_a_run_that_failed_for_an_environmental_reason_is_not_reused(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    dead = ModelRef("http://127.0.0.1:9", str(runner.model_file))
    a = runner.run(pr.path, policy(), dead, shim="unavailable")
    b = runner.run(pr.path, policy(), dead, shim="unavailable")
    assert "MODEL_UNAVAILABLE" in a.report()["reason_codes"]
    assert b.run_id != a.run_id and "DEDUPLICATED" not in b.stdout, "an outage result was served again after the outage"
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    c = runner.run(pr.path, policy(), ref, shim="unavailable", out=runner.tmp / "o2")
    d = runner.run(pr.path, policy(), ref, shim="unavailable", out=runner.tmp / "o2")
    assert "SANDBOX_UNAVAILABLE" in c.report()["reason_codes"]
    assert d.run_id != c.run_id, "a runtime-outage result was served again after the outage"


@pytest.mark.infra
def test_r09_a_killed_run_is_never_reused(runner, policy, make_stub):
    stub = make_stub([plan(["unit_tests"])], delay=30)
    ref = runner.stub_ref(stub)
    pr = fx.build_pr(runner.tmp, "valid_fix")
    live = runner.start(pr.path, policy(model_timeout_s=60), ref, shim="unavailable")
    rid = live.run_id
    live.wait_for(r"PLANNING", 30)
    time.sleep(1.0)
    runner.kill(rid, ref)
    assert live.finish(timeout=15).returncode == 3
    stub.delay = 0
    again = runner.run(pr.path, policy(model_timeout_s=60), ref, shim="unavailable")
    assert again.run_id != rid and "DEDUPLICATED" not in again.stdout
    assert again.report()["terminal_state"] == "DONE"
