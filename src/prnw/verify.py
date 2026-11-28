"""Offline trace verifier (spec section 5, requirement R11).

Reads a trace file and reports the first failure it finds, with a reason code and the sequence number.
It does not trust the writer: it recomputes every hash from the canonical form. It never raises on a malformed
trace; any unexpected shape is reported as MALFORMED_LINE.

A hash chain without a key proves the file is internally consistent, not who wrote it. Anyone who rewrites a trace and
recomputes every hash produces one that verifies, so the SHA-256 recorded for a trace elsewhere (requirement R14) is
what pins it.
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
    return payload.get("exit_code") not in (0, None) and not payload.get("timed_out") and not payload.get("oom_killed")


def _clean_pass(payload: dict) -> bool:
    return payload.get("exit_code") == 0 and not payload.get("timed_out") and not payload.get("oom_killed")


def _fail(code, idx, detail):
    return Verdict(False, code, idx, detail)


def _check_outcome(idx, payload, st):
    cites = payload.get("cites") or []
    if not isinstance(cites, list) or not all(isinstance(c, str) for c in cites):
        return _fail("MALFORMED_LINE", idx, "cites is not a list of event ids")
    for c in cites:
        if c not in st["ids"]:
            return _fail("DANGLING_CITATION", idx, "cite %r does not resolve to an earlier event" % c)
    st["cites"] += len(cites)
    results = [st["ids"][c] for c in cites if st["ids"][c].get("kind") == "tool_result"]

    def rp(r):
        p = r.get("payload") or {}
        if not isinstance(p, dict):
            raise TypeError("payload")
        return p

    outcome = payload.get("outcome")
    if outcome in ("CHECKS-PASSED", "CHECKS-FAILED") and any(rp(r).get("evidence_kind") == "supplied_evidence" for r in results):
        return _fail("UNSUPPORTED_OUTCOME", idx, "an outcome must not cite supplied evidence")
    if outcome == "CHECKS-PASSED":
        if st["applicable"] is None:
            return _fail("UNSUPPORTED_OUTCOME", idx, "CHECKS-PASSED needs the applicable checks recorded at SCOPING")
        covered = {rp(r).get("check_id") for r in results if _clean_pass(rp(r))}
        if any(a not in covered for a in st["applicable"]):
            return _fail("UNSUPPORTED_OUTCOME", idx, "CHECKS-PASSED lacks a passing result for an applicable check")
        if any(v not in cites for v in st["verification"]):
            return _fail("UNSUPPORTED_OUTCOME", idx, "CHECKS-PASSED leaves a verification result uncited")
        if not results or not all(_clean_pass(rp(r)) for r in results):
            return _fail("UNSUPPORTED_OUTCOME", idx, "CHECKS-PASSED needs cited results that all exited 0 without timeout or OOM")
    elif outcome == "CHECKS-FAILED":
        if not any(_failing(rp(r)) for r in results):
            return _fail("UNSUPPORTED_OUTCOME", idx, "CHECKS-FAILED needs a cited failing result")
    elif outcome == "INCONCLUSIVE":
        if not payload.get("reason_codes"):
            return _fail("UNSUPPORTED_OUTCOME", idx, "INCONCLUSIVE needs a reason code")
    else:
        return _fail("UNSUPPORTED_OUTCOME", idx, "unknown outcome %r" % outcome)
    st["outcome"] = outcome
    return None


def _check_line(idx, raw, st):
    try:
        obj = json.loads(raw)
    except ValueError:
        return _fail("MALFORMED_LINE", idx, "line %d is not valid JSON" % idx)
    if not isinstance(obj, dict) or obj.get("kind") not in KINDS:
        return _fail("MALFORMED_LINE", idx, "line %d is not a trace record" % idx)
    if idx == 0:
        if obj.get("kind") != "envelope" or obj.get("seq") != 0 or obj.get("prev_hash") != GENESIS or obj.get("state") != "IDLE":
            return _fail("MALFORMED_LINE", 0, "the first line is not a valid envelope")
    else:
        if st["terminal"]:
            return _fail("EVENT_AFTER_TERMINAL", idx, "an event follows the terminal event")
        if obj.get("kind") == "envelope":
            return _fail("MALFORMED_LINE", idx, "a second envelope")
        if obj.get("seq") != idx:
            return _fail("SEQ_GAP", idx, "expected seq %d, found %r" % (idx, obj.get("seq")))
    if obj.get("prev_hash") != st["prev"]:
        return _fail("HASH_MISMATCH", idx, "prev_hash does not match the previous line")
    if obj.get("event_hash") != event_hash(obj):
        return _fail("HASH_MISMATCH", idx, "event_hash does not match the line content")
    st["prev"], st["last"] = obj["event_hash"], idx
    if idx == 0:
        return None

    new_state = obj.get("state")
    if not isinstance(new_state, str) or not _transition_ok(st["state"], new_state):
        return _fail("BAD_TRANSITION", idx, "%s -> %s is not allowed" % (st["state"], new_state))
    st["state"] = new_state
    refs = obj.get("refs") or []
    if not isinstance(refs, list) or not all(isinstance(r, str) for r in refs):
        return _fail("MALFORMED_LINE", idx, "refs is not a list of event ids")
    for ref in refs:
        if ref not in st["ids"]:
            return _fail("DANGLING_CITATION", idx, "ref %r does not resolve to an earlier event" % ref)
    kind = obj["kind"]
    payload = obj.get("payload") or {}
    if not isinstance(payload, dict):
        return _fail("MALFORMED_LINE", idx, "payload is not an object")
    if new_state == "SCOPING" and st["applicable"] is None and "applicable_check_ids" in payload:
        ids = payload["applicable_check_ids"]
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            return _fail("MALFORMED_LINE", idx, "applicable_check_ids is not a list of ids")
        st["applicable"] = list(ids)
    if kind == "tool_result" and payload.get("evidence_kind") != "supplied_evidence":
        st["verification"].append(obj.get("event_id"))
    if kind == "outcome":
        bad = _check_outcome(idx, payload, st)
        if bad:
            return bad
    if kind == "terminal":
        if st["state"] not in TERMINAL_STATES:
            return _fail("BAD_TRANSITION", idx, "the terminal event is in non-terminal state %s" % st["state"])
        if st["state"] == "DONE" and not st["outcome"]:
            return _fail("UNSUPPORTED_OUTCOME", idx, "a DONE run has no outcome event")
        if st["state"] in FAULT_STATES and st["outcome"]:
            return _fail("UNSUPPORTED_OUTCOME", idx, "%s run must not carry an outcome" % st["state"])
        st["terminal"] = True
    st["ids"][obj.get("event_id")] = obj
    return None


def verify_text(text: str) -> Verdict:
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        return Verdict(False, "MALFORMED_LINE", 0, "the trace is empty")
    st = {"prev": GENESIS, "state": "IDLE", "ids": {}, "terminal": False, "outcome": "", "cites": 0, "last": 0,
          "applicable": None, "verification": []}
    for idx, raw in enumerate(lines):
        try:
            bad = _check_line(idx, raw, st)
        except (TypeError, AttributeError, KeyError, ValueError):
            bad = _fail("MALFORMED_LINE", idx, "line %d has an unexpected shape" % idx)
        if bad:
            return bad
    if not st["terminal"]:
        return Verdict(False, "UNSEALED", st["last"], "the trace has no terminal event")
    return Verdict(True, events=len(lines), terminal_state=st["state"], outcome=st["outcome"], citations=st["cites"])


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
