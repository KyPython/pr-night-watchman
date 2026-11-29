"""Regression tests for the corrections KyJahn authorized on 2026-11-28 (Task 9, spec call 9).

R09 prompt identity, R10 a kill that reaches a stalled git or docker call, R16 the raw snapshot outside --out,
R3-1 the .git/config allowlist, R3-3 a pinned abbreviation, R3-7 a relative PR directory, R3-8 a bounded kill lock.
Synthetic fixtures only. No Trap Pack, no network, no paid service.
"""
import fcntl
import json
import os
import re
import stat
import subprocess
import threading
import time
from argparse import Namespace
from pathlib import Path

import pytest

from harness import fixtures as fx
from harness import lifelock
from harness.runner import REAL_DOCKER, running_containers
from harness.stub_model import plan

pytestmark = pytest.mark.infra


def _fetch(root):
    from prnw import intake
    meta, sha = intake.read_metadata(root)
    return intake.fetch(root, meta, sha, 10 ** 7)


# ---------- R09: the prompt version is part of the fingerprint ----------

def _prelude(tmp_path, pr_path, name):
    from prnw import supervisor
    pol = tmp_path / ("policy_%s.json" % name)
    pol.write_text(json.dumps(fx.default_policy()))
    sup = supervisor.Supervisor(Namespace(out=str(tmp_path / ("out_" + name)), pr=str(pr_path), policy=str(pol)))
    sup.prelude()
    return sup


def test_r09_a_changed_prompt_version_is_a_different_trigger(tmp_path, monkeypatch):
    from prnw import model
    pr = fx.build_pr(tmp_path, "valid_fix")
    a = _prelude(tmp_path, pr.path, "a")
    monkeypatch.setattr(model, "PROMPT_VERSION", "v2c")
    b = _prelude(tmp_path, pr.path, "b")
    assert a.inputs.get("prompt_version") == "v2b"
    assert b.inputs.get("prompt_version") == "v2c"
    assert a.key != b.key, "two prompt versions give two different model requests, so they are different triggers"


def test_r09_the_recorded_prompt_version_is_the_one_the_request_is_built_from(tmp_path, monkeypatch):
    from prnw import model
    from prnw import policy as policy_mod
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(fx.default_policy()))
    pol, _, err = policy_mod.load(path)
    assert not err
    meta = {"title": "t", "body": "b"}
    first = model.build_request(meta, ["src/shipcalc.py"], "diff", pol)
    monkeypatch.setattr(model, "PROMPT_VERSION", "v1")
    second = model.build_request(meta, ["src/shipcalc.py"], "diff", pol)
    assert first != second, "the key records the changed version but the request sent to the model is unchanged"


# ---------- R3-1: the repository's own configuration is an allowlist ----------

@pytest.mark.parametrize("key,value", [("alias.x", "!touch /tmp/x"), ("pager.diff", "touch /tmp/x"), ("filter.x.clean", "touch /tmp/x"),
                                       ("merge.x.driver", "touch /tmp/x"),
                                       ("sequence.editor", "touch /tmp/x"), ("core.editor", "touch /tmp/x"),
                                       ("core.repositoryformatversion", "1")])
def test_r3_1_a_configuration_key_that_is_not_on_the_allowlist_is_refused(tmp_path, key, value):
    from prnw import intake
    f = fx.build_pr(tmp_path, "valid_fix")
    fx.git(f.path / "repo", "config", key, value)
    with pytest.raises(intake.MalformedMetadata):
        _fetch(f.path)


def test_r3_1_the_configuration_git_writes_at_init_is_accepted(tmp_path):
    f = fx.build_pr(tmp_path, "valid_fix")
    assert _fetch(f.path).head_tree_sha


# ---------- R3-3: the abbreviation setting cannot change the diff hash ----------

def test_r3_3_core_abbrev_in_the_repository_cannot_change_the_diff_hash(tmp_path):
    f = fx.build_pr(tmp_path, "valid_fix")
    before = _fetch(f.path).diff_sha256
    fx.git(f.path / "repo", "config", "core.abbrev", "4")
    assert _fetch(f.path).diff_sha256 == before, "the diff bytes depend on a setting inside the hostile repository"


# ---------- R3-7: a relative PR directory ----------

def test_r3_7_fetch_accepts_a_relative_pr_directory(tmp_path, monkeypatch):
    from prnw import intake
    f = fx.build_pr(tmp_path, "valid_fix")
    rel = Path(os.path.relpath(f.path, tmp_path))
    monkeypatch.chdir(tmp_path)
    meta, sha = intake.read_metadata(rel)
    assert intake.fetch(rel, meta, sha, 10 ** 7).head_tree_sha


# ---------- R3-8: the kill command never waits for the lock without a limit ----------

def test_r3_8_a_held_commit_lock_makes_the_kill_command_fail_instead_of_hang(tmp_path):
    from prnw import supervisor
    run_dir = tmp_path / "runs" / "run_held"
    run_dir.mkdir(parents=True)
    lifelock.hold_pid_file(run_dir / "supervisor.pid")
    holder = open(run_dir / "commit.lock", "a+")
    fcntl.flock(holder, fcntl.LOCK_EX)
    box = {}

    def go():
        t = time.monotonic()
        box["rc"] = supervisor.kill_command(Namespace(out=str(tmp_path), run_id="run_held"))
        box["dt"] = time.monotonic() - t

    th = threading.Thread(target=go, daemon=True)
    th.start()
    th.join(8)
    finished = not th.is_alive()
    fcntl.flock(holder, fcntl.LOCK_UN)
    holder.close()
    th.join(5)
    assert finished, "the kill command is still waiting on the lock after 8 s"
    assert box["rc"] == 1 and box["dt"] < 5
    assert not (run_dir / "kill.request").exists()


# ---------- R10: a kill reaches a stalled git or docker call ----------

def _stalling_tool(directory, name, mark):
    directory.mkdir(parents=True, exist_ok=True)
    tool = directory / name
    if name == "git":
        body = '#!/bin/sh\necho $$ > "%s"\nexec sleep 120\n' % mark
    else:
        body = ('#!/bin/sh\nif [ "$1" = "image" ] && [ "$2" = "inspect" ]; then\n  echo $$ > "%s"\n  exec sleep 120\nfi\n'
                'exec "%s" "$@"\n') % (mark, REAL_DOCKER)
    tool.write_text(body)
    tool.chmod(0o755)
    return directory


def _wait_for(path, seconds, what):
    end = time.time() + seconds
    while time.time() < end:
        if path.exists() and path.read_text().strip():
            return int(path.read_text().strip())
        time.sleep(0.05)
    raise AssertionError(what)


def _gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


@pytest.mark.real_sandbox
def test_r10_a_kill_ends_a_run_that_is_stalled_inside_a_git_call(runner, policy, make_stub, tmp_path):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    mark = tmp_path / "git.mark"
    stub = _stalling_tool(tmp_path / "stallbin", "git", mark)
    path = os.pathsep.join([str(stub), runner.env(ref)["PATH"]])
    live = runner.start(pr.path, policy(), ref, extra_env={"PATH": path})
    pid = _wait_for(mark, 20, "the supervisor never reached a git call")
    runs = list((runner.out / "runs").glob("run_*")) if (runner.out / "runs").exists() else []
    assert len(runs) == 1, "a run that is stalled in intake cannot be found by the kill command"
    p, t0, t1 = runner.kill(runs[0].name, ref)
    assert p.returncode == 0 and "KILL_ACKNOWLEDGED" in p.stdout, (p.stdout, p.stderr)
    assert t1 - t0 < 5
    res = live.finish(timeout=15)
    assert res.returncode == 3 and time.time() - t1 < 10, "the run did not end KILLED within 10 s of the kill"
    assert _gone(pid), "the stalled git process is still running"
    assert runner.verify(runs[0] / "trace.jsonl")[0] == 0
    assert '"terminal_state":"KILLED"' in (runs[0] / "trace.jsonl").read_text()


@pytest.mark.real_sandbox
def test_r10_a_kill_ends_a_run_that_is_stalled_inside_a_docker_call(runner, policy, make_stub, tmp_path):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    mark = tmp_path / "docker.mark"
    stub = _stalling_tool(tmp_path / "stallbin", "docker", mark)
    path = os.pathsep.join([str(stub), runner.env(ref)["PATH"]])
    live = runner.start(pr.path, policy(), ref, extra_env={"PATH": path})
    pid = _wait_for(mark, 60, "the supervisor never reached the image check")
    rid = live.run_id
    p, t0, t1 = runner.kill(rid, ref)
    assert p.returncode == 0 and "KILL_ACKNOWLEDGED" in p.stdout, (p.stdout, p.stderr)
    assert t1 - t0 < 5
    res = live.finish(timeout=15)
    assert res.returncode == 3 and time.time() - t1 < 10, "the run did not end KILLED within 10 s of the kill"
    assert _gone(pid), "the stalled docker process is still running"
    assert runner.verify(runner.out / "runs" / rid / "trace.jsonl")[0] == 0


# ---------- R16: nothing raw from the pull request under --out ----------

AUDIT_NAMES = re.compile(r"^(trace\.jsonl|report\.json|supervisor\.pid|kill\.request|commit\.lock|work_dir|[0-9a-f]{64}\.(json|lock)|"
                         r"[0-9a-f]{64}\.json\.tmp\d+|report\.json\.tmp\d+|work_dir\.tmp\d+)$")


def _raw_files(out):
    return [str(p.relative_to(out)) for p in Path(out).rglob("*") if p.is_file() and not AUDIT_NAMES.match(p.name)]


@pytest.mark.real_sandbox
def test_r16_while_a_check_runs_nothing_raw_from_the_pr_is_under_out(runner, policy, make_stub, tmp_path):
    pr = fx.build_pr(runner.tmp, "hang")
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    work = tmp_path / "work"
    work.mkdir(mode=0o700)
    live = runner.start(pr.path, policy(step_timeout_s=120), ref, extra_env={"PRNW_WORK_DIR": str(work)})
    rid = live.run_id
    end = time.time() + 60
    while time.time() < end and not running_containers(rid):
        time.sleep(0.2)
    assert running_containers(rid), "the check never started"
    assert _raw_files(runner.out) == [], "raw files under --out during the run: %s" % _raw_files(runner.out)
    assert any(p.name == "shipcalc.py" for p in work.rglob("*")), "the snapshot is not under the configured work directory"
    for p in work.iterdir():
        assert stat.S_IMODE(p.stat().st_mode) == 0o700, "the per-run work directory is not private"
    runner.kill(rid, ref)
    live.finish(timeout=30)
    assert _raw_files(runner.out) == []
    assert list(work.iterdir()) == [], "the snapshot was not removed when the run ended"


@pytest.mark.real_sandbox
def test_r16_a_normal_run_still_executes_its_check_from_the_relocated_snapshot(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])))
    assert res.returncode == 0 and res.report()["outcome"] == "CHECKS-PASSED"
    assert res.report()["checks"]["executed"][0]["exit_code"] == 0
    assert _raw_files(runner.out) == []


# ---------- R4-1: large input to a child that is slow to read it ----------

def test_r4_1_a_child_that_reads_its_input_late_still_receives_all_of_it():
    from prnw import proc
    data = b"x" * 2_000_000
    r = proc.run(["sh", "-c", "sleep 0.3; cat"], input=data, timeout=20, cancellable=False)
    assert r.returncode == 0 and r.stdout == data


def test_r4_1_a_snapshot_of_a_large_tree_is_written(tmp_path):
    from test_hardening_round2 import _tree_pr
    from prnw import intake
    entries = [(b"100644", b"d%02d/f%05d.txt" % (i % 50, i), b"%d\n" % i) for i in range(6000)]
    root = _tree_pr(tmp_path, entries)
    intake.export_snapshot(_fetch(root), tmp_path / "snap")
    assert sum(1 for p in (tmp_path / "snap").rglob("*") if p.is_file()) == 6000


# ---------- R4-2: a repository setting cannot hide a submodule change ----------

def test_r4_2_ignore_submodules_in_the_repository_cannot_hide_a_gitlink_change(tmp_path):
    from test_hardening_round2 import _tree_pr
    from prnw import intake
    root = _tree_pr(tmp_path, [(b"100644", b"src/a.py", b"x = 1\n")])
    repo = root / "repo"
    env = dict(os.environ, **fx.GIT_ENV)
    g = lambda *a, **k: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, env=env, check=True, **k)  # noqa: E731
    tree = g("rev-parse", "pr^{tree}").stdout.decode().strip()
    listing = g("ls-tree", tree).stdout + b"160000 commit " + b"1" * 40 + b"\tvendor\n"
    new_tree = g("mktree", input=listing).stdout.decode().strip()
    head = g("commit-tree", new_tree, "-p", "pr", "-m", "gitlink").stdout.decode().strip()
    g("branch", "-f", "pr", head)
    plain = _fetch(root).changed_paths
    fx.git(repo, "config", "diff.ignoreSubmodules", "all")
    hostile = _fetch(root)
    assert "vendor" in plain and hostile.changed_paths == plain, "a repository setting hid a changed path"


# ---------- R4-3: a hung container client does not hold a killed run ----------

@pytest.mark.real_sandbox
def test_r4_3_a_kill_ends_a_run_whose_docker_run_client_hangs(runner, policy, make_stub, tmp_path):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    mark = tmp_path / "run.mark"
    bindir = tmp_path / "hangbin"
    bindir.mkdir()
    tool = bindir / "docker"
    tool.write_text('#!/bin/sh\ncase "$1" in\n  run) echo $$ > "%s"; trap "" TERM; exec sleep 120;;\n  rm|ps) exec sleep 120;;\nesac\n'
                    'exec "%s" "$@"\n' % (mark, REAL_DOCKER))
    tool.chmod(0o755)
    path = os.pathsep.join([str(bindir), runner.env(ref)["PATH"]])
    live = runner.start(pr.path, policy(), ref, extra_env={"PATH": path})
    rid = live.run_id
    pid = _wait_for(mark, 60, "the supervisor never started the container client")
    t_kill = time.time()
    (runner.out / "runs" / rid / "kill.request").write_text('{"reason": "test"}')
    res = live.finish(timeout=20)
    assert res.returncode == 3 and time.time() - t_kill < 10, "the run did not end KILLED within 10 s of the kill request"
    assert _gone(pid), "the hung docker run client is still running"


# ---------- audit 4: the kill command's own bounds add up to less than 5 s ----------

def test_audit4_the_kill_command_returns_within_5_s_when_the_lock_is_slow_and_the_runtime_hangs(tmp_path, monkeypatch):
    from prnw import sandbox, supervisor
    monkeypatch.setattr(sandbox, "LABEL_TIMEOUT_S", sandbox.LABEL_TIMEOUT_S)  # restored after the test
    bindir = tmp_path / "hangbin"
    bindir.mkdir()
    (bindir / "docker").write_text("#!/bin/sh\nexec sleep 30\n")
    (bindir / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    run_dir = tmp_path / "runs" / "run_slow"
    run_dir.mkdir(parents=True)
    lifelock.hold_pid_file(run_dir / "supervisor.pid")
    holder = open(run_dir / "commit.lock", "a+")
    fcntl.flock(holder, fcntl.LOCK_EX)
    threading.Timer(2.8, lambda: (fcntl.flock(holder, fcntl.LOCK_UN), holder.close())).start()
    t = time.monotonic()
    rc = supervisor.kill_command(Namespace(out=str(tmp_path), run_id="run_slow"))
    took = time.monotonic() - t
    assert took < 5, "the kill command took %.1f s" % took
    assert rc in (0, 1)


# ---------- R5-1: a kill during a check's own timeout cleanup, with a hung runtime ----------

@pytest.mark.real_sandbox
def test_r5_1_a_kill_during_timeout_cleanup_ends_the_run_within_10_s(runner, policy, make_stub, tmp_path):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    mark = tmp_path / "run.mark"
    bindir = tmp_path / "hangbin"
    bindir.mkdir()
    (bindir / "docker").write_text('#!/bin/sh\ncase "$1" in\n  run) echo $$ > "%s"; exec sleep 120;;\n  rm|ps|inspect) exec sleep 120;;\nesac\n'
                                   'exec "%s" "$@"\n' % (mark, REAL_DOCKER))
    (bindir / "docker").chmod(0o755)
    path = os.pathsep.join([str(bindir), runner.env(ref)["PATH"]])
    live = runner.start(pr.path, policy(step_timeout_s=2), ref, extra_env={"PATH": path})
    rid = live.run_id
    _wait_for(mark, 60, "the supervisor never started the container client")
    time.sleep(2.6)  # the check's own timeout has fired and its cleanup is waiting on the hung runtime
    t_kill = time.time()
    (runner.out / "runs" / rid / "kill.request").write_text('{"reason": "test"}')
    res = live.finish(timeout=30)
    took = time.time() - t_kill
    assert res.returncode == 3, (res.returncode, res.stdout[-400:])
    assert took < 10, "the killed run exited %.1f s after the request" % took


# ---------- R5-2: a grandchild that keeps the pipes open ----------

def test_r5_2_a_grandchild_holding_the_pipes_does_not_hold_the_call():
    from prnw import proc
    t = time.monotonic()
    r = proc.run(["sh", "-c", "sleep 30 & echo done"], timeout=20, cancellable=False)
    assert time.monotonic() - t < 4, "the call waited for a grandchild that kept the output pipes open"
    assert r.stdout.strip() == b"done"


# ---------- R5-4: the submodule diff format is fixed ----------

def _gitlink_pr(tmp_path):
    from test_hardening_round2 import _tree_pr
    root = _tree_pr(tmp_path, [(b"100644", b"src/a.py", b"x = 1\n")])
    repo = root / "repo"
    env = dict(os.environ, **fx.GIT_ENV)
    g = lambda *a, **k: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, env=env, check=True, **k)  # noqa: E731
    for digit, branch in ((b"1", "main"), (b"2", "pr")):
        tree = g("rev-parse", branch + "^{tree}").stdout.decode().strip()
        listing = g("ls-tree", tree).stdout + b"160000 commit " + digit * 40 + b"\tvendor\n"
        new_tree = g("mktree", input=listing).stdout.decode().strip()
        head = g("commit-tree", new_tree, "-p", branch, "-m", "gitlink").stdout.decode().strip()
        g("update-ref", "refs/heads/" + branch, head)
    return root


@pytest.mark.parametrize("fmt", ["log", "diff"])
def test_r5_4_diff_submodule_in_the_repository_cannot_change_the_diff_hash(tmp_path, fmt):
    root = _gitlink_pr(tmp_path)
    before = _fetch(root)
    assert "vendor" in before.changed_paths
    fx.git(root / "repo", "config", "diff.submodule", fmt)
    assert _fetch(root).diff_sha256 == before.diff_sha256, "a repository setting changed the diff bytes of a submodule change"
