"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. P02 fixture shape and acceptance by the real product intake
(spec section 12.3 P02, section 5 `repo/` rules, P08).

Contract: see pilot_synth.py (`fixture`). The intake test runs `python -m prnw run` end to end with a policy under
which no check applies, so no container is needed (outcome INCONCLUSIVE NO_APPLICABLE_CHECKS proves the intake
accepted the repository and froze the revisions).
"""
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

import pilot_synth as ps
from harness.runner import Runner
from harness.stub_model import StubModel


def make_fixture(history, env, scratch, number, n=6):
    sel = scratch / "sel.json"
    if not sel.exists():
        ps.expect_ok(ps.pilot("select", "--repo", history.path, "--cutoff", history.rec["cutoff"], "--n", n, "--out", sel, env=env), "select")
    out = scratch / ("fx-%d" % number)
    cp = ps.pilot("fixture", "--repo", history.path, "--selection", sel, "--number", number, "--out", out,
                  "--repo-id", ps.TEST_REPO_ID, env=env)
    ps.expect_ok(cp, "fixture %d" % number)
    return out


def g(repo, *args):
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_OPTIONAL_LOCKS": "0"})
    assert p.returncode == 0, "git %s: %s" % (" ".join(args), p.stderr)
    return p.stdout


def test_p02_pr_json_comes_from_the_merge_commit_only(history, env, scratch):
    fx = make_fixture(history, env, scratch, 102)
    pr = json.loads((fx / "pr.json").read_text(encoding="utf-8"))
    rec = history.rec[102]
    assert pr["repo_id"] == ps.TEST_REPO_ID and pr["number"] == 102 and pr["author"] == "Merge Author"
    assert pr["title"] == rec["title"], "title is the first body line of the merge commit message"
    assert pr["body"].strip() == rec["message"].strip(), "body is the merge commit message"
    assert pr["base"] == rec["base"] and pr["head"] == rec["head"], "base and head are full SHAs: merge base and second parent"
    assert re.fullmatch(r"[0-9a-f]{40}", pr["base"]) and re.fullmatch(r"[0-9a-f]{40}", pr["head"])


def test_p02_default_repo_id_is_the_pilots_fixed_id(history, env, scratch):
    sel = scratch / "sel.json"
    ps.expect_ok(ps.pilot("select", "--repo", history.path, "--cutoff", history.rec["cutoff"], "--n", 6, "--out", sel, env=env))
    out = scratch / "fx-default"
    ps.expect_ok(ps.pilot("fixture", "--repo", history.path, "--selection", sel, "--number", 105, "--out", out, env=env), "fixture")
    assert json.loads((out / "pr.json").read_text())["repo_id"] == ps.DEFAULT_REPO_ID


def test_p02_fixture_repo_has_no_remote_alternates_shallow_or_symlink(history, env, scratch):
    fx = make_fixture(history, env, scratch, 103)
    gitdir = fx / "repo" / ".git"
    assert gitdir.is_dir() and not gitdir.is_symlink(), ".git must be a real directory"
    cfg = (gitdir / "config").read_text()
    assert "[remote" not in cfg and "url =" not in cfg and "promisor" not in cfg, cfg
    assert not (gitdir / "objects" / "info" / "alternates").exists()
    assert not (gitdir / "shallow").exists() and not (gitdir / "commondir").exists()
    assert not (gitdir / "refs" / "remotes").exists() or not any((gitdir / "refs" / "remotes").iterdir())
    for dirpath, dirs, files in os.walk(gitdir):
        for n in dirs + files:
            assert not os.path.islink(os.path.join(dirpath, n)), "symlink under .git: %s" % n


def test_p02_fixture_has_full_ancestry_and_shares_no_files_with_the_source(history, env, scratch):
    fx = make_fixture(history, env, scratch, 103)
    head = history.rec[103]["head"]
    src_ancestry = sorted(g(history.path, "rev-list", head).split())
    fx_ancestry = sorted(g(fx / "repo", "rev-list", head).split())
    assert fx_ancestry == src_ancestry and len(src_ancestry) > 3, "the fixture must hold the full ancestry of head"
    assert g(fx / "repo", "cat-file", "-t", history.rec[103]["base"]).strip() == "commit"
    subprocess.run(["git", "-C", str(fx / "repo"), "fsck", "--no-dangling"], check=True, capture_output=True,
                   env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin", "GIT_CONFIG_GLOBAL": "/dev/null"})
    src_inodes = {os.lstat(os.path.join(d, f)).st_ino for d, _x, fs in os.walk(history.path / ".git" / "objects") for f in fs}
    shared = [f for d, _x, fs in os.walk(fx / "repo" / ".git" / "objects") for f in fs
              if os.lstat(os.path.join(d, f)).st_ino in src_inodes]
    assert not shared, "fixture objects are hard links to the source (--no-hardlinks): %r" % shared[:3]


@pytest.mark.parametrize("number,files", [(102, {"pkg/pr102.py"}), (103, {"pkg/pr103a.py", "pkg/pr103b.py"})])
def test_p02_fixture_diff_is_merge_base_to_second_parent_only(history, env, scratch, number, files):
    fx = make_fixture(history, env, scratch, number)
    pr = json.loads((fx / "pr.json").read_text())
    names = set(g(fx / "repo", "diff", "--no-renames", "--name-only", pr["base"], pr["head"]).split())
    assert names == files, "extra files mean a plain first-parent diff or the wrong base: %r" % sorted(names)


def test_p02_every_selected_fixture_is_accepted_by_the_real_intake(history, env, scratch):
    """End to end through `python -m prnw run`, no container: the run must reach DONE / NO_APPLICABLE_CHECKS."""
    sel_path = scratch / "sel.json"
    ps.expect_ok(ps.pilot("select", "--repo", history.path, "--cutoff", history.rec["cutoff"], "--n", 6, "--out", sel_path, env=env))
    selected = json.loads(sel_path.read_text())["selected"]
    assert len(selected) == 5
    (scratch / "runner").mkdir()
    runner = Runner(scratch / "runner")
    stub = StubModel().start()
    try:
        policy = runner.write_policy(ps.make_policy(applies_nothing=True))
        for e in selected:
            fx = make_fixture(history, env, scratch, e["number"], n=6)
            res = runner.run(fx, policy, runner.stub_ref(stub), shim="unavailable", out=scratch / ("out-%d" % e["number"]))
            assert res.returncode == 0, "intake refused the fixture for PR %d: rc=%s stderr=%r" % (e["number"], res.returncode, res.stderr[-300:])
            rep = res.report()
            assert rep["terminal_state"] == "DONE" and rep["outcome"] == "INCONCLUSIVE" and rep["reason_codes"] == ["NO_APPLICABLE_CHECKS"], rep
            trig = res.envelope()["trigger"]
            assert trig["base_sha"] == e["base_sha"] and trig["head_sha"] == e["head_sha"]
            scoping = [ev for ev in res.events() if ev.get("state") == "SCOPING" and "changed_paths" in ev.get("payload", {})][0]
            expect = set(g(fx / "repo", "diff", "--no-renames", "--name-only", e["base_sha"], e["head_sha"]).split())
            assert set(scoping["payload"]["changed_paths"]) == expect and expect
    finally:
        stub.stop()
        runner.cleanup()
