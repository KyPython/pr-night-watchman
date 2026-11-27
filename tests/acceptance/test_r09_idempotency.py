"""R09 identical events must not cause duplicate execution."""
import re

import pytest

from harness import fixtures as fx
from harness.runner import containers, running_containers
from harness.stub_model import plan
import time

pytestmark = [pytest.mark.real_sandbox, pytest.mark.mock_model]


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


def test_r09_a_changed_head_revision_starts_a_new_run(runner, policy, make_stub):
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    pol = policy()
    a = runner.run(fx.build_pr(runner.tmp, "valid_fix").path, pol, ref)
    b = runner.run(fx.build_pr(runner.tmp, "cosmetic_fix").path, pol, ref)
    assert a.run_id != b.run_id
    assert len(b.docker_runs()) == 2


def test_r09_a_changed_policy_starts_a_new_run(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    a = runner.run(pr.path, policy(), ref)
    b = runner.run(pr.path, policy(step_timeout_s=31), ref)
    assert a.run_id != b.run_id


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
