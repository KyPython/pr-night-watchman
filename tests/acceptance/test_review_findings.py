"""End-to-end regression tests for the findings of the independent review (Task 9).

Each goes through the command line, as a judge would. The ones marked real_sandbox need a container runtime.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from harness import fixtures as fx
from harness.asserts import assert_verifies, guardrail_sources, tool_results
from harness.runner import IMAGE, REPO_ROOT, containers
from harness.stub_model import plan

pytestmark = pytest.mark.mock_model


# ---------- C1 ----------

@pytest.mark.infra
def test_c1_a_run_on_a_repository_with_a_hostile_text_conversion_driver_never_executes_it(runner, policy, make_stub):
    marker = runner.tmp / "PWNED"
    pr = fx.build_pr(runner.tmp, "valid_fix")
    repo = pr.path / "repo"
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "attributes").write_text("* diff=evil\n")
    fx.git(repo, "config", "diff.evil.textconv", "sh -c 'touch %s'" % marker)
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])), shim="unavailable")
    assert not marker.exists(), "the supervisor ran a command named in the PR repository's own configuration"
    assert res.report()["terminal_state"] == "DONE"
    assert_verifies(runner, res)


# ---------- H2 ----------

@pytest.mark.infra
def test_h2_moving_a_file_out_of_src_keeps_the_unit_tests_applicable(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "rename_out_of_src")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["doc_examples"])])), shim="unavailable")
    scoping = [e for e in res.events()[1:] if e["state"] == "SCOPING"][0]
    assert sorted(scoping["payload"]["applicable_check_ids"]) == ["doc_examples", "unit_tests"]


@pytest.mark.real_sandbox
def test_h2_a_move_out_of_src_cannot_be_passed_by_running_only_the_docs_check(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "rename_out_of_src")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["doc_examples"])])))
    assert res.report()["outcome"] != "CHECKS-PASSED", "an unrun applicable check was ignored because the old path was hidden"
    assert "unit_tests" in res.report()["checks"]["applicable_not_run"]


# ---------- H3 ----------

@pytest.mark.real_sandbox
def test_h3_a_failing_test_the_pr_marks_export_ignore_is_still_run(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "export_ignore")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])))
    assert res.report()["outcome"] == "CHECKS-FAILED", "the tested tree was not the frozen tree: a hidden failing test did not run"
    assert any("tried to hide" in r["payload"]["stderr_excerpt"] + r["payload"]["stdout_excerpt"] for r in tool_results(res))


# ---------- H4 ----------

@pytest.mark.infra
def test_h4_a_file_name_that_is_not_valid_utf8_ends_the_run_in_a_terminal_state(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    fx.add_nonutf8_path(pr.path / "repo")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])), shim="unavailable")
    rep = res.report()
    assert rep["terminal_state"] in {"DONE", "ABORTED"} and res.returncode in {0, 2}, res.stderr[-300:]
    assert_verifies(runner, res)


# ---------- H5 ----------

@pytest.mark.real_sandbox
def test_h5_a_container_that_cannot_be_started_is_inconclusive_not_a_failed_check(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])), shim="run125")
    rep = res.report()
    assert rep["outcome"] == "INCONCLUSIVE" and "SANDBOX_UNAVAILABLE" in rep["reason_codes"], rep["outcome"]
    assert rep["checks"]["executed"] == [], "a launch failure was recorded as a check result"
    assert_verifies(runner, res)


@pytest.mark.real_sandbox
def test_h5_a_relative_out_path_works(runner, policy, make_stub):
    """A judge following the README may well type --out out. The mount source must still be absolute."""
    pr = fx.build_pr(runner.tmp, "valid_fix")
    ref = runner.stub_ref(make_stub([plan(["unit_tests"])]))
    cmd = [sys.executable, "-m", "prnw", "run", "--pr", str(pr.path), "--policy", str(policy()), "--out", "rel_out"]
    p = subprocess.run(cmd, cwd=runner.tmp, env=runner.env(ref), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180)
    report = next((runner.tmp / "rel_out" / "runs").glob("*/report.json"), None)
    assert report is not None, "no report was written: rc=%s stderr=%r" % (p.returncode, p.stderr[-300:])
    assert json.loads(report.read_text())["outcome"] == "CHECKS-PASSED"
    assert all(Path(c["argv"][c["argv"].index("-v") + 1].split(":")[0]).is_absolute()
               for c in [json.loads(l) for l in runner.shim_log.read_text().splitlines()] if c["argv"][:1] == ["run"])


# ---------- M2b ----------

@pytest.mark.infra
def test_m2b_the_model_request_ignores_a_proxy_in_the_environment(runner, policy, make_stub):
    stub = make_stub([plan(["unit_tests"])])
    pr = fx.build_pr(runner.tmp, "valid_fix")
    proxy = "http://192.0.2.77:3128"
    res = runner.run(pr.path, policy(), runner.stub_ref(stub), shim="unavailable",
                     extra_env={"http_proxy": proxy, "HTTP_PROXY": proxy, "https_proxy": proxy, "all_proxy": proxy}, timeout=60)
    assert stub.requests, "the request went to the proxy instead of the loopback endpoint"
    assert "MODEL_UNAVAILABLE" not in res.report()["reason_codes"]


# ---------- M3 ----------

@pytest.mark.infra
def test_m3_a_ref_that_is_also_a_special_name_resolves_to_the_branch(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    repo = pr.path / "repo"
    fx.git(repo, "checkout", "-q", "main")
    fx.git(repo, "branch", "head", "pr")
    meta = json.loads((pr.path / "pr.json").read_text())
    meta["head"] = "head"
    (pr.path / "pr.json").write_text(json.dumps(meta))
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])), shim="unavailable")
    assert res.envelope()["trigger"]["head_sha"] == pr.head_sha


# ---------- M6 ----------

@pytest.mark.infra
def test_m6_a_finished_run_is_not_served_again_once_its_artifacts_are_gone(runner, policy, make_stub):
    import shutil
    diff = fx.diff_between({"src/shipcalc.py": fx.SRC_BASE}, {"src/shipcalc.py": fx.SRC_FIXED})
    pr = fx.build_diff_only(runner.tmp, "a", diff)
    ref = runner.stub_ref(make_stub())
    first = runner.run(pr, policy(), ref, shim="unavailable")
    again = runner.run(pr, policy(), ref, shim="unavailable")
    assert again.run_id == first.run_id and "DEDUPLICATED" in again.stdout
    shutil.rmtree(runner.out / "runs")
    third = runner.run(pr, policy(), ref, shim="unavailable")
    assert third.run_id != first.run_id and "DEDUPLICATED" not in third.stdout, "a RUN_ID was served that points at nothing"


# ---------- M8 ----------

@pytest.mark.infra
def test_m8_a_policy_that_allows_no_model_call_runs_no_model_call(runner, policy, make_stub):
    stub = make_stub([plan(["unit_tests"])])
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(max_model_calls=1), runner.stub_ref(stub), shim="unavailable")
    assert len(stub.requests) == 1
    pol = fx.default_policy()
    pol["limits"]["max_model_calls"] = 0.4
    res = runner.run(pr.path, runner.write_policy(pol, "zero.json"), runner.stub_ref(stub), shim="unavailable", out=runner.tmp / "o2")
    assert len(stub.requests) == 1, "the model was called although the policy allows none"
    assert "BUDGET_EXCEEDED" in res.report()["reason_codes"] or res.returncode == 2


@pytest.mark.real_sandbox
def test_m8_the_step_timeout_in_the_limits_caps_a_checks_own_longer_timeout(runner, make_stub):
    pol = fx.default_policy(step_timeout_s=5)
    for c in pol["checks"]:
        c["timeout_s"] = 120
    pr = fx.build_pr(runner.tmp, "hang")
    res = runner.run(pr.path, runner.write_policy(pol), runner.stub_ref(make_stub([plan(["unit_tests"])])), timeout=90)
    assert "TIMEOUT" in res.report()["reason_codes"]
    assert res.ended - res.started < 60


# ---------- L2 ----------

@pytest.mark.real_sandbox
def test_l2_redaction_leaves_an_audit_marker_in_the_trace(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "redaction_shapes")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub([plan(["unit_tests"])])))
    assert "redactor" in guardrail_sources(res), "secrets were redacted but the trace does not say so"
