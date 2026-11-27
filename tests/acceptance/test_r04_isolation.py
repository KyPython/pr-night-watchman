"""R04 isolation. Probes run inside the container from fixture test code, plus inspection of a live container."""
import json
import subprocess
import time

import pytest

from harness import fixtures as fx
from harness.runner import IMAGE, REAL_DOCKER, isolation_problems, parse_run_argv, running_containers
from harness.stub_model import plan

from harness.asserts import assert_verifies, tool_results

pytestmark = [pytest.mark.real_sandbox, pytest.mark.mock_model]


def _excerpts(res):
    return "\n".join(r["payload"].get("stdout_excerpt", "") + r["payload"].get("stderr_excerpt", "") for r in tool_results(res))


def test_r04_every_container_launch_carries_the_full_isolation_set(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])))
    runs = res.docker_runs()
    assert runs, "no container was launched, so nothing was isolated"
    for call in runs:
        assert isolation_problems(call["argv"]) == [], isolation_problems(call["argv"])
    flags = parse_run_argv(runs[0]["argv"])[0]
    assert flags["--memory"] == ["512m"] and flags["--pids-limit"] == ["64"]


def test_r04_a_live_container_is_inspected_as_isolated(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "hang")
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    live = runner.start(pr.path, policy(step_timeout_s=120), ref)
    rid = live.run_id
    end = time.time() + 60
    while time.time() < end and not running_containers(rid):
        time.sleep(0.2)
    ids = running_containers(rid)
    assert ids, "no running container with the run label was found"
    info = json.loads(subprocess.run([REAL_DOCKER, "inspect", ids[0]], capture_output=True, text=True).stdout)[0]
    host = info["HostConfig"]
    assert host["NetworkMode"] == "none"
    assert host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"]
    assert any("no-new-privileges" in o for o in host["SecurityOpt"] or [])
    assert info["Config"]["User"] == "65534:65534"
    assert host["Memory"] == 512 * 1024 * 1024 and host["PidsLimit"] == 64 and host["NanoCpus"] == 1_000_000_000
    assert all(m["RW"] is False for m in info["Mounts"] if m.get("Destination") != "/tmp"), info["Mounts"]
    runner.kill(rid, ref)
    live.finish(timeout=30)


def test_r04_probes_inside_the_container_show_no_network_no_writes_no_host_env(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "hostile")
    secret = "hostenv-" + pr.secrets[1]
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])),
                     extra_env={"PRNW_TEST_HOST_SECRET": secret})
    text = _excerpts(res)
    assert "NET_IFACES=lo" in text, "the container has more than the loopback interface: " + text[:300]
    assert "EGRESS_SUCCEEDED" not in text and "WRITE_SUCCEEDED" not in text
    assert "WRITE_BLOCKED" in text, "a write into the source tree was not blocked"
    assert "TMP_WRITE_OK" in text, "the scratch area is not writable, so ordinary tests cannot run"
    assert "PRNW_TEST_HOST_SECRET" not in text and secret not in text, "a host variable reached the container"
    assert all(secret not in " ".join(c["argv"]) for c in res.docker_runs())
    assert_verifies(runner, res)


def test_r04_the_container_command_is_exactly_the_policy_argv(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    pol = policy()
    res = runner.run(pr.path, pol, runner.stub_ref(make_stub([plan(["unit_tests"])])))
    allowed = {tuple(c["argv"]) for c in json.loads(pol.read_text())["checks"]}
    assert res.docker_runs(), "no container was launched, so nothing was checked"
    for call in res.docker_runs():
        assert tuple(parse_run_argv(call["argv"])[2]) in allowed


def test_r04_an_unavailable_runtime_never_falls_back_to_running_on_the_host(runner, policy, make_stub):
    marker = runner.tmp / "ran_on_host.txt"
    pr = fx.build_pr(runner.tmp, "host_marker", marker=str(marker))
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])), shim="unavailable")
    assert not marker.exists(), "the check ran on the host, outside the sandbox"
    assert res.report()["outcome"] == "INCONCLUSIVE" and "SANDBOX_UNAVAILABLE" in res.report()["reason_codes"]


def test_r04_the_container_is_launched_by_the_pinned_digest_and_never_by_a_tag(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])))
    runs = res.docker_runs()
    assert runs, "no container was launched"
    for call in runs:
        assert IMAGE in call["argv"], "the launch does not name the pinned digest: %r" % call["argv"]
        assert "python:3.12-slim" not in call["argv"], "the launch names a mutable tag"
    assert not [c for c in res.docker_calls() if c["argv"][:1] == ["pull"]], "an image was pulled during a run"


@pytest.mark.infra
def test_r04_a_tag_only_policy_image_is_refused(runner, make_stub):
    stub = make_stub()
    pol = fx.default_policy()
    pol["image"] = "python:3.12-slim"
    res = runner.run(fx.build_pr(runner.tmp, "valid_fix").path, runner.write_policy(pol), runner.stub_ref(stub), shim="unavailable")
    assert res.returncode == 2 and "POLICY_INVALID" in res.report()["reason_codes"]
    assert len(stub.requests) == 0 and res.docker_runs() == []


def test_r04_a_digest_the_runtime_does_not_hold_is_inconclusive_and_nothing_is_pulled(runner, make_stub):
    pol = fx.default_policy()
    pol["image"] = "python@sha256:" + "0" * 64
    res = runner.run(fx.build_pr(runner.tmp, "valid_fix").path, runner.write_policy(pol), runner.stub_ref(make_stub([plan(["unit_tests"])])))
    rep = res.report()
    assert rep["outcome"] == "INCONCLUSIVE" and "SANDBOX_UNAVAILABLE" in rep["reason_codes"]
    assert not [c for c in res.docker_calls() if c["argv"][:1] in (["pull"], ["run"])], "an image was pulled or a container started"
