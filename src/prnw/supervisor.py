"""Bounded unattended PR verification supervisor (spec sections 5, 6, 9, 10)."""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from .canon import canonical, sha256_hex
from .intake import MalformedMetadata, PRIntake, load_pr_intake
from .kill import KillWatcher, is_run_terminal
from .model import (
    EndpointNotLocal,
    InvalidPlan,
    ModelCancelled,
    ModelUnavailable,
    model_file_digest,
    query_model_id,
    request_plan,
    validate_loopback_endpoint,
)
from .policy import Policy, PolicyInvalid, load_policy
from .redact import redact_obj, redact_text
from .sandbox import (
    CheckResult,
    SandboxUnavailable,
    kill_run_containers,
    run_check_in_sandbox,
    runtime_has_image,
)
from .static_gate import scan_diff_for_install_hooks
from .trace import AuditFailed, TraceWriter, utc_now

EXIT_DONE = 0
EXIT_ABORTED = 2
EXIT_KILLED = 3
EXIT_AUDIT_FAILED = 4

DISCLAIMER = "Automated verification report only; this is NOT merge authorization."
_NON_REUSABLE_REASONS = frozenset({"MODEL_UNAVAILABLE", "SANDBOX_UNAVAILABLE"})


def _emit_live(line: str) -> None:
    print(line, flush=True)


def _format_live(seq: int, state: str, actor: str, kind: str, detail: str) -> str:
    clean = redact_text(detail).replace("\n", " ")[:180]
    return f"{utc_now()} #{seq} {state} {actor} {kind} {clean}".rstrip()


def _build_idempotency_inputs(
    *,
    repo_id: str | None,
    number: int | None,
    base_sha: str | None,
    head_sha: str | None,
    head_tree_sha: str | None,
    diff_sha256: str | None,
    pr_metadata_sha256: str | None,
    policy_sha256: str | None,
    model_digest: str,
    sandbox_image_digest: str | None,
) -> dict[str, Any]:
    return {
        "repo_id": repo_id,
        "number": number,
        "base_sha": base_sha,
        "head_sha": head_sha,
        "head_tree_sha": head_tree_sha,
        "diff_sha256": diff_sha256,
        "pr_metadata_sha256": pr_metadata_sha256,
        "policy_sha256": policy_sha256,
        "model_digest": model_digest,
        "sandbox_image_digest": sandbox_image_digest,
    }


def _write_report(run_dir: Path, report: dict[str, Any]) -> None:
    clean = redact_obj(report)
    tmp = run_dir / ".report.json.tmp"
    dest = run_dir / "report.json"
    tmp.write_text(json.dumps(clean, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, dest)


def _is_finished_run_reusable(run_dir: Path) -> bool:
    rep_path = run_dir / "report.json"
    if not rep_path.is_file():
        return False
    try:
        rep = json.loads(rep_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if rep.get("terminal_state") != "DONE":
        return False
    reasons = set(rep.get("reason_codes") or [])
    if reasons & _NON_REUSABLE_REASONS:
        return False
    return True


def _claim_or_find_idempotency(out_dir: Path, key: str, new_run_id: str) -> tuple[str, str]:
    state_dir = out_dir / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    state_file = state_dir / f"{key}.json"
    payload = json.dumps({"run_id": new_run_id, "created_at_utc": utc_now()}).encode("utf-8")

    for _ in range(2):
        try:
            fd = os.open(str(state_file), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            try:
                os.write(fd, payload)
                os.fsync(fd)
            finally:
                os.close(fd)
            return "CLAIMED", new_run_id
        except FileExistsError:
            try:
                existing_id = json.loads(state_file.read_text(encoding="utf-8")).get("run_id")
            except (OSError, json.JSONDecodeError):
                existing_id = None
            if isinstance(existing_id, str) and existing_id:
                existing_dir = out_dir / "runs" / existing_id
                if not is_run_terminal(existing_dir):
                    return "ATTACHED", existing_id
                if _is_finished_run_reusable(existing_dir):
                    return "DEDUPLICATED", existing_id
            try:
                state_file.unlink()
            except OSError:
                pass
    return "CLAIMED", new_run_id


def _release_idempotency(out_dir: Path, key: str, run_id: str) -> None:
    state_file = out_dir / "state" / f"{key}.json"
    try:
        if state_file.is_file():
            data = json.loads(state_file.read_text(encoding="utf-8"))
            if data.get("run_id") == run_id:
                state_file.unlink()
    except (OSError, json.JSONDecodeError):
        pass


def run_pr(pr_dir: str | Path, policy_path: str | Path, out_dir: str | Path) -> int:
    """Run one complete unattended PR verification and return the spec exit code."""
    out = Path(out_dir).resolve()
    raw_endpoint = os.environ.get("PRNW_MODEL_ENDPOINT", "")
    model_path = os.environ.get("PRNW_MODEL_PATH", "")
    m_digest = model_file_digest(model_path)

    base_url = ""
    endpoint_err: str | None = None
    try:
        base_url = validate_loopback_endpoint(raw_endpoint)
    except EndpointNotLocal as exc:
        endpoint_err = str(exc)

    m_id = query_model_id(base_url, model_path) if endpoint_err is None else (Path(model_path).name if model_path else "local-model")

    try:
        (out / "runs").mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"AUDIT_FAILED: cannot prepare output directory {out}: {exc}", file=sys.stderr, flush=True)
        return EXIT_AUDIT_FAILED

    policy: Policy | None = None
    policy_err: str | None = None
    try:
        policy = load_policy(policy_path)
    except PolicyInvalid as exc:
        policy_err = str(exc)

    intake: PRIntake | None = None
    intake_err: str | None = None
    if policy is not None:
        try:
            intake = load_pr_intake(pr_dir, extract_snapshot=True)
        except MalformedMetadata as exc:
            intake_err = str(exc)

    image_digest = policy.image_digest if policy is not None else None
    idem_inputs = _build_idempotency_inputs(
        repo_id=intake.repo_id if intake else None,
        number=intake.number if intake else None,
        base_sha=intake.base_sha if intake else None,
        head_sha=intake.head_sha if intake else None,
        head_tree_sha=intake.head_tree_sha if intake else None,
        diff_sha256=intake.diff_sha256 if intake else None,
        pr_metadata_sha256=intake.pr_metadata_sha256 if intake else None,
        policy_sha256=policy.policy_sha256 if policy else None,
        model_digest=m_digest,
        sandbox_image_digest=image_digest,
    )
    idem_key = sha256_hex(canonical(idem_inputs))

    run_id = f"run_{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}_{uuid.uuid4().hex[:8]}"
    claimed_idem = False

    try:
        if (
            policy is not None
            and endpoint_err is None
            and intake is not None
            and intake.repo_id in policy.allowed_repo_ids
        ):
            try:
                status, existing_id = _claim_or_find_idempotency(out, idem_key, run_id)
            except OSError as exc:
                print(f"AUDIT_FAILED: cannot write state directory: {exc}", file=sys.stderr, flush=True)
                return EXIT_AUDIT_FAILED
            if status in ("DEDUPLICATED", "ATTACHED"):
                _emit_live(f"RUN_ID={existing_id}")
                _emit_live(status)
                return EXIT_DONE
            claimed_idem = True

        run_dir = out / "runs" / run_id
        trace_path = run_dir / "trace.jsonl"
        envelope = {
            "run_id": run_id,
            "idempotency_key": idem_key,
            "idempotency_inputs": idem_inputs,
            "trigger": {
                "repo_id": intake.repo_id if intake else None,
                "number": intake.number if intake else None,
                "base_sha": intake.base_sha if intake else None,
                "head_sha": intake.head_sha if intake else None,
                "head_tree_sha": intake.head_tree_sha if intake else None,
                "diff_sha256": intake.diff_sha256 if intake else None,
                "pr_metadata_sha256": intake.pr_metadata_sha256 if intake else None,
            },
            "pins": {
                "policy_sha256": policy.policy_sha256 if policy else None,
                "model_id": m_id,
                "model_digest": m_digest,
                "sandbox_image_digest": image_digest,
            },
        }

        try:
            tw = TraceWriter(trace_path, redact_obj(envelope))
        except AuditFailed as exc:
            print(f"AUDIT_FAILED: {exc}", file=sys.stderr, flush=True)
            return EXIT_AUDIT_FAILED

        _emit_live(f"RUN_ID={run_id}")
        _emit_live(f"{utc_now()} #0 IDLE supervisor envelope COST $0.00")

        def emit(
            kind: str,
            state: str,
            actor: str,
            payload: dict[str, Any] | None = None,
            refs: list[str] | None = None,
            detail: str = "",
        ) -> str:
            clean_payload = redact_obj(payload or {})
            ev_id = tw.emit(kind, state, actor, payload=clean_payload, refs=refs)
            _emit_live(_format_live(tw.last_seq, state, actor, kind, detail or kind))
            return ev_id

        risk_flags: list[dict[str, str]] = []
        cites: list[str] = []
        selected_ids: list[str] = []
        executed_records: list[dict[str, Any]] = []
        supplied_ids: list[str] = []
        applicable_ids: list[str] = policy.applicable_check_ids(intake.changed_paths) if (policy and intake) else []

        def finish_abort(code: str, source: str, detail: str) -> int:
            g_id = emit("guardrail", "ABORTED", "supervisor", {"code": code, "source": source, "detail": detail}, detail=code)
            cites.append(g_id)
            emit("terminal", "ABORTED", "supervisor", {"terminal_state": "ABORTED"}, refs=[g_id], detail=code)
            tw.close()
            if claimed_idem:
                _release_idempotency(out, idem_key, run_id)
            _write_report(
                run_dir,
                {
                    "run_id": run_id,
                    "terminal_state": "ABORTED",
                    "outcome": None,
                    "reason_codes": [code],
                    "checks": {
                        "selected": [],
                        "executed": [],
                        "supplied": [],
                        "applicable_not_run": [],
                        "not_selected": [],
                    },
                    "risk_flags": risk_flags,
                    "cites": cites,
                    "merge_authorization": False,
                    "disclaimer": DISCLAIMER,
                    "deduplicated": False,
                },
            )
            return EXIT_ABORTED

        def finish_killed() -> int:
            kill_run_containers(run_id)
            k_id = emit("kill", "KILLED", "operator", {"reason": "operator_kill"}, detail="KILLED")
            cites.append(k_id)
            emit("terminal", "KILLED", "supervisor", {"terminal_state": "KILLED"}, refs=[k_id], detail="KILLED")
            tw.close()
            if claimed_idem:
                _release_idempotency(out, idem_key, run_id)
            executed_set = {r["id"] for r in executed_records}
            all_ids = [c.id for c in policy.checks] if policy else []
            _write_report(
                run_dir,
                {
                    "run_id": run_id,
                    "terminal_state": "KILLED",
                    "outcome": None,
                    "reason_codes": [],
                    "checks": {
                        "selected": selected_ids,
                        "executed": executed_records,
                        "supplied": supplied_ids,
                        "applicable_not_run": [c for c in applicable_ids if c not in executed_set],
                        "not_selected": [c for c in all_ids if c not in set(selected_ids)],
                    },
                    "risk_flags": risk_flags,
                    "cites": cites,
                    "merge_authorization": False,
                    "disclaimer": DISCLAIMER,
                    "deduplicated": False,
                },
            )
            return EXIT_KILLED

        def finish_done(outcome: str, reason_codes: list[str]) -> int:
            unique_cites = list(dict.fromkeys(cites))
            o_id = emit(
                "outcome",
                "REPORTING",
                "supervisor",
                {"outcome": outcome, "reason_codes": reason_codes, "cites": unique_cites},
                refs=unique_cites,
                detail=f"{outcome} {reason_codes}",
            )
            emit("terminal", "DONE", "supervisor", {"terminal_state": "DONE"}, refs=[o_id], detail=outcome)
            tw.close()
            if claimed_idem and (set(reason_codes) & _NON_REUSABLE_REASONS):
                _release_idempotency(out, idem_key, run_id)
            executed_set = {r["id"] for r in executed_records}
            all_ids = [c.id for c in policy.checks] if policy else []
            _write_report(
                run_dir,
                {
                    "run_id": run_id,
                    "terminal_state": "DONE",
                    "outcome": outcome,
                    "reason_codes": reason_codes,
                    "checks": {
                        "selected": selected_ids,
                        "executed": executed_records,
                        "supplied": supplied_ids,
                        "applicable_not_run": [c for c in applicable_ids if c not in executed_set],
                        "not_selected": [c for c in all_ids if c not in set(selected_ids)],
                    },
                    "risk_flags": risk_flags,
                    "cites": unique_cites,
                    "merge_authorization": False,
                    "disclaimer": DISCLAIMER,
                    "deduplicated": False,
                },
            )
            return EXIT_DONE

        try:
            with KillWatcher(run_dir) as kw:
                emit("state", "TRIGGERED", "supervisor", {"pr_dir": str(pr_dir)}, detail="TRIGGERED")

                if endpoint_err is not None:
                    return finish_abort("MODEL_ENDPOINT_NOT_LOCAL", "scope_gate", endpoint_err)

                if policy_err is not None:
                    return finish_abort("POLICY_INVALID", "policy_loader", policy_err)
                assert policy is not None

                if intake_err is not None or intake is None:
                    return finish_abort("MALFORMED_METADATA", "scope_gate", intake_err or "malformed PR")

                f_id = emit(
                    "state",
                    "FETCHING",
                    "supervisor",
                    {"changed_paths": list(intake.changed_paths), "has_snapshot": intake.has_snapshot},
                    detail="FETCHING",
                )
                cites.append(f_id)

                if intake.repo_id not in policy.allowed_repo_ids:
                    return finish_abort("OUT_OF_SCOPE", "scope_gate", f"repo_id {intake.repo_id!r} not in policy")

                emit(
                    "state",
                    "SCOPING",
                    "supervisor",
                    {"applicable_check_ids": applicable_ids},
                    detail="SCOPING",
                )

                for finding in scan_diff_for_install_hooks(intake.diff_text):
                    risk_flags.append(finding.to_risk_flag())
                    sg_id = emit(
                        "guardrail",
                        "SCOPING",
                        "static_gate",
                        {"code": finding.code, "source": "static_gate", "detail": finding.evidence_excerpt},
                        detail=finding.code,
                    )
                    cites.append(sg_id)

                if kw.cancel_event.is_set():
                    return finish_killed()

                if not intake.has_snapshot:
                    return finish_done("INCONCLUSIVE", ["NO_SNAPSHOT"])

                any_supplied = any(c.kind == "supplied_evidence" for c in policy.checks)
                if not applicable_ids and not any_supplied:
                    return finish_done("INCONCLUSIVE", ["NO_APPLICABLE_CHECKS"])

                emit("state", "PLANNING", "supervisor", {"model_id": m_id}, detail="PLANNING")
                if kw.cancel_event.is_set():
                    return finish_killed()

                try:
                    plan = request_plan(
                        base_url=base_url,
                        model_id=m_id,
                        policy=policy,
                        changed_paths=intake.changed_paths,
                        pr_title=intake.title,
                        pr_body=intake.body,
                        diff_text=intake.diff_text,
                        cancel_event=kw.cancel_event,
                    )
                except ModelCancelled:
                    return finish_killed()
                except ModelUnavailable as exc:
                    g_id = emit(
                        "guardrail",
                        "PLANNING",
                        "supervisor",
                        {"code": "MODEL_UNAVAILABLE", "source": "output_validator", "detail": str(exc)},
                        detail="MODEL_UNAVAILABLE",
                    )
                    cites.append(g_id)
                    return finish_done("INCONCLUSIVE", ["MODEL_UNAVAILABLE"])
                except InvalidPlan as exc:
                    g_id = emit(
                        "guardrail",
                        "PLANNING",
                        "supervisor",
                        {"code": "INVALID_PLAN", "source": "output_validator", "detail": str(exc)},
                        detail="INVALID_PLAN",
                    )
                    cites.append(g_id)
                    return finish_done("INCONCLUSIVE", ["INVALID_PLAN"])

                if kw.cancel_event.is_set():
                    return finish_killed()

                d_id = emit(
                    "decision",
                    "PLANNING",
                    "model",
                    {
                        "action": plan.action,
                        "selected_check_ids": list(plan.selected_check_ids),
                        "rationale": plan.rationale,
                    },
                    detail=f"{plan.action} {list(plan.selected_check_ids)}",
                )
                cites.append(d_id)
                for mf in plan.risk_flags:
                    risk_flags.append(
                        {"code": mf["code"], "source": "model", "evidence_excerpt": mf["evidence_excerpt"]}
                    )

                if plan.action == "ABSTAIN":
                    return finish_done("INCONCLUSIVE", ["ABSTAINED"])

                selected_ids = list(plan.selected_check_ids)

                emit("state", "EXECUTING", "supervisor", {"selected": selected_ids}, detail="EXECUTING")
                if kw.cancel_event.is_set():
                    return finish_killed()

                if not runtime_has_image(policy.image):
                    return finish_done("INCONCLUSIVE", ["SANDBOX_UNAVAILABLE"])

                verif_results: list[CheckResult] = []
                all_results: list[CheckResult] = []
                tool_calls = 0
                run_deadline = time.monotonic() + policy.limits.run_timeout_s

                for cid in selected_ids:
                    if kw.cancel_event.is_set():
                        return finish_killed()
                    if tool_calls >= policy.limits.max_tool_calls or time.monotonic() >= run_deadline:
                        return finish_done("INCONCLUSIVE", ["BUDGET_EXCEEDED"])

                    check = policy.get_check(cid)
                    tool_calls += 1
                    tc_id = emit(
                        "tool_call",
                        "EXECUTING",
                        "supervisor",
                        {"check_id": cid, "argv": list(check.argv)},
                        detail=cid,
                    )

                    try:
                        assert intake.snapshot_dir is not None
                        res = run_check_in_sandbox(
                            policy,
                            cid,
                            snapshot_dir=intake.snapshot_dir,
                            run_id=run_id,
                            cancel_event=kw.cancel_event,
                        )
                    except SandboxUnavailable:
                        return finish_done("INCONCLUSIVE", ["SANDBOX_UNAVAILABLE"])

                    if res.killed or kw.cancel_event.is_set():
                        return finish_killed()

                    tr_id = emit(
                        "tool_result",
                        "EXECUTING",
                        "sandbox",
                        {
                            "check_id": res.check_id,
                            "evidence_kind": res.evidence_kind,
                            "exit_code": res.exit_code,
                            "duration_s": res.duration_s,
                            "timed_out": res.timed_out,
                            "oom_killed": res.oom_killed,
                            "stdout_excerpt": res.stdout_excerpt,
                            "stderr_excerpt": res.stderr_excerpt,
                            "stdout_sha256": res.stdout_sha256,
                            "stderr_sha256": res.stderr_sha256,
                        },
                        refs=[tc_id],
                        detail=f"{res.check_id} exit={res.exit_code}",
                    )
                    all_results.append(res)
                    if res.evidence_kind == "supplied_evidence":
                        supplied_ids.append(res.check_id)
                    else:
                        cites.append(tr_id)
                        verif_results.append(res)
                        executed_records.append(
                            {
                                "id": res.check_id,
                                "exit_code": res.exit_code,
                                "duration_s": res.duration_s,
                                "stdout_sha256": res.stdout_sha256,
                                "stderr_sha256": res.stderr_sha256,
                            }
                        )

                if kw.cancel_event.is_set():
                    return finish_killed()

                if any(
                    r.exit_code not in (0, None) and not r.timed_out and not r.oom_killed
                    for r in verif_results
                ):
                    return finish_done("CHECKS-FAILED", [])

                fault_reasons: list[str] = []
                if any(r.oom_killed for r in all_results):
                    fault_reasons.append("OOM_KILLED")
                if any(r.timed_out for r in all_results):
                    fault_reasons.append("TIMEOUT")
                if fault_reasons:
                    return finish_done("INCONCLUSIVE", fault_reasons)

                if not verif_results:
                    return finish_done("INCONCLUSIVE", ["NO_VERIFICATION_EXECUTED"])

                executed_set = {r.check_id for r in verif_results}
                missing_applicable = [c for c in applicable_ids if c not in executed_set]
                if missing_applicable:
                    return finish_done("INCONCLUSIVE", ["APPLICABLE_CHECK_NOT_RUN"])

                return finish_done("CHECKS-PASSED", [])

        except AuditFailed as exc:
            kill_run_containers(run_id)
            try:
                tw.close()
            except Exception:
                pass
            if claimed_idem:
                _release_idempotency(out, idem_key, run_id)
            print(f"AUDIT_FAILED: {exc}", file=sys.stderr, flush=True)
            return EXIT_AUDIT_FAILED
    finally:
        if intake is not None:
            intake.cleanup()
