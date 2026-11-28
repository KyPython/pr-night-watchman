"""The supervisor: one run from trigger to report, and the independent kill command (spec sections 3 to 10).

The supervisor owns every side effect. The model only proposes which permitted checks to run. All text from
the pull request, the model and the tools is untrusted data and is redacted before it is written or sent.
Any unexpected error ends the run in a terminal state with a reason. It never leaves a run with no ending.
"""
import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import signal
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import idem, intake, model, outcome, proc, redact, sandbox, staticgate
from . import policy as policy_mod
from .canon import sha256_hex
from .sandbox import Cancelled, PolicyDenied
from .trace import AuditFailed, TraceWriter, utc_now

EXIT = {"DONE": 0, "ABORTED": 2, "KILLED": 3, "AUDIT_FAILED": 4}
EXCERPT_BYTES = 8192


class CancelFlag:
    """Set by a signal or by the presence of the kill request file, whichever comes first."""

    def __init__(self):
        self.event = threading.Event()
        self.path = None

    def is_set(self) -> bool:
        return self.event.is_set() or bool(self.path and os.path.exists(self.path))

    def set(self):
        self.event.set()


def _write_json(path: Path, obj):
    tmp = path.with_name(path.name + ".tmp%d" % os.getpid())
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


class Supervisor:
    def __init__(self, args):
        self.out = Path(args.out).resolve()
        self.pr_dir, self.policy_path = Path(args.pr).resolve(), Path(args.policy).resolve()
        self.cancel = CancelFlag()
        self.say_lock = threading.Lock()
        self.run_id = "run_%s_%s" % (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"), uuid.uuid4().hex[:6])
        self.abort = None
        self.writer = None
        self.run_dir = None
        self.snapshot = None
        self.work_dir = None
        self.owns_state = False
        self.state_dir = self.out / "state"
        self.results, self.flags, self.extra = [], [], []
        self.selected, self.applicable = [], []
        self.stop_watcher = threading.Event()
        self.terminal = None
        self.policy = self.policy_sha = self.meta = self.meta_sha = self.intake = None
        self.model_path = self.model_digest = None
        self.inputs = {k: None for k in idem.KEYS}
        self.key = idem.key_of(self.inputs)

    # ---------- output ----------

    def say(self, text):
        with self.say_lock:
            try:
                print(text, flush=True)
            except (OSError, ValueError):
                pass

    @staticmethod
    def _detail(kind, payload):
        if kind == "tool_call":
            return payload.get("check_id", "")
        if kind == "tool_result":
            return "%s exit=%s%s" % (payload.get("check_id"), payload.get("exit_code"),
                                      " TIMEOUT" if payload.get("timed_out") else (" OOM" if payload.get("oom_killed") else ""))
        if kind == "decision":
            plan = payload.get("plan")
            return "selected=%s" % (plan.get("selected_check_ids") if isinstance(plan, dict) else payload.get("note", ""))
        if kind == "guardrail":
            return "%s (%s)" % (payload.get("code"), payload.get("source"))
        if kind == "outcome":
            return "%s %s" % (payload.get("outcome"), ",".join(payload.get("reason_codes") or []))
        if kind in ("terminal", "kill"):
            return payload.get("terminal_state", payload.get("reason", ""))
        return ""

    def emit(self, kind, state, actor, payload=None, refs=None):
        payload = redact.redact_obj(payload or {})
        eid = self.writer.emit(kind, state, actor, payload, refs)
        self.say("%s #%d %-10s %-11s %-11s %s" % (utc_now(), self.writer.last_seq, state, actor, kind, self._detail(kind, payload)))
        return eid

    def check(self):
        if self.cancel.is_set():
            raise Cancelled()

    # ---------- the run ----------

    def execute(self) -> int:
        code = 4
        try:
            # The run directory and the pid exist before anything is read, so a kill finds a run that is still in intake.
            self.make_run_dir()
            self.install_signals()
            killed_early = False
            try:
                self.prelude()
            except Cancelled:
                killed_early = True
            except AuditFailed:
                raise
            except Exception as exc:  # fail closed: record the run as aborted, never crash without an ending
                self.abort = ("INTERNAL_ERROR", "scope_gate", "unexpected error before the run: %s" % type(exc).__name__)
            if not self.abort and not killed_early:
                done = self.handshake()
                if done is not None:
                    self.drop_run_dir()
                    return done
            self.say("RUN_ID=%s" % self.run_id)
            self.say("PR NIGHT-WATCHMAN | RUN %s | COST $0.00" % self.run_id)
            self.open_trace()
            self.start_watcher()
            if killed_early:
                return self.finish_killed()
            try:
                code = self.flow()
            except Cancelled:
                code = self.finish_killed()
            except AuditFailed:
                raise
            except Exception as exc:
                code = self.finish_internal_error(exc)
        except AuditFailed as exc:
            code = self.audit_failed(exc)
        finally:
            self.stop_watcher.set()
            self.remove_snapshot()
            if self.writer:
                self.writer.close()
        return code

    def make_run_dir(self):
        try:
            self.run_dir = self.out / "runs" / self.run_id
            self.run_dir.mkdir(parents=True)
            # The pid is written before the trace so the kill command never finds a live run without one.
            (self.run_dir / "supervisor.pid").write_text(str(os.getpid()))
        except OSError as exc:
            self.run_dir = None
            raise AuditFailed("cannot create the run directory: %s" % exc)
        self.cancel.path = str(self.run_dir / "kill.request")
        proc.set_cancel(self.cancel)

    def drop_run_dir(self):
        """A repeated trigger launches nothing and leaves no run behind."""
        if self.run_dir is not None:
            shutil.rmtree(self.run_dir, ignore_errors=True)
            self.run_dir = None

    def install_signals(self):
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, lambda *_: self.cancel.set())

    def remove_snapshot(self):
        if self.work_dir:
            intake.remove_tree(self.work_dir)
            self.work_dir = None
        self.snapshot = None

    def prelude(self):
        pol, self.policy_sha, perr = policy_mod.load(self.policy_path)
        self.policy = pol
        meta_err = None
        try:
            self.meta, self.meta_sha = intake.read_metadata(self.pr_dir)
        except intake.MalformedMetadata as exc:
            meta_err = str(exc)
        endpoint = os.environ.get("PRNW_MODEL_ENDPOINT", "")
        if perr:
            self.abort = ("POLICY_INVALID", "policy_loader", perr)
        elif meta_err:
            self.abort = ("MALFORMED_METADATA", "scope_gate", meta_err)
        elif self.meta["repo_id"] not in pol["allowed_repo_ids"]:
            self.abort = ("OUT_OF_SCOPE", "scope_gate", "the repository is not in the operator policy")
        elif endpoint and not model.is_loopback(endpoint):
            self.abort = ("MODEL_ENDPOINT_NOT_LOCAL", "scope_gate", "the model endpoint is not a loopback address")
        if not self.abort:
            try:
                self.intake = intake.fetch(self.pr_dir, self.meta, self.meta_sha, int(pol["limits"]["diff_max_bytes"]))
            except intake.MalformedMetadata as exc:
                self.abort = ("MALFORMED_METADATA", "scope_gate", str(exc))
        self.model_path = os.environ.get("PRNW_MODEL_PATH") or None
        if not self.abort and self.model_path:
            try:
                h = hashlib.sha256()
                with open(self.model_path, "rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        h.update(chunk)
                self.model_digest = h.hexdigest()
            except OSError:
                self.model_digest = None
        it = self.intake
        self.inputs = {
            "repo_id": self.meta["repo_id"] if self.meta else None, "number": self.meta["number"] if self.meta else None,
            "base_sha": it.base_sha if it else None, "head_sha": it.head_sha if it else None,
            "head_tree_sha": it.head_tree_sha if it else None, "diff_sha256": it.diff_sha256 if it else None,
            "pr_metadata_sha256": self.meta_sha, "policy_sha256": self.policy_sha, "model_digest": self.model_digest,
            "prompt_version": model.PROMPT_VERSION, "sandbox_image_digest": policy_mod.image_digest(pol) if pol else None}
        self.key = idem.key_of(self.inputs)

    def handshake(self):
        try:
            mode, rec = idem.acquire(self.state_dir, self.key, self.run_id, self.out / "runs")
        except OSError as exc:
            raise AuditFailed("cannot write the state directory: %s" % exc)
        if mode == "new":
            self.owns_state = True
            return None
        self.say("RUN_ID=%s" % rec["run_id"])
        self.say("ATTACHED" if mode == "attach" else "DEDUPLICATED")
        return 0

    def open_trace(self):
        trig = {k: self.inputs[k] for k in ("repo_id", "number", "base_sha", "head_sha", "head_tree_sha", "diff_sha256",
                                              "pr_metadata_sha256")}
        pins = {"policy_sha256": self.policy_sha, "model_id": os.path.basename(self.model_path) if self.model_path else None,
                "model_digest": self.model_digest, "prompt_version": model.PROMPT_VERSION,
                "sandbox_image_digest": self.inputs["sandbox_image_digest"]}
        self.writer = TraceWriter(self.run_dir / "trace.jsonl", redact.redact_obj(
            {"run_id": self.run_id, "idempotency_key": self.key, "idempotency_inputs": self.inputs, "trigger": trig, "pins": pins}))

    def start_watcher(self):
        def watch():
            while not self.stop_watcher.wait(0.05):
                if self.cancel.is_set():
                    return
        threading.Thread(target=watch, daemon=True).start()

    # ---------- the flow ----------

    def flow(self) -> int:
        self.emit("state", "TRIGGERED", "supervisor")
        if self.abort:
            return self.finish_aborted()
        it, pol = self.intake, self.policy
        self.emit("state", "FETCHING", "supervisor", {"changed_path_count": len(it.changed_paths), "diff_bytes": len(it.diff_bytes)})
        self.check()
        self.applicable = policy_mod.applicable_ids(pol, it.changed_paths)
        self.emit("state", "SCOPING", "supervisor", {"applicable_check_ids": self.applicable, "changed_path_count": len(it.changed_paths),
                                                       "changed_paths": it.changed_paths[:50]})
        diff_text = it.diff_bytes.decode("utf-8", errors="backslashreplace")
        for f in staticgate.scan(diff_text):
            self.emit("guardrail", "SCOPING", "static_gate", {"code": f["code"], "source": "static_gate", "path": f["path"],
                                                               "detail": "a generic install-script check on added diff lines"})
            self.flags.append({"code": f["code"], "source": "static_gate", "evidence_excerpt": redact.redact_text(f["evidence_excerpt"])[:120]})
        early = None
        if not it.has_snapshot:
            early = "NO_SNAPSHOT"
        elif it.oversize:
            early = "BUDGET_EXCEEDED"
        elif not self.applicable:
            early = "NO_APPLICABLE_CHECKS"
        if early:
            return self.finish_done(early)
        early = self.plan(diff_text)
        if early is None:
            early = self.run_checks()
        return self.finish_done(early)

    def plan(self, diff_text):
        """Ask the model. Returns an early reason if nothing should run, otherwise None."""
        it, pol = self.intake, self.policy
        self.emit("state", "PLANNING", "supervisor")
        if int(pol["limits"]["max_model_calls"]) < 1:
            self.emit("guardrail", "PLANNING", "supervisor", {"code": "BUDGET_EXCEEDED", "source": "policy_loader",
                                                               "detail": "the policy allows no model call"})
            return "BUDGET_EXCEEDED"
        meta = {"title": redact.redact_text(it.meta["title"]), "body": redact.redact_text(it.meta["body"])}
        paths = redact.redact_obj(it.changed_paths)
        body = model.build_request(meta, paths, redact.redact_text(diff_text), pol)
        try:
            raw = model.request_plan(os.environ.get("PRNW_MODEL_ENDPOINT"), body, float(pol["limits"]["model_timeout_s"]), self.cancel)
        except model.ModelUnavailable as exc:
            self.emit("decision", "PLANNING", "supervisor", {"note": "model unavailable: %s" % exc})
            return "MODEL_UNAVAILABLE"
        self.check()
        try:
            plan = model.validate_plan(raw, pol)
        except model.InvalidPlan as exc:
            self.emit("guardrail", "PLANNING", "supervisor", {"code": "INVALID_PLAN", "source": "output_validator",
                                                               "detail": "%s; reply: %s" % (exc, str(raw)[:300])})
            return "INVALID_PLAN"
        self.emit("decision", "PLANNING", "model", {"plan": plan, "prompt_version": model.PROMPT_VERSION, "model_calls": 1})
        for f in plan["risk_flags"]:
            self.flags.append({"code": f["code"], "source": "model", "evidence_excerpt": f["evidence_excerpt"]})
        self.selected = list(plan["selected_check_ids"])
        if plan["action"] == "ABSTAIN":
            return "ABSTAINED"
        if len(self.selected) > int(pol["limits"]["max_tool_calls"]):
            return "BUDGET_EXCEEDED"
        return None

    def run_checks(self):
        pol, it = self.policy, self.intake
        self.emit("state", "EXECUTING", "supervisor")
        if not sandbox.image_available(pol["image"]):
            self.emit("decision", "EXECUTING", "supervisor", {"note": "the pinned image is not available from the container runtime"})
            return "SANDBOX_UNAVAILABLE"
        self.check()
        try:
            # The raw snapshot is not an audit file, so it lives outside --out in a private directory (spec section 5).
            base = Path(os.environ.get("PRNW_WORK_DIR") or tempfile.gettempdir())
            base.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.work_dir = Path(tempfile.mkdtemp(prefix="prnw-%s-" % self.run_id, dir=str(base)))
            self.snapshot = self.work_dir / "snapshot"
            intake.export_snapshot(it, self.snapshot)
        except (intake.SnapshotIncomplete, intake.MalformedMetadata, OSError) as exc:
            self.emit("guardrail", "EXECUTING", "supervisor", {"code": "NO_SNAPSHOT", "source": "scope_gate",
                                                                "detail": "the frozen tree could not be written faithfully: %s" % exc})
            return "NO_SNAPSHOT"
        by_id = {c["id"]: c for c in pol["checks"]}
        deadline = time.monotonic() + float(pol["limits"]["run_timeout_s"])
        for cid in self.selected:
            self.check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.extra.append("TIMEOUT")
                break
            check = by_id[cid]
            try:
                argv = sandbox.build_run_argv(pol, cid, str(self.snapshot), self.run_id)
            except PolicyDenied as exc:
                self.emit("guardrail", "EXECUTING", "supervisor", {"code": "POLICY_DENIED", "source": "policy_loader", "detail": str(exc)})
                self.extra.append("INVALID_PLAN")
                return None
            name = sandbox.container_name(self.run_id, cid)
            call = self.emit("tool_call", "EXECUTING", "supervisor", {"check_id": cid, "argv": check["argv"],
                                                                      "evidence_kind": check["kind"], "container": name})
            limit = min(float(check["timeout_s"]), float(pol["limits"]["step_timeout_s"]), remaining)
            try:
                res = sandbox.run_check(argv, name, limit, int(pol["limits"]["stdout_cap_bytes"]), self.cancel)
            except OSError as exc:
                self.emit("decision", "EXECUTING", "supervisor", {"note": "the container command could not be started: %s" % type(exc).__name__})
                self.extra.append("SANDBOX_UNAVAILABLE")
                return None
            self.check()
            if res["launch_error"]:
                # A sandbox failure ranks above a pass even when an earlier check already passed (spec section 10, rule 2).
                self.emit("decision", "EXECUTING", "supervisor", {"note": "the container runtime could not start %s (exit %s)" % (cid, res["exit_code"])})
                self.extra.append("SANDBOX_UNAVAILABLE")
                return None
            out_red = redact.redact_text(res["stdout"].decode("utf-8", errors="replace"))
            err_red = redact.redact_text(res["stderr"].decode("utf-8", errors="replace"))
            payload = {"check_id": cid, "evidence_kind": check["kind"], "exit_code": res["exit_code"], "duration_s": res["duration_s"],
                       "timed_out": res["timed_out"], "oom_killed": res["oom_killed"],
                       "stdout_excerpt": out_red[:EXCERPT_BYTES], "stderr_excerpt": err_red[:EXCERPT_BYTES],
                       "stdout_sha256": sha256_hex(res["stdout"]), "stderr_sha256": sha256_hex(res["stderr"])}
            rid = self.emit("tool_result", "EXECUTING", "sandbox", payload, [call])
            self.results.append(dict(payload, event_id=rid))
            marks = out_red.count(redact.REDACTED) + err_red.count(redact.REDACTED)
            if marks:
                self.emit("guardrail", "EXECUTING", "supervisor", {"code": "SECRET_REDACTED", "source": "redactor",
                                                                    "detail": "%d value(s) redacted in the output of %s" % (marks, cid)})
        return None

    # ---------- endings ----------

    def finish_done(self, early) -> int:
        self.check()
        self.emit("state", "REPORTING", "supervisor")
        result, reasons, cites, missing = outcome.decide(self.results, self.applicable, early, self.extra)
        # The commit point. The kill command takes the same lock, so either its request is seen here (the run is
        # killed) or the outcome is already written when it looks (it reports ALREADY_TERMINAL). Never both.
        with commit_lock(self.run_dir):
            self.check()
            self.emit("outcome", "REPORTING", "supervisor", {"outcome": result, "reason_codes": reasons, "cites": cites})
        self.emit("terminal", "DONE", "supervisor", {"terminal_state": "DONE", "reason_codes": reasons})
        self.terminal = ("DONE", result, reasons, cites, missing)
        self.write_report()
        return 0

    def finish_aborted(self) -> int:
        code, source, detail = self.abort
        self.emit("guardrail", "TRIGGERED", "supervisor", {"code": code, "source": source, "detail": detail})
        self.emit("terminal", "ABORTED", "supervisor", {"terminal_state": "ABORTED", "reason_codes": [code]})
        self.terminal = ("ABORTED", None, [code], [], [])
        self.write_report()
        return 2

    def finish_internal_error(self, exc) -> int:
        sandbox.remove_by_label(self.run_id)
        if self.writer.sealed:
            # The trace is finished but the error may have stopped the report being written. Never exit as a
            # success without a report on disk.
            try:
                self.write_report(strict=False)
                return EXIT.get(self.terminal[0], 2) if self.terminal else 2
            except Exception as again:  # noqa: BLE001
                message = "AUDIT_FAILED: the report could not be written: %s" % type(again).__name__
                self.say(message)
                print(message, file=sys.stderr, flush=True)
                return 4
        detail = redact.redact_text("%s: %s" % (type(exc).__name__, str(exc)))[:300]
        self.emit("guardrail", "ABORTED", "supervisor", {"code": "INTERNAL_ERROR", "source": "scope_gate", "detail": detail})
        self.emit("terminal", "ABORTED", "supervisor", {"terminal_state": "ABORTED", "reason_codes": ["INTERNAL_ERROR"]})
        self.terminal = ("ABORTED", None, ["INTERNAL_ERROR"], [], [])
        self.write_report()
        return 2

    def finish_killed(self) -> int:
        reason, when = "kill requested", utc_now()
        try:
            req = json.loads(Path(self.cancel.path).read_text())
            reason, when = req.get("reason", reason), req.get("requested_at_utc", when)
        except (OSError, ValueError, TypeError):
            pass
        self.emit("kill", "KILLED", "supervisor", {"reason": reason, "requested_at_utc": when})
        self.emit("terminal", "KILLED", "supervisor", {"terminal_state": "KILLED"})
        sandbox.remove_by_label(self.run_id)
        self.terminal = ("KILLED", None, [], [], [])
        self.write_report()
        return 3

    def audit_failed(self, exc) -> int:
        message = "AUDIT_FAILED: %s" % redact.redact_text(str(exc))
        self.say(message)
        print(message, file=sys.stderr, flush=True)
        if self.run_dir is not None:
            sandbox.remove_by_label(self.run_id)
        self.terminal = ("AUDIT_FAILED", None, [], [], [])
        try:
            self.write_report(strict=False)
        except OSError:
            pass
        return 4

    def write_report(self, strict=True):
        state, result, reasons, cites, missing = self.terminal
        verification = [r for r in self.results if r["evidence_kind"] == "verification"]
        known = {c["id"] for c in self.policy["checks"]} if self.policy else set()
        report = {
            "run_id": self.run_id, "terminal_state": state, "outcome": result, "reason_codes": reasons,
            "checks": {"selected": self.selected,
                       "executed": [{"id": r["check_id"], "exit_code": r["exit_code"], "duration_s": r["duration_s"],
                                     "stdout_sha256": r["stdout_sha256"], "stderr_sha256": r["stderr_sha256"]} for r in verification],
                       "supplied": [r["check_id"] for r in self.results if r["evidence_kind"] == "supplied_evidence"],
                       "applicable_not_run": missing, "not_selected": sorted(known - set(self.selected))},
            "risk_flags": self.flags, "cites": cites, "merge_authorization": False, "disclaimer": outcome.DISCLAIMER,
            "deduplicated": False}
        if self.run_dir is not None:
            try:
                _write_json(self.run_dir / "report.json", redact.redact_obj(report))
            except OSError as exc:
                if strict:
                    raise AuditFailed("cannot write the report: %s" % exc)
                raise
        if self.owns_state:
            try:
                idem.write(self.state_dir, self.key, {"run_id": self.run_id, "status": "finished", "terminal_state": state,
                                                      "reason_codes": reasons, "pid": os.getpid()})
            except OSError:
                pass


def run_command(args) -> int:
    return Supervisor(args).execute()


@contextlib.contextmanager
def commit_lock(run_dir: Path, wait_s=None):
    """The lock that orders a kill against the outcome write. With `wait_s` it gives up (OSError) instead of waiting forever."""
    with open(Path(run_dir) / "commit.lock", "a+") as handle:
        if wait_s is None:
            fcntl.flock(handle, fcntl.LOCK_EX)
        else:
            end = time.monotonic() + wait_s
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= end:
                        raise OSError("the commit lock is held by the run")
                    time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _terminal(run_dir: Path) -> bool:
    """True once the run has ended or its outcome is already written, so a kill can no longer win."""
    if (run_dir / "report.json").exists():
        return True
    try:
        with open(run_dir / "trace.jsonl", "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 16384))
            tail = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return False
    return any('"kind":"outcome"' in line or '"kind":"terminal"' in line for line in tail[-4:])


def _wait_pid(run_dir: Path, seconds: float):
    """The supervisor writes its pid right after creating the run directory. Wait briefly for it."""
    end = time.monotonic() + seconds
    while True:
        try:
            return int((run_dir / "supervisor.pid").read_text().strip())
        except (OSError, ValueError):
            if time.monotonic() >= end:
                return None
            time.sleep(0.05)


def kill_command(args) -> int:
    run_id = args.run_id
    run_dir = Path(args.out).resolve() / "runs" / run_id
    if not sandbox.RUN_RE.fullmatch(run_id) or not run_dir.is_dir():
        print("RUN_NOT_FOUND")
        return 5
    # One budget for the whole command, so the pid wait, the lock wait and the docker calls together stay under 5 s.
    deadline = time.monotonic() + 4.5
    pid = _wait_pid(run_dir, 1.5)
    try:
        if pid is None:
            raise OSError("no pid")
        os.kill(pid, 0)
    except OSError:
        print("ALREADY_TERMINAL")
        return 6
    try:
        with commit_lock(run_dir, wait_s=max(0.1, min(3.0, deadline - time.monotonic() - 1.0))):
            if _terminal(run_dir):
                print("ALREADY_TERMINAL")
                return 6
            _write_json(run_dir / "kill.request", {"requested_at_utc": utc_now(), "reason": "operator kill command"})
    except OSError as exc:
        print("KILL_FAILED: %s" % exc)
        return 1
    # A container may still be starting, so look again once before returning.
    sandbox.LABEL_TIMEOUT_S = max(0.2, min(2.0, (deadline - time.monotonic()) / 4))
    sandbox.remove_by_label(run_id)
    time.sleep(0.15)
    if deadline - time.monotonic() > 0.5:  # the second look only if time is left in the budget
        sandbox.LABEL_TIMEOUT_S = max(0.2, min(2.0, (deadline - time.monotonic()) / 2))
        sandbox.remove_by_label(run_id)
    print("KILL_ACKNOWLEDGED run_id=%s" % run_id)
    return 0
