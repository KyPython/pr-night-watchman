"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. P08 product unchanged, run only as `python -m prnw` (spec 12.3).

Static checks of the pilot source (they fail until pilot/ exists), one runtime check of how the product is invoked, and
two guard tests that pass today and must keep passing: the product and spec sections 1 to 11 are not modified.
"""
import ast
import json
import os
import re
import subprocess

import pytest

import pilot_synth as ps

SUBMISSION_TAG = "agentware-2026-submission"


def pilot_sources():
    if not ps.PILOT_DIR.is_dir():
        ps.missing("pilot/ does not exist yet, so there is no pilot source to check")
    files = sorted(ps.PILOT_DIR.rglob("*.py"))
    if not files:
        ps.missing("pilot/ holds no Python source yet")
    return files


def git(*args):
    p = subprocess.run(["git", "-C", str(ps.REPO), *args], capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin", "GIT_OPTIONAL_LOCKS": "0", "HOME": "/nonexistent"})
    return p.returncode, p.stdout.strip()


def test_p08_pilot_source_imports_no_prnw_module():
    for f in pilot_sources():
        tree = ast.parse(f.read_text(encoding="utf-8"), str(f))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not any(a.name.split(".")[0] == "prnw" for a in node.names), "%s imports prnw (line %d)" % (f, node.lineno)
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] != "prnw", "%s imports from prnw (line %d)" % (f, node.lineno)
            elif isinstance(node, ast.Call):
                fn = ast.unparse(node.func)
                if fn in ("importlib.import_module", "__import__", "import_module") and node.args and isinstance(node.args[0], ast.Constant):
                    assert not str(node.args[0].value).startswith("prnw"), "%s imports prnw dynamically (line %d)" % (f, node.lineno)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not re.fullmatch(r"prnw\.(supervisor|intake|policy|sandbox|trace|verify|outcome|model|cli|canon|idem|proc|redact|staticgate)", node.value), "%s names a prnw internal module %r" % (f, node.value)
        text = f.read_text(encoding="utf-8")
        assert not re.search(r"sys\.path\.(insert|append)\([^)]*src", text), "%s puts the product source on sys.path" % f


def test_p08_pilot_source_runs_the_product_through_python_dash_m_prnw():
    text = "\n".join(f.read_text(encoding="utf-8") for f in pilot_sources())
    assert re.search(r"""["']-m["']\s*,\s*["']prnw["']""", text), 'the pilot must build the command ["-m", "prnw", ...]'
    for sub in ("run", "verify"):
        assert re.search(r"""["']%s["']""" % sub, text), "the pilot must call `prnw %s`" % sub


def test_p01_pilot_source_has_no_github_api_or_token():
    text = "\n".join(f.read_text(encoding="utf-8") for f in pilot_sources())
    for banned in (r"api\.github\.com", r"GITHUB_TOKEN", r"GH_TOKEN", r"\bgh\s+(api|pr|auth)"):
        assert not re.search(banned, text), "forbidden reference in the pilot source: %s" % banned


def test_p08_real_run_gives_each_pr_a_fresh_out_and_a_private_work_dir_outside_it(mixed_run):
    r = mixed_run().require_ok()
    calls = [e for e in r.doc["command_log"] if "-m" in e["argv"] and "prnw" in e["argv"] and "run" in e["argv"]]
    assert len(calls) == 4, "one `python -m prnw run` per selected PR, got %d" % len(calls)
    outs = [os.path.realpath(e["argv"][e["argv"].index("--out") + 1]) for e in calls]
    assert len(set(outs)) == 4, "--out must be fresh per replay (R09)"
    for e, out in zip(calls, outs):
        argv = e["argv"]
        assert argv[argv.index("-m") + 1] == "prnw" and argv[argv.index("-m") + 2] == "run"
        assert "--pr" in argv and "--policy" in argv
        work = e["env"].get("PRNW_WORK_DIR")
        assert work, "the pilot must set PRNW_WORK_DIR for the run"
        w = os.path.realpath(work)
        assert not (w == out or w.startswith(out + os.sep) or out.startswith(w + os.sep)), "PRNW_WORK_DIR must be outside --out"
        assert w.startswith(os.path.realpath(r.results) + os.sep)
    verifies = [e for e in r.doc["command_log"] if "prnw" in e["argv"] and "verify" in e["argv"]]
    assert len(verifies) >= 4, "every trace must be verified with `python -m prnw verify`"


# ---- guards: these pass today and must keep passing -------------------------------------------------------------
def test_p08_guard_submission_tag_is_unchanged():
    rc, out = git("rev-parse", SUBMISSION_TAG + "^{commit}")
    assert rc == 0 and out.startswith("10fde3e"), "the submission tag moved or is missing: %r" % out


def test_p08_guard_product_source_and_spec_sections_1_to_11_are_unchanged():
    rc, out = git("diff", "--name-only", SUBMISSION_TAG, "--", "src/prnw")
    assert rc == 0 and out == "", "src/prnw differs from the submission tag: %r" % out
    rc, num = git("diff", "--numstat", SUBMISSION_TAG, "--", "docs/spec.md")
    assert rc == 0
    if num:
        added, deleted, _ = num.split("\t")
        assert deleted == "0", "docs/spec.md has deletions or edits relative to the tag, so sections 1 to 11 changed"
    rc, hunks = git("diff", "-U0", SUBMISSION_TAG, "--", "docs/spec.md")
    starts = [int(m.group(1)) for m in re.finditer(r"(?m)^@@ -(\d+)", hunks)]
    assert all(s >= 336 for s in starts), "a spec hunk starts inside sections 1 to 11: %r" % starts
