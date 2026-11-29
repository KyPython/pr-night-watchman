"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. P01 isolation and the P06 location rule (spec section 12.3).

The synthetic repository stands in for the live LamportLogic checkout. Nothing here names, reads or runs anything in a
real LamportLogic clone. Contract: see pilot_synth.py.
"""
import json
import os
import stat
from pathlib import Path

import pytest

import pilot_synth as ps


def norm(p):
    return {str(p), os.path.realpath(p)}


def names_source(entry, source):
    blob = json.dumps(entry)
    return any(s in blob for s in norm(source))


# ---- the pilot's own read-only commands never write to the source -------------------------------------------
def test_p01_select_and_fixture_leave_the_source_byte_identical(history, env, scratch):
    before = ps.fingerprint(history.path)
    sel = scratch / "sel.json"
    ps.expect_ok(ps.pilot("select", "--repo", history.path, "--cutoff", history.rec["cutoff"], "--n", 4, "--out", sel, env=env))
    ps.expect_ok(ps.pilot("fixture", "--repo", history.path, "--selection", sel, "--number", 105, "--out", scratch / "fx",
                          "--repo-id", ps.TEST_REPO_ID, env=env))
    after = ps.fingerprint(history.path)
    assert after == before, "the source changed (refs, objects, files, locks or index): %r" % ps.diff_fingerprints(before, after)


# ---- refusals ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("where", ["inside_this_repo_work_tree", "inside_the_source_work_tree"])
def test_p01_p06_refuses_a_results_dir_inside_a_git_work_tree_and_writes_nothing(history, env, scratch, where, tmp_path):
    results = (tmp_path / "results") if where == "inside_this_repo_work_tree" else (history.path / "results")
    assert ps.subprocess.run(["git", "-C", str(results.parent), "rev-parse", "--is-inside-work-tree"], capture_output=True).returncode == 0, \
        "FIXTURE BUG: %s is not inside a git work tree" % results.parent
    policy = scratch / "policy.json"
    policy.write_text(json.dumps(ps.make_policy()))
    before = ps.fingerprint(history.path)
    cp = ps.pilot("run", "--source", history.path, "--cutoff", history.rec["cutoff"], "--n", 4, "--policy", policy,
                  "--results", results, "--repo-id", ps.TEST_REPO_ID, env=env)
    assert cp.returncode == 2 and "RESULTS_DIR_IN_GIT_WORKTREE" in cp.stdout + cp.stderr, ps.tail(cp)
    assert not results.exists() or not any(results.iterdir()), "the pilot wrote into a git work tree"
    assert ps.fingerprint(history.path) == before if where == "inside_this_repo_work_tree" else True


def test_p01_missing_cutoff_stops_and_does_not_fetch_from_a_remote(scratch, env):
    """The source is stale: its own `origin` has the cut-off commit, the source has not. The pilot must stop, not fetch."""
    upstream = ps.build_history(scratch / "upstream")
    stale = scratch / "stale"
    ps.subprocess.run(["git", "clone", "-q", str(upstream.path), str(stale)], check=True, capture_output=True,
                      env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin", "GIT_CONFIG_GLOBAL": "/dev/null"})
    genv = {"PATH": "/usr/bin:/bin:/opt/homebrew/bin", "GIT_CONFIG_GLOBAL": "/dev/null"}
    refs = ps.subprocess.run(["git", "-C", str(stale), "for-each-ref", "--format=%(refname)", "refs/remotes"], capture_output=True,
                             text=True, env=genv).stdout.split()
    for ref in refs:
        ps.subprocess.run(["git", "-C", str(stale), "update-ref", "-d", ref], check=True, capture_output=True, env=genv)
    for cmd in (["reset", "-q", "--hard", upstream.rec[102]["merge"]], ["reflog", "expire", "--expire=now", "--all"],
                ["gc", "-q", "--prune=now"]):
        ps.subprocess.run(["git", "-C", str(stale), *cmd], check=True, capture_output=True, env=genv)
    cutoff = upstream.rec["cutoff"]
    probe = ps.subprocess.run(["git", "-C", str(stale), "cat-file", "-e", cutoff], capture_output=True)
    assert probe.returncode != 0, "FIXTURE BUG: the stale source already has the cut-off"
    policy = scratch / "policy.json"
    policy.write_text(json.dumps(ps.make_policy()))
    results = scratch / "results"
    up_before = ps.fingerprint(upstream.path)
    cp = ps.pilot("run", "--source", stale, "--cutoff", cutoff, "--n", 2, "--policy", policy, "--results", results,
                  "--repo-id", ps.TEST_REPO_ID, env=env)
    assert cp.returncode == 4 and "CUTOFF_NOT_FOUND" in cp.stdout + cp.stderr, ps.tail(cp)
    for dirpath, dirs, _f in os.walk(results):
        for d in list(dirs):
            if d.endswith(".git") or d == "repo":
                probe = ps.subprocess.run(["git", "-C", os.path.join(dirpath, d), "cat-file", "-e", cutoff], capture_output=True)
                assert probe.returncode != 0, "the pilot fetched the cut-off into %s" % os.path.join(dirpath, d)
    assert ps.fingerprint(upstream.path) == up_before


# ---- a full run -----------------------------------------------------------------------------------------------
def test_p01_full_run_leaves_the_source_unchanged(mixed_run):
    r = mixed_run().require_ok()
    assert r.after == r.before, "the source changed during the run: %r" % ps.diff_fingerprints(r.before, r.after)


def test_p01_command_log_has_exactly_one_command_naming_the_source_and_it_is_the_clone(mixed_run):
    r = mixed_run().require_ok()
    log = r.doc["command_log"]
    naming = [e for e in log if names_source(e, r.source.path)]
    assert len(naming) == 1, "exactly one command may name the source path, got %d: %r" % (len(naming), naming)
    argv = naming[0]["argv"]
    assert argv[0] == "git" and "clone" in argv and "--no-hardlinks" in argv, argv
    assert str(naming[0].get("env", {}).get("GIT_OPTIONAL_LOCKS")) == "0", "git must run with GIT_OPTIONAL_LOCKS=0"
    for banned in ("status", "gc", "fetch", "checkout", "pull", "push", "remote", "worktree"):
        assert banned not in argv, "%s must not be run against the source" % banned
    assert not any("pnpm" in json.dumps(e) or '"node"' in json.dumps(e) for e in log), "no LamportLogic script may run"


def test_p01_mirror_is_read_only_and_shares_no_files_with_the_source(mixed_run):
    r = mixed_run().require_ok()
    mirror = r.results / "mirror.git"
    assert mirror.is_dir(), "the read-only clone must be at <results>/mirror.git"
    writable = []
    for dirpath, dirs, files in os.walk(mirror):
        for n in dirs + files:
            p = os.path.join(dirpath, n)
            if not os.path.islink(p) and os.lstat(p).st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH):
                writable.append(p)
    assert os.lstat(mirror).st_mode & stat.S_IWUSR == 0
    assert not writable, "the mirror must be made read-only; writable: %r" % writable[:3]
    src_inodes = {os.lstat(os.path.join(d, f)).st_ino for d, _x, fs in os.walk(r.source.path / ".git" / "objects") for f in fs}
    shared = [f for d, _x, fs in os.walk(mirror / "objects") for f in fs if os.lstat(os.path.join(d, f)).st_ino in src_inodes]
    assert not shared, "the mirror hard-links the source's objects"


def test_p01_the_only_paths_handed_to_prnw_are_under_the_results_dir(mixed_run):
    r = mixed_run().require_ok()
    calls = [e for e in r.doc["command_log"] if "-m" in e["argv"] and "prnw" in e["argv"]]
    assert len(calls) >= 4
    results = os.path.realpath(r.results)
    for e in calls:
        argv = e["argv"]
        for flag in ("--pr", "--out"):
            if flag in argv:
                path = os.path.realpath(argv[argv.index(flag) + 1])
                assert path.startswith(results + os.sep), "%s %s is outside the pilot work area" % (flag, path)
                assert not any(path.startswith(s) for s in norm(r.source.path)), "prnw was handed a path in the source"
        assert not names_source(e, r.source.path)
