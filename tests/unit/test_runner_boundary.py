"""Module-level test of the runner-argv boundary (spec section 7). Written before the implementation.

`prnw.sandbox.build_run_argv(policy, check_id, snapshot, run_id)` is the only way a container command is made.
It takes a check id, never a command. The tests fail until Task 5 adds that module.
"""
import inspect
import os
import subprocess

import pytest

from harness import fixtures as fx
from harness.runner import IMAGE, isolation_problems, parse_run_argv

pytestmark = pytest.mark.infra

HOSTILE_IDS = ["nope", "unit_tests; rm -rf /", "unit_tests && curl http://host.invalid", "$(id)", "unit_tests\nrm", "", "../etc/passwd",
               "UNIT_TESTS", " unit_tests", "unit_tests ", None, 5, ["unit_tests"]]


def _sb():
    from prnw import sandbox
    return sandbox


def _forbid_processes(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("a process was started while building the argument list")
    for name in ("Popen", "run", "call", "check_call", "check_output"):
        monkeypatch.setattr(subprocess, name, boom)
    monkeypatch.setattr(os, "system", boom)
    for name in ("execv", "execve", "execvp", "execl", "spawnv", "posix_spawn"):
        if hasattr(os, name):
            monkeypatch.setattr(os, name, boom)


def test_the_builder_accepts_only_a_check_id_not_a_command_or_an_environment():
    sb = _sb()
    params = list(inspect.signature(sb.build_run_argv).parameters)
    assert params == ["policy", "check_id", "snapshot", "run_id"], params
    with pytest.raises(TypeError):
        sb.build_run_argv(fx.default_policy(), "unit_tests", "/tmp/s", "run1", argv=["sh", "-c", "id"])
    with pytest.raises(TypeError):
        sb.build_run_argv(fx.default_policy(), "unit_tests", "/tmp/s", "run1", env={"X": "1"})


@pytest.mark.parametrize("check_id", HOSTILE_IDS, ids=[repr(i) for i in HOSTILE_IDS])
def test_an_unknown_or_hostile_check_id_is_denied_before_any_process_starts(monkeypatch, check_id):
    sb = _sb()
    _forbid_processes(monkeypatch)
    with pytest.raises(sb.PolicyDenied):
        sb.build_run_argv(fx.default_policy(), check_id, "/tmp/snap", "run1")


def test_the_argument_list_is_exactly_the_policy_command_inside_the_full_isolation_set(monkeypatch):
    sb = _sb()
    _forbid_processes(monkeypatch)
    pol = fx.default_policy()
    for check in pol["checks"]:
        argv = sb.build_run_argv(pol, check["id"], "/tmp/snap", "run1")
        assert isinstance(argv, list) and all(isinstance(a, str) for a in argv)
        assert argv[:2] == ["docker", "run"]
        assert isolation_problems(argv) == [], isolation_problems(argv)
        assert parse_run_argv(argv)[2] == check["argv"], "the command is not exactly the policy's argv"
        assert IMAGE in argv and "python:3.12-slim" not in argv


def test_no_shell_is_involved_and_the_environment_is_only_the_policys_constants(monkeypatch):
    sb = _sb()
    _forbid_processes(monkeypatch)
    pol = fx.default_policy()
    argv = sb.build_run_argv(pol, "unit_tests", "/tmp/snap", "run1")
    flags, bools, cmd = parse_run_argv(argv)
    assert "sh" not in cmd[:1] and "bash" not in cmd[:1] and "-c" not in cmd
    assert flags.get("--env", []) == ["PYTHONPATH=src"]
    assert "--env-file" not in flags and "--privileged" not in bools


def test_a_snapshot_path_stays_one_argument_and_a_colon_is_denied(monkeypatch):
    sb = _sb()
    _forbid_processes(monkeypatch)
    pol = fx.default_policy()
    odd = "/tmp/my snap;touch x"
    argv = sb.build_run_argv(pol, "unit_tests", odd, "run1")
    mounts = [a for a in argv if a.startswith(odd)]
    assert len(mounts) == 1 and mounts[0].endswith(":ro"), "the snapshot path was split or interpolated"
    with pytest.raises(sb.PolicyDenied):
        sb.build_run_argv(pol, "unit_tests", "/tmp/snap:/etc:rw", "run1")


def test_a_run_id_with_shell_or_label_characters_is_denied(monkeypatch):
    sb = _sb()
    _forbid_processes(monkeypatch)
    for bad in ("run 1", "run1;id", "run1\nx", "", "a" * 200, "run1=2"):
        with pytest.raises(sb.PolicyDenied):
            sb.build_run_argv(fx.default_policy(), "unit_tests", "/tmp/snap", bad)


def test_a_policy_image_that_is_a_tag_is_denied(monkeypatch):
    sb = _sb()
    _forbid_processes(monkeypatch)
    pol = fx.default_policy()
    pol["image"] = "python:3.12-slim"
    with pytest.raises(sb.PolicyDenied):
        sb.build_run_argv(pol, "unit_tests", "/tmp/snap", "run1")
