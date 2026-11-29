"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. P05 measurement (spec section 12.3, decisions 5 and 6 in 12.5).

Canned rows go through `replay.py aggregate`; a real run (mixed set) shows the per-PR fields and that the aggregate equals
what the rows imply. Contract: see pilot_synth.py for field names, definitions and denominators.
"""
import copy
import json
import os
import re
import statistics
from collections import Counter

import pytest

import pilot_synth as ps

ROW_FIELDS = ("pr_number", "run_id", "terminal_state", "outcome", "reason_codes", "applicable_check_ids", "selected_check_ids",
              "applicable_not_run", "executed", "runtime_s", "cleanup", "fixture_bytes", "ci_result", "trace_sha256", "verify",
              "cites", "merge_authorization")


def agg(rows, env, scratch, name="agg"):
    cp, out = ps.run_aggregate(rows, scratch, env, name)
    ps.expect_ok(cp, "aggregate")
    return json.loads((out / "aggregate.json").read_text(encoding="utf-8")), (out / "summary.md").read_text(encoding="utf-8")


# ---- canned rows ----------------------------------------------------------------------------------------------
def test_p05_aggregate_counts_and_denominators_from_canned_rows(env, scratch):
    a, s = agg(ps.canned_rows(), env, scratch)
    assert a["attempts"] == 6
    assert a["outcome_counts"] == {"CHECKS-PASSED": 2, "CHECKS-FAILED": 1, "INCONCLUSIVE": 3}
    assert a["coverage"] == {"numerator": 4, "denominator": 6}
    assert a["omissions"]["count"] == 2 and a["omissions"]["denominator"] == 7
    assert a["omissions"]["rate"] == pytest.approx(2 / 7)
    assert a["budget_exceeded"] == 1 and a["no_applicable_checks"] == 1
    assert a["runtime_median_s"] == pytest.approx(3.5) and a["runtime_max_s"] == pytest.approx(10.0)
    assert a["cleanup_not_removed"] == 1, "only row 5 (work_dir REMAINING) has a cleanup state other than removed"
    assert "4 of 6" in s and "2 of 7" in s, "the denominators must be stated in the summary"


def test_p05_ci_comparison_not_measured_is_printed_and_ci_is_never_inferred(env, scratch):
    a, s = agg(ps.canned_rows(), env, scratch)
    assert "CI COMPARISON NOT MEASURED" in s.splitlines() or any(l.strip() == "CI COMPARISON NOT MEASURED" for l in s.splitlines())
    assert a["ci_comparison"] == "NOT_MEASURED"
    assert set(a["ci_agreement"].values()) == {"UNKNOWN"}, "merged is not evidence of a CI result"


def test_p05_known_ci_results_give_per_pr_agreement_and_no_not_measured_line(env, scratch):
    rows = ps.canned_rows()
    ci = {1: "success", 2: "success", 3: "success", 4: "success", 5: "failure", 6: "success"}
    for r in rows:
        r["ci_result"] = {"status": "KNOWN", "source": "synthetic-test-source", "value": ci[r["pr_number"]]}
    a, s = agg(rows, env, scratch)
    assert a["ci_comparison"] == "MEASURED"
    assert a["ci_agreement"] == {"1": "AGREE", "2": "DISAGREE", "3": "NOT_COMPARABLE", "4": "NOT_COMPARABLE", "5": "DISAGREE",
                                 "6": "NOT_COMPARABLE"}
    assert "CI COMPARISON NOT MEASURED" not in s


def test_p05_summary_states_sample_scope_threshold_and_an_empty_decision(env, scratch):
    _a, s = agg(ps.canned_rows(), env, scratch)
    assert re.search(r"(?m)^SAMPLE:.*supports no claim beyond them", s), s
    assert re.search(r"(?m)^NO THRESHOLD SET IN ADVANCE", s)
    assert re.search(r"(?m)^DECISION:[ \t]*$", s), "the decision line must be present and empty (KyJahn fills it)"


def test_p05_failed_checks_are_listed_individually_with_cites_and_default_unclassified(env, scratch):
    a, s = agg(ps.canned_rows(), env, scratch)
    assert a["failed_checks"] == [{"pr_number": 2, "run_id": "run_canned_002", "cites": ["e7"], "failure_class": "UNCLASSIFIED"}]
    line = [l for l in s.splitlines() if "run_canned_002" in l]
    assert line and "e7" in line[0] and "UNCLASSIFIED" in line[0], line


def test_p05_failure_that_also_fails_on_the_base_is_fails_on_base(env, scratch):
    rows = ps.canned_rows()
    rows[1]["baseline_check_exit_codes"] = {"py_ast": 1}
    a, _s = agg(rows, env, scratch)
    assert a["failed_checks"][0]["failure_class"] == "FAILS_ON_BASE"


def test_p05_failure_that_passes_on_the_base_stays_unclassified(env, scratch):
    rows = ps.canned_rows()
    rows[1]["baseline_check_exit_codes"] = {"py_ast": 0}
    a, _s = agg(rows, env, scratch)
    assert a["failed_checks"][0]["failure_class"] == "UNCLASSIFIED"


@pytest.mark.parametrize("by", ["agent", "kiro", "codex", "cursor", "pilot", "", "claude"])
def test_p05_an_agent_can_never_set_confirmed(by, env, scratch):
    rows = ps.canned_rows()
    rows[1]["classification"] = {"class": "CONFIRMED", "by": by, "evidence": "a real defect"}
    a, s = agg(rows, env, scratch)
    assert a["failed_checks"][0]["failure_class"] == "UNCLASSIFIED"
    assert "CONFIRMED" not in json.dumps(a["failed_checks"]) and a["failure_class_counts"].get("CONFIRMED", 0) == 0


def test_p05_a_human_classification_by_kyjahn_is_kept(env, scratch):
    rows = ps.canned_rows()
    rows[1]["classification"] = {"class": "CONFIRMED", "by": "KyJahn", "evidence": "trace e7 shows the real defect"}
    a, _s = agg(rows, env, scratch)
    assert a["failed_checks"][0]["failure_class"] == "CONFIRMED"
    rows[1]["classification"] = {"class": "FALSE_FLAG", "by": "KyJahn", "evidence": "sandbox artefact"}
    a2, _s2 = agg(rows, env, scratch, name="agg2")
    assert a2["failed_checks"][0]["failure_class"] == "FALSE_FLAG"


def test_p05_confirmed_without_evidence_is_not_accepted(env, scratch):
    rows = ps.canned_rows()
    rows[1]["classification"] = {"class": "CONFIRMED", "by": "KyJahn", "evidence": ""}
    a, _s = agg(rows, env, scratch)
    assert a["failed_checks"][0]["failure_class"] == "UNCLASSIFIED"


@pytest.mark.parametrize("field", ["applicable_not_run", "cleanup", "runtime_s", "fixture_bytes", "ci_result", "applicable_check_ids"])
def test_p05_a_row_missing_a_required_field_is_refused_by_name(field, env, scratch):
    rows = ps.canned_rows()
    del rows[0][field]
    cp, _out = ps.run_aggregate(rows, scratch, env)
    assert cp.returncode == 2 and field in cp.stdout + cp.stderr, ps.tail(cp)


# ---- a real run -----------------------------------------------------------------------------------------------
def test_p05_real_rows_carry_every_field(mixed_run):
    r = mixed_run().require_ok()
    for row in r.doc["rows"]:
        missing = [f for f in ROW_FIELDS if f not in row]
        assert not missing, "PR %s lacks %s" % (row.get("pr_number"), missing)
    p = r.rows()[301]
    assert p["applicable_check_ids"] == ["py_ast"] and p["selected_check_ids"] == ["py_ast"] and p["applicable_not_run"] == []
    assert p["executed"] == [{"id": "py_ast", "exit_code": 0}]
    assert isinstance(p["runtime_s"], (int, float)) and p["runtime_s"] > 0
    assert p["cleanup"]["work_dir"] == "REMOVED_VERIFIED" and p["cleanup"]["containers"] in ("REMOVED_VERIFIED", "ABSENT_VERIFIED"), p["cleanup"]
    assert p["ci_result"] == {"status": "UNKNOWN"}
    assert r.rows()[303]["applicable_check_ids"] == [] and r.rows()[304]["applicable_check_ids"] == []


def test_p05_fixture_bytes_equals_the_fixture_size_on_disk(mixed_run):
    r = mixed_run().require_ok()
    for n, row in r.rows().items():
        assert row["fixture_bytes"] == ps.dir_file_bytes(r.results / ("pr-%d" % n) / "fixture") > 0


def test_p05_real_failure_is_listed_unclassified_never_confirmed(mixed_run):
    r = mixed_run().require_ok()
    failed = r.doc["aggregate"]["failed_checks"]
    assert [f["pr_number"] for f in failed] == [302] and failed[0]["cites"], failed
    assert failed[0]["failure_class"] == "UNCLASSIFIED", "the base and cut-off trees are clean, so this is not FAILS_ON_BASE"
    assert r.rows()[302]["failure_class"] == "UNCLASSIFIED" and r.rows()[302]["executed"][0]["exit_code"] != 0
    assert "CONFIRMED" not in r.summary


def test_p05_real_aggregate_equals_what_the_rows_imply(mixed_run):
    r = mixed_run().require_ok()
    rows, a = r.doc["rows"], r.doc["aggregate"]
    assert a["outcome_counts"] == dict(Counter(x["outcome"] for x in rows)) == {"CHECKS-PASSED": 1, "CHECKS-FAILED": 1, "INCONCLUSIVE": 2}
    covered = sum(1 for x in rows if {e["id"] for e in x["executed"]} & set(x["applicable_check_ids"]))
    assert a["coverage"] == {"numerator": covered, "denominator": 4} and covered == 2
    assert a["omissions"]["count"] == sum(len(x["applicable_not_run"]) for x in rows) == 0
    assert a["omissions"]["denominator"] == sum(len(x["applicable_check_ids"]) for x in rows) == 2
    times = [x["runtime_s"] for x in rows]
    assert a["runtime_median_s"] == pytest.approx(statistics.median(times)) and a["runtime_max_s"] == pytest.approx(max(times))
    assert a["cleanup_not_removed"] == 0


def test_p05_real_run_prints_ci_not_measured_on_stdout_and_in_the_summary(mixed_run):
    r = mixed_run().require_ok()
    assert "CI COMPARISON NOT MEASURED" in r.cp.stdout and "CI COMPARISON NOT MEASURED" in r.summary
    assert re.search(r"(?m)^DECISION:[ \t]*$", r.summary) and r.doc["decision"] == "" and r.doc["no_threshold_set_in_advance"] is True


def test_p05_pr_text_is_declared_to_be_the_merge_commit_message(mixed_run):
    r = mixed_run().require_ok()
    assert r.doc["pr_text_source"] == "MERGE_COMMIT_MESSAGE"
    assert "merge commit message" in r.summary.lower()
