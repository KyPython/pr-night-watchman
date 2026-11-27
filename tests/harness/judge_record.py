"""Checker for docs/evidence/judge-run.md (spec section 5, requirement R13).

It checks that a human-measured record exists and is consistent. It measures nothing itself.
"""
import re

LIMIT = 900


def _line(text, key):
    m = re.search(r"^%s:\s*(.+?)\s*$" % key, text, re.M)
    return m.group(1) if m else None


def evaluate(text: str) -> list:
    """Return problems. Empty means a consistent record whose total is strictly below 900 s."""
    problems = []
    total, limit = _line(text, "TOTAL_SECONDS"), _line(text, "LIMIT_SECONDS")
    slowest, verdict, runtime = _line(text, "SLOWEST_STEP"), _line(text, "VERDICT"), _line(text, "RUNTIME")
    for name, val in (("TOTAL_SECONDS", total), ("LIMIT_SECONDS", limit), ("SLOWEST_STEP", slowest),
                      ("VERDICT", verdict), ("RUNTIME", runtime)):
        if not val:
            problems.append("missing line %s" % name)
    if problems:
        return problems
    if not total.isdigit() or not limit.isdigit():
        return ["TOTAL_SECONDS and LIMIT_SECONDS must be whole numbers"]
    if int(limit) != LIMIT:
        problems.append("LIMIT_SECONDS must be %d" % LIMIT)
    within = int(total) < LIMIT
    if verdict not in ("PASS", "FAIL"):
        problems.append("VERDICT must be PASS or FAIL")
    elif (verdict == "PASS") != within:
        problems.append("VERDICT %s contradicts TOTAL_SECONDS %s against a strict limit of %d" % (verdict, total, LIMIT))
    if not within:
        problems.append("the recorded run took %s s, which is not strictly below %d s" % (total, LIMIT))
    return problems
