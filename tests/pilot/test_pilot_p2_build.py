"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. P10 and P11: image build inputs, build record, secrets, isolation.

Contract: p2_synth.py (`pilot/build_image.py build`). The build-plan and record logic is tested in --dry-run mode on a tiny synthetic
repository, with no container command. THE REAL BUILD IS TESTED ONLY AT REPLAY, except the two last tests, which need a local Node
image (PNW_P2_NODE_IMAGE) and public npm for the build step; none is present on this machine, so they fail with MISSING IMAGE.
"""
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

import pytest

import pilot_synth as ps
import p2_synth as p2

BIG = 10 ** 13


class Plan:
    def __init__(self, scratch, pm="pnpm", extra=None):
        self.dir = scratch
        self.synth = p2.node_repo(scratch / "src", pm=pm, extra=extra)
        self.commit = self.synth.rev("HEAD")
        self.pm = pm
        self.record = scratch / "out" / "record.json"
        self.context = scratch / "out" / "context"

    def run(self, env, base=p2.NODE_BASE, pm_version="10.30.3", commit=None, extra_args=(), build_env=None, dry=True, free=True):
        args = ["build", "--mirror", self.synth.path, "--commit", commit or self.commit, "--base-image", base, "--pm", self.pm,
                "--pm-version", pm_version, "--image-name", p2.RECORD_NAME, "--record", self.record, "--context-dir", self.context]
        if dry:
            args.append("--dry-run")
        if free:
            args += ["--host-free-bytes", BIG, "--vm-free-bytes", BIG]
        args += list(extra_args)
        e = dict(env)
        e.update(build_env or {})
        return p2.run_py(p2.BUILD_IMAGE, *args, env=e)

    def rec(self):
        return json.loads(self.record.read_text(encoding="utf-8"))


@pytest.fixture
def plan(scratch):
    return Plan(scratch)


def ok(plan, env, **kw):
    cp = plan.run(env, **kw)
    assert cp.returncode == 0, "dry-run build should exit 0. %s" % ps.tail(cp)
    return plan.rec()


# ---------------------------------------------------------------- P10: the record lists every input with its hash
def test_p10_record_lists_base_digest_pm_version_commit_and_status(plan, env):
    r = ok(plan, env)
    assert r["base_image"] == p2.NODE_BASE
    assert r["commit"] == plan.commit
    assert r["package_manager"]["name"] == "pnpm" and r["package_manager"]["version"] == "10.30.3"
    assert r["dry_run"] is True and r["status"] == "PLANNED"
    for k in ("reported_version", ):
        assert r["package_manager"][k] == "NOT_BUILT", "a dry run must not invent the version the image reports"
    for k in ("image_ref", "image_size_bytes", "duration_s"):
        assert r[k] == "NOT_BUILT", "%s needs a real build; a dry run records NOT_BUILT, not an estimate" % k


def test_p10_inputs_are_hashed_from_git_objects_and_listed_with_blob_ids(plan, env):
    r = ok(plan, env)
    assert r["inputs"] == p2.expected_inputs(plan.synth, plan.commit), \
        "inputs must be the lockfile, workspace file, root and package manifests with SHA-256 and git blob id, sorted by path"
    assert {i["path"] for i in r["inputs"]} == {"package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "packages/a/package.json",
                                                "packages/b/package.json"}


def test_p10_inputs_come_from_the_commit_not_from_a_dirty_work_tree(plan, env):
    (plan.synth.path / "pnpm-lock.yaml").write_text("DIRTY WORK TREE CONTENT\n", encoding="utf-8")
    r = ok(plan, env)
    lock = [i for i in r["inputs"] if i["path"] == "pnpm-lock.yaml"][0]
    assert lock["sha256"] == hashlib.sha256(p2.blob_text(plan.synth, plan.commit, "pnpm-lock.yaml")).hexdigest()
    ctx_lock = (plan.context / "inputs" / "pnpm-lock.yaml").read_bytes()
    assert b"DIRTY" not in ctx_lock, "the context holds work-tree bytes, not the committed blob"


def test_p10_install_is_frozen_filtered_and_scripts_are_disabled(plan, env):
    r = ok(plan, env)
    cmd = r["install_command"]
    assert "--frozen-lockfile" in cmd and "--ignore-scripts" in cmd
    assert any("packages" in a and "*" in a for a in cmd), "the install must be filtered to ./packages/*: %r" % cmd
    for relax in ("--no-frozen-lockfile", "--fix-lockfile", "--force"):
        assert relax not in cmd, "the build must not relax the lockfile (%s)" % relax
    assert r["scripts_disabled"] is True and r["scripts_run"] == []
    dockerfile = (plan.context / "Dockerfile").read_text(encoding="utf-8")
    assert "--ignore-scripts" in dockerfile and "--frozen-lockfile" in dockerfile
    assert dockerfile.count("FROM ") >= 1 and p2.NODE_BASE in dockerfile and "FROM node:" not in dockerfile


def test_p10_npm_projects_use_ci_with_scripts_disabled(scratch, env):
    pl = Plan(scratch, pm="npm")
    r = ok(pl, env, pm_version="10.9.8")
    cmd = r["install_command"]
    assert cmd[:2] == ["npm", "ci"] and "--ignore-scripts" in cmd, cmd
    assert "install" not in cmd
    assert {i["path"] for i in r["inputs"]} == {"package.json", "package-lock.json"}


def test_p10_files_section_hashes_equal_the_files_in_the_context(plan, env):
    r = ok(plan, env)
    for key, rel in (("dockerfile", "Dockerfile"), ("wrapper", "run-check"), ("manifest", "manifest.sha256")):
        f = plan.context / rel
        assert f.is_file(), "context lacks %s" % rel
        assert r["files"][key]["sha256"] == ps.sha256_path(f), "record hash for %s does not match the file" % key
    assert r["files"]["wrapper"]["sha256"] == ps.sha256_path(p2.WRAPPER_SRC), "the context wrapper must be the pilot's wrapper"


def test_p10_manifest_is_sha256sum_format_of_the_inputs(plan, env):
    r = ok(plan, env)
    lines = (plan.context / "manifest.sha256").read_text(encoding="utf-8").splitlines()
    assert lines == ["%s  %s" % (i["sha256"], i["path"]) for i in r["inputs"]]


@pytest.mark.parametrize("what,kw,token", [
    ("tag only base", dict(base="node:22-slim"), "BASE_NOT_PINNED"),
    ("short digest", dict(base="node@sha256:abc123"), "BASE_NOT_PINNED"),
    ("python base", dict(base="python@sha256:" + "d" * 64), "BASE_NOT_PINNED"),
    ("floating pm version", dict(pm_version="latest"), "PM_VERSION_NOT_PINNED"),
    ("range pm version", dict(pm_version="^10.30.3"), "PM_VERSION_NOT_PINNED"),
    ("empty pm version", dict(pm_version=""), "PM_VERSION_NOT_PINNED"),
    ("branch name as commit", dict(commit="main"), "COMMIT_NOT_PINNED"),
    ("abbreviated commit", dict(commit="c55fe2c"), "COMMIT_NOT_PINNED"),
    ("unknown commit", dict(commit="0" * 40), "COMMIT_NOT_PINNED"),
])
def test_p10_unpinned_inputs_are_refused_and_nothing_is_written(what, kw, token, plan, env):
    cp = plan.run(env, **kw)
    assert cp.returncode == 2 and token in text(cp), "%s: expected exit 2 and %s. %s" % (what, token, ps.tail(cp))
    assert not plan.record.exists(), "a refused build must not write a record"


def text(cp):
    return cp.stdout + cp.stderr


def test_p10_a_lockfile_the_install_would_reject_is_not_relaxed_in_the_plan(plan, env):
    """The dry run cannot run the install; the negative build test is replay-only (see the last test). What it can show: a changed
    lockfile changes the recorded hash and the plan never contains a fallback command."""
    a = ok(plan, env)
    plan.synth.commit({"pnpm-lock.yaml": "lockfileVersion: '9.0'\n# CHANGED\n"}, "change lock")
    b = ok(plan, env, commit=plan.synth.rev("HEAD"))
    la = [i for i in a["inputs"] if i["path"] == "pnpm-lock.yaml"][0]["sha256"]
    lb = [i for i in b["inputs"] if i["path"] == "pnpm-lock.yaml"][0]["sha256"]
    assert la != lb
    flat = json.dumps(b["command_log"] + [b["install_command"]])
    assert "--no-frozen-lockfile" not in flat and "--frozen-lockfile" in b["install_command"]


# ---------------------------------------------------------------- P11: secrets, no push, record fields, disk gate
def test_p11_environment_secrets_never_reach_record_context_or_commands(plan, env):
    r = ok(plan, env, build_env={"NPM_TOKEN": p2.SECRET_SENTINEL, "GITHUB_TOKEN": p2.ENV_SENTINEL, "NODE_AUTH_TOKEN": p2.SECRET_SENTINEL})
    blob = json.dumps(r)
    for f in plan.context.rglob("*"):
        if f.is_file():
            blob += f.read_text(encoding="utf-8", errors="replace")
    assert p2.SECRET_SENTINEL not in blob and p2.ENV_SENTINEL not in blob
    for argv in r["command_log"]:
        flat = " ".join(argv)
        assert "--build-arg" not in flat and "--secret" not in flat and "--ssh" not in flat, "a credential channel in %r" % argv


def test_p11_context_holds_only_the_named_files_and_not_the_committed_env_file(plan, env):
    ok(plan, env)
    files = sorted(str(f.relative_to(plan.context)) for f in plan.context.rglob("*") if f.is_file())
    allowed = {"Dockerfile", "run-check", "manifest.sha256"} | {"inputs/" + i for i in
                                                                 ["package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "packages/a/package.json", "packages/b/package.json"]}
    assert set(files) == allowed, "unexpected context files: %r" % sorted(set(files) ^ allowed)
    assert not any(".env" in f for f in files)


def test_p11_a_planted_registry_token_in_npmrc_is_refused(scratch, env):
    pl = Plan(scratch, extra={".npmrc": "//registry.npmjs.org/:_authToken=%s\n" % p2.SECRET_SENTINEL})
    cp = pl.run(env)
    assert cp.returncode == 2 and "SECRET_IN_CONTEXT" in text(cp), ps.tail(cp)
    assert not pl.record.exists()
    assert p2.SECRET_SENTINEL not in text(cp), "the refusal must not echo the secret"
    if pl.context.exists():
        assert all(p2.SECRET_SENTINEL not in f.read_text(encoding="utf-8", errors="replace") for f in pl.context.rglob("*") if f.is_file())


def test_p11_a_clean_npmrc_is_an_input_with_its_hash(scratch, env):
    pl = Plan(scratch, extra={".npmrc": "shamefully-hoist=false\n"})
    r = ok(pl, env)
    assert ".npmrc" in {i["path"] for i in r["inputs"]}


def test_p11_record_has_every_field_and_unread_figures_are_unknown_not_estimated(plan, env):
    r = ok(plan, env)
    for k in ("status", "dry_run", "base_image", "package_manager", "commit", "inputs", "install_command", "scripts_disabled", "scripts_run",
              "files", "image_ref", "image_size_bytes", "disk", "duration_s", "command_log", "network_for_checks", "reproducible",
              "reproducibility_note"):
        assert k in r, "record lacks %s" % k
    for k in ("host_free_before", "host_free_after", "vm_free_before", "vm_free_after"):
        assert k in r["disk"]
    assert r["disk"]["host_free_before"] == BIG
    assert r["disk"]["vm_free_before"] == BIG
    assert r["disk"]["host_free_after"] in ("NOT_BUILT", "UNKNOWN") and r["disk"]["vm_free_after"] in ("NOT_BUILT", "UNKNOWN")
    assert r["reproducible"] is False and "digest" in r["reproducibility_note"].lower() and "not" in r["reproducibility_note"].lower()
    assert r["network_for_checks"] == "none"


def test_p11_no_push_save_export_or_login_appears_in_the_command_log(plan, env):
    r = ok(plan, env)
    assert r["command_log"], "the plan must list the container-runtime commands it would run"
    for argv in r["command_log"]:
        assert argv[0:1] == ["docker"] or argv[0].endswith("docker"), argv
        assert not ({"push", "save", "export", "login"} & set(argv[1:3])), "forbidden docker verb in %r" % argv
    assert any("build" in a for a in r["command_log"][0] + (r["command_log"][1] if len(r["command_log"]) > 1 else []))


def test_p11_build_does_not_start_when_free_disk_is_below_the_need(plan, env):
    cp = plan.run(env, extra_args=["--min-free-bytes", str(BIG * 2)])
    assert cp.returncode == 2 and "DISK_INSUFFICIENT" in text(cp), ps.tail(cp)
    assert not plan.record.exists()


def test_p11_build_does_not_start_when_the_vm_disk_cannot_be_read(plan, env):
    cp = plan.run(env, free=False, extra_args=["--host-free-bytes", str(BIG), "--vm-free-bytes", "UNKNOWN"])
    assert cp.returncode == 2 and "DISK_UNREADABLE" in text(cp), ps.tail(cp)
    assert not plan.record.exists()


def test_p11_dry_run_runs_no_container_command(plan, env, scratch):
    """A fake `docker` first on PATH records any call. A dry run must not call it."""
    bindir = scratch / "bin"
    bindir.mkdir()
    log = scratch / "docker-calls.log"
    fake = bindir / "docker"
    fake.write_text("#!/bin/sh\necho \"$@\" >> %s\nexit 1\n" % log)
    fake.chmod(0o755)
    e = dict(env)
    e["PATH"] = "%s:%s" % (bindir, env["PATH"])
    ok(plan, e)
    assert not log.exists(), "a dry run called docker: %s" % (log.read_text() if log.exists() else "")


# ---------------------------------------------------------------- real builds (replay-only; need a local Node image and public npm)
def _public_lock_project(scratch):
    """A tiny npm project with one public dependency; the lockfile is made by npm and needs the public registry."""
    proj = scratch / "proj"
    proj.mkdir()
    (proj / "package.json").write_text('{"name":"tiny","version":"1.0.0","private":true,"dependencies":{"is-number":"7.0.0"}}\n')
    cp = subprocess.run(["npm", "install", "--package-lock-only", "--ignore-scripts"], cwd=str(proj), capture_output=True, text=True, timeout=120)
    if cp.returncode != 0:
        pytest.fail("NEEDS PUBLIC NPM: could not create the tiny lockfile (%s)" % cp.stderr[-200:], pytrace=False)
    return proj


def _real_args(scratch, ref, lock_mutator=None, manifest_mutator=None):
    proj = _public_lock_project(scratch)   # built once here; the lockfile may be altered via lock_mutator
    lock_text = None
    if lock_mutator is not None:
        lock = json.loads((proj / "package-lock.json").read_text())
        lock_mutator(lock)
        lock_text = json.dumps(lock)
    s = ps.Synth(scratch / "realsrc")
    manifest = (proj / "package.json").read_text()
    if manifest_mutator is not None:
        pkg = json.loads(manifest)
        manifest_mutator(pkg)
        manifest = json.dumps(pkg)
    files = {"package.json": manifest, "package-lock.json": lock_text or (proj / "package-lock.json").read_text()}
    s.commit(files, "Initial commit")
    pmv = subprocess.run([__import__("shutil").which("docker") or "docker", "run", "--rm", "--network=none", "--pull=never", ref, "npm", "--version"],
                         capture_output=True, text=True).stdout.strip()
    name = "prnw-p2-test-%d" % int(time.time())
    return s, pmv, name, ["build", "--mirror", s.path, "--commit", s.rev("HEAD"), "--base-image", ref, "--pm", "npm", "--pm-version", pmv,
                          "--image-name", name, "--record", scratch / "real" / "record.json", "--context-dir", scratch / "real" / "ctx",
                          "--min-free-bytes", 1]


def _rmi(ref):
    subprocess.run([__import__("shutil").which("docker") or "docker", "rmi", "-f", ref], capture_output=True)


def test_p10_real_build_records_digest_runs_isolated_and_resolves_a_dependency(scratch, env):
    ref = p2.node_image()
    s, pmv, name, args = _real_args(scratch, ref)
    cp = p2.run_py(p2.BUILD_IMAGE, *args, env=env, timeout=1500)
    rec = json.loads((scratch / "real" / "record.json").read_text()) if (scratch / "real" / "record.json").exists() else {}
    image = rec.get("image_ref")
    try:
        assert cp.returncode == 0, ps.tail(cp)
        assert rec["status"] == "BUILT" and re.fullmatch(re.escape(name) + r"@sha256:[0-9a-f]{64}", image), rec.get("image_ref")
        assert rec["package_manager"]["reported_version"] == pmv and rec["scripts_run"] == []
        assert rec["smoke"]["network"] == "none" and rec["smoke"]["exit_code"] == 0
        assert all(not ({"push", "save", "export", "login"} & set(a[1:3])) for a in rec["command_log"])
        out = subprocess.run([__import__("shutil").which("docker") or "docker", "run", "--rm", "--network=none", "--pull=never", image, "node", "-e",
                              "console.log(require('/opt/repo/node_modules/is-number')(5))"], capture_output=True, text=True)
        assert out.returncode == 0 and out.stdout.strip() == "true", ps.tail(out)
    finally:
        if image:
            _rmi(image)


def test_p10_real_build_with_a_lockfile_the_install_rejects_fails_without_fallback(scratch, env):
    ref = p2.node_image()
    def corrupt(pkg):
        pkg["dependencies"]["is-number"] = "6.0.0"   # manifest asks 6.0.0, lock pins 7.0.0: `npm ci` must refuse (out of sync)
    s, pmv, name, args = _real_args(scratch, ref, manifest_mutator=corrupt)
    cp = p2.run_py(p2.BUILD_IMAGE, *args, env=env, timeout=1500)
    rec = json.loads((scratch / "real" / "record.json").read_text()) if (scratch / "real" / "record.json").exists() else {}
    assert cp.returncode == 1, "a rejected lockfile must end the build FAILED (exit 1). %s" % ps.tail(cp)
    assert rec.get("status") == "FAILED" and not str(rec.get("image_ref", "")).startswith(name + "@")
    assert rec["install_command"][:2] == ["npm", "ci"] and not any("install" == c for c in rec["install_command"])
    imgs = subprocess.run([__import__("shutil").which("docker") or "docker", "images", "-q", name], capture_output=True, text=True).stdout.split()
    assert imgs == [], "a failed build must leave no image under the test name"
