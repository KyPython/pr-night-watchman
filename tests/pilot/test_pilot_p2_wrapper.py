"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. P12 (drift guard) and P13 (check layout) of the in-image wrapper.

Host tests run `pilot/node-image/run-check` on plain directories with the host `node` and fake tools (contract: p2_synth.py).
They prove the logic. The tests that need the container flags (read-only root, noexec tmpfs, user 65534, tmpfs size) need a local
Node image (PNW_P2_NODE_IMAGE); none exists on this machine, so they fail with MISSING IMAGE. They are unvalidated until the
implementation stage pulls the image.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import pilot_synth as ps
import p2_synth as p2


@pytest.fixture
def world(scratch):
    return p2.WrapperWorld(scratch)


def out(cp):
    return cp.stdout + cp.stderr


def reasons(cp):
    return [l for l in out(cp).splitlines() if l.startswith("DRIFT:") or l.startswith("SETUP:")]


# ---------------------------------------------------------------- P12 drift
def test_p12_identical_manifest_set_passes_the_guard_and_the_tool_runs(world):
    cp = world.run("tsc", "packages/pkg-a")
    assert cp.returncode == 0 and "TOOL_RAN tsc" in out(cp), ps.tail(cp)


@pytest.mark.parametrize("path,newtext", [("pnpm-lock.yaml", "lock-v2\n"), ("package.json", '{"name":"root2"}\n'),
                                          ("packages/pkg-b/package.json", '{"name":"pkg-b2"}\n')])
def test_p12_a_one_byte_difference_ends_75_with_a_reason_naming_the_path_and_no_tool_runs(world, path, newtext):
    (world.work / path).write_text(newtext)
    cp = world.run("tsc", "packages/pkg-a")
    assert cp.returncode == 75, "drift must exit 75. %s" % ps.tail(cp)
    r = reasons(cp)
    assert len(r) == 1 and path in r[0], "exactly one DRIFT line naming %s, got %r" % (path, r)
    assert "TOOL_RAN" not in out(cp), "no tool may run on drift"
    assert not (world.tmp / "w").exists(), "the guard runs before any copy"


def test_p12_the_lockfile_differing_by_exactly_one_byte(world):
    base = (world.work / "pnpm-lock.yaml").read_bytes()
    (world.work / "pnpm-lock.yaml").write_bytes(base[:-2] + b"X\n")
    assert len(base) == len((world.work / "pnpm-lock.yaml").read_bytes())
    cp = world.run("tsc", "packages/pkg-a")
    assert cp.returncode == 75 and "pnpm-lock.yaml" in out(cp)


def test_p12_the_first_differing_path_in_manifest_order_is_named(world):
    (world.work / "pnpm-lock.yaml").write_text("changed\n")
    (world.work / "packages/pkg-a/package.json").write_text('{"name":"changed"}\n')
    cp = world.run("tsc", "packages/pkg-a")
    r = reasons(cp)
    assert cp.returncode == 75 and len(r) == 1 and "packages/pkg-a/package.json" in r[0] and "pnpm-lock.yaml" not in r[0], r


def test_p12_a_missing_install_input_is_drift(world):
    (world.work / "pnpm-workspace.yaml").unlink()
    cp = world.run("tsc", "packages/pkg-a")
    assert cp.returncode == 75 and "pnpm-workspace.yaml" in out(cp) and "TOOL_RAN" not in out(cp)


def test_p12_an_extra_workspace_package_manifest_is_drift(world):
    world.put(world.work, "packages/extra/package.json", '{"name":"extra"}\n')
    cp = world.run("tsc", "packages/pkg-a")
    assert cp.returncode == 75 and "packages/extra/package.json" in out(cp), ps.tail(cp)


@pytest.mark.parametrize("tool_code", [75, 76])
def test_p12_a_tool_that_exits_75_or_76_is_mapped_to_1_so_only_the_wrapper_emits_them(world, tool_code):
    cp = world.run("tsc", "packages/pkg-a", FAKE_EXIT=str(tool_code))
    assert cp.returncode == 1, "the wrapper must map the tool's %d to 1: %s" % (tool_code, ps.tail(cp))
    assert not reasons(cp), "a tool exit must not produce a wrapper reason line"


def test_p12_other_tool_exit_codes_pass_through(world):
    assert world.run("tsc", "packages/pkg-a", FAKE_EXIT="3").returncode == 3
    assert world.run("jest", "packages/pkg-a", FAKE_EXIT="1").returncode == 1


# ---------------------------------------------------------------- P13 layout
def test_p13_copies_only_root_files_and_the_target_package_into_tmp_w(world):
    cp = world.run("tsc", "packages/pkg-a")
    assert cp.returncode == 0, ps.tail(cp)
    w = world.tmp / "w"
    assert (w / "tsconfig.base.json").is_file() and (w / "package.json").is_file(), "root-level regular files are copied"
    assert (w / "packages/pkg-a/src/index.ts").is_file()
    assert not (w / "packages/pkg-b").exists(), "sibling packages are not copied (they resolve to baked source)"
    assert not (w / "docs").exists() and not (w / "scripts").exists(), "nothing else is copied without --with-scripts"


def test_p13_with_scripts_copies_scripts_for_gate_checks(world):
    cp = world.run("--with-scripts", "tsc", "packages/pkg-a")
    assert cp.returncode == 0 and (world.tmp / "w/scripts/gate.js").is_file(), ps.tail(cp)


def test_p13_tool_runs_from_the_baked_path_in_the_tmp_copy_and_resolves_dependencies_from_opt(world):
    cp = world.run("tsc", "packages/pkg-a")
    o = out(cp)
    cwd = re.search(r"TOOL_RAN tsc cwd=(\S+)", o).group(1)
    assert Path(cwd).resolve() == (world.tmp / "w/packages/pkg-a").resolve(), cwd
    argv1 = re.search(r"TOOL_ARGV1 (\S+)", o).group(1)
    assert Path(argv1).resolve().is_relative_to(world.opt.resolve()), "the tool must be run from the baked path, not from tmp: %s" % argv1
    res = re.search(r"RESOLVED (\S+) (\S+)", o)
    assert Path(res.group(1)).is_relative_to(world.opt.resolve()) and Path(res.group(2)).is_relative_to(world.opt.resolve()), \
        "dependencies must resolve to the baked install (root and per-package): %s" % res.group(0)


def test_p13_writes_only_under_tmp(world):
    before = world.fingerprint_readonly()
    cp = world.run("jest", "packages/pkg-a")
    assert cp.returncode == 0, ps.tail(cp)
    after = world.fingerprint_readonly()
    assert before == after, "the wrapper or tool wrote outside tmp: %r" % ps.diff_fingerprints(before["opt"], after["opt"])[:3]
    assert (world.tmp / "w/packages/pkg-a/tool-out.txt").is_file(), "the tool's output lands under the tmp copy"


@pytest.mark.parametrize("tool,needle", [("tsc", "--noEmit"), ("eslint", "--no-cache"), ("jest", "--cacheDirectory")])
def test_p13_caches_and_outputs_are_kept_under_tmp(world, tool, needle):
    cp = world.run(tool, "packages/pkg-a")
    args = json.loads(re.search(r"TOOL_ARGS (.*)", out(cp)).group(1))
    assert needle in args, "%s must receive %s: %r" % (tool, needle, args)
    if tool == "jest":
        assert Path(args[args.index("--cacheDirectory") + 1]).resolve().is_relative_to(world.tmp.resolve())


def test_p13_tool_arguments_after_the_package_are_passed_through(world):
    cp = world.run("jest", "packages/pkg-a", "--runInBand")
    args = json.loads(re.search(r"TOOL_ARGS (.*)", out(cp)).group(1))
    assert "--runInBand" in args


def test_p13_output_names_the_siblings_that_resolve_to_baked_source(world):
    cp = world.run("tsc", "packages/pkg-a")
    lines = [l for l in out(cp).splitlines() if l.startswith("SIBLINGS_RESOLVE_TO_BAKED_SOURCE:")]
    assert len(lines) == 1 and "pkg-b" in lines[0] and "pkg-a" not in lines[0].split(":", 1)[1], lines


def test_p13_a_copy_over_the_cap_exits_76_with_a_setup_reason_and_no_tool_runs(world):
    world.put(world.work, "packages/pkg-a/src/big.ts", "x" * 5000)
    cp = world.run("tsc", "packages/pkg-a", PRNW_COPY_CAP_BYTES="1024")
    r = reasons(cp)
    assert cp.returncode == 76 and len(r) == 1 and r[0].startswith("SETUP:"), ps.tail(cp)
    assert "TOOL_RAN" not in out(cp)


def test_p13_a_copy_under_the_cap_is_not_refused(world):
    cp = world.run("tsc", "packages/pkg-a", PRNW_COPY_CAP_BYTES="1048576")
    assert cp.returncode == 0, ps.tail(cp)


def test_p13_a_copy_that_fails_for_lack_of_space_or_permission_exits_76(world):
    world.tmp.chmod(0o500)
    try:
        cp = world.run("tsc", "packages/pkg-a")
    finally:
        world.tmp.chmod(0o700)
    assert cp.returncode == 76 and reasons(cp) and reasons(cp)[0].startswith("SETUP:"), ps.tail(cp)
    assert "TOOL_RAN" not in out(cp)


def test_p13_drift_is_checked_before_setup_when_both_apply(world):
    (world.work / "pnpm-lock.yaml").write_text("changed\n")
    world.put(world.work, "packages/pkg-a/src/big.ts", "x" * 5000)
    cp = world.run("tsc", "packages/pkg-a", PRNW_COPY_CAP_BYTES="1024")
    assert cp.returncode == 75


def test_p13_unknown_tool_is_a_setup_failure(world):
    cp = world.run("rm", "packages/pkg-a")
    assert cp.returncode == 76 and out(cp).count("SETUP:") == 1


def test_p13_static_the_wrapper_never_names_git_pnpm_npm_npx_curl_wget_or_a_shell_c(world):
    p2.require_file(p2.WRAPPER_SRC, "the in-image wrapper")
    src = p2.WRAPPER_SRC.read_text(encoding="utf-8")
    assert src.startswith("#!"), "the wrapper needs a shebang"
    pat = re.compile(r"(?<![\w./-])(git|pnpm|npm|npx|curl|wget)(?![\w.-])")
    bad = [l for l in src.splitlines() if not l.strip().startswith("#") and pat.search(l)]
    assert not bad, "forbidden command word in wrapper lines: %r" % bad[:3]
    assert not re.search(r"\bsh\s+-c\b|\bbash\s+-c\b|\beval\b", src), "the wrapper must not run shell strings"
    assert not re.search(r"\bHOME=", src), "HOME is set only by the check env constant"


def test_p13_static_the_wrapper_starts_the_tool_with_node(world):
    p2.require_file(p2.WRAPPER_SRC, "the in-image wrapper")
    src = p2.WRAPPER_SRC.read_text(encoding="utf-8")
    assert "node " in src or "node\"" in src or "exec node" in src, "the tool must be started with node"


# ---------------------------------------------------------------- container tests (need a local Node image; unvalidated)
def _docker(*a, timeout=300):
    return subprocess.run([shutil.which("docker") or "docker", *a], capture_output=True, text=True, timeout=timeout)


def _container(world, scratch, image, tmpfs="rw,noexec,nosuid,size=256m", extra_env=(), args=("tsc", "packages/pkg-a"), read_only=True):
    return _docker(*_container_argv(world, _stage(world, scratch), tmpfs, extra_env, read_only), image, "/opt/prnw/run-check", *args)


def _stage(world, scratch):
    """Stage the wrapper and a manifest copy in a directory outside the fingerprinted tree (world.base)."""
    stage = scratch / "prnw-stage"
    stage.mkdir(exist_ok=True)
    shutil.copy(p2.WRAPPER_SRC, stage / "run-check")
    (stage / "run-check").chmod(0o755)
    shutil.copy(world.manifest, stage / "manifest.sha256")
    return stage


def _container_argv(world, stage, tmpfs, extra_env, read_only):
    argv = ["run", "--rm", "--network=none", "--pull=never", "--cap-drop=ALL", "-u", "65534", "--memory=1g", "--pids-limit=256",
            "--tmpfs", "/tmp:" + tmpfs, "-v", "%s:/work:ro" % world.work, "-v", "%s:/opt/repo:ro" % world.opt,
            "-v", "%s:/opt/prnw:ro" % stage, "-e", "HOME=/tmp"]
    if read_only:
        argv.append("--read-only")
    for e in extra_env:
        argv += ["-e", e]
    return argv


@pytest.fixture
def img():
    return p2.node_image()


def test_p13_container_success_under_the_real_sandbox_flags_writes_nothing_outside_tmp(world, scratch, img):
    p2.require_file(p2.WRAPPER_SRC, "the in-image wrapper")
    _stage(world, scratch)
    before = world.fingerprint_readonly()
    cp = _container(world, scratch, img)
    assert cp.returncode == 0 and "TOOL_RAN tsc" in out(cp), ps.tail(cp)
    assert world.fingerprint_readonly() == before


def test_p13_container_snapshot_larger_than_the_tmpfs_ends_76_not_a_check_failure(world, scratch, img):
    p2.require_file(p2.WRAPPER_SRC, "the in-image wrapper")
    world.put(world.work, "packages/pkg-a/src/big.bin", "x" * (3 * 1024 * 1024))
    cp = _container(world, scratch, img, tmpfs="rw,noexec,nosuid,size=1m", extra_env=["PRNW_COPY_CAP_BYTES=67108864"])
    assert cp.returncode == 76 and "SETUP:" in out(cp), "a full tmpfs is setup, not a check failure. %s" % ps.tail(cp)


def test_p13_container_copy_over_the_cap_ends_76(world, scratch, img):
    p2.require_file(p2.WRAPPER_SRC, "the in-image wrapper")
    world.put(world.work, "packages/pkg-a/src/big.bin", "x" * 5000)
    cp = _container(world, scratch, img, extra_env=["PRNW_COPY_CAP_BYTES=1024"])
    assert cp.returncode == 76 and "SETUP:" in out(cp), ps.tail(cp)


def test_p12_container_drift_ends_75_under_the_sandbox_flags(world, scratch, img):
    p2.require_file(p2.WRAPPER_SRC, "the in-image wrapper")
    (world.work / "pnpm-lock.yaml").write_text("changed\n")
    cp = _container(world, scratch, img)
    assert cp.returncode == 75 and "pnpm-lock.yaml" in out(cp), ps.tail(cp)
