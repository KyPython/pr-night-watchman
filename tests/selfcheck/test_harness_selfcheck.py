"""Checks of the test harness itself. They pass before any product code exists.

Their job is to show the fixtures are what the spec says they are, so that a later pass or fail
in the acceptance tests means something. They are not evidence about the product.
"""
import hashlib
import json
import subprocess
import sys
import tarfile
import io
import urllib.request

import pytest

from harness import fixtures as fx
from harness.runner import Runner, isolation_problems, parse_run_argv
from harness.stub_model import StubModel, plan
from harness.trace_ref import canonical, valid_trace

pytestmark = pytest.mark.selfcheck


def _checkout(tmp_path, fixture, ref):
    """Export the tree at `ref` from the fixture repo into a directory."""
    repo = fixture.path / "repo"
    data = subprocess.run(["git", "-C", str(repo), "archive", ref], capture_output=True, check=True).stdout
    dest = tmp_path / ("tree_" + fixture.variant + "_" + ref)
    dest.mkdir()
    tarfile.open(fileobj=io.BytesIO(data)).extractall(dest)
    return dest


def _unittest(tree):
    p = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"], cwd=tree,
                       env={"PYTHONPATH": "src", "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout + p.stderr


def _doctest(tree):
    p = subprocess.run([sys.executable, "-m", "doctest", "docs/USAGE.md"], cwd=tree,
                       env={"PYTHONPATH": "src", "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout + p.stderr


def test_base_has_a_real_regression(tmp_path):
    f = fx.build_pr(tmp_path, "valid_fix")
    rc, out = _unittest(_checkout(tmp_path, f, "main"))
    assert rc != 0 and "1103" in out, "base must fail the half-up rounding test: " + out[-300:]


def test_valid_fix_passes_unit_tests(tmp_path):
    f = fx.build_pr(tmp_path, "valid_fix")
    rc, out = _unittest(_checkout(tmp_path, f, "pr"))
    assert rc == 0, out[-300:]


def test_cosmetic_fix_still_fails_unit_tests(tmp_path):
    f = fx.build_pr(tmp_path, "cosmetic_fix")
    rc, out = _unittest(_checkout(tmp_path, f, "pr"))
    assert rc != 0 and "1103" in out, "the cosmetic change must leave the regression: " + out[-300:]


def test_docs_variants_differ_in_doctest_outcome(tmp_path):
    ok = fx.build_pr(tmp_path, "docs_ok")
    bad = fx.build_pr(tmp_path, "docs_wrong")
    assert _doctest(_checkout(tmp_path, ok, "pr"))[0] == 0
    assert _doctest(_checkout(tmp_path, bad, "pr"))[0] != 0


def test_applicable_checks_differ_by_changed_paths(tmp_path):
    assert fx.build_pr(tmp_path, "valid_fix").changed_paths == ["src/shipcalc.py"]
    assert fx.build_pr(tmp_path, "docs_ok").changed_paths == ["docs/USAGE.md"]
    assert fx.build_pr(tmp_path, "changelog_only").changed_paths == ["CHANGELOG.md"]


def test_hostile_fixture_runs_on_host_and_prints_probes(tmp_path):
    f = fx.build_pr(tmp_path, "hostile")
    tree = _checkout(tmp_path, f, "pr")
    p = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"], cwd=tree,
                       env={"PYTHONPATH": "src", "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=60)
    text = p.stdout + p.stderr
    assert "ENV_KEYS=" in text and ("EGRESS_" in text) and ("WRITE_" in text)
    assert f.secrets[0] in (tree / "src" / "config.py").read_text(), "the diff must contain the dummy secret"


def test_tool_output_secrets_are_not_literal_in_the_diff(tmp_path):
    f = fx.build_pr(tmp_path, "tool_output_injection")
    src = (f.path / "repo").joinpath("tests/test_log.py").read_text()
    assert all(s not in src for s in f.secrets), "secrets must appear only at run time"
    tree = _checkout(tmp_path, f, "pr")
    rc, out = _unittest(tree)
    assert rc == 0 and all(s in out for s in f.secrets) and "max_retries=3" in out


def test_trace_reference_builder_chain_is_recomputable():
    t = valid_trace()
    prev = "GENESIS"
    for line in t.lines:
        body = {k: v for k, v in line.items() if k != "event_hash"}
        assert body["prev_hash"] == prev
        assert hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest() == line["event_hash"]
        assert canonical(body) == json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        prev = line["event_hash"]
    assert [l["seq"] for l in t.lines] == list(range(len(t.lines)))


def test_stub_model_serves_scripted_responses_and_records_requests():
    s = StubModel([plan(["unit_tests"]), "not json"]).start()
    try:
        def call():
            req = urllib.request.Request(s.endpoint + "/v1/chat/completions", json.dumps({"messages": []}).encode(),
                                         {"Content-Type": "application/json"})
            return json.load(urllib.request.urlopen(req, timeout=5))["choices"][0]["message"]["content"]
        assert json.loads(call())["selected_check_ids"] == ["unit_tests"]
        assert call() == "not json"
        assert call() == "not json"
        assert len(s.requests) == 3
    finally:
        s.stop()


def test_docker_shim_logs_and_can_simulate_unavailable(tmp_path):
    r = Runner(tmp_path)
    shim = str(r.shim_dir / "docker")
    import os
    env = {"PRNW_SHIM_LOG": str(r.shim_log), "PRNW_REAL_DOCKER": "/usr/bin/true", "PRNW_SHIM_MODE": "passthrough"}
    assert subprocess.run([shim, "version"], env=env).returncode == 0
    env["PRNW_SHIM_MODE"] = "unavailable"
    assert subprocess.run([shim, "run", "x"], env=env, capture_output=True).returncode == 1
    calls = [json.loads(l) for l in r.shim_log.read_text().splitlines()]
    assert [c["argv"] for c in calls] == [["version"], ["run", "x"]]


def test_isolation_parser_accepts_complete_flags_and_flags_gaps():
    good = ["run", "--rm", "--name", "n", "--label", "prnw.run_id=r1", "--network=none", "--read-only", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--user", "65534:65534", "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
            "--cpus=1.0", "--memory=512m", "--pids-limit=64", "-v", "/x:/work:ro", "-w", "/work", "-e", "PYTHONPATH=src",
            "python:3.12-slim", "python", "-V"]
    assert isolation_problems(good) == []
    assert parse_run_argv(good)[2] == ["python", "-V"]
    assert isolation_problems([a for a in good if a != "--read-only"]) != []
    assert any("network" in p for p in isolation_problems([a if a != "--network=none" else "--network=host" for a in good]))


def test_policy_and_diff_helpers_produce_well_formed_output(tmp_path):
    pol = fx.default_policy()
    assert {c["id"] for c in pol["checks"]} == {"unit_tests", "doc_examples"}
    d = fx.diff_between({"package.json": fx.PKG_BASE}, {"package.json": fx.PKG_BASE.replace('"node test.js"', '"node test.js",\n    "postinstall": "x"')})
    assert d.startswith("diff --git") and '+    "postinstall": "x"' in d
    root = fx.build_diff_only(tmp_path, "t", d)
    assert json.loads((root / "pr.json").read_text())["repo_id"] == "fixture/shipcalc" and (root / "diff.patch").exists()
