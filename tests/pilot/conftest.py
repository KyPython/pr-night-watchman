"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. Fixtures for the pilot tests (spec section 12).

The shared replay runs are lazy: nothing runs until a test asks, and a missing implementation is reported by the
test that asked ("MISSING IMPLEMENTATION"), not as a fixture error.
"""
import pytest

import pilot_synth as ps


@pytest.fixture(scope="session")
def mixed_run():
    holder = {}

    def get():
        if "run" not in holder:
            holder["run"] = ps.ReplayRun(ps.build_mixed, n=4, prefix="mixed").execute()
        return holder["run"]
    yield get
    if "run" in holder:
        holder["run"].close()


@pytest.fixture
def scratch():
    d = ps.private_dir("scratch")
    yield d
    ps.rmtree_force(d)


@pytest.fixture
def history(scratch):
    return ps.build_history(scratch / "history")


@pytest.fixture
def env(scratch):
    return ps.base_env(scratch)


@pytest.fixture(autouse=True)
def _no_leftover_containers():
    before = set(ps.leftover_containers()) if ps.docker_ready() is None else set()
    yield
    if ps.docker_ready() is None:
        left = set(ps.leftover_containers()) - before
        if left:
            from harness.runner import REAL_DOCKER
            import subprocess
            subprocess.run([REAL_DOCKER, "rm", "-f", *left], capture_output=True)
            pytest.fail("a pilot test left prnw containers behind: %s" % sorted(left), pytrace=False)
