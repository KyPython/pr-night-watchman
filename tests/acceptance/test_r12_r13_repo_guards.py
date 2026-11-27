"""R12 no credentials, no spend, and R13 judge reproduction evidence.

The R12 checks are regression guards: they pass today and must keep passing. R13 checks that a
human-measured record exists; it does not measure anything itself.
"""
import re
import subprocess

import pytest

from harness.runner import REPO_ROOT

SECRET_SHAPES = [r"AKIA[0-9A-Z]{16}", r"gh[pousr]_[A-Za-z0-9]{20,}", r"sk-[A-Za-z0-9]{20,}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
                 r"xox[baprs]-[A-Za-z0-9-]{10,}"]


def _tracked():
    out = subprocess.run(["git", "-C", str(REPO_ROOT), "ls-files"], capture_output=True, text=True, check=True).stdout.split()
    return [REPO_ROOT / f for f in out]


@pytest.mark.infra
def test_r12_no_tracked_file_holds_a_credential_shaped_string():
    hits = []
    for p in _tracked():
        if p.suffix in {".png", ".jpg", ".gguf"} or not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="ignore")
        for shape in SECRET_SHAPES:
            if re.search(shape, text):
                hits.append("%s matches %s" % (p.relative_to(REPO_ROOT), shape))
    assert not hits, hits


@pytest.mark.infra
def test_r12_env_example_sets_no_value_and_env_is_ignored():
    lines = [l.strip() for l in (REPO_ROOT / ".env.example").read_text().splitlines() if l.strip() and not l.strip().startswith("#")]
    assert all(re.fullmatch(r"[A-Z_][A-Z0-9_]*=\s*", l) for l in lines), "an example value is set: %r" % lines
    assert ".env" in (REPO_ROOT / ".gitignore").read_text().splitlines()
    assert ".env" not in [p.name for p in _tracked()]


@pytest.mark.manual_evidence
def test_r13_a_timed_clean_state_run_is_recorded_and_within_the_limit():
    """Fails until Task 10 records a measurement. A recorded FAIL also fails this test, which is the honest result."""
    rec = REPO_ROOT / "docs" / "evidence" / "judge-run.md"
    assert rec.exists(), "docs/evidence/judge-run.md does not exist: no clean-state timing has been recorded"
    text = rec.read_text()
    total = re.search(r"^TOTAL_SECONDS:\s*(\d+)\s*$", text, re.M)
    limit = re.search(r"^LIMIT_SECONDS:\s*(\d+)\s*$", text, re.M)
    slowest = re.search(r"^SLOWEST_STEP:\s*\S+", text, re.M)
    assert total and limit and slowest, "record must hold TOTAL_SECONDS, LIMIT_SECONDS and SLOWEST_STEP lines"
    assert int(limit.group(1)) == 900
    assert int(total.group(1)) <= 900, "the recorded clean-state run took %s s" % total.group(1)
