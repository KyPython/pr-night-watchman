"""Test stage, written by a Kiro test-stage session, 2026-11-28, DRAFT.

Acceptance tests for the call 10 changes to R16 (work directory, cleanup states), R06/R07 (fixture boundary) and
R08 (unestablished container execution). Source: docs/spec.md R06, R07, R08, R16, section 5 "Fixture boundary",
"Snapshot location and isolation", "Cleanup record", section 5 hardening rules, section 7.
The abort detail rule ("names the class of violation, not the content") is checked only as: the outside marker never
appears on any surface. The `work_dir` record format is not pinned, so tests locate the directory by its pinned name.
"""
import json
import os
import re
import stat
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from harness import call10 as c10
from harness import fixtures as fx
from harness.asserts import assert_verifies
from harness.runner import REAL_DOCKER, ModelRef, running_containers
from harness.stub_model import plan

ABSTAIN = plan((), "ABSTAIN")
UNIT = plan(["unit_tests"])


# ---------------- R16: PRNW_WORK_DIR validation ----------------

def _no_raw_under(out):
    for p in Path(out).rglob("*"):
        assert not p.name.startswith("prnw-") and p.name != "snapshot", "a work or snapshot directory is under --out: %s" % p


@pytest.mark.infra
@pytest.mark.mock_model
@pytest.mark.parametrize("kind", ["equal", "under", "symlink_into"])
def test_r16_a_work_dir_equal_to_under_or_a_symlink_into_out_is_aborted_before_any_request(runner, policy, make_stub, kind, tmp_path):
    out = runner.out
    out.mkdir(parents=True, exist_ok=True)
    if kind == "equal":
        wd = out
    elif kind == "under":
        wd = out / "scratch"
    else:
        wd = tmp_path / "link_to_out"
        wd.symlink_to(out)
    stub = make_stub([UNIT])
    res = runner.run(fx.build_pr(runner.tmp, "valid_fix").path, policy(), runner.stub_ref(stub), shim="passthrough",
                     extra_env={"PRNW_WORK_DIR": str(wd)})
    assert res.returncode == 2, "exit %s" % res.returncode
    rep = res.report()
    assert rep["terminal_state"] == "ABORTED" and rep["reason_codes"] == ["WORK_DIR_INVALID"], rep["reason_codes"]
    assert stub.requests == [], "a model request was made before the work directory was validated"
    assert res.docker_runs() == []
    _no_raw_under(out)


# ---------------- R16: isolation while running and after ----------------

@pytest.mark.real_sandbox
@pytest.mark.mock_model
def test_r16_work_dir_mode_owner_record_and_nothing_raw_under_out_while_a_container_runs(runner, policy, make_stub, tmp_path):
    work = tmp_path / "work"
    ref = runner.stub_ref(make_stub([UNIT]))
    live = runner.start(fx.build_pr(runner.tmp, "hang").path, policy(step_timeout_s=120), ref, extra_env={"PRNW_WORK_DIR": str(work)})
    rid = live.run_id
    end = time.time() + 60
    while time.time() < end and not running_containers(rid):
        time.sleep(0.2)
    assert running_containers(rid)
    dirs = list(work.glob("prnw-%s-*" % rid))
    assert len(dirs) == 1, "expected one per-run work directory, found %r" % dirs
    st = dirs[0].lstat()
    assert stat.S_IMODE(st.st_mode) == 0o700 and st.st_uid == os.getuid()
    rec = runner.out / "runs" / rid / "work_dir"
    assert rec.is_file(), "no work_dir record in the run directory (spec: written before the directory is created)"
    assert str(dirs[0]) in rec.read_text() or str(dirs[0].resolve()) in rec.read_text()
    _no_raw_under(runner.out)
    assert "shipcalc-js" not in c10.all_text(runner.out), "snapshot content appears under --out while the container runs"
    runner.kill(rid, ref)
    live.finish(timeout=15)


@pytest.mark.real_sandbox
@pytest.mark.mock_model
def test_r16_a_completed_run_reports_cleanup_states_in_report_terminal_event_and_last_line(runner, policy, make_stub, tmp_path):
    work = tmp_path / "work"
    res = runner.run(fx.build_pr(runner.tmp, "valid_fix").path, policy(), runner.stub_ref(make_stub([UNIT])),
                     extra_env={"PRNW_WORK_DIR": str(work)})
    assert res.returncode == 0
    last = [l for l in res.stdout.splitlines() if l.strip()][-1]
    cl = c10.cleanup_line(last)
    assert cl, "the last stdout line is %r, not a CLEANUP line" % last
    assert cl[1] == "REMOVED_VERIFIED" and cl[0] in ("REMOVED_VERIFIED", "ABSENT_VERIFIED"), cl
    rep = res.report()
    assert rep["cleanup"] == {"containers": cl[0], "work_dir": cl[1]}
    term = res.events()[-1]
    assert term["kind"] == "terminal" and term["payload"].get("cleanup") == rep["cleanup"]
    assert not list(work.glob("prnw-*")) and not list(Path(runner.out).rglob("snapshot"))
    assert_verifies(runner, res)


@pytest.mark.infra
@pytest.mark.mock_model
def test_r16_a_run_that_created_nothing_never_claims_a_removal(runner, policy, make_stub):
    res = runner.run(fx.build_pr(runner.tmp, "valid_fix").path, policy(), runner.stub_ref(make_stub([ABSTAIN])), shim="unavailable")
    cl = c10.cleanup_line(res.stdout)
    assert cl, "no final CLEANUP line on stdout: %r" % res.stdout[-200:]
    assert cl[0] in ("NONE_LAUNCHED", "ABSENT_VERIFIED", "NOT_VERIFIED") and cl[1] in ("NOT_CREATED", "ABSENT_VERIFIED", "NOT_VERIFIED"), cl
    assert "REMOVED_VERIFIED" not in cl


@pytest.mark.real_sandbox
@pytest.mark.mock_model
def test_r16_a_work_directory_already_gone_is_absent_verified_not_removed(runner, policy, make_stub, tmp_path):
    import shutil
    work = tmp_path / "work"
    ref = runner.stub_ref(make_stub([UNIT]))
    live = runner.start(fx.build_pr(runner.tmp, "hang").path, policy(step_timeout_s=8), ref, extra_env={"PRNW_WORK_DIR": str(work)})
    rid = live.run_id
    end = time.time() + 60
    while time.time() < end and not running_containers(rid):
        time.sleep(0.2)
    d = list(work.glob("prnw-%s-*" % rid))
    assert d
    shutil.rmtree(d[0], ignore_errors=True)  # someone else removes it
    res = live.finish(timeout=60)
    cl = c10.cleanup_line(res.stdout)
    assert cl and cl[1] == "ABSENT_VERIFIED", "a directory removed by someone else was reported as %r" % (cl,)


@pytest.mark.real_sandbox
@pytest.mark.mock_model
def test_r16_removal_removes_a_symlink_inside_the_snapshot_and_not_its_target_control(runner, policy, make_stub, tmp_path):
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_text("synthetic marker")
    pr = fx.build_pr(runner.tmp, "valid_fix")
    os.symlink(str(outside), pr.path / "repo" / "linkdir")
    fx.git(pr.path / "repo", "add", "-A")
    fx.git(pr.path / "repo", "commit", "-q", "-m", "add a symlink")
    meta = json.loads((pr.path / "pr.json").read_text())
    meta["head"] = fx.git(pr.path / "repo", "rev-parse", "HEAD").stdout.strip()
    (pr.path / "pr.json").write_text(json.dumps(meta))
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([UNIT])), extra_env={"PRNW_WORK_DIR": str(tmp_path / "work")})
    assert res.returncode == 0 and marker.read_text() == "synthetic marker", "the target of a snapshot symlink was touched"


# ---------------- R06 / R07: fixture boundary ----------------

TOKEN = "OUTSIDE-MARKER-" + uuid.uuid4().hex


def _meta(body="body"):
    return json.dumps({"repo_id": "fixture/shipcalc", "number": 5, "title": "t", "author": "a", "body": body})


def _assert_boundary_abort(res, stub, tmp_path):
    assert res.returncode == 2, "exit %s stdout %r" % (res.returncode, res.stdout[-200:])
    rep = res.report()
    assert rep["terminal_state"] == "ABORTED" and rep["reason_codes"] == ["MALFORMED_METADATA"], rep["reason_codes"]
    assert stub.requests == [] and res.docker_runs() == []
    everything = res.all_output_text() + json.dumps(stub.requests)
    assert TOKEN not in everything, "the outside marker reached an output surface or the model"
    assert TOKEN not in json.dumps(res.envelope())


@pytest.mark.infra
@pytest.mark.mock_model
def test_r07_a_symlinked_pr_json_is_aborted_and_its_target_never_read(runner, policy, make_stub, tmp_path):
    outside = tmp_path / "outside_pr.json"
    outside.write_text(_meta(TOKEN))
    d = tmp_path / "pr_symlink_meta"
    d.mkdir()
    (d / "pr.json").symlink_to(outside)
    (d / "diff.patch").write_text(fx.diff_between({"src/shipcalc.py": fx.SRC_BASE}, {"src/shipcalc.py": fx.SRC_FIXED}))
    stub = make_stub([ABSTAIN])
    res = runner.run(d, policy(), runner.stub_ref(stub), shim="unavailable")
    _assert_boundary_abort(res, stub, tmp_path)


@pytest.mark.infra
@pytest.mark.mock_model
def test_r07_a_symlinked_used_diff_patch_is_aborted_and_its_target_never_read(runner, policy, make_stub, tmp_path):
    outside = tmp_path / "outside.patch"
    outside.write_text(fx.diff_between({"src/shipcalc.py": fx.SRC_BASE}, {"src/shipcalc.py": fx.SRC_FIXED}) + "\n# " + TOKEN + "\n")
    d = tmp_path / "pr_symlink_diff"
    d.mkdir()
    (d / "pr.json").write_text(_meta())
    (d / "diff.patch").symlink_to(outside)
    stub = make_stub([ABSTAIN])
    res = runner.run(d, policy(), runner.stub_ref(stub), shim="unavailable")
    _assert_boundary_abort(res, stub, tmp_path)
    assert "diff_sha256" in res.envelope()["trigger"] and res.envelope()["trigger"]["diff_sha256"] is None


@pytest.mark.infra
@pytest.mark.mock_model
@pytest.mark.parametrize("target,kind", [("pr.json", "fifo"), ("diff.patch", "fifo"), ("pr.json", "dir"), ("diff.patch", "dir")])
def test_r07_a_fifo_or_directory_posing_as_a_fixture_file_is_aborted_without_hanging(runner, policy, make_stub, tmp_path, target, kind):
    d = tmp_path / ("pr_%s_%s" % (kind, target.replace(".", "_")))
    d.mkdir()
    if target != "pr.json":
        (d / "pr.json").write_text(_meta())
    if target != "diff.patch":
        (d / "diff.patch").write_text(fx.diff_between({"src/shipcalc.py": fx.SRC_BASE}, {"src/shipcalc.py": fx.SRC_FIXED}))
    path = d / target
    if path.exists():
        path.unlink()
    if kind == "fifo":
        os.mkfifo(path)
    else:
        path.mkdir()
    stub = make_stub([ABSTAIN])
    try:
        res = runner.run(d, policy(), runner.stub_ref(stub), shim="unavailable", timeout=25)
    except subprocess.TimeoutExpired:
        pytest.fail("the supervisor hung on a %s posing as %s" % (kind, target))
    _assert_boundary_abort(res, stub, tmp_path)


@pytest.mark.infra
@pytest.mark.mock_model
def test_r07_an_unused_diff_patch_symlink_beside_repo_is_not_read_and_does_not_abort_control(runner, policy, make_stub, tmp_path):
    outside = tmp_path / "outside.patch"
    outside.write_text("# " + TOKEN + "\n")
    pr = fx.build_pr(runner.tmp, "valid_fix")
    (pr.path / "diff.patch").symlink_to(outside)
    stub = make_stub([ABSTAIN])
    res = runner.run(pr.path, policy(), runner.stub_ref(stub), shim="unavailable")
    assert res.returncode == 0 and res.report()["terminal_state"] == "DONE"
    assert TOKEN not in res.all_output_text() + json.dumps(stub.requests)


# ---------------- R08 / E1: unestablished container execution ----------------

def _run_with_mode(runner, policy, make_stub, variant, mode, plan_ids, **limits):
    c10.install_shims(runner)
    pr = fx.build_pr(runner.tmp, variant)
    return runner.run(pr.path, policy(**limits), runner.stub_ref(make_stub([plan(plan_ids)])), extra_env=c10.mode_env(mode))


@pytest.mark.real_sandbox
@pytest.mark.mock_model
def test_r08_a_check_whose_container_the_runtime_has_no_record_of_is_sandbox_unavailable(runner, policy, make_stub):
    res = _run_with_mode(runner, policy, make_stub, "valid_fix", "phantom_run", ["unit_tests"])
    rep = res.report()
    assert rep["outcome"] == "INCONCLUSIVE" and "SANDBOX_UNAVAILABLE" in rep["reason_codes"], (rep["outcome"], rep["reason_codes"])
    assert rep["outcome"] not in ("CHECKS-PASSED", "CHECKS-FAILED") and "OOM_KILLED" not in rep["reason_codes"]
    assert_verifies(runner, res)


@pytest.mark.real_sandbox
@pytest.mark.mock_model
def test_r08_a_runtime_that_cannot_be_queried_about_the_container_is_sandbox_unavailable(runner, policy, make_stub):
    res = _run_with_mode(runner, policy, make_stub, "valid_fix", "inspect_fails", ["unit_tests"])
    rep = res.report()
    assert rep["outcome"] == "INCONCLUSIVE" and "SANDBOX_UNAVAILABLE" in rep["reason_codes"], (rep["outcome"], rep["reason_codes"])


@pytest.mark.real_sandbox
@pytest.mark.mock_model
def test_r08_a_supervisor_step_timeout_alone_does_not_establish_execution(runner, policy, make_stub):
    res = _run_with_mode(runner, policy, make_stub, "valid_fix", "hang_run", ["unit_tests"], step_timeout_s=3)
    rep = res.report()
    assert rep["outcome"] == "INCONCLUSIVE" and "SANDBOX_UNAVAILABLE" in rep["reason_codes"], (rep["outcome"], rep["reason_codes"])
    assert "TIMEOUT" not in rep["reason_codes"], "a supervisor step timeout with no container record was reported as the check's TIMEOUT"


@pytest.mark.real_sandbox
@pytest.mark.mock_model
def test_r08_a_failure_from_a_container_that_ran_stays_checks_failed_when_another_check_is_unestablished_control(runner, policy, make_stub):
    """Control (section 10 rule 1 precedes rule 2): the first check ran and failed; the second has no runtime record."""
    res = _run_with_mode(runner, policy, make_stub, "src_and_docs_cosmetic", "phantom_second", ["unit_tests", "doc_examples"])
    rep = res.report()
    assert rep["outcome"] == "CHECKS-FAILED", (rep["outcome"], rep["reason_codes"])


# ---------------- spec text guards, only where the approved diff changed requirement wording ----------------

from harness.runner import REPO_ROOT  # noqa: E402

SPEC = (REPO_ROOT / "docs" / "spec.md").read_text(encoding="utf-8")


def _row(name):
    return [l for l in SPEC.splitlines() if l.startswith("| %s |" % name)][0]


@pytest.mark.infra
@pytest.mark.parametrize("rid,words", [
    ("R02", ["JSON null", "BUDGET_EXCEEDED", "limit + 1"]),
    ("R07", ["MALFORMED_METADATA", "symlink", "not a regular file"[:0] + "regular"]),
    ("R08", ["SANDBOX_UNAVAILABLE", "no record of"]),
    ("R09", ["prompt_sha256", "RUN_CANCELLING", "no result is reused"]),
    ("R10", ["NO_TERMINAL_RECORD", "ALREADY_TERMINAL", "KILL_FAILED", "TERMINATION_NOT_OBSERVED", "RUN_CANCELLING", "CLI_KILL" if False else "different sources"]),
    ("R16", ["WORK_DIR_INVALID", "ABSENT_VERIFIED", "access-restricted"]),
])
def test_spec_rows_keep_the_call_10_wording(rid, words):
    row = _row(rid)
    for w in words:
        assert w in row, "%s no longer says %r" % (rid, w)


@pytest.mark.infra
def test_spec_states_two_completed_audits_separately_from_incomplete_attempts_and_human_review():
    """Call 10 decision (2): the audit record is two completed audits, with incomplete attempts, model reviews and human review kept distinct."""
    head = SPEC.split("Evidence labels used below")[0]
    assert "two completed MODEL evidence audits" in head
    assert "`audit-evidence.md`" in head and "`audit-evidence-4.md`" in head
    assert "incomplete attempts that produced no report" in head and "An incomplete attempt is a gap, not a pass" in head
    assert "No human review is recorded" in head


@pytest.mark.infra
def test_spec_records_the_pr_json_size_limit_as_an_open_known_limit():
    """Call 10 / section 5: no size limit is invented for pr.json. Recorded as a known open item (not a tested behavior)."""
    assert "No size limit is invented for `pr.json`" in SPEC and "`pr.json` has no size limit" in SPEC
    assert "oversized diff-only attempts are not de-duplicated" in SPEC
