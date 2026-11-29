"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. Finding H1 of review13 (approved by KyJahn, 2026-11-29).

H1: when `--results` is a pre-existing dangling symlink, a failed or refused `run` must leave that symlink alone. It must still
exist (os.path.lexists), still be a symlink and still point at the same target string, and nothing may be created at or under
the target. Every repository is synthetic; no LamportLogic data is read or run.
"""
import os
from pathlib import Path

import pytest

import pilot_synth as ps
from test_pilot_review11 import Quick

SCRATCH4 = Path("/Users/ky/pnw-task1/pilot-teststage4/tmp")


@pytest.fixture
def wd(monkeypatch):
    monkeypatch.setattr(ps, "PRIVATE_ROOT", SCRATCH4)
    d = ps.private_dir("r13")
    yield d
    ps.rmtree_force(d)


@pytest.mark.parametrize("target_kind", ["absolute", "relative"])
@pytest.mark.parametrize("auth_kind", ["valid", "banned_wording", "missing"])
def test_h1_dangling_symlink_results_survives_failed_or_refused_run(wd, target_kind, auth_kind):
    link = wd / "results-link"
    target_str = str(wd / "nowhere") if target_kind == "absolute" else "nowhere"
    os.symlink(target_str, link)
    assert os.path.islink(link) and not os.path.exists(link)  # fixture check: dangling
    auth = {"valid": ps.AUTHORIZATION_TEXT, "banned_wording": "KyJahn approved this replay on 2026-11-29", "missing": None}[auth_kind]
    q = Quick(wd, ps.build_single, 1, auth=auth, results=lambda _q: link)
    try:
        q.go()
    finally:
        q.close()
    assert q.cp.returncode != 0, "the run must fail or be refused here: " + q.text[-400:]
    # H1: the user's symlink is untouched.
    assert os.path.lexists(link), "H1: the pre-existing dangling symlink was deleted by the failed run"
    assert os.path.islink(link), "H1: the path is no longer a symlink"
    assert os.readlink(link) == target_str, "H1: the symlink target string changed"
    # Nothing was created at or under the target.
    resolved = link.parent / target_str if target_kind == "relative" else Path(target_str)
    assert not os.path.lexists(resolved), "H1: something was created at the symlink target"
    assert not any(p.name == "nowhere" for p in wd.iterdir())
