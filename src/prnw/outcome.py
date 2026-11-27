"""Outcome rules (spec section 10). Pure functions: the outcome comes only from observed results."""

DISCLAIMER = ("This report does not authorize a merge. It states only what the selected, permitted checks observed "
              "on the frozen revision, and which applicable checks were not run.")


def _failing(r) -> bool:
    return r["exit_code"] != 0 and not r["timed_out"] and not r["oom_killed"]


def decide(results, applicable_ids, early_reason, extra_reasons=()):
    """results: dicts with event_id, check_id, evidence_kind, exit_code, timed_out, oom_killed.

    Returns (outcome, reason_codes, cites, applicable_not_run).
    Precedence: an observed failure; then timeout, out of memory or sandbox failure; then nothing executed;
    then an omitted applicable check; otherwise a pass.
    """
    ver = [r for r in results if r["evidence_kind"] == "verification"]
    sup = [r for r in results if r["evidence_kind"] == "supplied_evidence"]
    ran = {r["check_id"] for r in ver}
    missing = [a for a in applicable_ids if a not in ran]
    cites = [r["event_id"] for r in ver]
    reasons = list(extra_reasons)
    if any(_failing(r) for r in ver):
        return "CHECKS-FAILED", reasons, cites, missing
    bad = [r for r in ver if r["timed_out"] or r["oom_killed"]]
    if bad:
        if any(r["timed_out"] for r in bad):
            reasons.append("TIMEOUT")
        if any(r["oom_killed"] for r in bad):
            reasons.append("OOM_KILLED")
        return "INCONCLUSIVE", reasons, cites, missing
    if not ver:
        if early_reason:
            reasons.append(early_reason)
        elif sup:
            reasons.append("NO_VERIFICATION_EXECUTED")
        if not reasons:
            reasons.append("NO_VERIFICATION_EXECUTED")
        return "INCONCLUSIVE", reasons, [], missing
    if missing:
        reasons.append("APPLICABLE_CHECK_NOT_RUN")
        return "INCONCLUSIVE", reasons, cites, missing
    if reasons:
        return "INCONCLUSIVE", reasons, cites, missing
    return "CHECKS-PASSED", [], cites, missing
