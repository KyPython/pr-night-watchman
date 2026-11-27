"""Offline trace verifier (spec section 5, requirements R05, R11).

Reads a trace file and reports the first failure it finds, with a reason code and the sequence number.
It does not trust the writer: it recomputes every hash from the canonical form.
"""
import json
from dataclasses import dataclass

from .canon import GENESIS, event_hash

TERMINAL_STATES = {"DONE", "ABORTED", "KILLED", "AUDIT_FAILED"}
FAULT_STATES = {"ABORTED", "KILLED", "AUDIT_FAILED"}
NON_TERMINAL = {"IDLE", "TRIGGERED", "FETCHING", "SCOPING", "PLANNING", "EXECUTING", "REPORTING"}
ALLOWED = {
    ("IDLE", "TRIGGERED"), ("TRIGGERED", "FETCHING"), ("FETCHING", "SCOPING"), ("SCOPING", "PLANNING"),
    ("SCOPING", "REPORTING"), ("PLANNING", "EXECUTING"), ("PLANNING", "REPORTING"), ("EXECUTING", "REPORTING"),
    ("REPORTING", "DONE"),
}
KINDS = {"envelope", "state", "decision", "tool_call", "tool_result", "guardrail", "outcome", "terminal", "kill"}
OUTCOMES = {"CHECKS-PASSED", "CHECKS-FAILED", "INCONCLUSIVE"}


@dataclass
class Verdict:
    ok: bool
    code: str = ""
    seq: int = 0
    detail: str = ""
    events: int = 0
    terminal_state: str = ""
    outcome: str = ""
    citations: int = 0

    def line(self) -> str:
        if self.ok:
            return ("VERIFY PASS | events=%d | chain=INTACT | fsm=VALID | citations=%d/%d RESOLVED | terminal=%s | outcome=%s"
                    % (self.events, self.citations, self.citations, self.terminal_state, self.outcome or "none"))
        return "VERIFY FAIL %s seq=%d | %s" % (self.code, self.seq, self.detail)


def _transition_ok(a: str, b: str) -> bool:
    if a == b:
        return True
    if (a, b) in ALLOWED:
        return True
    return a in NON_TERMINAL and b in FAULT_STATES


def _failing(payload: dict) -> bool:
    return (payload.get("exit_code") not in (0, None) and not payload.get("timed_out") and not payload.get("oom_killed"))


def _clean_pass(payload: dict) -> bool:
    return payload.get("exit_code") == 0 and not payload.get("timed_out") and not payload.get("oom_killed")


def verify_text(text: str) -> Verdict:
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        return Verdict(False, "MALFORMED_LINE", 0, "the trace is empty")

    prev_hash = GENESIS
    state = "IDLE"
    ids = {}
    terminal_seen = False
    outcome_seen = ""
    cites_total = 0
    last_seq = 0
    applicable_ids: list[str] = []

    for idx, raw in enumerate(lines):
        try:
            obj = json.loads(raw)
        except ValueError:
            return Verdict(False, "MALFORMED_LINE", idx, "line %d is not valid JSON" % idx)
        if not isinstance(obj, dict) or obj.get("kind") not in KINDS:
            return Verdict(False, "MALFORMED_LINE", idx, "line %d is not a trace record" % idx)

        if idx == 0:
            if obj.get("kind") != "envelope" or obj.get("seq") != 0 or obj.get("prev_hash") != GENESIS or obj.get("state") != "IDLE":
                return Verdict(False, "MALFORMED_LINE", 0, "the first line is not a valid envelope")
        else:
            if terminal_seen:
                return Verdict(False, "EVENT_AFTER_TERMINAL", obj.get("seq", idx), "an event follows the terminal event")
            if obj.get("kind") == "envelope":
                return Verdict(False, "MALFORMED_LINE", idx, "a second envelope")
            if obj.get("seq") != idx:
                return Verdict(False, "SEQ_GAP", idx, "expected seq %d, found %r" % (idx, obj.get("seq")))

        if obj.get("prev_hash") != prev_hash:
            return Verdict(False, "HASH_MISMATCH", idx, "prev_hash does not match the previous line")
        if obj.get("event_hash") != event_hash(obj):
            return Verdict(False, "HASH_MISMATCH", idx, "event_hash does not match the line content")
        prev_hash = obj["event_hash"]
        last_seq = idx

        if idx == 0:
            continue

        new_state = obj.get("state")
        if not isinstance(new_state, str) or not _transition_ok(state, new_state):
            return Verdict(False, "BAD_TRANSITION", idx, "%s -> %s is not allowed" % (state, new_state))
        state = new_state

        for ref in obj.get("refs") or []:
            if ref not in ids:
                return Verdict(False, "DANGLING_CITATION", idx, "ref %r does not resolve to an earlier event" % ref)

        kind = obj["kind"]
        payload = obj.get("payload") or {}
        if kind == "state" and state == "SCOPING" and isinstance(payload.get("applicable_check_ids"), list):
            applicable_ids = [x for x in payload["applicable_check_ids"] if isinstance(x, str)]

        if kind == "outcome":
            cites = payload.get("cites") or []
            for c in cites:
                if c not in ids:
                    return Verdict(False, "DANGLING_CITATION", idx, "cite %r does not resolve to an earlier event" % c)
            cites_total += len(cites)
            results = [ids[c] for c in cites if ids[c].get("kind") == "tool_result"]
            if any((r.get("payload") or {}).get("evidence_kind") == "supplied_evidence" for r in results):
                return Verdict(False, "UNSUPPORTED_OUTCOME", idx, "outcome cites supplied_evidence which is not verification")

            outcome = payload.get("outcome")
            if outcome == "CHECKS-PASSED":
                if not results or not all(_clean_pass(r.get("payload") or {}) for r in results):
                    return Verdict(False, "UNSUPPORTED_OUTCOME", idx, "CHECKS-PASSED needs cited results that all exited 0 without timeout or OOM")
                passed_ids = {(r.get("payload") or {}).get("check_id") for r in results}
                missing_app = [a for a in applicable_ids if a not in passed_ids]
                if missing_app:
                    return Verdict(False, "UNSUPPORTED_OUTCOME", idx, "CHECKS-PASSED lacks cited passing result for applicable check(s): %s" % ", ".join(missing_app))
            elif outcome == "CHECKS-FAILED":
                if not any(_failing(r.get("payload") or {}) for r in results):
                    return Verdict(False, "UNSUPPORTED_OUTCOME", idx, "CHECKS-FAILED needs a cited failing result")
            elif outcome == "INCONCLUSIVE":
                if not payload.get("reason_codes"):
                    return Verdict(False, "UNSUPPORTED_OUTCOME", idx, "INCONCLUSIVE needs a reason code")
            else:
                return Verdict(False, "UNSUPPORTED_OUTCOME", idx, "unknown outcome %r" % outcome)
            outcome_seen = outcome
        if kind == "terminal":
            if state not in TERMINAL_STATES:
                return Verdict(False, "BAD_TRANSITION", idx, "the terminal event is in non-terminal state %s" % state)
            if state == "DONE" and not outcome_seen:
                return Verdict(False, "UNSUPPORTED_OUTCOME", idx, "a DONE run has no outcome event")
            if state in FAULT_STATES and outcome_seen:
                return Verdict(False, "UNSUPPORTED_OUTCOME", idx, "%s run must not carry an outcome" % state)
            terminal_seen = True
        ids[obj.get("event_id")] = obj

    if not terminal_seen:
        return Verdict(False, "UNSEALED", last_seq, "the trace has no terminal event")
    return Verdict(True, events=len(lines), terminal_state=state, outcome=outcome_seen, citations=cites_total)


def verify_file(path) -> Verdict:
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        return Verdict(False, "MALFORMED_LINE", 0, "cannot read the trace: %s" % exc)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return Verdict(False, "MALFORMED_LINE", 0, "the trace is not valid UTF-8")
    return verify_text(text)
