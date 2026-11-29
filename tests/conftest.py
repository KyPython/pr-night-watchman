"""Shared fixtures. Tests that need a real runtime or a real model say so with a marker.

If a prerequisite is missing the test is reported as NOT_RUN (a skip whose reason starts with
NOT_RUN). That is not a pass. The red-run record counts these separately.
"""
import os
import shutil
from pathlib import Path
import socket
import subprocess
import time
import urllib.request

import pytest

from harness import fixtures as fx
from harness import lifelock
from harness.runner import IMAGE, REAL_DOCKER, ModelRef, Runner
from harness.stub_model import StubModel


@pytest.fixture(autouse=True)
def _release_held_pid_files():
    """Test stage, Kiro test-stage session, 2026-11-29, DRAFT. Close the lock-holding pid files of simulated supervisors."""
    yield
    lifelock.release_all()


@pytest.fixture
def runner(tmp_path):
    r = Runner(tmp_path)
    yield r
    r.cleanup()


@pytest.fixture
def make_stub():
    made = []

    def _make(responses=None, delay=0.0):
        s = StubModel(responses, delay).start()
        made.append(s)
        return s

    yield _make
    for s in made:
        s.stop()


@pytest.fixture
def policy(runner):
    def _make(**limits):
        return runner.write_policy(fx.default_policy(**limits))
    return _make


@pytest.fixture(scope="session")
def sandbox_ready():
    try:
        p = subprocess.run([REAL_DOCKER, "info"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        pytest.skip("NOT_RUN: container runtime not reachable (%s)" % exc)
    if p.returncode != 0:
        pytest.skip("NOT_RUN: container runtime not reachable: %s" % p.stderr.strip()[:200])
    q = subprocess.run([REAL_DOCKER, "image", "inspect", IMAGE], capture_output=True, text=True)
    if q.returncode != 0:
        pytest.skip("NOT_RUN: image %s is not present locally. Pull python:3.12-slim and confirm its digest first." % IMAGE)
    return True


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def real_model():
    path = os.environ.get("PRNW_MODEL_PATH")
    binary = shutil.which("llama-server")
    if not path or not os.path.exists(path):
        pytest.skip("NOT_RUN: set PRNW_MODEL_PATH to the Qwen3-0.6B GGUF file")
    if not binary:
        pytest.skip("NOT_RUN: llama-server is not installed")
    port = _free_port()
    proc = subprocess.Popen([binary, "-m", path, "--host", "127.0.0.1", "--port", str(port), "-c", "4096", "-ngl", "99",
                             "--no-webui"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    endpoint = "http://127.0.0.1:%d" % port
    end = time.time() + 120
    while time.time() < end:
        try:
            urllib.request.urlopen(endpoint + "/health", timeout=2)
            break
        except OSError:
            if proc.poll() is not None:
                pytest.skip("NOT_RUN: llama-server exited early")
            time.sleep(0.5)
    else:
        proc.kill()
        pytest.skip("NOT_RUN: llama-server did not become ready")
    yield ModelRef(endpoint, path)
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture(autouse=True)
def _prerequisites(request):
    if request.node.get_closest_marker("real_sandbox"):
        request.getfixturevalue("sandbox_ready")
    if request.node.get_closest_marker("real_model"):
        request.getfixturevalue("real_model")


def pytest_configure(config):
    """Keep temporary files under the repo (Colima shares only the home directory with its VM), one folder per process.

    A fixed basetemp is emptied at the start of every pytest session, so two sessions sharing one would delete each
    other's files mid-run.
    """
    if not config.option.basetemp:
        base = Path(__file__).resolve().parents[1] / ".pytest-tmp" / ("p%d" % os.getpid())
        config.option.basetemp = str(base)
