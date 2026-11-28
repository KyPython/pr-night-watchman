"""Reference trace builder for the acceptance tests.

Independent of the product. It follows docs/spec.md section 5 so the verifier tests
do not depend on the product's own writer being right.
"""
import hashlib
import json
from pathlib import Path


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def seal(line: dict, prev_hash: str) -> dict:
    d = {k: v for k, v in line.items() if k != "event_hash"}
    d["prev_hash"] = prev_hash
    d["event_hash"] = hashlib.sha256(canonical(d)).hexdigest()
    return d


class TraceBuilder:
    def __init__(self, run_id="run_ref_0001"):
        self.lines = []
        self.seq = 0
        env = {
            "seq": 0, "kind": "envelope", "state": "IDLE", "run_id": run_id,
            "idempotency_key": "k" * 64, "started_at_utc": "2026-11-27T21:00:00Z",
            "trigger": {"repo_id": "fixture/shipcalc", "number": 7, "base_sha": "a" * 40,
                        "head_sha": "b" * 40, "head_tree_sha": "c" * 40, "diff_sha256": "d" * 64},
            "pins": {"policy_sha256": "e" * 64, "model_id": "ref", "model_digest": "f" * 64,
                     "sandbox_image_digest": "sha256:" + "1" * 64},
        }
        self.lines.append(seal(env, "GENESIS"))

    def add(self, kind, state, actor="supervisor", payload=None, refs=None, seq=None):
        self.seq += 1
        s = self.seq if seq is None else seq
        line = {"seq": s, "event_id": f"e{s}", "timestamp_utc": "2026-11-27T21:00:%02dZ" % (s % 60),
                "state": state, "actor": actor, "kind": kind, "payload": payload or {}, "refs": refs or []}
        self.lines.append(seal(line, self.lines[-1]["event_hash"]))
        return line["event_id"]

    def text(self) -> str:
        return "".join(json.dumps(l, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
                       for l in self.lines)

    def write(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.text(), encoding="utf-8")
        return path


def result_payload(exit_code=0, timed_out=False, oom=False, evidence_kind="verification"):
    return {"check_id": "unit_tests", "evidence_kind": evidence_kind, "exit_code": exit_code, "duration_s": 1.0, "timed_out": timed_out,
            "oom_killed": oom, "stdout_excerpt": "ok", "stderr_excerpt": "", "stdout_sha256": "0" * 64,
            "stderr_sha256": "0" * 64}


DEFAULT = object()


def valid_trace(exit_code=0, outcome="CHECKS-PASSED", cites=None, reasons=None, timed_out=False, oom=False,
                applicable=DEFAULT, evidence_kind="verification", extra_results=()) -> TraceBuilder:
    """A sealed run: TRIGGERED..DONE with one executed check, plus optional further executed checks.

    extra_results: iterable of (check_id, exit_code, evidence_kind) executed after the first check.
    applicable: the applicable_check_ids recorded when the run enters SCOPING. The default is ["unit_tests"], as a real run records.
    Pass None to leave the field out, which a strict verifier must reject for a CHECKS-PASSED.
    """
    if applicable is DEFAULT:
        applicable = ["unit_tests"]
    t = TraceBuilder()
    t.add("state", "TRIGGERED")
    t.add("state", "FETCHING")
    t.add("state", "SCOPING", payload={"applicable_check_ids": applicable} if applicable is not None else None)
    t.add("state", "PLANNING")
    t.add("decision", "PLANNING", "model", {"plan": {"action": "RUN_CHECKS", "selected_check_ids": ["unit_tests"]}})
    t.add("state", "EXECUTING")
    result_ids = []
    runs = [("unit_tests", exit_code, evidence_kind, timed_out, oom)] + [(c, e, k, False, False) for c, e, k in extra_results]
    for check_id, code, kind, to, om in runs:
        call = t.add("tool_call", "EXECUTING", "supervisor", {"check_id": check_id, "argv": ["python", "-V"]})
        payload = result_payload(code, to, om, kind)
        payload["check_id"] = check_id
        result_ids.append(t.add("tool_result", "EXECUTING", "sandbox", payload, [call]))
    t.add("state", "REPORTING")
    t.add("outcome", "REPORTING", "supervisor",
          {"outcome": outcome, "reason_codes": reasons or [], "cites": cites if cites is not None else result_ids})
    t.add("terminal", "DONE", "supervisor", {"terminal_state": "DONE"})
    return t
