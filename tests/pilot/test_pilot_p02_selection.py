"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. P02 replay selection (spec section 12.3, 12.5 decisions 1 and 2).

Contract: see pilot_synth.py (`select`). Synthetic repository only. Each test fails now because pilot/replay.py
does not exist ("MISSING IMPLEMENTATION").
"""
import json
import time

import pilot_synth as ps


def select(history, env, scratch, n, cutoff=None, out="sel.json"):
    out_path = scratch / out
    cp = ps.pilot("select", "--repo", history.path, "--cutoff", cutoff or history.rec["cutoff"], "--n", n, "--out", out_path, env=env)
    return cp, out_path


def view(entry):
    return {k: entry[k] for k in ("number", "merge_sha", "base_sha", "head_sha", "title", "author")}


def expected(history, number):
    r = history.rec[number]
    return {"number": number, "merge_sha": r["merge"], "base_sha": r["base"], "head_sha": r["head"], "title": r["title"],
            "author": "Merge Author"}


def test_p02_n4_selects_exactly_the_rule_and_counts_ambiguous_and_other_merges(history, env, scratch):
    cp, out = select(history, env, scratch, 4)
    ps.expect_ok(cp, "select")
    sel = json.loads(out.read_text(encoding="utf-8"))
    assert sel["cutoff_sha"] == history.rec["cutoff"] and sel["n"] == 4
    # Newest first; 104 has two merge bases, is excluded and is NOT replaced by 103.
    assert [view(e) for e in sel["selected"]] == [expected(history, n) for n in (107, 106, 105)]
    assert sel["replayed_count"] == 3
    assert [(e["merge_sha"], e["reason"], e["number"]) for e in sel["excluded"]] == [
        (history.rec["nonum"]["merge"], "NO_PR_SUBJECT", None), (history.rec[104]["merge"], "AMBIGUOUS_BASE", 104)]
    assert sel["excluded_counts"] == {"NO_PR_SUBJECT": 1, "AMBIGUOUS_BASE": 1}


def test_p02_ambiguous_base_is_never_replaced_by_an_older_merge(history, env, scratch):
    cp, out = select(history, env, scratch, 4)
    ps.expect_ok(cp, "select")
    numbers = [e["number"] for e in json.loads(out.read_text())["selected"]]
    assert 104 not in numbers and 103 not in numbers and len(numbers) == 3, "the replay set must shrink, not backfill: %r" % numbers


def test_p02_n6_window_reaches_the_oldest_pr_and_lists_every_other_merge(history, env, scratch):
    cp, out = select(history, env, scratch, 6)
    ps.expect_ok(cp, "select")
    sel = json.loads(out.read_text())
    assert [e["number"] for e in sel["selected"]] == [107, 106, 105, 103, 102]
    assert sel["replayed_count"] == 5 and sel["n"] == 6
    reasons = {e["merge_sha"]: e["reason"] for e in sel["excluded"]}
    assert reasons == {history.rec[104]["merge"]: "AMBIGUOUS_BASE", history.rec["nonum"]["merge"]: "NO_PR_SUBJECT",
                       history.rec["P"]["merge"]: "NO_PR_SUBJECT", history.rec["hotfix"]["merge"]: "NO_PR_SUBJECT"}
    assert sel["excluded_counts"] == {"AMBIGUOUS_BASE": 1, "NO_PR_SUBJECT": 3}


def test_p02_base_is_the_merge_base_not_the_first_parent(history, env, scratch):
    cp, out = select(history, env, scratch, 6)
    ps.expect_ok(cp, "select")
    by_num = {e["number"]: e for e in json.loads(out.read_text())["selected"]}
    pr102 = by_num[102]
    # main moved (the squash commit) after the branch point, so first parent != merge base.
    assert pr102["first_parent"] == history.rec[102]["first_parent"]
    assert pr102["base_sha"] == history.rec[102]["base"] != pr102["first_parent"], "plain first parent to second parent must not be used"
    assert pr102["head_sha"] == pr102["second_parent"] == history.rec[102]["head"]
    # 103 merged main into its branch: the merge base is the main commit it merged.
    assert by_num[103]["base_sha"] == history.rec[103]["base"]
    for e in by_num.values():
        for k in ("merge_sha", "first_parent", "second_parent", "base_sha", "head_sha"):
            assert len(e[k]) == 40 and set(e[k]) <= set("0123456789abcdef"), "%s must be a full 40-hex SHA: %r" % (k, e[k])


def test_p02_cutoff_is_inclusive_and_later_history_is_ignored(history, env, scratch):
    cp, out = select(history, env, scratch, 2, cutoff=history.rec[106]["merge"])
    ps.expect_ok(cp, "select at an earlier cut-off")
    sel = json.loads(out.read_text())
    assert [e["number"] for e in sel["selected"]] == [106, 105]
    text = out.read_text()
    for later in (107, 108):
        assert history.rec[later]["merge"] not in text, "PR %d is after the cut-off" % later
    cp2, out2 = select(history, env, scratch, 1, out="sel2.json")  # the cut-off commit is itself a merge
    ps.expect_ok(cp2, "select N=1")
    assert [e["number"] for e in json.loads(out2.read_text())["selected"]] == [107]


def test_p02_selection_never_includes_squash_commits_or_later_merges(history, env, scratch):
    cp, out = select(history, env, scratch, 6)
    ps.expect_ok(cp, "select")
    text = out.read_text()
    assert history.rec[108]["merge"] not in text, "a merge after the cut-off was selected"
    assert not any(e["number"] in (101, 109) for e in json.loads(text)["selected"]), "a squash commit is not a merge commit"


def test_p02_shortfall_is_an_error_naming_the_count_and_writes_no_smaller_set(history, env, scratch):
    cp, out = select(history, env, scratch, 7)  # only six merge commits match the subject rule
    assert cp.returncode == 3, "a shortfall must exit 3. %s" % ps.tail(cp)
    msg = cp.stdout + cp.stderr
    assert "SHORTFALL" in msg and "found 6" in msg and "need 7" in msg, msg
    assert not out.exists(), "a smaller set must not be written silently"


def test_p02_a_cutoff_missing_from_the_repository_stops(history, env, scratch):
    cp, out = select(history, env, scratch, 3, cutoff="1" * 40)
    assert cp.returncode == 4 and "CUTOFF_NOT_FOUND" in cp.stdout + cp.stderr, ps.tail(cp)
    assert not out.exists()


def test_p02_selection_is_reproducible_byte_for_byte(history, env, scratch):
    cp1, out1 = select(history, env, scratch, 6, out="a.json")
    ps.expect_ok(cp1, "first select")
    time.sleep(1.2)  # a timestamp in the output would show up here
    cp2, out2 = select(history, env, scratch, 6, out="b.json")
    ps.expect_ok(cp2, "second select")
    assert out1.read_bytes() == out2.read_bytes()
