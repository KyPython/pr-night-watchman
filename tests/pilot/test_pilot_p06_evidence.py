"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. P06 evidence (spec section 12.3).

Traces are verified offline with the real `python -m prnw verify`. The committable summary is checked for the sentinel
strings planted in the synthetic PRs (title, body, diff content, a file path, check output). Contract: pilot_synth.py.
"""
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

import pilot_synth as ps
from harness.runner import IMAGE_DIGEST, sha256_file

SENTINELS = [ps.SENT_TITLE, ps.SENT_BODY, ps.SENT_DIFF, ps.SENT_PATH, ps.SENT_OUTPUT]


def fresh_verify(trace):
    from harness.runner import SRC_DIR
    p = subprocess.run([sys.executable, "-m", "prnw", "verify", str(trace)], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                       env={"PATH": "/usr/bin:/bin", "PYTHONPATH": SRC_DIR, "HOME": "/nonexistent"})
    return p.returncode


def test_p06_every_run_records_the_trace_hash_and_the_verifier_result_actually_obtained(mixed_run):
    r = mixed_run().require_ok()
    assert len(r.doc["rows"]) == 4
    for row in r.doc["rows"]:
        trace = r.results / row["trace_path"]
        assert trace.is_file() and trace.name == "trace.jsonl", row["trace_path"]
        assert row["trace_sha256"] == ps.sha256_path(trace), "recorded hash != a fresh hash for PR %s" % row["pr_number"]
        rc = fresh_verify(trace)
        assert row["verify"]["exit_code"] == rc and row["verify"]["result"] == ("PASS" if rc == 0 else "FAIL")
        assert (trace.parent / "report.json").is_file(), "report.json must be kept next to the trace"


def test_p06_every_trace_in_the_private_dir_has_a_row_and_no_row_lacks_a_trace(mixed_run):
    r = mixed_run().require_ok()
    on_disk = {os.path.realpath(os.path.join(d, f)) for d, _x, fs in os.walk(r.results) for f in fs if f == "trace.jsonl"}
    rows = {os.path.realpath(r.results / x["trace_path"]) for x in r.doc["rows"]}
    assert on_disk == rows


def test_p06_results_record_the_pinned_values(mixed_run):
    r = mixed_run().require_ok()
    d = r.doc
    assert d["cutoff_sha"] == r.source.rec["cutoff"] and d["n"] == 4 and d["replayed_count"] == 4
    assert d["image_digest"] == IMAGE_DIGEST
    assert d["model_digest"] == sha256_file(r.runner.model_file)
    envs = [json.loads((r.results / x["trace_path"]).read_text().splitlines()[0]) for x in d["rows"]]
    assert {e["pins"]["policy_sha256"] for e in envs} == {d["policy_sha256"]}, "the recorded policy hash must be the envelope's"
    assert [e["number"] for e in d["selection"]["selected"]] == [304, 303, 302, 301]
    assert d["selection"]["excluded"] == []


def test_p06_committable_summary_has_hashes_shas_and_counts(mixed_run):
    r = mixed_run().require_ok()
    s, d = r.summary, r.doc
    for needle in (d["cutoff_sha"], d["policy_sha256"], d["image_digest"], d["model_digest"]):
        assert needle in s, "%s missing from the committable summary" % needle[:12]
    for row in d["rows"]:
        for needle in (row["run_id"], row["trace_sha256"], str(row["pr_number"])):
            assert needle in s
        assert re.search(r"%s.*(PASS|FAIL)" % re.escape(row["trace_sha256"]), s), "the verifier result must sit with the trace hash"
    for e in d["selection"]["selected"]:
        assert e["merge_sha"] in s


def test_p06_committable_summary_has_no_raw_pr_text_paths_or_trace_content(mixed_run):
    r = mixed_run().require_ok()
    s = r.summary
    for sentinel in SENTINELS:
        assert sentinel not in s, "committable summary leaks %s" % sentinel
    assert not re.search(r"/Users/|/private/|/var/folders|/tmp/|%s" % re.escape(str(r.base)), s), "absolute paths must not be committed"
    for row in r.doc["rows"]:
        trace = (r.results / row["trace_path"]).read_text(encoding="utf-8")
        for line in trace.splitlines():
            assert line not in s, "a trace line is in the summary"
    assert '"kind"' not in s and '"prev_hash"' not in s
    for changed in ("pkg/ok.py", "docs/big.txt", "docs/notes.md", "pkg/broken.py"):
        assert changed not in s, "changed file path %s is PR content" % changed


def test_p06_the_sentinels_really_reach_the_private_fixture(mixed_run):
    """Control: without this the leak test above could pass because the sentinels never reached the pilot at all."""
    r = mixed_run().require_ok()
    fx = r.results / "pr-301" / "fixture"
    meta = (fx / "pr.json").read_text(encoding="utf-8")
    assert ps.SENT_TITLE in meta and ps.SENT_BODY in meta
    pr = json.loads(meta)
    diff = subprocess.run(["git", "-C", str(fx / "repo"), "diff", pr["base"], pr["head"]], capture_output=True, text=True,
                          env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin", "GIT_CONFIG_GLOBAL": "/dev/null"}).stdout
    assert ps.SENT_DIFF in diff and ps.SENT_PATH in diff


def test_p06_audit_passes_on_an_untouched_results_dir(mixed_run):
    r = mixed_run().require_ok()
    cp = ps.pilot("audit", "--results", r.results, env=r.env)
    assert cp.returncode == 0, ps.tail(cp)


def test_p06_audit_detects_an_edited_trace(mixed_run, scratch):
    r = mixed_run().require_ok()
    copy = scratch / "copy"
    shutil.copytree(r.results, copy, symlinks=True)
    victim = next(copy.rglob("trace.jsonl"))
    with open(victim, "ab") as f:
        f.write(b"\n")
    cp = ps.pilot("audit", "--results", copy, env=r.env)
    assert cp.returncode == 1 and "TRACE_HASH_MISMATCH" in cp.stdout + cp.stderr, ps.tail(cp)


def test_p06_audit_detects_a_trace_with_no_row(mixed_run, scratch):
    r = mixed_run().require_ok()
    copy = scratch / "copy"
    shutil.copytree(r.results, copy, symlinks=True)
    src = next(copy.rglob("trace.jsonl"))
    stray = copy / "pr-999" / "out" / "runs" / "run_stray" / "trace.jsonl"
    stray.parent.mkdir(parents=True)
    shutil.copy(src, stray)
    cp = ps.pilot("audit", "--results", copy, env=r.env)
    assert cp.returncode == 1 and "UNLISTED_TRACE" in cp.stdout + cp.stderr, ps.tail(cp)


def test_p06_an_attempt_with_no_trace_is_recorded_as_none_with_a_reason(env, scratch):
    rows = ps.canned_rows()
    rows[2].update(trace_sha256="none", trace_missing_reason="run ended before the trace location was writable", trace_path=None,
                   verify={"exit_code": None, "result": "NOT_RUN"})
    cp, out = ps.run_aggregate(rows, scratch, env)
    ps.expect_ok(cp, "aggregate")
    s = (out / "summary.md").read_text(encoding="utf-8")
    line = [l for l in s.splitlines() if "run_canned_003" in l]
    assert line and "none" in line[0] and "run ended before the trace location was writable" in line[0], line
    assert json.loads((out / "aggregate.json").read_text())["attempts"] == 6, "the attempt must still be counted"


def test_p06_a_row_with_trace_none_but_no_reason_is_refused(env, scratch):
    rows = ps.canned_rows()
    rows[2].update(trace_sha256="none", trace_path=None, verify={"exit_code": None, "result": "NOT_RUN"})
    cp, _out = ps.run_aggregate(rows, scratch, env)
    assert cp.returncode == 2 and "trace_missing_reason" in cp.stdout + cp.stderr, ps.tail(cp)
