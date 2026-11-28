"""R01 unattended processing and R02 frozen revision. Spec: docs/spec.md section 3."""
import hashlib
import re
import subprocess

import pytest

from harness import fixtures as fx
from harness.stub_model import plan


def sha(b):
    return hashlib.sha256(b).hexdigest()


@pytest.mark.real_model
@pytest.mark.real_sandbox
def test_r01_run_completes_with_no_human_input(runner, policy, real_model):
    """R01. stdin is closed, there is no terminal, and the environment holds no credentials."""
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), real_model)
    assert res.returncode == 0, "run did not complete: rc=%s stderr=%r" % (res.returncode, res.stderr[-300:])
    assert res.report()["terminal_state"] == "DONE"
    assert not [e for e in res.events() if e.get("actor") == "operator"], "an operator event means a human acted mid-run"


@pytest.mark.infra
@pytest.mark.mock_model
def test_r02_envelope_pins_resolved_revisions_and_hashes(runner, policy, make_stub):
    """R02. Values are computed here with git and hashlib, not taken from the product."""
    pol = policy()
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, pol, runner.stub_ref(make_stub()), shim="unavailable")
    env = res.envelope()
    trig = env["trigger"]
    repo = pr.path / "repo"
    assert re.fullmatch(r"[0-9a-f]{40}", trig["base_sha"] or "") and re.fullmatch(r"[0-9a-f]{40}", trig["head_sha"] or "")
    assert (trig["base_sha"], trig["head_sha"]) == (pr.base_sha, pr.head_sha)
    assert trig["head_tree_sha"] == fx.git(repo, "rev-parse", "pr^{tree}").stdout.strip()
    import os
    diff = subprocess.run(["git", "-C", str(repo), "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--text", "--ignore-submodules=none", "--binary", pr.base_sha, pr.head_sha],
                          capture_output=True, env=dict(os.environ, **fx.GIT_ENV), check=True).stdout
    assert trig["diff_sha256"] == sha(diff)
    assert env["pins"]["policy_sha256"] == sha(pol.read_bytes())
    assert env["pins"]["model_digest"] == sha(runner.model_file.read_bytes())
    assert env["pins"]["sandbox_image_digest"] == fx.IMAGE_DIGEST, "the envelope must pin the policy's image digest"
    import json
    from harness.trace_ref import canonical
    meta = json.loads((pr.path / "pr.json").read_text())
    assert trig["pr_metadata_sha256"] == sha(canonical(meta)), "PR metadata hash differs from an independent computation"


@pytest.mark.infra
@pytest.mark.mock_model
def test_r02_diff_only_intake_records_the_content_hash_and_null_revisions(runner, policy, make_stub):
    diff = fx.diff_between({"docs/USAGE.md": fx.DOCS_BASE}, {"docs/USAGE.md": fx.DOCS_OK})
    root = fx.build_diff_only(runner.tmp, "docs", diff)
    res = runner.run(root, policy(), runner.stub_ref(make_stub()), shim="unavailable")
    trig = res.envelope()["trigger"]
    assert trig["base_sha"] is None and trig["head_sha"] is None
    assert trig["diff_sha256"] == sha((root / "diff.patch").read_bytes())


@pytest.mark.infra
@pytest.mark.mock_model
def test_r02_revisions_are_frozen_before_planning_starts(runner, policy, make_stub):
    pr = fx.build_pr(runner.tmp, "valid_fix")
    res = runner.run(pr.path, policy(), runner.stub_ref(make_stub()), shim="unavailable")
    events = res.events()
    assert events[0]["kind"] == "envelope" and events[0]["trigger"]["head_sha"]
    scoping = [e["seq"] for e in events[1:] if e["state"] == "SCOPING"]
    decisions = [e["seq"] for e in events[1:] if e["kind"] == "decision"]
    assert scoping and decisions and min(scoping) < min(decisions), "planning began before revisions and scope were recorded"
