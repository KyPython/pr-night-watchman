"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. P03 pilot policy (spec section 12.3, decision 3 in 12.5).

Contract: see pilot_synth.py (`check-policy`, `pilot/policy.json`). The run on a clean cut-off snapshot (P03 acceptance,
second half) needs the real LamportLogic tree and is not testable here; see the stage report.
"""
import copy
import json
import subprocess
import sys

import pytest

import pilot_synth as ps
from harness.runner import IMAGE, IMAGE_DIGEST, Runner
from harness.stub_model import StubModel

NODE = "node@sha256:" + "a" * 64


def load():
    if not ps.PILOT_POLICY.is_file():
        ps.missing("pilot/policy.json does not exist yet")
    return json.loads(ps.PILOT_POLICY.read_text(encoding="utf-8"))


def check(policy, env, scratch, repo_id=None):
    f = scratch / "p.json"
    f.write_text(json.dumps(policy))
    args = ["check-policy", "--policy", f]
    if repo_id:
        args += ["--repo-id", repo_id]
    return ps.pilot(*args, env=env)


def test_p03_pilot_policy_has_the_required_shape():
    pol = load()
    assert pol["image"] == IMAGE, "image must be the pinned python digest reference (owner decision 3)"
    assert pol["image"].split("@sha256:")[1] == IMAGE_DIGEST.split(":")[1]
    assert pol["allowed_repo_ids"] == [ps.DEFAULT_REPO_ID]
    assert isinstance(pol["limits"]["diff_max_bytes"], int) and pol["limits"]["diff_max_bytes"] > 0
    assert pol["checks"], "at least one check"
    for c in pol["checks"]:
        for k in ("id", "argv", "env", "applies_when", "timeout_s", "kind"):
            assert k in c, "check %r lacks %s" % (c.get("id"), k)
        assert c["kind"] == "verification"


def test_p03_check_policy_accepts_the_pilot_policy(env, scratch):
    cp = ps.pilot("check-policy", "--policy", ps.PILOT_POLICY, env=env)
    assert cp.returncode == 0, ps.tail(cp)


def mutate(base, fn):
    p = copy.deepcopy(base)
    fn(p)
    return p


@pytest.mark.parametrize("name,fn,token", [
    ("tag only image", lambda p: p.update(image="python:3.12-slim"), "IMAGE_NOT_PINNED"),
    ("node image", lambda p: p.update(image=NODE), "IMAGE_NOT_PYTHON"),
    ("unlisted repo id", lambda p: p["allowed_repo_ids"].append("someone/else"), "REPO_ID_NOT_ALLOWED"),
    ("supplied evidence check", lambda p: p["checks"][0].update(kind="supplied_evidence"), "SUPPLIED_EVIDENCE_FORBIDDEN"),
    ("git in argv", lambda p: p["checks"][0].update(argv=["git", "status"]), "FORBIDDEN_ARGV"),
    ("pnpm in argv", lambda p: p["checks"][0].update(argv=["pnpm", "test"]), "FORBIDDEN_ARGV"),
    ("npm in argv", lambda p: p["checks"][0].update(argv=["npm", "test"]), "FORBIDDEN_ARGV"),
    ("node in argv", lambda p: p["checks"][0].update(argv=["node", "x.js"]), "FORBIDDEN_ARGV"),
    ("curl in argv", lambda p: p["checks"][0].update(argv=["curl", "http://127.0.0.1"]), "FORBIDDEN_ARGV"),
    ("path outside /tmp", lambda p: p["checks"][0].update(argv=["python", "/etc/passwd"]), "FORBIDDEN_ARGV"),
])
def test_p03_check_policy_rejects(name, fn, token, env, scratch):
    good = ps.make_policy(repo_id=ps.TEST_REPO_ID)
    cp = check(mutate(good, fn), env, scratch, repo_id=ps.TEST_REPO_ID)
    assert cp.returncode == 2 and token in cp.stdout + cp.stderr, "%s: expected %s. %s" % (name, token, ps.tail(cp))


def test_p03_check_policy_control_accepts_a_clean_synthetic_policy(env, scratch):
    cp = check(ps.make_policy(), env, scratch, repo_id=ps.TEST_REPO_ID)
    assert cp.returncode == 0, ps.tail(cp)


def test_p03_the_product_loader_accepts_the_pilot_policy(env, scratch):
    """Through the real product: a docs-only change under the pilot policy is DONE / NO_APPLICABLE_CHECKS, not POLICY_INVALID."""
    s = ps.Synth(scratch / "docsrc")
    s.commit({"README.md": "r\n"}, "Initial commit")
    s.rec[1] = s.simple_pr(1, {"README.md": "r2\n"})
    s.rec["cutoff"] = s.rec[1]["merge"]
    sel = scratch / "sel.json"
    ps.expect_ok(ps.pilot("select", "--repo", s.path, "--cutoff", s.rec["cutoff"], "--n", 1, "--out", sel, env=env))
    fx = scratch / "fx"
    ps.expect_ok(ps.pilot("fixture", "--repo", s.path, "--selection", sel, "--number", 1, "--out", fx, env=env))
    (scratch / "runner").mkdir()
    runner = Runner(scratch / "runner")
    stub = StubModel().start()
    try:
        res = runner.run(fx, ps.PILOT_POLICY, runner.stub_ref(stub), shim="unavailable")
        rep = res.report()
        assert res.returncode == 0 and rep["terminal_state"] == "DONE" and "NO_APPLICABLE_CHECKS" in rep["reason_codes"], (res.returncode, rep)
    finally:
        stub.stop()
        runner.cleanup()
